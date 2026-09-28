"""Per-camera stream freshness (pure; used by app/main.py Camera and by tests).

fps is MEASURED: frames processed within the last `window` seconds. It drops to 0 as soon as frames stop - a value
from an earlier second is never reported as current. State comes from frame times only:
  starting      no frame yet since the process started (and no restart attempted)
  healthy       last frame <= 2 s ago and fps >= min_fps
  degraded      frames arrive, but late (> 2 s) or slowly (< min_fps)
  reconnecting  a reconnect is in progress (source restart / nvurisrcbin reconnect) and not yet stalled
  stalled       no frame for more than stall_s (or a reconnect that has not produced frames for 4 x stall_s)
"""
from __future__ import annotations


def fps_in_window(times, now: float, first_frame: float, window: float = 5.0) -> float:
    n = 0
    for t in reversed(times):
        if now - t > window:
            break
        n += 1
    span = min(window, now - first_frame) if first_frame else window
    return n / span if span > 0.5 else 0.0


def stream_state(*, now: float, first_frame: float, last_frame: float, fps: float, reconnecting: bool,
                 restarts: int, restart_at: float, stall_s: float, min_fps: float = 5.0) -> str:
    if not first_frame:
        return "reconnecting" if restarts else "starting"
    age = now - last_frame
    if reconnecting or (restarts and last_frame < restart_at):
        return "reconnecting" if age <= stall_s * 4 else "stalled"
    if age > stall_s:
        return "stalled"
    if age > 2.0 or fps < min_fps:
        return "degraded"
    return "healthy"


def epoch_change(*, reset_pending: bool, frame_num: int, last_frame_num: int, gap_s: float, gap_limit_s: float) -> str | None:
    """Why the next frame starts a NEW stream epoch, or None. Only real discontinuities count: a reconnect signal
    (watchdog rebuild / nvurisrcbin reconnection), the frame counter going backwards (a new stream), or a gap as
    long as a watchdog stall. Ordinary jitter and short dropouts never change the epoch."""
    if last_frame_num < 0:
        return None
    if reset_pending:
        return "reconnect"
    if frame_num < last_frame_num:
        return "frame_num_reset"
    if gap_s > gap_limit_s:
        return "long_gap"
    return None
