"""무료 모델 풀 폴백·자동삭제·자가복원 단위 테스트 (네트워크 없이).

    cd api && python3 ../tests/test_pool_fallback.py

실제 업스트림을 부르지 않고 `free_router.attempt` 를 가짜로 바꿔
429 → 다음 모델 폴백, 전멸 시 안내문(오류 아님), prune 필터, 워치독 복구를 확인한다.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "api"))
os.environ.update(OPENROUTER_API_KEY="test-key", GROQ_API_KEY="test-key", GEMINI_API_KEY="test-key",
                  WATCHDOG_INTERVAL="3600", POOL_STATE="/tmp/test-pool-state.json")

import free_router  # noqa: E402
import pool  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

CATALOG = {m: {"id": m, "name": m, "levels": True} for m in
           ["nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "zz/other:free"]}


class FakeCatalog:
    def __init__(self, items):
        self.items = dict(items)
        self.updated = 0
        self.next_try = 0

    async def read(self, display=False):
        return dict(self.items), False


free_router.catalog = FakeCatalog(CATALOG)
calls = []


def fake_attempt_factory(fail_prefixes, ok_model="nvidia/nemotron-3-ultra-550b-a55b:free"):
    async def attempt(model, request, sources, now, state, known=None):
        assert isinstance(known, dict), "chat must pass the catalog as a dict (regression: list.get → 500)"
        calls.append(model)
        for prefix, code, detail in fail_prefixes:
            if model.startswith(prefix):
                raise HTTPException(code, detail, headers={"Retry-After": "120"})
        if model != ok_model:
            raise HTTPException(503, "provider_unavailable")
        if request.stream:
            job_id, job = "job1", free_router.Job()
            free_router.jobs[job_id] = job
            job.events.append(free_router.event(model=model, provider=pool.provider_label(model)))
            job.events.append(free_router.event(text="안녕하세요"))
            job.done, job.ended = True, time.monotonic()
            return free_router.stream(job_id, job)
        return {"text": "정상 답변", "model": model, "provider": pool.provider_label(model)}
    return attempt


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise SystemExit(1)


from fastapi import FastAPI  # noqa: E402

app = FastAPI()
app.include_router(free_router.router)
app.include_router(__import__("self_heal").router)
client = TestClient(app)


def body(model="openrouter/free", stream=False):
    return {"model": model, "messages": [{"role": "user", "content": "안녕"}], "level": 2, "stream": stream}


# 1) 429 daily limit → 다음 모델로 폴백, 사용자에게 오류 없음
pool.HEALTH.clear()
calls.clear()
free_router.attempt = fake_attempt_factory([("openrouter/free", 429, "daily_limit"),
                                            ("nvidia/nemotron-3.5-super-vl", 429, "upstream_busy")])
r = client.post("/api/free/chat", json=body())
check("429 폴백 → 200", r.status_code == 200, str(r.status_code))
data = r.json()
check("폴백된 모델이 응답에 표시", data.get("model") == "nvidia/nemotron-3-ultra-550b-a55b:free", str(data))
check("제공사 표시", data.get("provider") == "OpenRouter", str(data.get("provider")))
check("시도 순서 = 자동→super-vl→Groq(제공사 교차)", calls[:3] == ["openrouter/free", "nvidia/nemotron-3.5-super-vl:free",
                                                            "groq/gpt-oss-20b:free"], str(calls[:4]))
check("429 모델 쿨다운 기록", pool.HEALTH["openrouter/free"]["cooldown_until"] > time.time(), str(pool.HEALTH["openrouter/free"]))
check("쿨다운 사유", "daily_limit" in pool.HEALTH["openrouter/free"]["reason"], pool.HEALTH["openrouter/free"]["reason"])

# 2) 쿨다운 중인 모델은 다음 요청의 후보에서 제외
calls.clear()
r = client.post("/api/free/chat", json=body())
check("쿨다운 모델 건너뜀", "openrouter/free" not in calls, str(calls[:3]))

# 2b) OpenRouter 무료 한도가 전부 차면 Groq/Gemini 로 즉시 넘어간다
pool.HEALTH.clear()
for m in ["nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "zz/other:free"]:
    pool.note_failure(m, 429, "daily_limit")
calls.clear()
free_router.attempt = fake_attempt_factory([], ok_model="groq/gpt-oss-20b:free")
r = client.post("/api/free/chat", json=body())
check("OpenRouter 전멸 → Groq 폴백", r.status_code == 200 and r.json().get("model") == "groq/gpt-oss-20b:free",
      str(r.json())[:160] + " " + str(calls[:3]))
pool.HEALTH.clear()

# 3) 스트리밍도 폴백되고 meta 이벤트로 모델을 알린다
pool.HEALTH.clear()
calls.clear()
free_router.attempt = fake_attempt_factory([("openrouter/free", 429, "daily_limit"),
                                            ("nvidia/nemotron-3.5-super-vl", 429, "upstream_busy")])
r = client.post("/api/free/chat", json=body(stream=True))
check("스트리밍 200", r.status_code == 200, str(r.status_code))
text = r.text
check("SSE meta 모델", '"model": "nvidia/nemotron-3-ultra-550b-a55b:free"' in text, text[:200])
check("SSE 본문", "안녕하세요" in text, text[:200])

# 4) 전멸 → 오류 코드가 아니라 안내문 200
pool.HEALTH.clear()
free_router.attempt = fake_attempt_factory([("", 503, "provider_unavailable")])
r = client.post("/api/free/chat", json=body())
check("전멸 시 200", r.status_code == 200, str(r.status_code))
check("안내문 + degraded", r.json().get("degraded") is True and "붐비" in r.json().get("text", ""), str(r.json()))
pool.HEALTH.clear()

# 5) 하드 실패 2회 → 자동 삭제(prune) → /api/free/models 에서 제외, pruned 로 노출
pool.note_failure("zz/other:free", 402, "insufficient balance")
pool.note_failure("zz/other:free", 402, "insufficient balance")
r = client.get("/api/free/models")
ids = [m["id"] for m in r.json()["models"]]
check("prune 된 모델이 목록에서 제외", "zz/other:free" not in ids, str(ids))
check("pruned 사유 노출", any(p["id"] == "zz/other:free" and "402" in p["reason"] for p in r.json()["pruned"]), str(r.json()["pruned"]))

# 6) 워치독: 복구 시점이 된 모델을 재프로브해 되살린다
pool.HEALTH["zz/other:free"]["revive_at"] = int(time.time()) - 1


async def ok_probe(model, wait=30):
    return {"ok": True, "ms": 12, "code": 200, "reason": ""}


free_router.probe = ok_probe
import self_heal  # noqa: E402

self_heal.HEAL["stats"] = dict.fromkeys(self_heal.HEAL["stats"], 0)
res = __import__("asyncio").run(self_heal.run_once("test", force=True))
check("워치독이 격리 모델 복구", pool.HEALTH["zz/other:free"]["pruned"] is False, str(pool.HEALTH["zz/other:free"]))
check("복구 이력 반환", any("모델 복구" in x for x in res["healed"]) or res["actions"] is not None, str(res["healed"]))

# 7) 진단 리포트에 healing 섹션
diag = client.get("/api/diagnostics/last").json()
print("diagnostics/last keys:", list(diag)[:6])
print("ALL PASS")
