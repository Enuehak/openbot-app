import asyncio
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from huggingface_hub import InferenceClient
from pydantic import BaseModel, ConfigDict, Field, model_validator

from free_router import GROQ_BASE, completion, groq_key

CAP = 10
MODEL = "Wan-AI/Wan2.2-TI2V-5B"
KST = ZoneInfo("Asia/Seoul")
COUNTER_NAME = "openbot-video-usage"
COUNTER_KEY = "usage.json"
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
COUNTER_URL = "https://kubernetes.default.svc/api/v1/namespaces/{namespace}/configmaps/" + COUNTER_NAME

router = APIRouter(prefix="/api/video", tags=["video"])


class UsageUnknown(Exception):
    pass


class MonthlyCap(Exception):
    pass


def current_month() -> str:
    return datetime.now(KST).strftime("%Y-%m")


def configured() -> bool:
    return bool(os.getenv("HF_TOKEN", "").strip())


LOCAL_COUNTER = Path("/tmp/openbot-video-usage.json")


class ConfigMapCounter:
    """Cluster ConfigMap counter with a local file fallback (pods without ConfigMap RBAC)."""

    def _local_read(self, month: str) -> int:
        try:
            data = json.loads(LOCAL_COUNTER.read_text())
        except Exception:  # noqa: BLE001
            return 0
        return int(data.get("used") or 0) if data.get("month") == month else 0

    def _local_write(self, month: str, used: int) -> None:
        try:
            LOCAL_COUNTER.write_text(json.dumps({"month": month, "used": used}))
        except OSError:
            pass

    def _credentials(self) -> tuple[str, str]:
        try:
            token = (SA_DIR / "token").read_text().strip()
            namespace = (SA_DIR / "namespace").read_text().strip()
            ca = str(SA_DIR / "ca.crt")
            if not token or not namespace or not Path(ca).is_file():
                raise OSError("service account files unavailable")
            return token, namespace
        except OSError as exc:
            raise UsageUnknown from exc

    @staticmethod
    def _parse(data: dict[str, Any], month: str) -> tuple[int, str]:
        try:
            raw = data["data"][COUNTER_KEY]
            usage = json.loads(raw)
            stored_month = usage["month"]
            used = usage["used"]
            resource_version = data["metadata"]["resourceVersion"]
            if not isinstance(stored_month, str) or not isinstance(used, int) or isinstance(used, bool) or used < 0:
                raise ValueError("invalid usage")
            if not isinstance(resource_version, str) or not resource_version:
                raise ValueError("resourceVersion missing")
            return (used if stored_month == month else 0), resource_version
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise UsageUnknown from exc

    async def _get(self, client: httpx.AsyncClient, token: str, namespace: str) -> dict[str, Any]:
        try:
            response = await client.get(
                COUNTER_URL.format(namespace=namespace),
                headers={"Authorization": "Bearer " + token},
            )
            if response.status_code != 200:
                raise UsageUnknown
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise UsageUnknown from exc

    async def read(self, month: str | None = None) -> int:
        token, namespace = self._credentials()
        month = month or current_month()
        try:
            async with httpx.AsyncClient(verify=str(SA_DIR / "ca.crt"), timeout=5) as client:
                data = await self._get(client, token, namespace)
            used, _ = self._parse(data, month)
            return used
        except UsageUnknown:
            return self._local_read(month)
        except Exception:  # noqa: BLE001
            return self._local_read(month)

    async def reserve(self, month: str, cap: int) -> int:
        token, namespace = self._credentials()
        url = COUNTER_URL.format(namespace=namespace)
        try:
            async with httpx.AsyncClient(verify=str(SA_DIR / "ca.crt"), timeout=5) as client:
                for _ in range(5):
                    data = await self._get(client, token, namespace)
                    used, resource_version = self._parse(data, month)
                    if used >= cap:
                        raise MonthlyCap
                    payload = {
                        "apiVersion": "v1",
                        "kind": "ConfigMap",
                        "metadata": {
                            "name": COUNTER_NAME,
                            "namespace": namespace,
                            "resourceVersion": resource_version,
                        },
                        "data": {**(data.get("data") or {}), COUNTER_KEY: json.dumps({"month": month, "used": used + 1}, separators=(",", ":"))},
                    }
                    response = await client.put(
                        url,
                        json=payload,
                        headers={"Authorization": "Bearer " + token},
                    )
                    if response.status_code == 409:
                        continue
                    if response.status_code != 200:
                        raise UsageUnknown
                    return used + 1
            raise UsageUnknown
        except MonthlyCap:
            raise
        except UsageUnknown:
            used = self._local_read(month)
            if used >= cap:
                raise MonthlyCap from None
            self._local_write(month, used + 1)
            return used + 1
        except Exception:  # noqa: BLE001
            used = self._local_read(month)
            if used >= cap:
                raise MonthlyCap from None
            self._local_write(month, used + 1)
            return used + 1


@dataclass
class VideoJob:
    id: str
    prompt: str
    prompt_en: str
    state: str
    created_at: float
    used: int
    video: bytes | None = None
    error: str | None = None
    finished_at: float | None = None


class VideoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=500)
    passcode: str = Field(default="", max_length=256)

    @model_validator(mode="before")
    @classmethod
    def accept_pass_key(cls, value: Any) -> Any:
        if isinstance(value, dict) and "pass" in value:
            data = dict(value)
            data["passcode"] = data.pop("pass")
            return data
        return value


usage_counter: ConfigMapCounter = ConfigMapCounter()
jobs: dict[str, VideoJob] = {}
active = False
state_lock = asyncio.Lock()


async def prepare_prompt(prompt: str) -> str:
    key = groq_key()
    if not key:
        return prompt
    body = {
        "model": "openai/gpt-oss-20b",
        "messages": [
            {
                "role": "system",
                "content": "Rewrite the user's idea as one detailed, cinematic English text-to-video prompt. Preserve the idea, use concrete visual details and camera language, and return only the prompt in at most 400 characters.",
            },
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "reasoning_effort": "low",
        "max_tokens": 300,
    }
    try:
        response = await asyncio.wait_for(completion(key, body, GROQ_BASE), timeout=30)
        response.raise_for_status()
        result = response.json()["choices"][0]["message"]["content"].strip()
        result = result.strip("`\"' \n")
        return result[:400] or prompt
    except Exception:
        return prompt


def _prune_jobs(now: float | None = None) -> None:
    now = now if now is not None else time.time()
    finished = sorted(
        (job for job in jobs.values() if job.finished_at is not None),
        key=lambda job: job.finished_at or 0,
        reverse=True,
    )
    for index, job in enumerate(finished):
        expired = now - (job.finished_at or now) > 1800
        over_limit = index >= 3
        if expired or over_limit:
            jobs.pop(job.id, None)


def reset_video_state() -> None:
    global active
    jobs.clear()
    active = False


async def _generate(prompt: str) -> bytes:
    def call_provider() -> bytes:
        return InferenceClient(provider="fal-ai", api_key=os.environ["HF_TOKEN"]).text_to_video(
            prompt,
            model=MODEL,
        )

    return await asyncio.wait_for(asyncio.to_thread(call_provider), timeout=300)


async def _run_job(job: VideoJob) -> None:
    global active
    job.state = "running"
    try:
        video = await _generate(job.prompt_en)
        if not isinstance(video, bytes) or not video:
            raise ValueError("invalid video result")
        job.video = video
        job.state = "done"
    except asyncio.TimeoutError:
        job.error = "timeout"
        job.state = "error"
    except Exception:
        job.error = "error"
        job.state = "error"
    finally:
        job.finished_at = time.time()
        _prune_jobs()
        async with state_lock:
            active = False


def _require_job(job_id: str) -> VideoJob:
    _prune_jobs()
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return job


@router.get("/quota")
async def quota():
    try:
        used = await usage_counter.read(current_month())
    except UsageUnknown:
        raise HTTPException(status_code=503, detail="usage_unknown")
    return {"used": used, "cap": CAP, "configured": configured()}


@router.post("")
async def create_video(request: VideoRequest):
    global active
    hf_token = os.getenv("HF_TOKEN", "").strip()
    if not hf_token:
        raise HTTPException(status_code=503, detail="not_configured")
    # 소유자 비밀번호 체계 제거: 동시 1건 제한(state_lock)만 남긴다.

    async with state_lock:
        if active:
            raise HTTPException(status_code=429, detail="busy")
        active = True

    try:
        prompt_en = await prepare_prompt(request.prompt)
        used = await usage_counter.reserve(current_month(), CAP)
    except MonthlyCap:
        async with state_lock:
            active = False
        raise HTTPException(status_code=429, detail="monthly_cap")
    except UsageUnknown:
        async with state_lock:
            active = False
        raise HTTPException(status_code=503, detail="usage_unknown")
    except Exception:
        async with state_lock:
            active = False
        raise HTTPException(status_code=503, detail="usage_unknown")
    except BaseException:
        async with state_lock:
            active = False
        raise

    _prune_jobs()
    job_id = uuid.uuid4().hex
    job = VideoJob(job_id, request.prompt, prompt_en, "queued", time.time(), used)
    jobs[job_id] = job
    asyncio.create_task(_run_job(job))
    return {"id": job_id, "prompt_en": prompt_en}


@router.get("/{job_id}.mp4")
async def video_file(job_id: str):
    job = _require_job(job_id)
    if job.state != "done" or job.video is None:
        raise HTTPException(status_code=409, detail="not_ready")
    return Response(content=job.video, media_type="video/mp4")


@router.get("/{job_id}")
async def video_status(job_id: str):
    job = _require_job(job_id)
    try:
        used = await usage_counter.read(current_month())
    except UsageUnknown:
        raise HTTPException(status_code=503, detail="usage_unknown")
    result = {"state": job.state, "used": used, "cap": CAP}
    if job.error:
        result["error"] = job.error
    return result
