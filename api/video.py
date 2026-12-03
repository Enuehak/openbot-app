"""openbot.ink video generation: 5–60 s clips at 720p60 / 1080p60 / 1440p60 / 2160p60.

Pipeline (all stages reported through `GET /api/video/{id}`):

  prompt    → the idea is rewritten into a cinematic English prompt + shot plan
  segments  → ceil(duration / 5 s) AI clips are generated in parallel (Wan 2.2 TI2V 5B)
  concat    → the clips are joined losslessly (ffmpeg concat demuxer, -c copy)
  master    → lanczos scale to the requested height, 60 fps timeline, exact duration
  github    → the clip is queued for the GitHub Actions + Hugging Face 60 fps master
              (motion interpolation), which posts the improved master back to
              `/api/video/{id}/ingest?k=…`; the pod master stays playable meanwhile

The owner passcode is gone for good. A single job runs at a time and two may wait.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from huggingface_hub import InferenceClient
from pydantic import BaseModel, ConfigDict, Field, model_validator

import space_clips
import video_master
from free_router import GROQ_BASE, completion, groq_key

# Monthly job budget. The paid Hugging Face provider was the only one that cost money;
# the free Space and Kaggle workers do not, so the default ceiling is a safety valve
# (200 films a month) rather than a wallet guard.
CAP = int(os.getenv("VIDEO_MONTHLY_CAP", "200"))
CLIP_ENGINE = os.getenv("VIDEO_CLIP_ENGINE", "auto").strip().lower()
MODEL = "Wan-AI/Wan2.2-TI2V-5B"
SEGMENT_FRAMES = 121          # 5.04 s at 24 fps — the provider maximum for this model
# Chained clips are 10 s each (the I2V Space's ceiling), so a 60 s film has six joins
# instead of twelve. They continue each other frame-for-frame, so no cross-fade is used:
# a dissolve between two shots that already match only softens the picture.
SEGMENT_SECONDS = space_clips.CLIP_SECONDS
SEGMENT_PARALLEL = 1
XFADE = float(os.getenv("VIDEO_XFADE", "0"))
KST = ZoneInfo("Asia/Seoul")
COUNTER_NAME = "openbot-video-usage"
COUNTER_KEY = "usage.json"
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
COUNTER_URL = "https://kubernetes.default.svc/api/v1/namespaces/{namespace}/configmaps/" + COUNTER_NAME

WORK = Path(os.getenv("VIDEO_WORK", "/tmp/openbot-video"))
PUBLIC_BASE = os.getenv("VIDEO_PUBLIC_BASE", "https://openbot.ink").rstrip("/")
HF_ARCHIVE = os.getenv("VIDEO_HF_ARCHIVE", "jakeha2024/openbot-videos")
HEIGHT_CHOICES = (720, 1080, 1440, 2160)
ALLOWED_SECONDS = (5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60)
GITHUB_WINDOW = int(os.getenv("VIDEO_GITHUB_WINDOW", "900"))

router = APIRouter(prefix="/api/video", tags=["video"])

# stage → (label, start %, end %)
STAGES: list[tuple[str, str, int, int]] = [
    ("queued", "대기 중", 0, 1),
    ("prompt", "장면 설계", 1, 4),
    ("segments", "AI 클립 생성", 4, 58),
    ("concat", "클립 이어붙이기", 58, 62),
    ("master", "60fps 마스터링", 62, 88),
    ("github", "GitHub·HF 60fps 보정", 88, 99),
    ("done", "완료", 100, 100),
]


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


# ─────────────────────────── request parsing ───────────────────────────

_SECONDS_RE = re.compile(r"(\d{1,2})\s*(?:초|s\b|sec|seconds?)", re.I)
_MINUTE_RE = re.compile(r"(\d{1,2})\s*(?:분|min|minutes?)", re.I)
_HEIGHT_RE = re.compile(r"(2160|1440|1080|720)\s*p?(?:60)?", re.I)
_FOURK_RE = re.compile(r"\b(4k|uhd)\b", re.I)
_FPS_RE = re.compile(r"(\d{2,3})\s*fps|(?:^|\D)(60|30|24)\s*프레임", re.I)


def _pick_seconds(value: float | int | None, prompt: str) -> int:
    candidates: list[float] = []
    if value is not None:
        candidates.append(float(value))
    for m in _SECONDS_RE.finditer(prompt):
        candidates.append(float(m.group(1)))
    for m in _MINUTE_RE.finditer(prompt):
        candidates.append(float(m.group(1)) * 60)
    chosen = 10.0
    for cand in candidates:
        if 3 <= cand <= 600:
            chosen = cand
            break
    # snap into 5 s steps between 5 and 60 s
    snapped = min(ALLOWED_SECONDS, key=lambda s: abs(s - chosen))
    return int(snapped)


def _pick_height(value: Any, resolution: str | None, prompt: str) -> int:
    text = " ".join(str(x) for x in (value, resolution) if x not in (None, ""))
    m = _HEIGHT_RE.search(text)
    if m:
        return int(m.group(1))
    if _FOURK_RE.search(text):
        return 2160
    if not text.strip():
        m = _HEIGHT_RE.search(prompt) or _FOURK_RE.search(prompt)
        if m:
            return 2160 if m.re is _FOURK_RE else int(m.group(1))
        return 1080
    try:
        return min(HEIGHT_CHOICES, key=lambda h: abs(h - int(float(value))))
    except Exception:  # noqa: BLE001
        return 1080


def _pick_fps(value: Any, resolution: str | None, prompt: str) -> int:
    for candidate in (value, resolution):
        if isinstance(candidate, str):
            m = _FPS_RE.search(candidate)
            if m:
                return int(m.group(1) or m.group(2))
        elif candidate is not None:
            try:
                fps = int(float(candidate))
                if 12 <= fps <= 120:
                    return 60 if fps > 60 else max(24, fps)
            except Exception:  # noqa: BLE001
                pass
    m = _FPS_RE.search(prompt)
    if m:
        return int(m.group(1) or m.group(2))
    return 60


class VideoRequest(BaseModel):
    """Accepts the fields the web app sends, plus the older names, and never 422s on extras."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=2000)
    duration: float | None = None
    seconds: float | None = None
    duration_seconds: float | None = None
    resolution: str | None = None
    quality: str | None = None
    height: float | None = None
    fps: float | None = None
    interp: str | None = None
    passcode: str | None = Field(default=None, max_length=256)
    pass_: str | None = Field(default=None, alias="pass")

    @model_validator(mode="before")
    @classmethod
    def _compat(cls, value: Any) -> Any:
        if isinstance(value, dict):
            data = dict(value)
            for alias, target in (("pass", "pass_"), ("durationSec", "duration"), ("res", "resolution")):
                if alias in data and target not in data:
                    data[target] = data.pop(alias)
            return data
        return value

    def plan(self) -> dict[str, Any]:
        seconds = self.duration if self.duration is not None else self.seconds if self.seconds is not None else self.duration_seconds
        resolution = self.resolution or self.quality
        height = _pick_height(self.height, resolution, self.prompt)
        return {
            "duration": _pick_seconds(seconds, self.prompt),
            "height": height,
            "fps": _pick_fps(self.fps, resolution, self.prompt),
            "interp": (self.interp or "fast").lower(),
        }


# ─────────────────────────── jobs ───────────────────────────


@dataclass
class VideoJob:
    id: str
    prompt: str
    prompt_en: str = ""
    duration: int = 10
    height: int = 1080
    fps: int = 60
    interp: str = "fast"
    state: str = "queued"
    stage: str = "queued"
    created_at: float = field(default_factory=time.time)
    stage_started: float = field(default_factory=time.time)
    started_at: float = field(default_factory=time.time)
    segment_started: float = 0.0
    segments_total: int = 0
    segments_done: int = 0
    segment_seconds: float = 0.0
    used: int = 0
    path: Path | None = None
    source_path: Path | None = None
    size: int = 0
    measured: dict = field(default_factory=dict)
    error: str | None = None
    finished_at: float | None = None
    meta: str = ""
    producer: str = ""            # "pod" | "github"
    github: str = "pending"        # pending | queued | mastered | skipped | failed
    github_secret: str = ""
    github_until: float = 0.0
    hf_url: str = ""
    prompt_shots: list[str] = field(default_factory=list)
    engine: str = ""


usage_counter: ConfigMapCounter = ConfigMapCounter()
jobs: dict[str, VideoJob] = {}
active = False
queue: list[str] = []
state_lock = asyncio.Lock()
worker_task: asyncio.Task | None = None
MAX_WAITING = 2


def _workdir(job_id: str) -> Path:
    path = WORK / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _prune_jobs(now: float | None = None) -> None:
    now = now if now is not None else time.time()
    finished = sorted(
        (job for job in jobs.values() if job.finished_at is not None),
        key=lambda job: job.finished_at or 0,
        reverse=True,
    )
    for index, job in enumerate(finished):
        expired = now - (job.finished_at or now) > 3600
        over_limit = index >= 4
        if expired or over_limit:
            if job.path:
                job.path.unlink(missing_ok=True)
            shutil.rmtree(WORK / job.id, ignore_errors=True)
            jobs.pop(job.id, None)


def reset_video_state() -> None:
    global active
    jobs.clear()
    queue.clear()
    active = False


def _set_stage(job: VideoJob, stage: str) -> None:
    job.stage = stage
    job.stage_started = time.time()


def _stage_bounds(stage: str) -> tuple[str, int, int]:
    for name, label, start, end in STAGES:
        if name == stage:
            return label, start, end
    return "작업 중", 0, 0


def progress(job: VideoJob, now: float | None = None) -> tuple[int, int, str]:
    """(percent, eta_seconds, stage_label) — measured from the work actually done."""
    now = now or time.time()
    label, start, end = _stage_bounds("done" if job.state == "done" else job.stage)
    if job.state == "done":
        return 100, 0, "완료"
    if job.state == "error":
        return min(99, start), 0, "실패"
    if job.state == "queued":
        ahead = queue.index(job.id) + 1 if job.id in queue else 1
        return max(1, 1 - min(ahead, 3)), 0, "대기 %d번째" % ahead
    if job.stage == "segments" and job.segments_total:
        frac = min(1.0, job.segments_done / job.segments_total)
        percent = start + (end - start) * frac
        # Chained clips are generated one after another (each needs the previous last
        # frame), so the wall clock is simply the clips left × the measured per-clip time.
        parallel = 1
        per = job.segment_seconds or (55.0 if job.engine == "space" else 35.0)
        remaining = max(0, job.segments_total - job.segments_done) * per / parallel
        return round(percent), round(remaining) + 25, label
    elapsed = now - job.stage_started
    # Measured on the pod: a 4K60 pass costs about 6 s of encode per output second on
    # four cores, 1440p about 3 s, 1080p about 1.6 s. Frames above 60 barely matter.
    per_second = {2160: 6.0, 1440: 3.0, 1080: 1.6, 720: 0.9}.get(job.height, 1.6)
    expected = {
        "prompt": 12,
        "concat": 6,
        "master": max(20, job.duration * per_second),
        "github": GITHUB_WINDOW,
    }.get(job.stage, 30)
    frac = min(0.97, elapsed / expected) if expected else 0
    percent = start + (end - start) * frac
    eta = max(0, expected - elapsed) + (25 if job.stage != "github" else 0)
    return round(percent), round(eta), label


# ─────────────────────────── prompt planning ───────────────────────────


async def prepare_prompt(prompt: str) -> str:
    key = groq_key()
    if not key:
        return prompt
    body = {
        "model": "openai/gpt-oss-20b",
        "messages": [
            {
                "role": "system",
                "content": ("Rewrite the user's idea as one richly detailed, cinematic English text-to-video prompt. "
                            "Keep the idea and a single subject in a single setting. Add concrete lighting (time of day, "
                            "key and rim light), lens and framing (e.g. 35mm, shallow depth of field, slow dolly), "
                            "surface texture, colour grade and film grain, and one continuous camera move. "
                            "No on-screen text, no watermark. Return only the prompt, at most 420 characters."),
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
        return result[:420] or prompt
    except Exception:  # noqa: BLE001
        return prompt


def _fallback_beats(prompt_en: str, count: int) -> list[str]:
    """Deterministic progression so a long film still moves forward without an LLM."""
    steps = [
        "the subject begins to move, camera slowly pushes in",
        "the action continues at a steady pace, camera tracks alongside",
        "a small detail draws attention, camera drifts closer",
        "the subject reacts, camera holds a medium shot",
        "the movement carries on toward the far side of the scene, camera follows",
        "the action settles, camera eases back to a wide view",
    ]
    return ["%s. Beat %d of %d: %s." % (prompt_en, i + 1, count, steps[(i * len(steps)) // max(1, count) % len(steps)])
            for i in range(count)]


async def plan_beats(prompt_en: str, count: int) -> list[str]:
    """Turn the idea into `count` beats of one continuous take, not `count` new shots.

    This is what stops the same action from restarting every ten seconds: beat N only
    says what happens next, and the picture itself is carried over by the chained
    image-to-video call, not re-described.
    """
    if count <= 1:
        return [prompt_en]
    key = groq_key()
    if key:
        body = {
            "model": "openai/gpt-oss-20b",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Write a shot list for ONE unbroken take of a %d-second film, split into %d beats "
                        "of about 10 seconds each. The camera never cuts: every beat continues exactly where "
                        "the previous one stopped, and the action must PROGRESS (begin → develop → react → "
                        "finish). Never restart the action, never repeat a beat, never change subject, "
                        "wardrobe, location or lighting. Each beat is one English sentence of what happens "
                        "next plus the camera's slow movement, under 160 characters. "
                        "Answer with a JSON array of %d strings and nothing else."
                    ) % (count * 10, count, count),
                },
                {"role": "user", "content": prompt_en},
            ],
            "stream": False,
            "reasoning_effort": "low",
            "max_tokens": 900,
        }
        try:
            response = await asyncio.wait_for(completion(key, body, GROQ_BASE), timeout=40)
            response.raise_for_status()
            text = response.json()["choices"][0]["message"]["content"].strip()
            start, stop = text.find("["), text.rfind("]")
            beats = json.loads(text[start:stop + 1]) if start >= 0 and stop > start else []
            beats = [str(s).strip() for s in beats if str(s).strip()][:count]
            if len(beats) == count:
                return beats
        except Exception:  # noqa: BLE001
            pass
    return _fallback_beats(prompt_en, count)


# ─────────────────────────── generation ───────────────────────────


def _generate_blocking(prompt: str, seed: int | None = None) -> bytes:
    kwargs: dict[str, Any] = {"model": MODEL, "num_frames": SEGMENT_FRAMES}
    if seed is not None:
        kwargs["seed"] = seed
    return InferenceClient(provider="fal-ai", api_key=os.environ["HF_TOKEN"]).text_to_video(prompt, **kwargs)


async def _generate(prompt: str) -> bytes:
    """One full provider clip (kept for /api/video/gpu and compatibility)."""
    return await asyncio.wait_for(asyncio.to_thread(_generate_blocking, prompt), timeout=300)


def segment_count(duration: int) -> int:
    """How many chained clips the requested length needs (none overlapping)."""
    step = max(1.0, SEGMENT_SECONDS - max(0.0, XFADE))
    return max(1, math.ceil((duration - max(0.0, XFADE)) / step))


def clip_engine() -> str:
    """Which engine makes the 5 s clips: the free Space first, then paid HF inference.

    `VIDEO_CLIP_ENGINE` pins one (`space` or `hf`); `auto` prefers the free Space so
    the site keeps working when the pre-paid Hugging Face credits are gone.
    """
    if CLIP_ENGINE in ("space", "hf"):
        return CLIP_ENGINE
    return "space" if space_clips.configured() else "hf"


async def generate_segments(job: VideoJob, folder: Path) -> list[Path]:
    total = segment_count(job.duration)
    job.segments_total = total
    job.segment_started = time.time()
    job.engine = clip_engine()

    if job.engine == "space":
        shots = [job.prompt_shots[i] if i < len(job.prompt_shots) else job.prompt_en
                 for i in range(total)]

        def on_clip(done: int) -> None:
            job.segments_done = done
            job.segment_seconds = ((time.time() - job.segment_started) / max(1, done))

        # Chained generation: clip N+1 starts on clip N's last frame.
        parts, note = await space_clips.generate(shots, folder, float(job.duration), on_clip)
        job.segments_done = max(job.segments_done, len(parts))
        if note:
            job.meta = note
        return parts

    paths: list[Path] = [None] * total  # type: ignore[list-item]
    semaphore = asyncio.Semaphore(SEGMENT_PARALLEL)
    failures: list[int] = []

    async def one(index: int) -> None:
        prompt = job.prompt_shots[index] if index < len(job.prompt_shots) else job.prompt_en
        async with semaphore:
            for attempt in range(2):
                try:
                    data = await asyncio.wait_for(
                        asyncio.to_thread(_generate_blocking, prompt, 1000 + index + attempt * 7919),
                        timeout=240,
                    )
                    if not isinstance(data, bytes) or len(data) < 20000:
                        raise ValueError("short_clip")
                    target = folder / ("seg%02d.mp4" % index)
                    target.write_bytes(data)
                    paths[index] = target
                    job.segments_done += 1
                    job.segment_seconds = (time.time() - job.segment_started) / max(1, job.segments_done) * SEGMENT_PARALLEL
                    return
                except Exception:  # noqa: BLE001
                    if attempt == 1:
                        failures.append(index)
            job.segments_done += 1

    await asyncio.gather(*(one(i) for i in range(total)))
    done = [p for p in paths if p is not None]
    if not done:
        raise RuntimeError("generation_failed")
    if failures:
        job.meta = ("%d/%d 클립만 생성되어 이미 만든 클립을 이어 붙여 %d초를 채웠습니다"
                    % (len(done), total, job.duration))
    return done


# ─────────────────────────── publishing ───────────────────────────


async def publish_hf(job: VideoJob, path: Path) -> str:
    """Best-effort archive of the finished master on Hugging Face."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token or os.getenv("VIDEO_HF_ARCHIVE_ENABLED", "1").strip().lower() in ("0", "false", "off"):
        return ""
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=token)
        repo = HF_ARCHIVE
        try:
            api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
        remote = "masters/%s_%dp%d.mp4" % (job.id, job.height, job.fps)
        await asyncio.to_thread(api.upload_file, path_or_fileobj=str(path), path_in_repo=remote,
                                repo_id=repo, repo_type="dataset")
        return "https://huggingface.co/datasets/%s/resolve/main/%s" % (repo, remote)
    except Exception:  # noqa: BLE001
        return ""


def queue_payload(job: VideoJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "source_url": "%s/api/video/%s.mp4" % (PUBLIC_BASE, job.id),
        "duration": job.duration,
        "height": job.height,
        "fps": job.fps,
        "prompt_en": job.prompt_en[:400],
        "ingest_url": "%s/api/video/%s.mp4?k=%s" % (PUBLIC_BASE, job.id, job.github_secret),
        "created": int(job.created_at),
    }


# ─────────────────────────── pipeline ───────────────────────────


async def _run_job(job: VideoJob) -> None:
    global active
    folder = _workdir(job.id)
    try:
        job.state = "running"
        job.started_at = time.time()
        _set_stage(job, "prompt")
        job.prompt_en = await prepare_prompt(job.prompt)
        total = segment_count(job.duration)
        job.prompt_shots = await plan_beats(job.prompt_en, total)

        _set_stage(job, "segments")
        parts = await generate_segments(job, folder)

        _set_stage(job, "concat")
        if len(parts) == 1:
            job.source_path = parts[0]
        else:
            job.source_path = await asyncio.to_thread(
                video_master.concat, parts, folder / "joined.mp4")

        _set_stage(job, "master")
        final = WORK / ("%s.mp4" % job.id)
        # Chained clips already match, so the master joins them, upscales, holds 60 fps
        # and sharpens lightly — in one encode pass, with no dissolve and no warping
        # motion interpolation (the Space already delivered 64 fps via RIFE).
        # If a clip could not be made (free GPU quota), the film stops where the footage
        # stops: holding 10 s of one frozen frame is exactly the "stuck picture" bug.
        available = 0.0
        for part in parts:
            try:
                available += float(video_master.probe(part).get("duration") or 0)
            except Exception:  # noqa: BLE001
                continue
        real = min(float(job.duration), available) if available > 0 else float(job.duration)
        short = real < job.duration - 0.5
        if short:
            real = max(1.0, real)
        result = await asyncio.to_thread(
            video_master.master_chain, parts, final, job.height, job.fps, real)
        if short:
            kept = int(round(real))
            note = ("%d초만 생성되어 %d초로 마무리했습니다 (무료 GPU 쿼터/생성 실패)"
                    % (kept, kept))
            job.meta = (job.meta + " · " + note) if job.meta else note
            job.duration = kept
        job.path = result.path
        job.measured = result.meta
        job.size = final.stat().st_size
        job.producer = "pod"
        job.finished_at = time.time()
        job.state = "done"
        _set_stage(job, "done")
        job.hf_url = await publish_hf(job, final)
        job.github_secret = uuid.uuid4().hex
        job.github_until = time.time() + GITHUB_WINDOW
        job.github = "queued"
        if not job.meta:
            job.meta = "%d초 · %dp%d · %d개 클립" % (
                job.duration, job.height, job.fps, job.segments_total)
    except asyncio.TimeoutError:
        job.error = "timeout"
        job.state = "error"
        job.finished_at = time.time()
        job.stage = "error"
    except Exception as exc:  # noqa: BLE001
        job.error = str(exc)[:200] or "error"
        job.state = "error"
        job.finished_at = time.time()
        job.stage = "error"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _prune_jobs()
        async with state_lock:
            active = False
        await _next_queued()


async def _next_queued() -> None:
    global active, worker_task
    async with state_lock:
        if active or not queue:
            return
        job_id = queue.pop(0)
        job = jobs.get(job_id)
        if job is None:
            return
        active = True
    worker_task = asyncio.create_task(_run_job(job))


def _require_job(job_id: str) -> VideoJob:
    _prune_jobs()
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return job


def view(job: VideoJob) -> dict[str, Any]:
    percent, eta, label = progress(job)
    result: dict[str, Any] = {
        "id": job.id,
        "state": job.state,
        "stage": job.stage,
        "stage_label": label,
        "progress": percent,
        "percent": percent,
        "eta_sec": eta,
        "eta_seconds": eta,
        "elapsed": round(time.time() - job.started_at, 1),
        "duration": job.duration,
        "height": job.height,
        "fps": job.fps,
        "resolution": "%dp%d" % (job.height, job.fps),
        "segments": job.segments_total,
        "segments_done": job.segments_done,
        "engine": job.engine,
        "producer": job.producer,
        "github": job.github,
        "prompt_en": job.prompt_en,
    }
    if job.state == "done":
        result.update({
            "video_url": "/api/video/%s.mp4" % job.id,
            "download_url": "/api/video/%s.mp4?download=1" % job.id,
            "media": job.measured,
            "bytes": job.size,
            "meta": job.meta,
        })
        if job.hf_url:
            result["hf_url"] = job.hf_url
    if job.error:
        result["error"] = job.error
    return result


# ─────────────────────────── routes ───────────────────────────


@router.get("/quota")
async def quota():
    try:
        used = await usage_counter.read(current_month())
    except UsageUnknown:
        raise HTTPException(status_code=503, detail="usage_unknown")
    now = time.time()
    pending = [queue_payload(job) for job in jobs.values()
               if job.state == "done" and job.github == "queued" and job.github_until > now]
    return {"used": used, "cap": CAP, "configured": configured(),
            "engine": clip_engine(),
            "durations": list(ALLOWED_SECONDS), "heights": list(HEIGHT_CHOICES), "fps": [24, 30, 60],
            "pending_masters": pending}


@router.post("")
async def create_video(request: VideoRequest):
    global active
    hf_token = os.getenv("HF_TOKEN", "").strip()
    if not hf_token:
        raise HTTPException(status_code=503, detail="not_configured")
    plan = request.plan()

    async with state_lock:
        if active and len(queue) >= MAX_WAITING:
            raise HTTPException(status_code=429, detail="busy")
        busy_now = active
        if not busy_now:
            active = True

    try:
        prompt_en = await prepare_prompt(request.prompt)
        used = await usage_counter.reserve(current_month(), CAP)
    except MonthlyCap:
        async with state_lock:
            if not busy_now:
                active = False
        raise HTTPException(status_code=429, detail="monthly_cap")
    except UsageUnknown:
        async with state_lock:
            if not busy_now:
                active = False
        raise HTTPException(status_code=503, detail="usage_unknown")
    except Exception:  # noqa: BLE001
        async with state_lock:
            if not busy_now:
                active = False
        raise HTTPException(status_code=503, detail="usage_unknown")

    _prune_jobs()
    job = VideoJob(uuid.uuid4().hex, request.prompt, prompt_en, plan["duration"], plan["height"],
                   plan["fps"], plan["interp"], used=used)
    job.segments_total = segment_count(job.duration)
    jobs[job.id] = job
    if busy_now:
        job.state = "queued"
        queue.append(job.id)
        return {"id": job.id, "prompt_en": prompt_en, "queued": True,
                "position": len(queue), "duration": job.duration, "resolution": "%dp%d" % (job.height, job.fps)}
    asyncio.create_task(_run_job(job))
    return {"id": job.id, "prompt_en": prompt_en, "duration": job.duration,
            "resolution": "%dp%d" % (job.height, job.fps)}


@router.get("/queue")
async def master_queue():
    """Open jobs waiting for the GitHub Actions 60 fps master (polled by the workflow)."""
    now = time.time()
    items = [queue_payload(job) for job in jobs.values()
             if job.state == "done" and job.github == "queued" and job.github_until > now]
    return {"count": len(items), "items": items}


@router.post("/{job_id}/ingest")
async def ingest_master(job_id: str, request: Request, k: str = ""):
    return await _ingest(job_id, request, k)


@router.post("/{job_id}.mp4")
async def ingest_master_mp4(job_id: str, request: Request, k: str = ""):
    """Same ingest on the `.mp4` path — the one path the web tier already proxies."""
    return await _ingest(job_id, request, k)


async def _ingest(job_id: str, request: Request, k: str = ""):
    """Accept the GitHub Actions master for one job, guarded by its one-time key."""
    job = _require_job(job_id)
    if not job.github_secret or k != job.github_secret:
        raise HTTPException(status_code=403, detail="bad_key")
    if job.state != "done":
        raise HTTPException(status_code=409, detail="not_ready")
    target = WORK / ("%s-github.mp4" % job.id)
    total = 0
    limit = 600 * 1024 * 1024
    with target.open("wb") as handle:
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                handle.close()
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="too_large")
            handle.write(chunk)
    if total < 20000:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="empty")
    try:
        info = await asyncio.to_thread(video_master.probe, target)
    except Exception:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="unreadable")
    if abs(float(info.get("duration") or 0) - job.duration) > 0.6:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="duration_mismatch")
    old = job.path
    target.replace(WORK / ("%s.mp4" % job.id))
    if old and old != WORK / ("%s.mp4" % job.id):
        old.unlink(missing_ok=True)
    job.measured = info
    job.size = (WORK / ("%s.mp4" % job.id)).stat().st_size
    job.producer = "github"
    job.github = "mastered"
    job.meta = "%d초 · %dp%d · GitHub Actions 마스터" % (job.duration, job.height, job.fps)
    return JSONResponse({"ok": True, "media": info})


@router.get("/{job_id}.mp4")
async def video_file(job_id: str, download: int = 0):
    job = _require_job(job_id)
    if job.state != "done" or not job.path or not job.path.is_file():
        raise HTTPException(status_code=409, detail="not_ready")
    headers = {"Cache-Control": "public, max-age=600"}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="openbot-%ds-%dp.mp4"' % (job.duration, job.height)
    return FileResponse(job.path, media_type="video/mp4", headers=headers)


@router.get("/{job_id}")
async def video_status(job_id: str):
    job = _require_job(job_id)
    try:
        used = await usage_counter.read(current_month())
    except UsageUnknown:
        used = job.used
    result = view(job)
    result.update({"used": used, "cap": CAP})
    return result
