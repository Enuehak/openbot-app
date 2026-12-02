import asyncio
import hmac
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

import video
from video import KST, SA_DIR, VideoRequest, prepare_prompt

router = APIRouter(prefix="/api/video/gpu", tags=["video-gpu"])

KERNEL = os.getenv("KAGGLE_KERNEL", "hajake/openbot-video-worker")
KAGGLE_DIR = os.getenv("KAGGLE_CONFIG_DIR", "/etc/kaggle")
SPACE = os.getenv("UPSCALER_SPACE", "jakeha2024/openbot-upscaler")
WORK = Path(os.getenv("VIDEO_WORK", "/tmp/openbot-video"))
TEMPLATE = Path(__file__).with_name("kaggle_worker_template.py")
WEEK_CAP_SECONDS = 25 * 3600
JOB_RESERVE_SECONDS = 3600
DAY_CAP = 6
GEN_EXPECTED = 2400
UPSCALE_EXPECTED = 280
QUEUE_WAIT = int(os.getenv("KAGGLE_QUEUE_WAIT", "1200"))
HF_EXPECTED = 180
COUNTER = "https://kubernetes.default.svc/api/v1/namespaces/{ns}/configmaps/openbot-video-usage"
KEY = "kaggle.json"


class QuotaStop(Exception):
    pass


class KaggleQueued(Exception):
    pass


def week_id(now=None):
    y, w, _ = (now or datetime.now(KST)).isocalendar()
    return "%d-W%02d" % (y, w)


def day_id(now=None):
    return (now or datetime.now(KST)).strftime("%Y-%m-%d")


class KaggleBudget:
    async def _io(self):
        token = (SA_DIR / "token").read_text().strip()
        ns = (SA_DIR / "namespace").read_text().strip()
        return token, ns

    @staticmethod
    def parse(data, week, day):
        raw = (data.get("data") or {}).get(KEY)
        u = json.loads(raw) if raw else {}
        seconds = u.get("seconds", 0) if u.get("week") == week else 0
        jobs = u.get("jobs", 0) if u.get("day") == day else 0
        return {"week": week, "seconds": int(seconds), "day": day, "jobs": int(jobs)}

    async def read(self):
        token, ns = await self._io()
        async with httpx.AsyncClient(verify=str(SA_DIR / "ca.crt"), timeout=5) as c:
            r = await c.get(COUNTER.format(ns=ns), headers={"Authorization": "Bearer " + token})
            r.raise_for_status()
            return self.parse(r.json(), week_id(), day_id())

    async def add(self, seconds, jobs):
        token, ns = await self._io()
        h = {"Authorization": "Bearer " + token}
        async with httpx.AsyncClient(verify=str(SA_DIR / "ca.crt"), timeout=5) as c:
            for _ in range(5):
                r = await c.get(COUNTER.format(ns=ns), headers=h)
                r.raise_for_status()
                data = r.json()
                u = self.parse(data, week_id(), day_id())
                if jobs > 0 and (u["seconds"] + seconds > WEEK_CAP_SECONDS or u["jobs"] + jobs > DAY_CAP):
                    raise QuotaStop
                u["seconds"] = max(0, u["seconds"] + seconds)
                u["jobs"] += jobs
                data["data"] = {**(data.get("data") or {}), KEY: json.dumps(u, separators=(",", ":"))}
                r = await c.put(COUNTER.format(ns=ns), json=data, headers=h)
                if r.status_code == 409:
                    continue
                r.raise_for_status()
                return u
        raise RuntimeError("counter_conflict")


budget = KaggleBudget()


@dataclass
class GpuJob:
    id: str
    prompt: str
    prompt_en: str = ""
    stage: str = "queued"
    created: float = field(default_factory=time.time)
    stage_started: float = field(default_factory=time.time)
    gpu_used: float = 0.0
    gen_started: float | None = None
    error: str | None = None
    provider: str = "kaggle"
    path: Path | None = None
    meta: str = ""
    finished: float | None = None


jobs: dict[str, GpuJob] = {}
queue: asyncio.Queue | None = None
worker_task: asyncio.Task | None = None


def progress(job, now=None):
    now = now or time.time()
    s = now - job.stage_started
    if job.stage == "queued":
        return 0, GEN_EXPECTED + UPSCALE_EXPECTED + 300
    if job.stage in ("prompt", "kaggle_wait"):
        return 1, GEN_EXPECTED + UPSCALE_EXPECTED + 300
    if job.stage == "hf":
        return round(1 + min(83, 84 * s / HF_EXPECTED)), max(20, HF_EXPECTED - s) + UPSCALE_EXPECTED
    if job.stage == "kaggle":
        pct = 1 + min(83, 84 * s / GEN_EXPECTED)
        return round(pct), max(60, GEN_EXPECTED - s) + UPSCALE_EXPECTED
    if job.stage == "upscale":
        return round(85 + min(13, 14 * s / UPSCALE_EXPECTED)), max(20, UPSCALE_EXPECTED - s)
    if job.stage == "done":
        return 100, 0
    return 0, 0


def set_stage(job, stage):
    job.stage = stage
    job.stage_started = time.time()


def kaggle(*args, timeout=180):
    env = {**os.environ, "KAGGLE_CONFIG_DIR": KAGGLE_DIR, "HOME": "/tmp"}
    p = subprocess.run(["kaggle", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if p.returncode:
        raise RuntimeError("kaggle_failed: " + (p.stderr or p.stdout)[-300:])
    return p.stdout


def build_kernel(job, folder):
    src = TEMPLATE.read_text()
    src = (src.replace("__PROMPT__", json.dumps(job.prompt_en)).replace("__FRAMES__", "81")
           .replace("__STEPS__", "30").replace("__SEED__", str(int(time.time()) % 100000))
           .replace("__SUBMITTED__", str(int(time.time()))).replace("__MAX_START__", str(QUEUE_WAIT + 120)))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "worker.py").write_text(src)
    slug = KERNEL.split("/")[1]
    (folder / "kernel-metadata.json").write_text(json.dumps({
        "id": KERNEL, "title": slug, "code_file": "worker.py", "language": "python", "kernel_type": "script",
        "is_private": True, "enable_gpu": True, "enable_internet": True, "machine_shape": "NvidiaTeslaT4",
        "dataset_sources": [], "competition_sources": [], "kernel_sources": []}))


async def run_kaggle(job, folder):
    await asyncio.to_thread(kaggle, "kernels", "push", "-p", str(folder), "-t", str(JOB_RESERVE_SECONDS))
    start = time.time()
    await asyncio.sleep(20)
    while True:
        out = await asyncio.to_thread(kaggle, "kernels", "status", KERNEL)
        if "COMPLETE" in out:
            break
        if "RUNNING" in out:
            job.gpu_used = time.time() - start
            if job.stage == "kaggle_wait":
                set_stage(job, "kaggle")
        if "QUEUED" in out and time.time() - start > QUEUE_WAIT:
            raise KaggleQueued
        if "ERROR" in out or "CANCEL" in out:
            raise RuntimeError("kaggle_error")
        if time.time() - start > JOB_RESERVE_SECONDS + 600:
            raise RuntimeError("kaggle_timeout")
        await asyncio.sleep(30)
    dest = folder / "out"
    await asyncio.to_thread(kaggle, "kernels", "output", KERNEL, "-p", str(dest), timeout=600)
    src = dest / "src.mp4"
    if not src.is_file() or src.stat().st_size < 10000:
        raise RuntimeError("kaggle_no_video")
    return src, time.time() - start


async def run_hf(job, folder):
    await video.usage_counter.reserve(video.current_month(), video.CAP)
    job.provider = "hf"
    set_stage(job, "hf")
    data = await video._generate(job.prompt_en)
    if not isinstance(data, bytes) or len(data) < 10000:
        raise RuntimeError("hf_no_video")
    src = folder / "src.mp4"
    src.write_bytes(data)
    return src


def upscale(src):
    from gradio_client import Client, handle_file
    client = Client(SPACE, hf_token=os.environ.get("HF_TOKEN") or None, verbose=False)
    path, meta = client.predict(handle_file(str(src)), api_name="/upscale")
    return Path(path["video"] if isinstance(path, dict) else path), meta


async def process(job):
    folder = WORK / job.id
    used = 0.0
    try:
        set_stage(job, "prompt")
        job.prompt_en = await prepare_prompt(job.prompt)
        set_stage(job, "kaggle_wait")
        build_kernel(job, folder)
        try:
            src, used = await run_kaggle(job, folder)
        except KaggleQueued:
            used = float(JOB_RESERVE_SECONDS)
            src = await run_hf(job, folder)
        set_stage(job, "upscale")
        final = WORK / (job.id + ".mp4")
        try:
            out, job.meta = await asyncio.wait_for(asyncio.to_thread(upscale, src), timeout=1200)
            shutil.move(str(out), final)
        except Exception as exc:
            job.error = "upscale_failed: " + str(exc)[:160]
            shutil.copy(src, final)
            job.meta = "2160p60 변환이 실패해 원본을 보냅니다"
        job.path = final
        set_stage(job, "done")
    except Exception as exc:
        job.error = str(exc)[:200]
        set_stage(job, "error")
    finally:
        job.finished = time.time()
        shutil.rmtree(folder, ignore_errors=True)
        try:
            await budget.add(int(used or job.gpu_used) - JOB_RESERVE_SECONDS, 0)
        except Exception:
            pass
        prune()


def prune():
    done = sorted((j for j in jobs.values() if j.finished), key=lambda j: j.finished, reverse=True)
    for i, j in enumerate(done):
        if i >= 5 or time.time() - j.finished > 86400:
            if j.path:
                j.path.unlink(missing_ok=True)
            jobs.pop(j.id, None)


async def worker():
    while True:
        job = await queue.get()
        try:
            await process(job)
        finally:
            queue.task_done()


def configured():
    return Path(KAGGLE_DIR, "kaggle.json").is_file()


def view(job):
    pct, eta = progress(job)
    out = {"id": job.id, "stage": job.stage, "provider": job.provider, "percent": pct, "eta_seconds": int(eta), "prompt_en": job.prompt_en,
           "position": [j.id for j in jobs.values() if j.stage == "queued"].index(job.id) + 1 if job.stage == "queued" else 0}
    if job.error:
        out["error"] = job.error
    if job.stage == "done":
        out["url"] = "/api/video/gpu/%s.mp4" % job.id
        out["meta"] = job.meta
    return out


@router.get("/quota")
async def gpu_quota():
    try:
        u = await budget.read()
    except Exception:
        raise HTTPException(503, "usage_unknown")
    return {"configured": configured(), "week_hours": round(u["seconds"] / 3600, 1), "week_cap_hours": WEEK_CAP_SECONDS // 3600,
            "today": u["jobs"], "day_cap": DAY_CAP, "queued": sum(1 for j in jobs.values() if j.stage not in ("done", "error"))}


@router.post("")
async def gpu_create(request: VideoRequest):
    global queue, worker_task
    owner = ""  # 소유자 비밀번호 체계 제거
    if not configured():
        raise HTTPException(503, "not_configured")
    if False:  # 비밀번호 검사 없음 (기존 401 bad_pass 경로 유지용)
        raise HTTPException(401, "bad_pass")
    if sum(1 for j in jobs.values() if j.stage not in ("done", "error")) >= 3:
        raise HTTPException(429, "busy")
    try:
        await budget.add(JOB_RESERVE_SECONDS, 1)
    except QuotaStop:
        raise HTTPException(429, "gpu_cap")
    except Exception:
        raise HTTPException(503, "usage_unknown")
    if queue is None:
        queue = asyncio.Queue()
    if worker_task is None or worker_task.done():
        worker_task = asyncio.create_task(worker())
    job = GpuJob(uuid.uuid4().hex, request.prompt)
    jobs[job.id] = job
    await queue.put(job)
    return view(job)


@router.get("/{job_id}.mp4")
async def gpu_file(job_id: str):
    job = jobs.get(job_id)
    if not job or job.stage != "done" or not job.path or not job.path.is_file():
        raise HTTPException(404, "not_ready")
    return FileResponse(job.path, media_type="video/mp4", filename="openbot-2160p60.mp4")


@router.get("/{job_id}")
async def gpu_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job_not_found")
    return view(job)
