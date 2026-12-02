"""Full health & bug diagnostics for the openbot stack — every value is measured, never assumed.

GET  /api/diagnostics/full   -> run every check now and return the report
POST /api/diagnostics/run    -> same, with {"heal": true} to also trigger safe repairs
GET  /api/diagnostics/last   -> last report (cached for 20s)
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])

GATEWAY = "https://jakeha2024.alwaysdata.net/gateway"
LAST: dict = {}
CACHE_SECONDS = 20
ERRORS: list = []          # filled by the app middleware in main.py
ERRORS_MAX = 20


def _ms(t0: float) -> int:
    return int(round((time.time() - t0) * 1000))


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _cgroup_mem() -> tuple[int, int]:
    """Current and max bytes for this container, from cgroup v2 then v1."""
    cur = _read("/sys/fs/cgroup/memory.current")
    if cur:
        mx = _read("/sys/fs/cgroup/memory.max")
        return int(cur), (int(mx) if mx.isdigit() else 0)
    cur = _read("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    mx = _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if cur:
        return int(cur), (int(mx) if mx.isdigit() else 0)
    return 0, 0


def _cpu_quota() -> float:
    q = _read("/sys/fs/cgroup/cpu.max")
    if q:
        parts = q.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and int(parts[1]):
            return round(int(parts[0]) / int(parts[1]), 2)
    quota = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period = _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota.lstrip("-").isdigit() and period.isdigit() and int(period) and int(quota) > 0:
        return round(int(quota) / int(period), 2)
    return float(os.cpu_count() or 1)


async def check_server() -> dict:
    t0 = time.time()
    used, cap = _cgroup_mem()
    disk = shutil.disk_usage("/")
    cpu = _cpu_quota()
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    mem_pct = round(used / cap * 100) if cap else 0
    disk_free_gb = round(disk.free / 1024 ** 3, 1)
    state = "ok"
    notes = []
    if mem_pct >= 88:
        state = "warn"
        notes.append("메모리 %d%%" % mem_pct)
    if disk_free_gb < 0.5:
        state = "warn" if state == "ok" else state
        notes.append("디스크 여유 %.1fGB" % disk_free_gb)
    detail = "CPU %.1f코어 · RAM %d%% (%.0f/%.0fMB) · 디스크 여유 %.1fGB · load %.2f" % (
        cpu, mem_pct, used / 1024 ** 2, cap / 1024 ** 2, disk_free_gb, load)
    return {"key": "server", "name": "서버·파드", "state": state,
            "detail": detail + (" · " + ", ".join(notes) if notes else ""), "ms": _ms(t0),
            "data": {"cpu_cores": cpu, "mem_used": used, "mem_cap": cap, "mem_pct": mem_pct,
                     "disk_free_gb": disk_free_gb, "load1": round(load, 2)}}


async def check_models() -> dict:
    t0 = time.time()
    import free_router
    try:
        entries, stale = await asyncio.wait_for(free_router.catalog.read(display=True), 12)
    except Exception as exc:  # noqa: BLE001
        free_router.catalog.next_try = 0  # let the next request retry the upstream right away
        return {"key": "models", "name": "모델 풀", "state": "bad",
                "detail": "모델 목록을 못 받았습니다: %s (다음 요청에서 재시도하도록 초기화)" % type(exc).__name__,
                "ms": _ms(t0), "data": {"error": str(exc)[:200]}}
    extra = {**free_router.groq_models(), **free_router.gemini_models()}
    total = len(entries) + len(extra)
    keys = {k: bool(os.getenv(k, "").strip()) for k in
            ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "HF_TOKEN")}
    state = "ok"
    notes = []
    if total == 0:
        state = "bad"
        notes.append("모델 0개")
    if stale:
        state = "warn" if state == "ok" else state
        notes.append("캐시된 목록(최신 아님)")
    missing = [k for k, v in keys.items() if not v and k.endswith("_KEY")]
    if missing:
        state = "warn" if state == "ok" else state
        notes.append("키 없음: " + ",".join(missing))
    detail = "모델 %d개 (OpenRouter %d · Groq %d · Gemini %d)%s" % (
        total, len(entries), len(extra) - len(free_router.gemini_models()), len(free_router.gemini_models()),
        (" · " + ", ".join(notes)) if notes else "")
    return {"key": "models", "name": "모델 풀", "state": state, "detail": detail, "ms": _ms(t0),
            "data": {"total": total, "stale": stale, "keys": keys}}


async def check_chat() -> dict:
    t0 = time.time()
    import free_router
    slots_free = not free_router.slots.locked()
    recent = len(free_router.attempts)
    state = "ok"
    detail = "라우터 정상 · 최근 60초 요청 %d건 · 동시 슬롯 %s" % (recent, "여유" if slots_free else "포화")
    if not slots_free:
        state = "warn"
    # one real upstream round-trip: the public model catalog OpenRouter serves
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as c:
            r = await c.get(free_router.BASE + "/models")
        ok = r.status_code == 200
        detail += " · OpenRouter /models %d (%dms)" % (r.status_code, _ms(t0))
        if not ok:
            state = "bad"
    except Exception as exc:  # noqa: BLE001
        state = "bad"
        detail += " · OpenRouter 응답 없음 (%s)" % type(exc).__name__
    return {"key": "chat", "name": "채팅 경로", "state": state, "detail": detail, "ms": _ms(t0),
            "data": {"slots_free": slots_free, "recent_requests": recent}}


async def check_video() -> dict:
    t0 = time.time()
    import video
    import video_queue
    detail = []
    state = "ok"
    configured = bool(os.getenv("HF_TOKEN", "").strip())
    if not configured:
        state = "bad"
        detail.append("HF_TOKEN 없음")
    try:
        used = await asyncio.wait_for(video.usage_counter.read(video.current_month()), 6)
        detail.append("HF 영상 %d/%d" % (used, video.CAP))
        if used >= video.CAP:
            state = "warn" if state == "ok" else state
            detail.append("이번 달 한도 소진")
    except Exception as exc:  # noqa: BLE001
        detail.append("사용량 확인 실패(%s)" % type(exc).__name__)
        state = "warn" if state == "ok" else state
    try:
        active = bool(video.active)
        detail.append("진행 중 %s" % ("있음" if active else "없음"))
    except Exception:  # noqa: BLE001
        pass
    return {"key": "video", "name": "영상 파이프라인", "state": state,
            "detail": " · ".join(detail), "ms": _ms(t0),
            "data": {"hf_token": configured}}


async def check_gateway() -> dict:
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=9, follow_redirects=True) as c:
            r = await c.get(GATEWAY, headers={"Cache-Control": "no-cache"})
        text = r.text[:4000]
        up = down = None
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                for k in ("up", "up_nodes", "online"):
                    if isinstance(data.get(k), int):
                        up = data[k]
                        break
                for k in ("down", "down_nodes", "offline"):
                    if isinstance(data.get(k), int):
                        down = data[k]
                        break
                if up is None and isinstance(data.get("nodes"), list):
                    nodes = data["nodes"]
                    up = sum(1 for n in nodes if str(n.get("state", n.get("status", ""))).lower() in ("up", "ok", "online"))
                    down = len(nodes) - up
        except ValueError:
            pass
        started = text.count("UP") if up is None else 0
        state = "ok" if r.status_code == 200 else "warn"
        if up == 0:
            state = "bad"
        detail = "게이트웨이 %d (%dms)" % (r.status_code, _ms(t0))
        if up is not None:
            detail += " · 노드 UP %s / DOWN %s" % (up, down)
        elif started:
            detail += " · 응답에 UP %d회" % started
        return {"key": "gateway", "name": "분산 게이트웨이", "state": state, "detail": detail,
                "ms": _ms(t0), "data": {"status": r.status_code, "up": up, "down": down}}
    except Exception as exc:  # noqa: BLE001
        return {"key": "gateway", "name": "분산 게이트웨이", "state": "bad",
                "detail": "게이트웨이 응답 없음 (%s)" % type(exc).__name__, "ms": _ms(t0), "data": {}}


async def check_storage() -> dict:
    t0 = time.time()
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        return {"key": "storage", "name": "스토리지·백업", "state": "warn",
                "detail": "HF_TOKEN 없음 — 영상·백업 저장소 확인 불가", "ms": _ms(t0), "data": {}}
    try:
        async with httpx.AsyncClient(timeout=9) as c:
            r = await c.get("https://huggingface.co/api/whoami-v2", headers={"Authorization": "Bearer " + token})
            ok = r.status_code == 200
            who = ""
            if ok:
                who = (r.json().get("name") or "")[:40]
        state = "ok" if ok else "bad"
        detail = "Hugging Face %s (%dms)" % (("연결됨 · " + who) if ok else "인증 실패 %d" % r.status_code, _ms(t0))
        return {"key": "storage", "name": "스토리지·백업", "state": state, "detail": detail,
                "ms": _ms(t0), "data": {"status": r.status_code}}
    except Exception as exc:  # noqa: BLE001
        return {"key": "storage", "name": "스토리지·백업", "state": "bad",
                "detail": "Hugging Face 응답 없음 (%s)" % type(exc).__name__, "ms": _ms(t0), "data": {}}


CHECKS = [
    ("server", check_server),
    ("models", check_models),
    ("chat", check_chat),
    ("video", check_video),
    ("gateway", check_gateway),
    ("storage", check_storage),
]


def check_errors() -> dict:
    """Errors recorded by the app middleware (last 20) and the process start time."""
    t0 = time.time()
    items = list(ERRORS)[-6:]
    state = "ok" if not items else ("warn" if len(items) < 4 else "bad")
    detail = "최근 오류 없음" if not items else "%d건: %s" % (
        len(ERRORS), " / ".join("%s %s" % (e.get("path"), e.get("status")) for e in items[:4]))
    return {"key": "errors", "name": "최근 오류 로그", "state": state, "detail": detail,
            "ms": _ms(t0), "data": {"items": items}}


async def report(heal: bool = False) -> dict:
    t0 = time.time()
    mixed = [fn() for _, fn in CHECKS]
    results = await asyncio.gather(*(asyncio.sleep(0, result=m) if not asyncio.iscoroutine(m) else m for m in mixed),
                                   return_exceptions=True)
    checks = []
    healed = []
    for (key, _), res in zip(CHECKS, results):
        if isinstance(res, BaseException):
            checks.append({"key": key, "name": key, "state": "bad",
                           "detail": "점검 실패: %s" % type(res).__name__, "ms": 0, "data": {}})
        else:
            checks.append(res)
    checks.append(check_errors())

    if heal:
        # 1) a dead model catalog: drop the backoff so the next chat retries upstream now
        if any(c["key"] == "models" and c["state"] == "bad" for c in checks):
            try:
                import free_router
                free_router.catalog.next_try = 0
                healed.append("모델 카탈로그 재시도 예약")
            except Exception:  # noqa: BLE001
                pass
        # 2) gateway: one clean re-probe with cache busting
        if any(c["key"] == "gateway" and c["state"] == "bad" for c in checks):
            try:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.get(GATEWAY + "?t=%d" % int(time.time()), headers={"Cache-Control": "no-cache"})
                if r.status_code == 200:
                    healed.append("게이트웨이 재조회 정상(%d)" % r.status_code)
            except Exception:  # noqa: BLE001
                pass
        # 3) stale catalog that still serves: refresh in the background
        if any(c["key"] == "models" and c["state"] == "warn" for c in checks):
            try:
                import free_router
                free_router.catalog.updated = float("-inf")
                healed.append("모델 목록 새로고침")
            except Exception:  # noqa: BLE001
                pass

    counts = {s: sum(1 for c in checks if c["state"] == s) for s in ("ok", "warn", "bad")}
    doc = {
        "at": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": _ms(t0),
        "summary": counts,
        "checks": checks,
        "healed": healed,
        "version": os.getenv("APP_VERSION", "openbot-2"),
    }
    LAST.clear()
    LAST.update(doc)
    return doc


@router.get("/full")
async def full():
    if LAST and (time.time() - datetime.fromisoformat(LAST["at"]).timestamp()) < CACHE_SECONDS:
        return JSONResponse(LAST)
    return JSONResponse(await report())


@router.post("/run")
async def run(heal: bool = Body(default=False, embed=True)):
    return JSONResponse(await report(heal=heal))


@router.get("/last")
async def last():
    return JSONResponse(LAST or {"checks": [], "summary": {}, "at": None})
