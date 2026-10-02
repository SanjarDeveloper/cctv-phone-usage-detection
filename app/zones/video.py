"""Video extraction service for zone evidence and incident replay.

Extracts short 10-second MP4 evidence clips from continuous 24/7 background
recordings saved on SSD /media/egox/42. Uses hardware NVENC when available
or fast libx264 for cross-browser web playback (H.264/AAC with faststart).
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("numenor.zones.video")


def find_ffmpeg() -> str:
    """Locates the best available ffmpeg binary."""
    candidates = [
        "/app/bin/ffmpeg",
        "/home/egox/ffmpeg7/ffmpeg",
        shutil.which("ffmpeg"),
        "/usr/bin/ffmpeg",
    ]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return "ffmpeg"


def get_recordings_dir() -> Path:
    """Returns the base recordings directory on disk."""
    candidates = [
        Path("data/recordings"),
        Path("/app/data/recordings"),
        Path("/media/egox/42/PHONEWATCH_DS/data/recordings"),
    ]
    for c in candidates:
        if c.exists():
            return c
    # Default to data/recordings
    d = Path("data/recordings")
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_clips_dir() -> Path:
    """Returns directory where on-demand evidence clips are cached."""
    d = get_recordings_dir() / "clips"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _parse_segment_start(filename: str) -> float | None:
    """Parses UTC timestamp from filename formatted as YYYYMMDD_HHMMSS.mp4."""
    stem = Path(filename).stem
    # If filename is like 20260930_132421
    if len(stem) >= 15 and stem[:8].isdigit() and stem[8] == "_" and stem[9:15].isdigit():
        try:
            dt = datetime.strptime(stem[:15], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    # Alternatively try unix epoch in filename
    if stem.isdigit() and len(stem) >= 10:
        try:
            return float(stem)
        except ValueError:
            return None
    return None


def extract_evidence_clip(
    camera: str,
    start_ts: float,
    duration_s: float = 10.0,
    pre_roll_s: float = 2.0,
    clip_id: str | None = None,
) -> Path | None:
    """Extracts a short clip around start_ts for the given camera.

    target window: [start_ts - pre_roll_s, start_ts - pre_roll_s + duration_s]
    Returns Path to cached MP4 clip if available, or None if no recordings exist.
    """
    recordings_dir = get_recordings_dir()
    cam_dir = recordings_dir / camera
    if not cam_dir.exists():
        log.warning("No recording directory for camera %s at %s", camera, cam_dir)
        return None

    target_start = float(start_ts) - float(pre_roll_s)
    target_end = target_start + float(duration_s)

    # Check cache first
    cid = str(clip_id) if clip_id is not None else f"{int(start_ts)}"
    clips_dir = get_clips_dir()
    cached_path = clips_dir / f"{camera}_{cid}_{int(duration_s)}.mp4"
    if cached_path.exists() and cached_path.stat().st_size > 1024:
        return cached_path

    # Discover and inspect segments
    segment_files = sorted(cam_dir.glob("*.mp4"))
    if not segment_files:
        log.info("No recording segments found for camera %s", camera)
        return None

    segments: list[dict] = []
    for f in segment_files:
        try:
            if f.stat().st_size < 5000:
                continue
        except Exception:
            continue
        ts = _parse_segment_start(f.name)
        if ts is not None:
            # Segments are written in 30-second chunks
            segments.append({"path": f, "start": ts, "end": ts + 35.0})

    if not segments:
        return None

    # Refine end times based on consecutive segments
    for i in range(len(segments) - 1):
        gap = segments[i + 1]["start"] - segments[i]["start"]
        if 0 < gap <= 120.0:
            segments[i]["end"] = segments[i + 1]["start"] + 1.0

    # Find overlapping segments
    overlapping = [
        s for s in segments
        if s["start"] <= target_end and s["end"] >= target_start
    ]

    if not overlapping:
        log.info(
            "No overlapping recording segments for %s in [%.1f, %.1f] (have %d segments, range %.1f to %.1f)",
            camera, target_start, target_end, len(segments), segments[0]["start"], segments[-1]["end"]
        )
        return None

    ffmpeg_bin = find_ffmpeg()
    temp_clip = cached_path.with_suffix(".tmp.mp4")

    # If 1 segment, slice directly
    if len(overlapping) == 1:
        seg = overlapping[0]
        offset = max(0.0, target_start - seg["start"])
        input_args = ["-ss", f"{offset:.2f}", "-i", str(seg["path"])]
        concat_file = None
    else:
        # Multiple segments: build concat list
        concat_file = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        for s in overlapping:
            concat_file.write(f"file '{Path(s['path']).resolve().as_posix()}'\n")
        concat_file.flush()
        concat_file.close()
        offset = max(0.0, target_start - overlapping[0]["start"])
        input_args = ["-f", "concat", "-safe", "0", "-ss", f"{offset:.2f}", "-i", concat_file.name]

    try:
        # Try NVENC first for sub-second hardware encoding
        cmd = [
            ffmpeg_bin, "-y",
            *input_args,
            "-t", f"{duration_s:.2f}",
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-cq", "28",
            "-an",
            "-movflags", "+faststart",
            str(temp_clip),
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)

        # Fallback to libx264 if NVENC was unavailable or failed
        if res.returncode != 0 or not temp_clip.exists() or temp_clip.stat().st_size < 1024:
            log.warning("NVENC failed (exit %d), falling back to libx264: %s", res.returncode, res.stderr[-200:])
            cmd_cpu = [
                ffmpeg_bin, "-y",
                *input_args,
                "-t", f"{duration_s:.2f}",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "26",
                "-an",
                "-movflags", "+faststart",
                str(temp_clip),
            ]
            subprocess.run(cmd_cpu, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=25)

        if temp_clip.exists() and temp_clip.stat().st_size > 1024:
            temp_clip.replace(cached_path)
            return cached_path
        else:
            log.error("Failed to generate evidence clip for %s at %.1f", camera, start_ts)
            return None
    except Exception as exc:
        log.exception("Exception during evidence clip extraction: %s", exc)
        return None
    finally:
        if concat_file and os.path.exists(concat_file.name):
            try:
                os.unlink(concat_file.name)
            except OSError:
                pass
        if temp_clip.exists():
            try:
                temp_clip.unlink()
            except OSError:
                pass
