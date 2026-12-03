"""Free clip generation for openbot.ink — one continuous film, not a pile of shots.

Why this module looks the way it does
-------------------------------------
The old engine asked a text-to-video Space for N independent 5 s clips. Every call
invented its own subject, wardrobe, location and light, so the finished film jumped
and repeated the same action every five seconds. Here the film is built the way a
camera actually works: a single opening frame is drawn, and every following clip is
generated **from the last frame of the clip before it** (image-to-video chaining), with
a prompt that only says what happens next. The subject, set and light therefore carry
over instead of being re-imagined.

  opening still ──► clip 1 ──► last frame ──► clip 2 ──► last frame ──► …

Clips are 10 s at most (the model's ceiling) so a 60 s film needs six joins rather
than twelve. The Space renders 16 fps natively and runs RIFE ×4 inside the same GPU
call, so each clip comes back at 64 fps — real motion, not duplicated frames.

Everything here is blocking and is called from `video.py` through `asyncio.to_thread`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable

I2V_SPACES = [s.strip() for s in os.getenv(
    "VIDEO_I2V_SPACES",
    "Saravutw/WAN2.2_I2V_LIGHTNING_4-8step_custom,Upsampler/ltx-video").split(",") if s.strip()]
T2V_SPACES = [s.strip() for s in os.getenv(
    "VIDEO_SPACES", "Upsampler/wan-2-2-14b-text-to-video").split(",") if s.strip()]
CLIP_SECONDS = float(os.getenv("VIDEO_CLIP_SECONDS", "10.0"))
# Wan Lightning is a 4-step distillate and its steps slider stops at 10 (measured on the
# Space); asking for more is rejected or silently degraded, so the value is clamped.
STEPS = max(1, min(10, int(os.getenv("VIDEO_SPACE_STEPS", "4"))))
# 16 fps native × RIFE ×4 inside the Space → 64 fps back here, so the 60 fps master
# is a real resample instead of a 16 fps slideshow held for four frames.
FPS_MULTIPLIER = int(os.getenv("VIDEO_SPACE_FPS_MULT", "64"))
ASPECT = os.getenv("VIDEO_SPACE_ASPECT", "16:9 (832x480)")
NEGATIVE = ("flickering, morphing, distorted anatomy, extra limbs, deformed face, extra fingers, "
            "text, subtitles, watermark, logo, blurry, low quality, jpeg artifacts, static, "
            "freeze frame, repeated loop, scene cut, different person, different location, "
            "oversaturated, harsh contrast")
CALL_TIMEOUT = int(os.getenv("VIDEO_SPACE_TIMEOUT", "900"))

# Free opening still (Agnes AI image 2.5 flash, $0 promotional tier). The API key is
# optional: without it the first clip is made by the text-to-video Space instead.
AGNES_BASE = os.getenv("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1").rstrip("/")
AGNES_KEY = os.getenv("AGNES_API_KEY", "").strip()
AGNES_MODEL = os.getenv("AGNES_IMAGE_MODEL", "agnes-image-2.5-flash")


def configured() -> bool:
    """A Space is configured; the HF token is preferred but not required."""
    return bool(I2V_SPACES or T2V_SPACES)


def _token() -> str:
    return os.getenv("HF_TOKEN", "").strip()


def _client(space: str, token):
    """Gradio client that works with both the old (`hf_token`) and new (`token`) signature.

    `token=False` asks for an anonymous call; passing `None` would silently reuse the
    HF_TOKEN environment variable instead.
    """
    from gradio_client import Client

    last: Exception | None = None
    for kwargs in ({"token": token}, {"hf_token": token}, {}):
        try:
            return Client(space, verbose=False, **kwargs)
        except TypeError as exc:  # older gradio_client uses a different keyword
            last = exc
    raise RuntimeError("gradio_client_incompatible: %s" % last)


def _video_path(result) -> str:
    """The Gradio return value has been a tuple, a dict and a bare path across versions."""
    item = result[0] if isinstance(result, (tuple, list)) else result
    if isinstance(item, dict):
        item = item.get("video") or item.get("path") or item.get("name")
    return str(item)


def _is_quota_error(exc: Exception) -> bool:
    text = str(exc)
    return "ZeroGPU quota" in text or "quota" in text.lower() and "exceeded" in text.lower()


# Shown to the user instead of a Gradio stack trace. The free GPU allowance is 40 min a
# day for the signed-in PRO account and a few minutes per IP anonymously; when both are
# gone no clip can be made until it resets, and saying so is more useful than "i2v_failed".
QUOTA_MESSAGE = ("무료 GPU(ZeroGPU) 하루 한도를 다 썼습니다. 한도는 UTC 0시(한국시간 오전 9시)에 "
                 "다시 채워지고, HF 유료 크레딧을 충전하면 바로 생성됩니다.")


def _save(source: str, dest: Path) -> Path:
    src = Path(source)
    if not src.is_file() or src.stat().st_size < 20000:
        raise RuntimeError("space_empty_clip")
    shutil.copy(src, dest)
    return dest


def _i2v_once(space: str, image: Path, prompt: str, seconds: float, seed: int, dest: Path,
              token: str | None) -> Path:
    """One image-to-video call on whichever Space was picked."""
    from gradio_client import handle_file

    client = _client(space, token)
    if "ltx" in space.lower():
        # LTX takes its own, much smaller parameter set.
        result = client.predict(
            handle_file(str(image)), prompt, float(min(seconds, 6.0)), False, float(seed),
            False, 704, 1216, api_name="/generate_video")
    else:
        # Wan Lightning: positional call, the parameter names drift between versions.
        result = client.predict(
            handle_file(str(image)),   # input_image
            None,                      # last_image (unused)
            prompt,
            STEPS,
            NEGATIVE,
            float(seconds),
            1,                         # guidance_scale
            1,                         # guidance_scale_2
            float(seed),
            False,                     # randomize_seed
            5,                         # quality
            "UniPCMultistep",
            3.0,                       # flow_shift
            FPS_MULTIPLIER,            # frame_multiplier → RIFE ×4 inside the Space
            False,                     # safe_mode
            True,                      # video_component
            api_name="/generate_video",
        )
    return _save(_video_path(result), dest)


def i2v(image: Path, prompt: str, seconds: float, seed: int, dest: Path) -> Path:
    """One image-to-video clip, retried across Spaces and then anonymously.

    The signed-in token can run out of the daily ZeroGPU allowance; a Space call
    without a token still gets the anonymous per-IP allowance, which keeps a small
    job alive instead of failing the whole film.
    """
    last = ""
    # `None` is not anonymous: gradio_client falls back to the HF_TOKEN environment
    # variable. Only `False` makes the call anonymous, which is what we need once the
    # signed-in account's daily ZeroGPU allowance is spent.
    tokens: list[str | bool] = [_token(), False] if _token() else [False]
    for attempt in range(6):
        space = I2V_SPACES[attempt % len(I2V_SPACES)]
        token = tokens[min(attempt // 2, len(tokens) - 1)]
        try:
            return _i2v_once(space, image, prompt, seconds, seed, dest, token)
        except Exception as exc:  # noqa: BLE001
            last = "%s: %s" % (space.split("/")[-1], str(exc)[:150] or type(exc).__name__)
            if _is_quota_error(exc) and token:
                continue  # same space, anonymous next
            time.sleep(3 + attempt * 3)
    if "quota" in last.lower():
        raise RuntimeError(QUOTA_MESSAGE)
    raise RuntimeError("i2v_failed: " + last)


def _t2v_once(space: str, prompt: str, seconds: float, seed: int, dest: Path) -> Path:
    # This Space's duration slider stops at 5 s; a longer value is rejected outright.
    seconds = max(1.5, min(5.0, float(seconds)))
    client = _client(space, _token())
    result = client.predict(
        prompt=prompt,
        aspect_ratio=ASPECT,
        steps=STEPS,
        negative_prompt=NEGATIVE,
        duration_seconds=float(seconds),
        guidance_scale=1,
        guidance_scale_2=1,
        seed=float(seed),
        randomize_seed=False,
        api_name="/generate_video",
    )
    return _save(_video_path(result), dest)


def t2v(prompt: str, seconds: float, seed: int, dest: Path) -> Path:
    """Text-to-video fallback for the opening clip when no still can be drawn."""
    last = ""
    for attempt in range(len(T2V_SPACES) * 2):
        space = T2V_SPACES[attempt % len(T2V_SPACES)]
        try:
            return _t2v_once(space, prompt, seconds, seed, dest)
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:180] or type(exc).__name__
            time.sleep(3 + attempt * 4)
    if "quota" in last.lower():
        raise RuntimeError(QUOTA_MESSAGE)
    raise RuntimeError("t2v_failed: " + last)


def opening_still(prompt: str, dest: Path, width: int = 1280, height: int = 720) -> Path:
    """Draw the first frame as a proper cinematic still (free Agnes image endpoint)."""
    if not AGNES_KEY:
        raise RuntimeError("agnes_key_missing")
    body = {
        "model": AGNES_MODEL,
        "prompt": prompt,
        "n": 1,
        "size": "%dx%d" % (width, height),
    }
    request = urllib.request.Request(
        AGNES_BASE + "/images/generations",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + AGNES_KEY, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.loads(response.read())
    item = (data.get("data") or [{}])[0]
    url = item.get("url")
    if url:
        with urllib.request.urlopen(url, timeout=120) as response:
            payload = response.read()
    else:
        payload = base64.b64decode(item.get("b64_json") or "")
    if len(payload) < 10000:
        raise RuntimeError("agnes_empty_image")
    dest.write_bytes(payload)
    return dest


def last_frame(video: Path, dest: Path) -> Path:
    """The frame a chained clip has to continue from (measured, not assumed)."""
    from video_master import ffmpeg

    subprocess.run([ffmpeg(), "-hide_banner", "-y", "-v", "error", "-sseof", "-0.10",
                    "-i", str(video), "-frames:v", "1", "-q:v", "2", str(dest)], check=True)
    if not dest.is_file() or dest.stat().st_size < 5000:
        raise RuntimeError("last_frame_failed")
    return dest


def continuation_prompt(beat: str, first: bool) -> str:
    """What the next clip should show — never a re-description of the whole scene."""
    lead = "Start the shot from this exact first frame." if first else "Continue the same unbroken shot."
    return ("%s %s Keep the identical subject, face, wardrobe, set, lighting and colour grade "
            "of the first frame; the camera keeps moving smoothly and the action moves forward. "
            "Photoreal cinematic footage, natural motion, no cut, no scene change, no new people, "
            "no text." % (lead, beat.strip()))


async def generate(beats: list[str], folder: Path, want_seconds: float,
                   on_clip: Callable[[int], None] | None = None) -> tuple[list[Path], str]:
    """Build the film clip by clip, each one starting on the previous clip's last frame."""
    if not beats:
        raise RuntimeError("no_beats")
    total = len(beats)
    seconds = max(3.0, min(CLIP_SECONDS, want_seconds / total + 0.3))
    clips: list[Path] = []
    notes: list[str] = []

    def progress(done: int) -> None:
        if on_clip:
            on_clip(done)

    # 1. The opening frame. A still first gives the whole film one designed look.
    frame: Path | None = None
    try:
        frame = await asyncio.to_thread(opening_still, beats[0], folder / "frame000.jpg")
    except Exception as exc:  # noqa: BLE001
        notes.append("opening still skipped (%s)" % str(exc)[:60])

    # 2. The opening clip: continue the still when there is one, otherwise start from text.
    first: Path | None = None
    if frame is not None:
        try:
            first = await asyncio.to_thread(i2v, frame, continuation_prompt(beats[0], True),
                                            seconds, 1000, folder / "seg00.mp4")
        except Exception as exc:  # noqa: BLE001
            notes.append("opening i2v failed (%s)" % str(exc)[:80])
    if first is None:
        try:
            first = await asyncio.to_thread(t2v, continuation_prompt(beats[0], True),
                                            seconds, 1000, folder / "seg00.mp4")
        except Exception as exc:  # noqa: BLE001
            if "ZeroGPU" in str(exc) or "무료 GPU" in str(exc):
                raise
            raise RuntimeError("opening_clip_failed: i2v=%s / t2v=%s"
                               % ("; ".join(notes)[-80:], str(exc)[:120])) from exc
    clips.append(first)
    progress(1)
    frame = await asyncio.to_thread(last_frame, first, folder / "frame001.jpg")

    # 3. Every remaining clip continues from the frame the last one ended on.
    while len(clips) < total:
        index = len(clips)
        prompt = continuation_prompt(beats[index], False)
        target = folder / ("seg%02d.mp4" % index)
        made: Path | None = None
        last = ""
        for attempt in range(2):
            try:
                made = await asyncio.wait_for(
                    asyncio.to_thread(i2v, frame, prompt, seconds, 1000 + index + attempt * 17, target),
                    timeout=CALL_TIMEOUT)
                break
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:160] or type(exc).__name__
                await asyncio.sleep(2)
        if made is None:
            notes.append("clip %d skipped (%s)" % (index + 1, last))
            progress(total)
            break
        clips.append(made)
        progress(len(clips))
        frame = await asyncio.to_thread(last_frame, made, folder / ("frame%03d.jpg" % (index + 1)))

    if not clips:
        raise RuntimeError("generation_failed: " + ("; ".join(notes)[:180] or "space_failed"))
    if len(clips) < total:
        notes.append("%d/%d 클립만 생성되어 이은 만큼만 썼습니다" % (len(clips), total))
    return clips, "; ".join(n for n in notes if n)
