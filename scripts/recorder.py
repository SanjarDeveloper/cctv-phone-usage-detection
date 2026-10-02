#!/usr/bin/env python3
"""Continuous background video recorder for Numenor cameras.

Records RTSP streams from local go2rtc (127.0.0.1:8554) into 60-second MP4 segments
saved to the high-capacity SSD mounted at /media/egox/42.
Features:
- Stream copy (-c copy): 0% CPU, 0% GPU overhead.
- Automatic supervisor: restarts ffmpeg if stream drops or network glitches.
- Pruning policy: automatically deletes segments older than 48 hours or when disk space is below 40 GB.
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [recorder] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("recorder")

CAMERAS = {
    "office1": "rtsp://127.0.0.1:8554/c302_2k",
    "office2": "rtsp://127.0.0.1:8554/cam2_2k",
}

RECORDINGS_DIR = Path("/media/egox/42/PHONEWATCH_DS/data/recordings")
SEGMENT_SECONDS = 30
RETENTION_HOURS = 48
MIN_FREE_GB = 40.0


def find_ffmpeg() -> str:
    candidates = [
        "/home/egox/ffmpeg7/ffmpeg",
        "/app/bin/ffmpeg",
        shutil.which("ffmpeg"),
        "/usr/bin/ffmpeg",
    ]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return "ffmpeg"


def cleanup_recordings():
    now = time.time()
    max_age_s = RETENTION_HOURS * 3600

    try:
        total, used, free = shutil.disk_usage(RECORDINGS_DIR)
        free_gb = free / (1024 ** 3)
    except Exception as e:
        log.warning("Could not read disk usage: %s", e)
        free_gb = 100.0

    force_clean_all = free_gb < MIN_FREE_GB
    if force_clean_all:
        log.warning("Disk space low (%.1f GB free < %.1f GB threshold)! Purging older segments.", free_gb, MIN_FREE_GB)

    deleted_count = 0
    for cam in CAMERAS:
        cam_dir = RECORDINGS_DIR / cam
        if not cam_dir.exists():
            continue
        for p in sorted(cam_dir.glob("*.mp4")):
            try:
                mtime = p.stat().st_mtime
                if force_clean_all or (now - mtime > max_age_s):
                    p.unlink()
                    deleted_count += 1
            except Exception as e:
                log.debug("Failed to delete %s: %s", p, e)

    # Also cleanup old cached clips (> 24 hours)
    clips_dir = RECORDINGS_DIR / "clips"
    if clips_dir.exists():
        for p in clips_dir.glob("*.mp4"):
            try:
                if now - p.stat().st_mtime > 86400:
                    p.unlink()
            except Exception:
                pass

    if deleted_count > 0:
        log.info("Pruned %d expired recording segments", deleted_count)


def start_ffmpeg(cam: str, url: str, ffmpeg_bin: str) -> subprocess.Popen:
    cam_dir = RECORDINGS_DIR / cam
    cam_dir.mkdir(parents=True, exist_ok=True)
    out_pattern = str(cam_dir / "%Y%m%d_%H%M%S.mp4")

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel", "warning",
        "-rtsp_transport", "tcp",
        "-i", url,
        "-c:v", "copy",
        "-an",
        "-f", "segment",
        "-segment_time", str(SEGMENT_SECONDS),
        "-segment_format", "mp4",
        "-reset_timestamps", "1",
        "-strftime", "1",
        out_pattern,
    ]
    log.info("Starting ffmpeg recorder for camera %s -> %s", cam, cam_dir)
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def main():
    ffmpeg_bin = find_ffmpeg()
    log.info("Numenor recorder starting up with binary: %s", ffmpeg_bin)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

    procs: dict[str, subprocess.Popen] = {}
    running = True

    def _sig_handler(sig, frame):
        nonlocal running
        log.info("Shutdown signal received (%s), terminating recorders...", sig)
        running = False

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    last_cleanup = 0.0

    while running:
        now = time.time()
        # Periodic cleanup every 10 minutes
        if now - last_cleanup > 600:
            cleanup_recordings()
            last_cleanup = now

        for cam, url in CAMERAS.items():
            proc = procs.get(cam)
            if proc is None or proc.poll() is not None:
                if proc is not None:
                    err = ""
                    try:
                        err = proc.stderr.read().decode("utf-8", "ignore")[-300:] if proc.stderr else ""
                    except Exception:
                        pass
                    log.warning("Recorder for %s died (code %s): %s", cam, proc.returncode, err.strip())
                procs[cam] = start_ffmpeg(cam, url, ffmpeg_bin)

        time.sleep(2.0)

    # Terminate all processes cleanly
    for cam, proc in procs.items():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    log.info("Numenor recorder stopped.")


if __name__ == "__main__":
    main()
