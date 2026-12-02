"""pool — 무료 모델 풀 정책·건강 상태 (2026-12-02, 🛡️ 안정화).

이 모듈은 '어느 모델이 살아있고, 다음에 무엇을 쓸지'만 결정한다.
전송은 free_router 가 하고, 여기서는

  * 지능·속도 실측 순서(ORDER)로 후보 체인을 만든다
  * 429/5xx 는 짧은 쿨다운, 401/402/403/404/410·모델 삭제는 자동 prune(목록에서 제거)
  * prune 된 모델은 사유와 함께 /api/free/models 의 pruned 로 노출하고,
    일정 시간(REVIVE) 뒤 워치독이 다시 재보고 살아나면 복구한다
  * 상태는 /tmp 에 best-effort 로 저장해 재시작 직후에도 유지한다

상태 파일이 없거나 읽히지 않아도 동작에는 지장이 없다.
"""
from __future__ import annotations

import json
import os
import time
from collections import deque

# OpenRouter 무료 모델 — 2026-12-02 실측(같은 한국어 질문): super-vl 10.6s/1,237자,
# ultra 27.7s/1,817자, lightning 10.9s/250자, ernie·gemma 는 429 잦음.
ORDER = [
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-lightning:free",
    "baidu/ernie-5.5-flash-preview:free",
    "google/gemma-4-31b-it:free",
]
# 다른 제공사(자체 키) 모델은 체인 뒤쪽에 둔다.
EXTRA_ORDER = [
    "groq/gpt-oss-120b:free",
    "groq/qwen3.8-27b:free",
    "groq/gpt-oss-20b:free",
    "gemini/gemini-3.5-flash-lite:free",
    "gemini/gemini-3.5-flash:free",
    "gemini/gemini-3.8-flash:free",
    "gemini/gemma-4-31b-it:free",
]
AUTO = "openrouter/free"

COOLDOWN_RATE = 90          # 429: 90초부터 지수 백오프
COOLDOWN_MAX = 1800
COOLDOWN_SOFT = 15          # 5xx/타임아웃 첫 실패는 짧게, 연속이면 늘어난다
HARD_CODES = {"401", "402", "403", "404", "410", "model_removed", "not_configured"}
PRUNE_AFTER_HARD = 2        # 같은 하드 실패 2회 연속이면 목록에서 제거
PRUNE_AFTER_SOFT = 4        # 5xx/타임아웃 4회 연속이면 격리
REVIVE_AFTER = 6 * 3600     # 6시간 뒤 워치독이 재시도해 살아나면 복구
STATE_PATH = os.getenv("POOL_STATE", "/tmp/openbot-pool-state.json")

HEALTH: dict[str, dict] = {}
RECENT = deque(maxlen=120)


def rank(model: str) -> int:
    if model == AUTO:
        return -1
    if model in ORDER:
        return ORDER.index(model)
    if model in EXTRA_ORDER:
        return 100 + EXTRA_ORDER.index(model)
    if model.startswith("openrouter/"):
        return 60
    if model.startswith("groq/"):
        return 110
    if model.startswith("gemini/"):
        return 160
    return 200


def provider_label(model: str) -> str:
    if model.startswith("groq/"):
        return "Groq"
    if model.startswith("gemini/"):
        return "Google Gemini"
    if model.startswith("cerebras/"):
        return "Cerebras"
    if model.startswith("cloudflare/"):
        return "Cloudflare Workers AI"
    if model.startswith("cohere/"):
        return "Cohere"
    if model.startswith("zai/") or model.startswith("z.ai/"):
        return "Z.AI"
    if model.startswith("hf/") or model.startswith("huggingface/"):
        return "Hugging Face"
    if model == AUTO:
        return "OpenRouter (무료 자동 선택)"
    return "OpenRouter"


# --------------------------------------------------------------------------- 키 링
# 여러 키를 콤마로 넣어 두면(GEMINI_API_KEYS= 키1,키2 …) 일일 한도(429)에서 다음 키로 넘어간다.
KEY_INDEX: dict[str, int] = {}


def keys_for(prefix: str) -> list[str]:
    multi = os.getenv(prefix + "_API_KEYS", "")
    single = os.getenv(prefix + "_API_KEY", "")
    ring = [k.strip() for k in multi.split(",") if k.strip()]
    if not ring and single.strip():
        ring = [single.strip()]
    return ring


def current_key(prefix: str) -> str:
    ring = keys_for(prefix)
    if not ring:
        return ""
    return ring[KEY_INDEX.get(prefix, 0) % len(ring)]


def rotate_key(prefix: str, reason: str = "") -> bool:
    ring = keys_for(prefix)
    if len(ring) < 2:
        return False
    KEY_INDEX[prefix] = (KEY_INDEX.get(prefix, 0) + 1) % len(ring)
    RECENT.append({"at": int(time.time()), "model": prefix, "action": "키 로테이션",
                   "detail": "%d/%d번 키로 전환%s" % (KEY_INDEX[prefix] + 1, len(ring),
                                                  (" — " + reason) if reason else "")})
    _save()
    return True


def _key_for(model: str) -> str:
    if model.startswith("groq/"):
        return "GROQ_API_KEY"
    if model.startswith("gemini/"):
        return "GEMINI_API_KEY"
    return "OPENROUTER_API_KEY"


def configured(model: str) -> bool:
    return bool(os.getenv(_key_for(model), "").strip())


def record(model: str) -> dict:
    return HEALTH.setdefault(model, {
        "fails": 0, "ok": None, "reason": "", "ms": 0, "last": 0,
        "cooldown_until": 0, "pruned_at": 0, "revive_at": 0, "pruned": False,
        "cooldown_level": 0, "success": 0, "failure": 0,
    })


def available(model: str, now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    h = HEALTH.get(model)
    if h is None:
        return True
    if h["pruned"]:
        return False
    return not h["cooldown_until"] or h["cooldown_until"] <= now


def note_success(model: str, ms: int = 0) -> None:
    h = record(model)
    h.update(ok=True, fails=0, reason="", ms=int(ms or 0), last=int(time.time()),
             cooldown_until=0, cooldown_level=0, success=h["success"] + 1)
    if h["pruned"]:
        h.update(pruned=False, pruned_at=0, revive_at=0)
        RECENT.append({"at": int(time.time()), "model": model, "action": "모델 복구", "detail": "재시도 성공"})
    _save()


def note_failure(model: str, code: int, detail: str = "", retry_after: float = 0) -> None:
    """code: 업스트림/내부 HTTP 코드. 429 는 쿨다운, 하드 코드는 2회면 prune."""
    now = time.time()
    h = record(model)
    h["fails"] += 1
    h["failure"] += 1
    h["last"] = int(now)
    h["ok"] = False
    tag = str(code) + ((" " + detail) if detail else "")
    h["reason"] = tag[:120]
    if str(code) in HARD_CODES or detail in HARD_CODES:
        if h["fails"] >= PRUNE_AFTER_HARD:
            h.update(pruned=True, pruned_at=int(now), revive_at=int(now + REVIVE_AFTER), cooldown_until=0)
            RECENT.append({"at": int(now), "model": model, "action": "자동 삭제",
                           "detail": "%s (%d회 연속)" % (tag, h["fails"])})
        else:
            h["cooldown_until"] = now + COOLDOWN_SOFT
        _save()
        return
    if code == 429 or detail in ("busy", "upstream_busy", "daily_limit"):
        h["cooldown_level"] = min(h["cooldown_level"] + 1, 6)
        wait = retry_after or min(COOLDOWN_RATE * (2 ** (h["cooldown_level"] - 1)), COOLDOWN_MAX)
        h["cooldown_until"] = now + min(wait, COOLDOWN_MAX)
        _save()
        return
    if h["fails"] >= PRUNE_AFTER_SOFT:
        h.update(pruned=True, pruned_at=int(now), revive_at=int(now + REVIVE_AFTER))
        RECENT.append({"at": int(now), "model": model, "action": "자동 삭제",
                       "detail": "%s (%d회 연속)" % (tag, h["fails"])})
    else:
        h["cooldown_until"] = now + min(COOLDOWN_SOFT * (2 ** max(0, h["fails"] - 1)), 300)
    _save()


def revive(model: str, ms: int = 0) -> None:
    note_success(model, ms)


def pruned_list() -> list[dict]:
    out = []
    for model, h in sorted(HEALTH.items(), key=lambda kv: kv[1].get("pruned_at", 0), reverse=True):
        if h["pruned"]:
            out.append({"id": model, "reason": h["reason"], "at": h["pruned_at"],
                        "revive_at": h["revive_at"], "fails": h["fails"]})
    return out


def cooling(now: float | None = None) -> list[dict]:
    now = now if now is not None else time.time()
    return [{"id": m, "until": int(h["cooldown_until"]), "left": int(h["cooldown_until"] - now),
             "reason": h["reason"]} for m, h in HEALTH.items()
            if (not h["pruned"]) and h["cooldown_until"] > now]


def summary() -> dict:
    now = time.time()
    alive = [m for m, h in HEALTH.items() if not h["pruned"] and not (h["cooldown_until"] > now)]
    return {
        "tracked": len(HEALTH),
        "healthy": sorted(alive, key=rank),
        "pruned": pruned_list(),
        "cooling": cooling(now),
        "recent": list(RECENT)[-12:],
    }


def revive_due(now: float | None = None) -> list[str]:
    now = now if now is not None else time.time()
    return [m for m, h in HEALTH.items() if h["pruned"] and h["revive_at"] and h["revive_at"] <= now]


def expire_cooldowns(now: float | None = None) -> list[str]:
    """쿨다운이 끝난 모델을 '다시 시도 가능'으로 되돌린다(상태만 정리, 실제 확인은 probe)."""
    now = now if now is not None else time.time()
    done = []
    for model, h in HEALTH.items():
        if h["cooldown_until"] and h["cooldown_until"] <= now:
            h["cooldown_until"] = 0
            done.append(model)
    if done:
        _save()
    return done


def chain(requested: str, level: int = 3, catalog: list[str] | tuple[str, ...] = (), now: float | None = None) -> list[str]:
    """시도 순서 — 제공사를 섞어 둔다.

    OpenRouter 무료 한도가 하루치 다 차면 OpenRouter 후보가 전부 429 가 되므로,
    한 제공사 후보만 연달아 넣지 않고 Groq/Gemini 를 앞쪽에 끼워 넣는다.

        선택한 모델 → OpenRouter 1순위 → Groq 상위 2 → OpenRouter 2~3순위
        → Gemini → 나머지 OpenRouter → 무료 자동 선택
    """
    now = now if now is not None else time.time()
    out: list[str] = []

    def add(model: str) -> None:
        model = model or ""
        if model and model not in out and configured(model) and available(model, now):
            out.append(model)

    add(requested if requested != AUTO else AUTO)
    ors = [m for m in ORDER if (not catalog or m in catalog)]
    ors += [m for m in sorted(catalog, key=rank) if m not in ORDER]
    big = "groq/gpt-oss-120b:free" if level >= 3 else "groq/gpt-oss-20b:free"
    small = "groq/gpt-oss-20b:free" if level >= 3 else "groq/qwen3.8-27b:free"
    side = [big, small, "gemini/gemini-3.5-flash-lite:free", "gemini/gemini-3.5-flash:free"]
    for model in ors[:1]:
        add(model)
    for model in side[:2]:
        add(model)
    for model in ors[1:3]:
        add(model)
    for model in side[2:]:
        add(model)
    for model in ors[3:]:
        add(model)
    add(AUTO)
    return out


def best(catalog=(), now: float | None = None) -> str:
    chain_now = chain(AUTO, 3, catalog, now)
    return chain_now[0] if chain_now else AUTO


def _save() -> None:
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"saved": int(time.time()), "health": HEALTH}, fh)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


def load() -> None:
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        health = data.get("health")
        if isinstance(health, dict):
            now = time.time()
            for model, h in health.items():
                if not isinstance(h, dict):
                    continue
                base = record(model)
                base.update({k: h.get(k, base[k]) for k in base})
                # 오래된 prune 은 재시도 대상으로 돌린다
                if base["pruned"] and base["pruned_at"] and now - base["pruned_at"] > 24 * 3600:
                    base.update(pruned=False, pruned_at=0, revive_at=0)
    except (OSError, ValueError):
        pass


load()
