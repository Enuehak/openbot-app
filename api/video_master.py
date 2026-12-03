"""ffmpeg helpers for the openbot.ink video pipeline.

Everything here is deliberately dependency-light: the pod image ships a static ffmpeg
through `imageio-ffmpeg`, so no system package is required. All functions are blocking
and are called from `video.py` through `asyncio.to_thread`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

PRESETS = {
    720: (1280, 720),
    1080: (1920, 1080),
    1440: (2560, 1440),
    2160: (3840, 2160),
}

_ffmpeg_cache: str | None = None


def ffmpeg() -> str:
    """Path to an ffmpeg binary: env override, static wheel, then system PATH."""
    global _ffmpeg_cache
    if _ffmpeg_cache:
        return _ffmpeg_cache
    env = os.getenv("VIDEO_FFMPEG", "").strip()
    if env and Path(env).is_file():
        _ffmpeg_cache = env
        return env
    try:
        import imageio_ffmpeg

        _ffmpeg_cache = imageio_ffmpeg.get_ffmpeg_exe()
        return _ffmpeg_cache
    except Exception:  # noqa: BLE001
        pass
    found = shutil.which("ffmpeg")
    if found:
        _ffmpeg_cache = found
        return found
    raise RuntimeError("ffmpeg_unavailable")


def ffprobe() -> str | None:
    env = os.getenv("VIDEO_FFPROBE", "").strip()
    if env and Path(env).is_file():
        return env
    sibling = Path(ffmpeg()).with_name("ffprobe")
    if sibling.is_file():
        return str(sibling)
    return shutil.which("ffprobe")


def run(args: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def probe(path: str | Path) -> dict:
    """Duration/width/height/fps of a media file, measured (never assumed)."""
    path = str(path)
    probe_bin = ffprobe()
    if probe_bin:
        p = run([probe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,codec_name,pix_fmt:format=duration,size",
                 "-of", "json", path], timeout=120)
        try:
            data = json.loads(p.stdout or "{}")
            stream = (data.get("streams") or [{}])[0]
            fmt = data.get("format") or {}
            num, _, den = str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1").partition("/")
            fps = round(float(num) / float(den or 1), 3) if float(den or 1) else 0.0
            return {
                "duration": round(float(fmt.get("duration") or 0), 3),
                "width": int(stream.get("width") or 0),
                "height": int(stream.get("height") or 0),
                "fps": fps,
                "frames": int(stream.get("nb_frames") or 0),
                "codec": stream.get("codec_name") or "",
                "pix_fmt": stream.get("pix_fmt") or "",
                "bytes": int(fmt.get("size") or 0),
                "source": "ffprobe",
            }
        except Exception:  # noqa: BLE001
            pass
    # ffmpeg-only fallback: parse the banner
    p = run([ffmpeg(), "-hide_banner", "-i", path], timeout=120)
    text = p.stderr or ""
    out = {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0, "frames": 0,
           "codec": "", "pix_fmt": "", "bytes": Path(path).stat().st_size if Path(path).is_file() else 0,
           "source": "ffmpeg"}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            hms = line.split("Duration:")[1].split(",")[0].strip()
            try:
                h, m, s = hms.split(":")
                out["duration"] = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
            except Exception:  # noqa: BLE001
                pass
        elif "Video:" in line and "x" in line:
            import re

            m = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if m:
                out["width"], out["height"] = int(m.group(1)), int(m.group(2))
            f = re.search(r"([\d.]+) fps", line)
            if f:
                out["fps"] = round(float(f.group(1)), 3)
            c = re.search(r"Video:\s*([a-z0-9_]+)", line)
            if c:
                out["codec"] = c.group(1)
            pm = re.search(r"\((yuv[0-9a-z]+|gbr[0-9a-z]+)\)", line)
            if pm:
                out["pix_fmt"] = pm.group(1)
    return out


def master_chain(parts: list[Path], out: Path, height: int, fps: int, duration: float,
                preset: str | None = None, crf: int | None = None,
                sharp: float = 0.35) -> MasterResult:
    """Join chained clips, upscale, retime to `fps` and cut to the exact length.

    The clips already continue each other (clip N+1 was generated from clip N's last
    frame), so they are joined straight — a cross-fade here would only smear two
    matching pictures, and a motion-compensated retime would warp them. The Space
    returns 64 fps, so `fps=60` is a real resample; on lower-rate sources the frames
    are held, never invented. Sharpening is deliberately light: the old 0.85 haloed
    edges on every cut and made the upscale look crunchy.
    """
    if not parts:
        raise RuntimeError("no_parts")
    if preset is None:
        preset = "superfast" if height >= 2160 else "veryfast"
    if crf is None:
        crf = 19 if height >= 2160 else 18
    width, out_h = PRESETS.get(height, PRESETS[1080])
    total = sum(float((probe(p).get("duration") or 0)) for p in parts)
    if total <= 0:
        raise RuntimeError("unreadable_part")
    args = [ffmpeg(), "-hide_banner", "-y"]
    for part in parts:
        args += ["-i", str(part)]
    chain = []
    for index in range(len(parts)):
        chain.append(
            "[%d:v]fps=%d,scale=%d:%d:force_original_aspect_ratio=increase:"
            "flags=lanczos+accurate_rnd+full_chroma_int,crop=%d:%d,setsar=1[v%d]"
            % (index, fps, width, out_h, width, out_h, index))
    joined = "".join("[v%d]" % i for i in range(len(parts))) + \
        "concat=n=%d:v=1:a=0[c]" % len(parts)
    chain.append(joined)
    tail = []
    if total + 0.05 < duration:
        tail.append("tpad=stop_mode=clone:stop_duration=%.2f" % (duration - total + 0.2))
    if sharp > 0:
        tail.append("unsharp=5:5:%.2f:5:5:0.0" % sharp)
    tail += ["trim=duration=%.3f" % duration, "setpts=PTS-STARTPTS"]
    chain.append("[c]" + ",".join(tail) + "[out]")
    args += ["-filter_complex", ";".join(chain), "-map", "[out]",
             "-r", str(fps), "-frames:v", str(int(round(duration * fps))),
             "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out)]
    p = run(args, timeout=2400)
    if p.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
        raise RuntimeError("chain_master_failed: " + (p.stderr or "")[-300:])
    measured = probe(out)
    if abs(float(measured.get("duration") or 0) - duration) > 0.35:
        raise RuntimeError("chain_duration_mismatch: %.2f" % float(measured.get("duration") or 0))
    return MasterResult(out, measured)


def master_multi(parts: list[Path], out: Path, height: int, fps: int, duration: float,
                 interp: str = "fast", xfade: float = 0.25, preset: str | None = None,
                 crf: int | None = None) -> MasterResult:
    """Cross-fade the clips, upscale, sharpen and retime to the exact length in one pass.

    One encode instead of two keeps 4K work inside a few minutes and avoids a second
    generation of compression. Falls back to concat + master when the filter graph fails.
    """
    try:
        if not parts:
            raise RuntimeError("no_parts")
        durations = [float((probe(p).get("duration") or 0)) for p in parts]
        if min(durations) <= 0:
            raise RuntimeError("unreadable_part")
        width, out_h = PRESETS.get(height, PRESETS[1080])
        if preset is None:
            preset = "superfast" if height >= 2160 else "veryfast"
        if crf is None:
            crf = 19 if height >= 2160 else 18
        xf = min(max(0.0, xfade), min(durations) / 3) if len(parts) > 1 else 0.0
        args = [ffmpeg(), "-hide_banner", "-y"]
        for part in parts:
            args += ["-i", str(part)]
        chain = []
        if len(parts) > 1 and xf > 0:
            prev = "[0:v]"
            offset = durations[0] - xf
            for index in range(1, len(parts)):
                label = "[x%d]" % index
                chain.append("%s[%d:v]xfade=transition=fade:duration=%.3f:offset=%.3f%s"
                             % (prev, index, xf, max(0.0, offset), label))
                prev = label
                offset += durations[index] - xf
            source = prev
            source_seconds = sum(durations) - xf * (len(parts) - 1)
        else:
            source = "".join("[%d:v]" % i for i in range(len(parts))) + "concat=n=%d:v=1:a=0[c]" % len(parts)
            source = "[c]"
            source_seconds = sum(durations)
        pad = max(0.0, duration - source_seconds) + 0.5
        steps = []
        # Interpolate at the clip's own resolution, before the upscale: 832x480 motion
        # interpolation is cheap, the same filter at 3840x2160 takes minutes on a pod.
        steps.append(f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:vsbmc=1"
                     if (interp == "motion" and duration <= 15) else f"fps={fps}")
        steps += [
            f"scale={width}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd+full_chroma_int",
            f"crop={width}:{out_h}",
            "unsharp=5:5:0.85:5:5:0.0",
            "setsar=1",
        ]
        steps.append(f"tpad=stop_mode=clone:stop_duration={pad:.2f}")
        steps.append(f"trim=duration={duration:.3f}")
        steps.append("setpts=PTS-STARTPTS")
        chain.append("%s%s[out]" % (source, ",".join(steps)))
        args += ["-filter_complex", ";".join(chain), "-map", "[out]",
                 "-r", str(fps), "-frames:v", str(int(round(duration * fps))),
                 "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high",
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out)]
        p = run(args, timeout=2400)
        if p.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
            raise RuntimeError("multi_failed: " + (p.stderr or "")[-300:])
        measured = probe(out)
        if abs(float(measured.get("duration") or 0) - duration) > 0.35:
            raise RuntimeError("multi_duration_mismatch: %.2f" % float(measured.get("duration") or 0))
        return MasterResult(out, measured)
    except Exception:  # noqa: BLE001
        joined = concat_xfade(parts, out.with_name(out.stem + "-joined.mp4"), xfade)
        return master(joined, out, height, fps, duration, interp, preset, crf)


def concat_xfade(parts: list[Path], out: Path, seconds: float = 0.25) -> Path:
    """Join clips with a short cross-fade so shot changes do not snap.

    Falls back to the lossless concat when the clips disagree on format or the filter
    graph fails, so a hiccup here never costs the film.
    """
    if len(parts) < 2 or seconds <= 0:
        return concat(parts, out)
    durations = []
    for part in parts:
        info = probe(part)
        if not info.get("duration"):
            return concat(parts, out)
        durations.append(float(info["duration"]))
    xf = min(seconds, min(durations) / 3)
    args = [ffmpeg(), "-hide_banner", "-y"]
    for part in parts:
        args += ["-i", str(part)]
    chain = []
    prev = "[0:v]"
    offset = durations[0] - xf
    for index in range(1, len(parts)):
        label = "[x%d]" % index
        chain.append("%s[%d:v]xfade=transition=fade:duration=%.3f:offset=%.3f%s"
                     % (prev, index, xf, max(0.0, offset), label))
        prev = label
        offset += durations[index] - xf
    args += ["-filter_complex", ";".join(chain), "-map", prev,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-an", str(out)]
    p = run(args, timeout=1800)
    if p.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
        return concat(parts, out)
    return out


def concat(parts: list[Path], out: Path) -> Path:
    """Join identical-encode clips without re-encoding; fall back to re-encode."""
    if len(parts) == 1:
        shutil.copy(parts[0], out)
        return out
    listing = out.with_suffix(".txt")
    listing.write_text("".join("file '%s'\n" % str(p.resolve()).replace("'", "'\\''") for p in parts))
    p = run([ffmpeg(), "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
             "-c", "copy", "-movflags", "+faststart", str(out)], timeout=600)
    if p.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
        # clips whose encoder settings differ cannot be stream-copied; re-encode once
        run([ffmpeg(), "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out)], timeout=1800)
    listing.unlink(missing_ok=True)
    if not out.is_file() or out.stat().st_size < 10000:
        raise RuntimeError("concat_failed")
    return out


@dataclass
class MasterResult:
    path: Path
    meta: dict


def master(src: Path, out: Path, height: int, fps: int, duration: float,
           interp: str = "fast", preset: str | None = None, crf: int | None = None) -> MasterResult:
    """Scale to the requested height, force the frame rate and cut to the exact length.

    The output always has `duration` seconds at `fps`: missing tail frames are held
    (tpad) and the stream is trimmed, so a 60 s request never comes back as a 3 s clip.
    Encoder effort follows the output size: 4K on a small pod needs a faster preset to
    stay inside a few minutes, while 1080p keeps the crisper one.
    """
    if preset is None:
        preset = "superfast" if height >= 2160 else "veryfast"
    if crf is None:
        crf = 19 if height >= 2160 else 18
    width, out_h = PRESETS.get(height, PRESETS[1080])
    info = probe(src)
    src_dur = float(info.get("duration") or 0)
    if src_dur <= 0:
        raise RuntimeError("source_unreadable")
    pad = max(0.0, duration - src_dur) + 0.5
    vf_parts = [
        f"scale={width}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos+accurate_rnd+full_chroma_int",
        f"crop={width}:{out_h}",
        # A 480p clip blown up to 1080p/2160p stays soft without a light sharpen; this is
        # the same trick the 4K60 pipeline uses, tuned not to ring on moving edges.
        "unsharp=5:5:0.85:5:5:0.0",
        "setsar=1",
    ]
    if fps and abs(float(info.get("fps") or 0) - fps) > 0.5:
        if interp == "motion" and duration <= 15:
            vf_parts.append(f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:vsbmc=1")
        else:
            vf_parts.append(f"fps={fps}")
    vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad:.2f}")
    vf_parts.append(f"trim=duration={duration:.3f}")
    vf_parts.append("setpts=PTS-STARTPTS")
    frames = int(round(duration * fps))
    cmd = [ffmpeg(), "-hide_banner", "-y", "-i", str(src), "-vf", ",".join(vf_parts),
           "-r", str(fps), "-frames:v", str(frames),
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out)]
    p = run(cmd, timeout=2400)
    if p.returncode != 0 or not out.is_file() or out.stat().st_size < 10000:
        raise RuntimeError("master_failed: " + (p.stderr or "")[-300:])
    measured = probe(out)
    if abs(float(measured.get("duration") or 0) - duration) > 0.35:
        raise RuntimeError("master_duration_mismatch: %.2f" % float(measured.get("duration") or 0))
    return MasterResult(out, measured)


def still_frame(src: Path, out: Path, at: float | None = None) -> Path:
    """Grab the last frame of a clip (used for continuity checks)."""
    info = probe(src)
    at = at if at is not None else max(0.0, float(info.get("duration") or 0) - 0.15)
    p = run([ffmpeg(), "-hide_banner", "-y", "-ss", f"{at:.3f}", "-i", str(src),
             "-frames:v", "1", "-q:v", "2", str(out)], timeout=120)
    if not out.is_file():
        raise RuntimeError("frame_failed: " + (p.stderr or "")[-200:])
    return out
