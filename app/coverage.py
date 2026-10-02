"""Camera and processing coverage monitoring (Phase 1 Foundation).

Distinguishes:
  - Video source unavailable
  - Frame delivery timeout / stall
  - Application processing stalled
  - Detector observations unavailable
  - Calibration invalid
  - Feature disabled
  - Feature healthy

Explicit states:
  starting, healthy, degraded, reconnecting, unavailable, disabled

Key Design Guarantees:
  - None is used as unset timestamp sentinel; 0.0 is treated as valid monotonic time.
  - Reject duplicate and non-progressing frame observations.
  - Distinguish observed facts (e.g. frame_timeout) from speculative root causes.
  - Heartbeat-driven crash reconciliation: never extends healthy status through downtime.
  - Intervals queried with true range overlap [since, until), clipped to boundaries.
  - Interval union merging guarantees coverage <= 100%. Explicit gap accounting.
  - Mandatory site_id scoping.
"""
from __future__ import annotations

import collections
import dataclasses
import datetime
import sqlite3
import threading
from typing import Any, Literal

COVERAGE_STATES = ("starting", "healthy", "degraded", "reconnecting", "unavailable", "disabled")
CoverageState = Literal["starting", "healthy", "degraded", "reconnecting", "unavailable", "disabled"]

MODULES = ("video", "phone_detection", "posture", "zones", "reid")

# Observed fact reason codes
REASON_STREAM_STARTING = "stream_starting"
REASON_HEALTHY = "healthy"
REASON_FPS_BELOW_MIN = "fps_below_min"
REASON_FRAME_GAP = "frame_gap"
REASON_FRAME_TIMEOUT = "frame_timeout"
REASON_PROCESSING_STALLED = "processing_stalled"
REASON_SOURCE_UNAVAILABLE = "source_unavailable"
REASON_RECONNECTING = "reconnecting"
REASON_DETECTOR_UNAVAILABLE = "detector_unavailable"
REASON_CALIBRATION_INVALID = "calibration_invalid"
REASON_FEATURE_DISABLED = "feature_disabled"
REASON_PROCESS_DOWNTIME = "process_downtime"
REASON_CONFIG_CHANGED = "config_changed"
REASON_SHUTDOWN = "clean_shutdown"


def utc_now() -> float:
    """Standard epoch UTC timestamp."""
    return datetime.datetime.now(datetime.timezone.utc).timestamp()


def fps_window(times: collections.deque, now_mono: float, first_mono: float | None, window: float = 5.0) -> float:
    """Sliding-window fps. Strictly drops to 0.0 when frames stop.
    Accurately handles first_mono == 0.0 without treating it as None.
    """
    if not times or first_mono is None:
        return 0.0
    n = 0
    for t in reversed(times):
        if now_mono - t > window:
            break
        n += 1
    span = min(window, now_mono - first_mono)
    return n / span if span >= 0.05 else 0.0


@dataclasses.dataclass
class ModuleHealth:
    module: str
    state: CoverageState
    reason: str
    last_success_mono: float | None = None
    last_success_utc: float | None = None
    last_obs_age_s: float | None = None
    error_count: int = 0
    last_error: str = ""
    ttl_s: float = 5.0

    def is_stale(self, now_mono: float) -> bool:
        if self.last_success_mono is None:
            return True
        return (now_mono - self.last_success_mono) > self.ttl_s


class CameraCoverageTracker:
    def __init__(self, camera_id: str, site_id: str = "default", stream_epoch: int = 0,
                 min_fps: float = 5.0, stall_s: float = 20.0, fps_window_s: float = 5.0,
                 config_version: str = "v1"):
        self.camera_id = camera_id
        self.site_id = site_id
        self.stream_epoch = stream_epoch
        self.min_fps = min_fps
        self.stall_s = stall_s
        self.fps_window_s = fps_window_s
        self.config_version = config_version

        # Sentinel None for unset timestamps
        self.first_frame_mono: float | None = None
        self.last_frame_mono: float | None = None
        self.last_frame_utc: float | None = None
        self.last_frame_seq: int | None = None
        self._frame_times: collections.deque = collections.deque(maxlen=600)

        self.reconnecting: bool = False
        self.reconnect_attempts: int = 0
        self.reconnect_mono: float | None = None
        self.reconnect_outcome: str = ""

        self.video_state: CoverageState = "starting"
        self.video_reason: str = REASON_STREAM_STARTING

        # Per-module health with specific TTLs
        ttls = {"phone_detection": 6.0, "posture": 4.0, "zones": 2.0, "reid": 10.0}
        self.modules: dict[str, ModuleHealth] = {
            m: ModuleHealth(module=m, state="starting", reason=REASON_STREAM_STARTING, ttl_s=ttls.get(m, 5.0))
            for m in MODULES if m != "video"
        }

    def record_frame(self, frame_seq: int, now_mono: float, now_utc: float | None = None) -> tuple[bool, str | None]:
        """Record an incoming processed frame.
        Rejects non-progressing or duplicate frames.
        Returns: (is_new_epoch, epoch_reason)
        """
        now_u = now_utc if now_utc is not None else utc_now()
        is_new_epoch = False
        epoch_reason = None

        if self.first_frame_mono is None:
            self.first_frame_mono = now_mono

        # Reject duplicate / non-progressing frame observations
        if self.last_frame_mono is not None and now_mono <= self.last_frame_mono:
            return False, None  # Non-advancing timestamp or duplicate: reject

        if self.last_frame_seq is not None:
            if frame_seq == self.last_frame_seq:
                return False, None  # Exact duplicate sequence: reject

            if self.reconnecting:
                is_new_epoch = True
                epoch_reason = "reconnect"
            elif frame_seq < self.last_frame_seq:
                is_new_epoch = True
                epoch_reason = "seq_reset"
            elif self.last_frame_mono is not None and (now_mono - self.last_frame_mono) > self.stall_s:
                is_new_epoch = True
                epoch_reason = "long_gap"

        if is_new_epoch:
            self.stream_epoch += 1
            self.reconnecting = False
            self.reconnect_outcome = "success"
            self._frame_times.clear()
            self.first_frame_mono = now_mono

        self.last_frame_mono = now_mono
        self.last_frame_utc = now_u
        self.last_frame_seq = frame_seq
        self._frame_times.append(now_mono)

        self.update_video_state(now_mono)
        return is_new_epoch, epoch_reason

    def trigger_reconnect(self, now_mono: float, attempt: int = 1):
        self.reconnecting = True
        self.reconnect_attempts = attempt
        self.reconnect_mono = now_mono
        self.video_state = "reconnecting"
        self.video_reason = REASON_RECONNECTING

    def fps(self, now_mono: float) -> float:
        return fps_window(self._frame_times, now_mono, self.first_frame_mono, self.fps_window_s)

    def update_video_state(self, now_mono: float) -> tuple[CoverageState, str]:
        current_fps = self.fps(now_mono)
        if self.first_frame_mono is None:
            self.video_state = "reconnecting" if self.reconnecting else "starting"
            self.video_reason = REASON_RECONNECTING if self.reconnecting else REASON_STREAM_STARTING
            return self.video_state, self.video_reason

        age = (now_mono - self.last_frame_mono) if self.last_frame_mono is not None else (now_mono - self.first_frame_mono)
        if self.reconnecting:
            if age > self.stall_s * 4:
                self.video_state = "unavailable"
                self.video_reason = REASON_FRAME_TIMEOUT
            else:
                self.video_state = "reconnecting"
                self.video_reason = REASON_RECONNECTING
            return self.video_state, self.video_reason

        if age > self.stall_s:
            self.video_state = "unavailable"
            self.video_reason = REASON_FRAME_TIMEOUT
        elif age > 2.0:
            self.video_state = "degraded"
            self.video_reason = REASON_FRAME_GAP
        elif current_fps < self.min_fps:
            self.video_state = "degraded"
            self.video_reason = REASON_FPS_BELOW_MIN
        else:
            self.video_state = "healthy"
            self.video_reason = REASON_HEALTHY

        return self.video_state, self.video_reason

    def update_module(self, module: str, state: CoverageState, reason: str,
                      now_mono: float, now_utc: float | None = None, error: str = ""):
        if module not in self.modules:
            self.modules[module] = ModuleHealth(module=module, state=state, reason=reason)
        mh = self.modules[module]
        mh.state = state
        mh.reason = reason
        if state == "healthy":
            mh.last_success_mono = now_mono
            mh.last_success_utc = now_utc if now_utc is not None else utc_now()
        if error:
            mh.error_count += 1
            mh.last_error = error[:200]

    def is_monitored(self, module: str = "video", now_mono: float | None = None) -> bool:
        """Evaluates whether valid monitoring is currently active.
        Degraded video does NOT automatically mean valid module monitoring.
        Stale module results expire monitoring.
        """
        if now_mono is not None:
            self.update_video_state(now_mono)
        # Video stream must be healthy or mildly degraded
        if self.video_state == "healthy":
            video_ok = True
        elif self.video_state == "degraded" and self.video_reason == REASON_FPS_BELOW_MIN:
            video_ok = True  # Slow fps may still allow slow monitoring
        else:
            video_ok = False

        if not video_ok:
            return False

        if module == "video":
            return True

        mh = self.modules.get(module)
        if not mh or mh.state not in ("healthy", "degraded"):
            return False

        if now_mono is not None and mh.is_stale(now_mono):
            return False

        return True

    def snapshot(self, now_mono: float) -> dict[str, Any]:
        cur_fps = self.fps(now_mono)
        v_state, v_reason = self.update_video_state(now_mono)
        age = (now_mono - self.last_frame_mono) if self.last_frame_mono is not None else None
        return {
            "site_id": self.site_id,
            "camera_id": self.camera_id,
            "stream_epoch": self.stream_epoch,
            "config_version": self.config_version,
            "state": v_state,
            "reason": v_reason,
            "fps": round(cur_fps, 2),
            "last_frame_seq": self.last_frame_seq,
            "last_frame_age_s": round(age, 2) if age is not None else None,
            "reconnect_attempts": self.reconnect_attempts,
            "reconnect_outcome": self.reconnect_outcome,
            "is_monitored": self.is_monitored("video", now_mono),
            "modules": {
                m: {
                    "state": h.state,
                    "reason": h.reason,
                    "last_success_utc": h.last_success_utc,
                    "error_count": h.error_count,
                    "monitored": self.is_monitored(m, now_mono)
                } for m, h in self.modules.items()
            }
        }


class CoverageStore:
    """Persists coverage intervals and heartbeats in SQLite.
    Guarantees honest crash reconciliation, clipping, and gap accounting.
    """

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS coverage_intervals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        site_id TEXT NOT NULL,
        camera_id TEXT NOT NULL,
        module TEXT NOT NULL,
        started_at REAL NOT NULL,
        ended_at REAL,
        state TEXT NOT NULL,
        reason TEXT,
        stream_epoch INTEGER NOT NULL,
        config_version TEXT NOT NULL,
        session_id TEXT NOT NULL,
        last_heartbeat_at REAL NOT NULL,
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_cov_int_site_cam_mod ON coverage_intervals(site_id, camera_id, module, started_at);
    CREATE INDEX IF NOT EXISTS ix_cov_int_overlap ON coverage_intervals(site_id, camera_id, module, started_at, ended_at);
    CREATE INDEX IF NOT EXISTS ix_cov_int_session ON coverage_intervals(site_id, session_id);

    CREATE TABLE IF NOT EXISTS coverage_heartbeats (
        site_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        last_heartbeat_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (site_id, session_id)
    );
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.Lock()
        self.db = sqlite3.connect(db_path, check_same_thread=False, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(self.SCHEMA)
        self.db.commit()

        # In-memory active tracking: (site_id, camera_id, module) -> dict
        self._active: dict[tuple[str, str, str], dict[str, Any]] = {}

    def heartbeat(self, site_id: str, session_id: str, now_utc: float | None = None):
        """Persist periodic heartbeat for the session and active intervals."""
        now = now_utc if now_utc is not None else utc_now()
        with self._lock:
            self.db.execute(
                "INSERT INTO coverage_heartbeats(site_id, session_id, last_heartbeat_at, updated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(site_id, session_id) DO UPDATE SET "
                "last_heartbeat_at=excluded.last_heartbeat_at, updated_at=excluded.updated_at",
                (site_id, session_id, now, now)
            )
            # Update last_heartbeat on active open intervals
            self.db.execute(
                "UPDATE coverage_intervals SET last_heartbeat_at=? "
                "WHERE site_id=? AND session_id=? AND ended_at IS NULL",
                (now, site_id, session_id)
            )
            self.db.commit()

    def reconcile_restart(self, site_id: str, current_session: str, restart_utc: float | None = None):
        """On startup, reconcile any unclosed intervals from prior crashes.
        Closes them at their LAST HEARTBEAT (not restart time!).
        Inserts an explicit process_downtime gap interval.
        """
        now = restart_utc if restart_utc is not None else utc_now()
        with self._lock:
            # Query all open intervals for site_id that do not belong to current active session
            rows = self.db.execute(
                "SELECT id, site_id, camera_id, module, started_at, last_heartbeat_at, stream_epoch, "
                "config_version, session_id FROM coverage_intervals "
                "WHERE site_id=? AND ended_at IS NULL AND session_id!=?",
                (site_id, current_session)
            ).fetchall()

            for r in rows:
                interval_id = r["id"]
                last_hb = r["last_heartbeat_at"] or r["started_at"]
                # Close the interrupted interval at last heartbeat time
                self.db.execute(
                    "UPDATE coverage_intervals SET ended_at=?, reason=COALESCE(reason || ' + crash', 'crash') "
                    "WHERE id=?",
                    (last_hb, interval_id)
                )

                # Record the gap from last_hb to restart as unavailable process_downtime
                if now > last_hb:
                    self.db.execute(
                        "INSERT INTO coverage_intervals (site_id, camera_id, module, started_at, ended_at, "
                        "state, reason, stream_epoch, config_version, session_id, last_heartbeat_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'unavailable', ?, ?, ?, ?, ?, ?)",
                        (r["site_id"], r["camera_id"], r["module"], last_hb, now,
                         REASON_PROCESS_DOWNTIME, r["stream_epoch"], r["config_version"], current_session, now, now)
                    )

            self.db.commit()
            # Clear in-memory active cache
            self._active.clear()

    def record_transition(self, site_id: str, camera_id: str, module: str,
                          new_state: CoverageState, reason: str, stream_epoch: int,
                          session_id: str = "default", config_version: str = "v1",
                          now_utc: float | None = None) -> int:
        """Transitions state or config version. Closes previous interval and starts a new one."""
        now = now_utc if now_utc is not None else utc_now()
        key = (site_id, camera_id, module)
        with self._lock:
            cur = self._active.get(key)
            if (cur and cur["state"] == new_state and cur["reason"] == reason and
                    cur["stream_epoch"] == stream_epoch and cur["config_version"] == config_version and
                    cur["session_id"] == session_id):
                # Unchanged: update heartbeat
                self.db.execute("UPDATE coverage_intervals SET last_heartbeat_at=? WHERE id=?", (now, cur["id"]))
                self.db.commit()
                return cur["id"]

            if cur:
                # Close old interval exactly at transition time
                self.db.execute("UPDATE coverage_intervals SET ended_at=?, last_heartbeat_at=? WHERE id=?",
                                (now, now, cur["id"]))

            # Insert new interval
            res = self.db.execute(
                "INSERT INTO coverage_intervals (site_id, camera_id, module, started_at, ended_at, "
                "state, reason, stream_epoch, config_version, session_id, last_heartbeat_at, created_at) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                (site_id, camera_id, module, now, new_state, reason, stream_epoch, config_version, session_id, now, now)
            )
            interval_id = res.lastrowid
            self.db.commit()

            self._active[key] = {
                "id": interval_id,
                "state": new_state,
                "reason": reason,
                "stream_epoch": stream_epoch,
                "config_version": config_version,
                "session_id": session_id,
                "started_at": now
            }
            return interval_id

    def close_all(self, site_id: str, now_utc: float | None = None, reason: str = "shutdown"):
        now = now_utc if now_utc is not None else utc_now()
        with self._lock:
            for key, cur in list(self._active.items()):
                if key[0] == site_id:
                    self.db.execute(
                        "UPDATE coverage_intervals SET ended_at=?, last_heartbeat_at=?, "
                        "reason=COALESCE(reason || ' + ' || ?, ?) WHERE id=?",
                        (now, now, reason, reason, cur["id"])
                    )
            self.db.commit()
            self._active = {k: v for k, v in self._active.items() if k[0] != site_id}

    def query_overlapping(self, site_id: str, camera_id: str, module: str = "video",
                          since: float = 0.0, until: float | None = None) -> list[dict[str, Any]]:
        """Selects all intervals overlapping [since, until) without silent truncation.
        Formula: started_at < until AND (ended_at IS NULL OR ended_at > since)
        """
        end_time = until if until is not None else utc_now()
        sql = (
            "SELECT * FROM coverage_intervals "
            "WHERE site_id=? AND camera_id=? AND module=? AND started_at < ? AND (ended_at IS NULL OR ended_at > ?) "
            "ORDER BY started_at ASC"
        )
        with self._lock:
            rows = self.db.execute(sql, (site_id, camera_id, module, end_time, since)).fetchall()
        return [dict(r) for r in rows]

    def coverage_breakdown(self, site_id: str, camera_id: str, module: str = "video",
                           since: float = 0.0, until: float | None = None) -> dict[str, Any]:
        """Calculates monitored vs unavailable durations within [since, until).
        Clips intervals to boundary.
        Merges overlapping intervals so total coverage cannot exceed 100%.
        Explicitly accounts for unrecorded gaps.
        """
        end_time = until if until is not None else utc_now()
        total_span = max(0.0, end_time - since)
        if total_span <= 0:
            return {"total_span_s": 0.0, "monitored_s": 0.0, "coverage_pct": 0.0, "by_state": {}, "unaccounted_gap_s": 0.0}

        intervals = self.query_overlapping(site_id, camera_id, module, since, end_time)

        # 1. Clip intervals and group by state
        state_segments: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
        for it in intervals:
            s = max(since, it["started_at"])
            e = min(end_time, it["ended_at"] if it["ended_at"] is not None else end_time)
            if e > s:
                state_segments[it["state"]].append((s, e))

        # 2. Merge overlapping segments per state to avoid double counting
        by_state_s: dict[str, float] = {}
        all_covered_segments: list[tuple[float, float]] = []

        for st, segs in state_segments.items():
            segs.sort(key=lambda x: x[0])
            merged = []
            for s, e in segs:
                if not merged or merged[-1][1] < s:
                    merged.append([s, e])
                else:
                    merged[-1][1] = max(merged[-1][1], e)
            dur = sum(e - s for s, e in merged)
            by_state_s[st] = round(dur, 2)
            all_covered_segments.extend((s, e) for s, e in merged)

        # 3. Merge all covered segments to find total accounted time
        all_covered_segments.sort(key=lambda x: x[0])
        total_merged = []
        for s, e in all_covered_segments:
            if not total_merged or total_merged[-1][1] < s:
                total_merged.append([s, e])
            else:
                total_merged[-1][1] = max(total_merged[-1][1], e)

        accounted_s = sum(e - s for s, e in total_merged)
        unaccounted_gap_s = max(0.0, total_span - accounted_s)

        monitored_s = by_state_s.get("healthy", 0.0) + by_state_s.get("degraded", 0.0)
        # Cap at total_span
        monitored_s = min(monitored_s, total_span)
        coverage_pct = round((monitored_s / total_span * 100.0), 1)

        return {
            "site_id": site_id,
            "camera_id": camera_id,
            "module": module,
            "total_span_s": round(total_span, 2),
            "monitored_s": round(monitored_s, 2),
            "coverage_pct": coverage_pct,
            "by_state": by_state_s,
            "unaccounted_gap_s": round(unaccounted_gap_s, 2)
        }
