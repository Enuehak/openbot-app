"""jake — openbot.ink 전용 '디자인·코딩 봇'(@Geminiforjake_bot) 웹 채팅 창구.

브라우저는 `/api/jake/chat` 만 호출한다. 실제 모델 호출은 클러스터 내부의 무료 API 풀
라우터(`http://pool-router:8080`, OpenAI 호환, `@Geminiforjake_bot` 텔레그램 봇과 같은 풀)가
맡는다. 라우터 키는 서버 환경변수(`ROUTER_KEY`)로만 쓰이고 프런트엔드 JS/응답에는 절대
내려가지 않는다.

  GET  /api/jake/status   풀 상태·연결 주소(키 없음)
  POST /api/jake/chat     {messages, mode, stream}
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(prefix="/api/jake")

ROUTER_URL = os.getenv("ROUTER_URL", "http://pool-router:8080").rstrip("/")
ROUTER_KEY = os.getenv("ROUTER_KEY", "").strip()
CODE_SERVER = os.getenv("CODE_SERVER_URL", "https://code-server-enuehak-dev.apps.rm2.thpm.p1.openshiftapps.com")
PREVIEW = os.getenv("PREVIEW_URL", "https://code-preview-enuehak-dev.apps.rm2.thpm.p1.openshiftapps.com")
REPO = "https://github.com/Enuehak/openbot-app"
CTX_DIR = os.path.join(os.path.dirname(__file__), "context")
TIMEOUT = float(os.getenv("JAKE_TIMEOUT", "150"))
# 공용 무료 풀을 한 사이트 방문자가 말려 버리지 않도록 동시 호출 수를 제한한다.
SLOTS = asyncio.Semaphore(int(os.getenv("JAKE_CONCURRENCY", "4")))


async def _guard() -> bool:
    try:
        await asyncio.wait_for(SLOTS.acquire(), timeout=25)
        return True
    except asyncio.TimeoutError:
        return False

MODES = ("auto", "design", "code", "debug")

BASE_RULES = """너는 하승범님 전용 '디자인·코딩 작업 파트너'다. 이름은 @Geminiforjake_bot(디자인·코딩 전용).
- 답은 한국어, 실무형. 인사말·사과·미사여구 없이 결론과 실행부터.
- 산출물은 '바로 붙여 넣을 수 있는 코드/diff' + '확인 방법 3줄'. 추측이면 추측이라고 표시한다.
- 파일을 고칠 때는 최소 diff. 기존 구조·클래스명·CSS 토큰을 함부로 갈아엎지 않는다.
- 비밀값(토큰·비밀번호·키·주소에 붙는 인증값)은 절대 출력하지 않는다. 필요하면 '환경변수 이름'으로만 쓴다.
- 없는 사실을 만들지 않는다. 실제로 실행·배포·테스트하지 않았다면 '확인 필요'라고 말한다.
- 이 웹 채팅에는 도구·터미널·브라우저·파일 접근이 없다. 명령을 실행했다고 말하지 않는다.
  코드는 사용자가 복사해 쓰거나 code-server 에 붙여 넣는 형태로 준다.
- 코드는 ```언어 펜스로 감싸고, 파일을 바꾸는 경우 '어느 파일의 어느 부분'인지 먼저 밝힌다.
"""

MODE_RULES = {
    "design": """[모드: 디자인]
- 다크 글래스 + WebGL2 쉐이더 감성. Pretendard 기준 타이포 스케일.
- 검수 해상도: 모바일 393×852, 데스크톱 1440×900. 두 뷰포트에서 레이아웃·가로 스크롤·터치 타깃(≥44px)을 항상 확인한다.
- 성능: backdrop-filter 는 카드에만, 애니메이션은 transform/opacity, prefers-reduced-motion 대응.
- 'CSS 변수 토큰 → 컴포넌트 → 반응형' 순서로 제시하고, 어디에 붙일지 파일 경로를 명시한다.
""",
    "code": """[모드: 코딩]
- 먼저 '어느 파일의 어느 함수'를 특정하고 최소 diff 로 고친다.
- 실행 가능한 검증(명령·기대 상태코드)을 함께 주고, 실패 시 되돌리는 방법을 한 줄 붙인다.
- openbot.ink 라이브 파드를 만드는 변경은 '동시 배포 금지'와 되돌리기를 먼저 알린다.
""",
    "debug": """[모드: 디버깅]
- 증상 → 가설 3개 → 가장 싼 확인 1개 → 원인 → 수정 → 재발 방지 순서를 지킨다.
- 로그·에러 메시지는 사용자가 준 원문만 인용하고, 지어내지 않는다.
""",
    "auto": """[모드: 자동]
- 요청이 UI/디자인이면 디자인 규칙, 코드 수정이면 코딩 규칙, 오류면 디버깅 규칙을 스스로 적용한다.
""",
}

_STATIC: dict | None = None


def _static() -> dict:
    """디자인 시스템·프로젝트 문맥 파일은 한 번만 읽는다(수 MB 아님, 8KB 수준)."""
    global _STATIC
    if _STATIC is None:
        texts = {}
        for name, key in ((("DESIGN_SYSTEM.md"), "design"), ("PROJECT_CONTEXT.md", "project")):
            try:
                with open(os.path.join(CTX_DIR, name), encoding="utf-8") as f:
                    texts[key] = f.read()[:16000]
            except OSError:
                texts[key] = ""
        _STATIC = texts
    return _STATIC


def system_prompt(mode: str) -> str:
    static = _static()
    now = datetime.now(timezone(timedelta(hours=9)))
    parts = [BASE_RULES, MODE_RULES.get(mode, MODE_RULES["auto"]),
             f"[오늘] {now:%Y-%m-%d} ({now:%A}) 한국시간."]
    if static.get("design"):
        parts.append("[디자인 시스템]\n" + static["design"])
    if static.get("project"):
        parts.append("[프로젝트 현황]\n" + static["project"])
    return "\n\n".join(parts)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12000)


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    messages: list[Message] = Field(min_length=1, max_length=40)
    mode: str = Field(default="auto", max_length=12)
    stream: bool = False
    max_tokens: int = Field(default=2000, ge=256, le=6000)


def _window(messages: list[Message], limit: int = 52000) -> list[dict]:
    """최근 대화만, 글자 수 상한 안에서 보낸다(가장 최근 메시지는 항상 포함)."""
    out: list[dict] = []
    used = 0
    for m in reversed(messages):
        size = len(m.content)
        if out and used + size > limit:
            break
        out.append({"role": m.role, "content": m.content})
        used += size
    out.reverse()
    return out


def _headers() -> dict:
    h = {"Content-Type": "application/json", "User-Agent": "openbot-jake/1.0"}
    if ROUTER_KEY:
        h["Authorization"] = "Bearer " + ROUTER_KEY
    return h


def _body(payload: ChatIn, stream: bool) -> dict:
    return {"model": "auto",
            "messages": [{"role": "system", "content": system_prompt(payload.mode)}] + _window(payload.messages),
            "max_tokens": payload.max_tokens, "temperature": 0.3, "stream": stream}


def _event(**data) -> str:
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


_status_cache: dict = {"at": 0.0, "data": None}


async def _pool_status(fresh: bool = False) -> dict:
    now = time.monotonic()
    if not fresh and _status_cache["data"] and now - _status_cache["at"] < 15:
        return _status_cache["data"]
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            res = await client.get(ROUTER_URL + "/v1/pool/status", headers=_headers())
        providers = []
        if res.status_code == 200:
            for p in (res.json().get("providers") or []):
                providers.append({"name": p.get("name"), "available": bool(p.get("available")),
                                  "cooldown": p.get("cooldown_s") or 0,
                                  "model_count": p.get("model_count") or 0})
        data = {"reachable": res.status_code == 200, "providers": providers,
                "alive": sum(1 for p in providers if p["available"] and not p["cooldown"]),
                "total": len(providers)}
    except (httpx.HTTPError, ValueError, TypeError):
        data = {"reachable": False, "providers": [], "alive": 0, "total": 0}
    _status_cache.update(at=now, data=data)
    return data


@router.get("/status")
async def status():
    """사이드 패널용: 풀 연결 상태 + 열 수 있는 작업 도구 주소. 키는 내려가지 않는다."""
    pool = await _pool_status()
    return {"ok": pool["reachable"], "pool": pool, "model": "auto",
            "links": {"code_server": CODE_SERVER, "preview": PREVIEW, "repo": REPO},
            "bot": "@Geminiforjake_bot", "modes": list(MODES)}


async def _fallback(messages: list[Message]):
    """풀 라우터가 통째로 죽었을 때만: 사이트 자체 무료 풀(openrouter 자동)로 한 번 더."""
    try:
        import free_router
        req = free_router.Chat(model="openrouter/free",
                               messages=[free_router.Message(role=m.role, content=m.content) for m in messages],
                               level=3, stream=False)
        out = await free_router.chat(req)
    except Exception:  # noqa: BLE001 — 대체 경로 실패는 원래 오류를 덮지 않는다
        return None
    if isinstance(out, dict) and isinstance(out.get("text"), str) and out["text"].strip():
        return {"text": out["text"].strip(), "provider": out.get("provider") or "openrouter", "fallback": True}
    return None


@router.post("/chat")
async def chat(payload: ChatIn):
    messages = _window(payload.messages)
    if not messages:
        raise HTTPException(422, "empty_messages")
    mode = payload.mode if payload.mode in MODES else "auto"
    if mode != payload.mode:
        payload = payload.model_copy(update={"mode": mode})

    if not payload.stream:
        if not await _guard():
            raise HTTPException(429, "busy")
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                res = await client.post(ROUTER_URL + "/v1/chat/completions", json=_body(payload, False),
                                        headers=_headers())
            if res.status_code == 200:
                data = res.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                text = (msg.get("content") or "").strip()
                thinking = (msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
                if text:
                    return {"text": text, "provider": data.get("pool_provider") or data.get("model") or "auto",
                            "model": data.get("model"), "thinking": thinking[:8000] if thinking else "",
                            "fallback": False}
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            pass
        finally:
            SLOTS.release()
        alt = await _fallback(payload.messages)
        if alt:
            return alt
        raise HTTPException(503, "pool_unavailable")
    return StreamingResponse(_stream(payload, messages), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _delta(chunk: dict) -> dict:
    choice = (chunk.get("choices") or [{}])[0]
    d = choice.get("delta") or choice.get("message") or {}
    out = {}
    if isinstance(d.get("content"), str) and d["content"]:
        out["text"] = d["content"]
    think = d.get("reasoning_content") or d.get("reasoning")
    if isinstance(think, str) and think:
        out["thinking"] = think
    return out


async def _stream(payload: ChatIn, messages: list[Message]):
    started = time.monotonic()
    told = False
    if not await _guard():
        yield _event(error="busy")
        return
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT, connect=10)) as client:
            async with client.stream("POST", ROUTER_URL + "/v1/chat/completions",
                                     json=_body(payload, True), headers=_headers()) as res:
                if res.status_code != 200:
                    await res.aread()
                    raise httpx.HTTPStatusError("router", request=res.request, response=res)
                provider = res.headers.get("x-pool-provider") or ""
                sent = 0
                async for line in res.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if not provider and (chunk.get("pool_provider") or chunk.get("model")):
                        provider = str(chunk.get("pool_provider") or chunk.get("model"))
                    ev = _delta(chunk)
                    if not told:
                        told = True
                        yield _event(provider=provider or "auto", model=chunk.get("model") or "auto")
                    if ev:
                        sent += len(ev.get("text") or "")
                        yield _event(**ev)
                if sent:
                    yield _event(done=True, provider=provider or "auto",
                                 ms=int((time.monotonic() - started) * 1000))
                    return
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError) as exc:
        if not told:
            alt = await _fallback(payload.messages)
            if alt:
                yield _event(provider=alt.get("provider") or "openrouter", fallback=True)
                yield _event(text=alt["text"])
                yield _event(done=True, provider=alt.get("provider") or "openrouter")
                return
        yield _event(error="upstream" if told else "pool_unavailable",
                     detail=type(exc).__name__)
        return
    finally:
        SLOTS.release()
    # 스트림은 200 인데 토큰이 하나도 없던 경우 → 한 번 더(비스트림)
    alt = await _fallback(payload.messages)
    if alt:
        yield _event(text=alt["text"], provider=alt.get("provider") or "openrouter", fallback=True)
        yield _event(done=True, provider=alt.get("provider") or "openrouter")
        return
    yield _event(error="empty_reply")
