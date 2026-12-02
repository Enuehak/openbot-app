"""self_heal — openbot.ink 상시 자동 복원(Self-Healing Watchdog).

60초마다(diagnostics 와 무관하게) 스스로 돌면서 아래를 감시·복구한다.

  1. 모델 풀: 429·5xx·하드 실패를 격리/쿨다운하고, 6시간 뒤 재프로브로 복구.
     OpenRouter 쪽이 전부 막혔으면 Groq/Gemini 키로 자동 전환. 여러 키가 설정돼 있으면
     일일 한도(429 daily limit)에서 다음 키로 로테이션한다.
  2. 영상 큐: 진행 표시가 STUCK 초과로 멈춘 job 을 실패 처리하고 임시 폴더를 지운 뒤
     워커가 죽었으면 다시 띄운다. `video.active` 가 고착되면 상태를 복원한다.
  3. 임시 파일: 오래된 영상 작업 폴더·대용량 /tmp 파일을 지워 디스크를 되찾는다.
  4. 모델 카탈로그 백오프가 고착되면 재조회를 예약한다.

복구 이력은 /api/heal/status, /api/diagnostics/full 의 healing 섹션,
POST /api/diagnostics/run {"heal":true} 의 healed/actions 로 노출된다.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter

import pool

router = APIRouter(prefix="/api/heal", tags=["self-heal"])

INTERVAL = int(os.getenv("WATCHDOG_INTERVAL", "60"))
STUCK_SECONDS = int(os.getenv("VIDEO_STUCK_SECONDS", "2700"))
TMP_MAX_AGE = int(os.getenv("TMP_MAX_AGE", str(6 * 3600)))
BIG_FILE = 200 * 1024 ** 2
PROBE_FRESH = int(os.getenv("PROBE_FRESH", "900"))

HEAL = {
    "started": int(time.time()),
    "runs": 0,
    "last_run": 0,
    "last_ok": 0,
    "last_actions": [],
    "history": deque(maxlen=200),
    "stats": {"probes": 0, "revived": 0, "pruned": 0, "stuck_jobs": 0, "cooling_expired": 0,
              "temp_bytes": 0, "worker_restarts": 0, "state_resets": 0, "key_rotations": 0},
}
_TASK: asyncio.Task | None = None
_ACTIVE_SINCE = {"on": 0.0}


def _now() -> int:
    return int(time.time())


def log(action: str, detail: str, ok: bool = True, kind: str = "heal") -> None:
    item = {"at": _now(), "iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind, "action": action, "detail": detail, "ok": ok}
    HEAL["last_actions"].append(item)
    HEAL["history"].append(item)
    print("[self_heal] %s — %s" % (action, detail), flush=True)


# --------------------------------------------------------------------------- 모델 풀
async def heal_pool(force: bool = False) -> list[dict]:
    import free_router
    done: list[dict] = []
    deadline = time.time() + (45 if force else 20)   # 점검 버튼이 오래 매달리지 않게 하는 예산
    try:
        ids = await free_router.catalog_ids()
    except Exception:  # noqa: BLE001
        ids = list(getattr(free_router.catalog, "items", {}))

    # 1) 만료된 쿨다운 정리 (모델을 되살린 것이 아니라 '다시 시도 가능'으로 돌린 것)
    for model in pool.expire_cooldowns():
        HEAL["stats"]["cooling_expired"] += 1

    # 2) 격리 해제 시점이 된 모델은 실제로 재보고, 살아나면 복구
    for model in pool.revive_due()[:3]:
        if time.time() > deadline:
            break
        res = await free_router.probe(model, wait=20)
        HEAL["stats"]["probes"] += 1
        free_router.apply_probe(model, res)
        if res.get("ok"):
            pool.revive(model, res.get("ms", 0))
            HEAL["stats"]["revived"] += 1
            item = {"at": _now(), "action": "모델 복구", "detail": "%s (%dms)" % (model, res.get("ms", 0)), "ok": True}
            done.append(item)
            log(item["action"], item["detail"])
        else:
            pool.record(model)["revive_at"] = _now() + 1800

    # 3) 정기 프로브: 오래 확인하지 않은 모델을 순위대로 조금씩
    if not force and getattr(free_router.slots, "_value", 0) <= 0:
        return done
    now = time.time()
    stale = [m for m in sorted(set(ids) | set(pool.HEALTH), key=pool.rank)
             if pool.configured(m) and now - pool.record(m)["last"] > PROBE_FRESH]
    for model in stale[:2 if not force else 4]:
        if getattr(free_router.slots, "_value", 1) <= 0 or time.time() > deadline:
            break
        res = await free_router.probe(model, wait=20)
        HEAL["stats"]["probes"] += 1
        before = bool(pool.record(model)["pruned"])
        free_router.apply_probe(model, res)
        after = bool(pool.record(model)["pruned"])
        if after and not before:
            HEAL["stats"]["pruned"] += 1
            item = {"at": _now(), "action": "불량 모델 자동 삭제", "detail": "%s — %s" % (model, res.get("reason")), "ok": True}
            done.append(item)
            log(item["action"], item["detail"])
        elif res.get("ok") and before:
            HEAL["stats"]["revived"] += 1

    # 4) 카탈로그 백오프 고착 해제
    try:
        cat = free_router.catalog
        if now - getattr(cat, "updated", 0) > 1200 and getattr(cat, "next_try", 0) > now:
            cat.next_try = 0
            done.append({"at": _now(), "action": "모델 카탈로그 재조회 예약", "detail": "20분 이상 갱신 없음", "ok": True})
            log("모델 카탈로그 재조회 예약", "20분 이상 갱신 없음")
    except Exception:  # noqa: BLE001
        pass
    return done


# --------------------------------------------------------------------------- 영상 큐
async def heal_video() -> list[dict]:
    done: list[dict] = []
    try:
        import video
        import video_queue
    except Exception:  # noqa: BLE001
        return done
    now = time.time()
    jobs = getattr(video_queue, "jobs", {}) or {}
    work = Path(os.getenv("VIDEO_WORK", "/tmp/openbot-video"))
    running = 0
    for job in list(jobs.values()):
        stage = getattr(job, "stage", "?")
        if stage in ("done", "error") or getattr(job, "finished", None):
            continue
        running += 1
        created = getattr(job, "created", now)
        stage_started = getattr(job, "stage_started", created)
        if now - created > STUCK_SECONDS or now - stage_started > STUCK_SECONDS:
            detail = "%s 단계 %d분 정지 → 실패 처리" % (stage, int((now - stage_started) / 60))
            try:
                job.error = "watchdog: stuck in %s" % stage
                job.stage = "error"
                job.finished = now
            except Exception:  # noqa: BLE001
                pass
            shutil.rmtree(work / getattr(job, "id", ""), ignore_errors=True)
            HEAL["stats"]["stuck_jobs"] += 1
            item = {"at": _now(), "action": "멈춘 영상 작업 정리", "detail": "%s — %s" % (getattr(job, "id", "?")[:8], detail), "ok": True}
            done.append(item)
            log(item["action"], item["detail"])
    try:
        if hasattr(video_queue, "prune"):
            video_queue.prune()
    except Exception:  # noqa: BLE001
        pass

    # 워커가 죽었는데 큐에 일이 남아 있으면 다시 띄운다
    try:
        q = getattr(video_queue, "queue", None)
        worker = getattr(video_queue, "worker_task", None)
        pending = q.qsize() if q is not None and hasattr(q, "qsize") else 0
        if pending and (worker is None or worker.done()):
            video_queue.worker_task = asyncio.create_task(video_queue.worker())
            HEAL["stats"]["worker_restarts"] += 1
            item = {"at": _now(), "action": "영상 워커 재시작", "detail": "대기 %d건" % pending, "ok": True}
            done.append(item)
            log(item["action"], item["detail"])
    except Exception:  # noqa: BLE001
        pass

    # video.active 고착 복원
    try:
        active = bool(getattr(video, "active", False))
        if active and running == 0:
            _ACTIVE_SINCE["on"] = _ACTIVE_SINCE["on"] or now
            if now - _ACTIVE_SINCE["on"] > 900:
                video.reset_video_state()
                HEAL["stats"]["state_resets"] += 1
                item = {"at": _now(), "action": "영상 상태 복원", "detail": "active 플래그 15분 고착", "ok": True}
                done.append(item)
                log(item["action"], item["detail"])
                _ACTIVE_SINCE["on"] = 0.0
        else:
            _ACTIVE_SINCE["on"] = 0.0
    except Exception:  # noqa: BLE001
        pass
    return done


# --------------------------------------------------------------------------- 임시 파일
def heal_temp() -> list[dict]:
    import video_queue
    now = time.time()
    freed = 0
    removed = 0
    active = {getattr(j, "id", "") for j in (getattr(video_queue, "jobs", {}) or {}).values()
              if getattr(j, "stage", "done") not in ("done", "error")}
    work = Path(os.getenv("VIDEO_WORK", "/tmp/openbot-video"))
    if work.is_dir():
        for path in work.iterdir():
            if path.name.split(".")[0] in active:
                continue
            try:
                age = now - path.stat().st_mtime
            except OSError:
                continue
            if age < TMP_MAX_AGE:
                continue
            size = 0
            if path.is_dir():
                for sub in path.rglob("*"):
                    try:
                        size += sub.stat().st_size
                    except OSError:
                        pass
                shutil.rmtree(path, ignore_errors=True)
            else:
                size = path.stat().st_size
                path.unlink(missing_ok=True)
            freed += size
            removed += 1
    tmp = Path("/tmp")
    if tmp.is_dir():
        for path in tmp.iterdir():
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > BIG_FILE and now - stat.st_mtime > TMP_MAX_AGE:
                try:
                    path.unlink()
                    freed += stat.st_size
                    removed += 1
                except OSError:
                    pass
    if not removed:
        return []
    HEAL["stats"]["temp_bytes"] += freed
    item = {"at": _now(), "action": "임시 파일 정리", "detail": "%d개 · %.1fMB 회수" % (removed, freed / 1024 ** 2), "ok": True}
    log(item["action"], item["detail"])
    return [item]


# --------------------------------------------------------------------------- 실행
async def run_once(reason: str = "watchdog", force: bool = False) -> dict:
    started = time.time()
    HEAL["last_actions"] = []
    actions: list[dict] = []
    try:
        actions += await heal_pool(force=force)
    except Exception as exc:  # noqa: BLE001
        log("모델 풀 복구 오류", type(exc).__name__, ok=False, kind="error")
    try:
        actions += await heal_video()
    except Exception as exc:  # noqa: BLE001
        log("영상 큐 복구 오류", type(exc).__name__, ok=False, kind="error")
    try:
        actions += heal_temp()
    except Exception as exc:  # noqa: BLE001
        log("임시 파일 정리 오류", type(exc).__name__, ok=False, kind="error")

    HEAL["runs"] += 1
    HEAL["last_run"] = _now()
    HEAL["last_ok"] = _now() if all(a.get("ok", True) for a in actions) else HEAL["last_ok"]
    HEAL["last_actions"] = actions
    return {"reason": reason, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ms": int((time.time() - started) * 1000), "actions": actions,
            "healed": ["%s — %s" % (a["action"], a["detail"]) for a in actions]}


async def watchdog() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await run_once("watchdog")
        except Exception as exc:  # noqa: BLE001
            print("[self_heal] watchdog error:", type(exc).__name__, exc, flush=True)
        await asyncio.sleep(INTERVAL)


def start() -> None:
    global _TASK
    if _TASK is None or _TASK.done():
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            print("[self_heal] no running loop — watchdog not started", flush=True)
            return
        _TASK = loop.create_task(watchdog())
        print("[self_heal] watchdog started", flush=True)


def status() -> dict:
    return {
        "running": bool(_TASK and not _TASK.done()),
        "interval": INTERVAL,
        "started": HEAL["started"],
        "runs": HEAL["runs"],
        "last_run": HEAL["last_run"],
        "age": _now() - HEAL["last_run"] if HEAL["last_run"] else None,
        "last_actions": HEAL["last_actions"],
        "history": list(HEAL["history"])[-15:],
        "stats": HEAL["stats"],
        "stuck_seconds": STUCK_SECONDS,
    }


@router.get("/status")
async def status_route():
    return {"watchdog": status(), "pool": pool.summary()}


@router.post("/run")
async def run_route(body: dict | None = None):
    return await run_once("manual", force=True)
