"""Comprehensive hermetic tests for Stage 1 Camera and Processing Coverage Monitoring."""
import collections
import time
import pytest

from app.coverage import (
    CameraCoverageTracker,
    CoverageStore,
    REASON_STREAM_STARTING,
    REASON_HEALTHY,
    REASON_FPS_BELOW_MIN,
    REASON_FRAME_GAP,
    REASON_FRAME_TIMEOUT,
    REASON_PROCESS_DOWNTIME,
    REASON_CONFIG_CHANGED,
    REASON_RECONNECTING,
    fps_window,
)


def test_time_starting_at_monotonic_zero():
    """Time starting at monotonic 0.0 must be handled as a valid timestamp, not None."""
    times = collections.deque([0.0, 0.1, 0.2, 0.3])
    fps = fps_window(times, now_mono=0.4, first_mono=0.0, window=5.0)
    assert fps > 0.0

    tracker = CameraCoverageTracker("office2", stall_s=5.0)
    tracker.record_frame(frame_seq=0, now_mono=0.0, now_utc=1000.0)
    assert tracker.first_frame_mono == 0.0
    assert tracker.last_frame_mono == 0.0
    assert tracker.last_frame_seq == 0
    state, reason = tracker.update_video_state(now_mono=0.1)
    assert state == "healthy"


def test_reject_duplicate_and_non_progressing_frames():
    """Duplicate frame sequences or non-advancing monotonic timestamps must be rejected."""
    tracker = CameraCoverageTracker("office2")
    tracker.record_frame(frame_seq=10, now_mono=100.0)
    assert len(tracker._frame_times) == 1

    # Exact duplicate frame seq at same monotonic timestamp
    is_new, _ = tracker.record_frame(frame_seq=10, now_mono=100.0)
    assert not is_new
    assert len(tracker._frame_times) == 1  # Not appended

    # Non-advancing timestamp
    is_new, _ = tracker.record_frame(frame_seq=11, now_mono=99.9)
    assert not is_new
    assert len(tracker._frame_times) == 1


def test_stale_module_health_expires_coverage():
    """Missing or stale module observations must expire is_monitored for that module."""
    tracker = CameraCoverageTracker("office2")
    tracker.record_frame(frame_seq=1, now_mono=100.0)
    tracker.update_video_state(now_mono=100.0)
    assert tracker.is_monitored("video", now_mono=100.0)

    # Update danger zones module: fresh
    tracker.update_module("zones", "healthy", REASON_HEALTHY, now_mono=100.0)
    assert tracker.is_monitored("zones", now_mono=100.5)

    # Advance beyond TTL (2.0s for zones)
    assert not tracker.is_monitored("zones", now_mono=103.0)


def test_frame_gap_marked_degraded_not_valid_monitoring():
    """A severe frame gap (>2s) marks video degraded and suspends valid safety monitoring."""
    tracker = CameraCoverageTracker("office2", min_fps=5.0, stall_s=10.0)
    tracker.record_frame(frame_seq=1, now_mono=100.0)
    tracker.update_module("zones", "healthy", REASON_HEALTHY, now_mono=100.0)

    # At 2.5s gap: video is degraded due to frame gap
    state, reason = tracker.update_video_state(now_mono=102.5)
    assert state == "degraded"
    assert reason == REASON_FRAME_GAP
    # Danger zones monitoring suspended during frame gap
    assert not tracker.is_monitored("zones", now_mono=102.5)


def test_healthy_interval_beginning_before_requested_period(tmp_path):
    """Intervals that began before the query window [since, until) must be included and clipped."""
    db_file = str(tmp_path / "test_overlap.db")
    store = CoverageStore(db_file)

    # Interval starts at 100.0 and ends at 200.0
    store.record_transition("site1", "office2", "video", "healthy", REASON_HEALTHY,
                            stream_epoch=0, session_id="s1", now_utc=100.0)
    store.record_transition("site1", "office2", "video", "unavailable", REASON_FRAME_TIMEOUT,
                            stream_epoch=0, session_id="s1", now_utc=200.0)
    store.close_all("site1", now_utc=200.0)

    # Query period is [150.0, 250.0) -> window is 100s
    bd = store.coverage_breakdown("site1", "office2", "video", since=150.0, until=250.0)
    assert bd["total_span_s"] == 100.0
    # The healthy interval was [100, 200), clipped to [150, 200) = 50s
    assert bd["monitored_s"] == 50.0
    assert bd["coverage_pct"] == 50.0
    assert bd["by_state"]["healthy"] == 50.0


def test_crash_followed_by_long_outage_reconciliation(tmp_path):
    """Crash at 1010s followed by restart at 1100s must NOT extend healthy time to 1100s.
    It must end the healthy interval at 1010s and record the 90s outage as process_downtime.
    """
    db_file = str(tmp_path / "test_crash.db")
    store = CoverageStore(db_file)

    # Process 1 starts and stays healthy
    store.record_transition("site1", "office2", "video", "healthy", REASON_HEALTHY,
                            stream_epoch=0, session_id="proc_1", now_utc=1000.0)
    # Heartbeats at 1005s and 1010s
    store.heartbeat("site1", "proc_1", now_utc=1005.0)
    store.heartbeat("site1", "proc_1", now_utc=1010.0)

    # Server crashes abruptly at 1010s!
    # Server reboots 90 seconds later at 1100s with proc_2
    store.reconcile_restart("site1", current_session="proc_2", restart_utc=1100.0)

    # Check intervals
    intervals = store.query_overlapping("site1", "office2", "video", since=900.0, until=1200.0)
    assert len(intervals) == 2

    int_healthy = intervals[0]
    assert int_healthy["state"] == "healthy"
    assert int_healthy["started_at"] == 1000.0
    assert int_healthy["ended_at"] == 1010.0  # Ended strictly at last heartbeat! NOT 1100!

    int_downtime = intervals[1]
    assert int_downtime["state"] == "unavailable"
    assert int_downtime["reason"] == REASON_PROCESS_DOWNTIME
    assert int_downtime["started_at"] == 1010.0
    assert int_downtime["ended_at"] == 1100.0


def test_same_camera_name_at_two_sites_are_isolated(tmp_path):
    """Site scope must strictly isolate cameras with identical names at different sites."""
    db_file = str(tmp_path / "test_sites.db")
    store = CoverageStore(db_file)

    store.record_transition("plant_alpha", "cam1", "video", "healthy", REASON_HEALTHY, 0, now_utc=100.0)
    store.record_transition("plant_beta", "cam1", "video", "unavailable", REASON_FRAME_TIMEOUT, 0, now_utc=100.0)
    store.close_all("plant_alpha", now_utc=200.0)
    store.close_all("plant_beta", now_utc=200.0)

    bd_alpha = store.coverage_breakdown("plant_alpha", "cam1", "video", since=100.0, until=200.0)
    bd_beta = store.coverage_breakdown("plant_beta", "cam1", "video", since=100.0, until=200.0)

    assert bd_alpha["monitored_s"] == 100.0
    assert bd_alpha["coverage_pct"] == 100.0

    assert bd_beta["monitored_s"] == 0.0
    assert bd_beta["coverage_pct"] == 0.0


def test_configuration_change_creates_new_interval_with_same_health(tmp_path):
    """Configuration / calibration change must close old interval and start a new interval
    with the new config_version even if health state remains 'healthy'.
    """
    db_file = str(tmp_path / "test_cfg_change.db")
    store = CoverageStore(db_file)

    id1 = store.record_transition("site1", "office2", "video", "healthy", REASON_HEALTHY, 0,
                                  config_version="v1", now_utc=100.0)
    id2 = store.record_transition("site1", "office2", "video", "healthy", REASON_CONFIG_CHANGED, 0,
                                  config_version="v2", now_utc=150.0)
    assert id1 != id2

    intervals = store.query_overlapping("site1", "office2", "video", since=50.0, until=200.0)
    assert len(intervals) == 2
    assert intervals[0]["config_version"] == "v1" and intervals[0]["ended_at"] == 150.0
    assert intervals[1]["config_version"] == "v2" and intervals[1]["started_at"] == 150.0


def test_more_than_one_thousand_intervals_no_silent_truncation(tmp_path):
    """Querying a large interval history must not silently truncate at 1,000 records."""
    db_file = str(tmp_path / "test_large.db")
    store = CoverageStore(db_file)

    # Insert 1,200 small intervals
    now = 0.0
    for i in range(1200):
        store.record_transition("site1", "office2", "video", "healthy" if i % 2 == 0 else "degraded",
                                REASON_HEALTHY, stream_epoch=0, now_utc=now)
        now += 1.0

    intervals = store.query_overlapping("site1", "office2", "video", since=0.0, until=1200.0)
    assert len(intervals) == 1200  # Exactly 1,200 returned, no silent cap!

    bd = store.coverage_breakdown("site1", "office2", "video", since=0.0, until=1200.0)
    assert bd["total_span_s"] == 1200.0
    assert bd["monitored_s"] == 1200.0  # healthy + degraded
    assert bd["coverage_pct"] == 100.0


def test_actual_runtime_to_store_integration(tmp_path):
    """Simulates real video frame processing and periodic background coverage flushing."""
    db_file = str(tmp_path / "test_runtime_cov.db")
    store = CoverageStore(db_file)
    tracker = CameraCoverageTracker("office2", site_id="site1", stall_s=5.0)

    # 1. Pipeline starts: tracker in starting state
    assert tracker.video_state == "starting"
    session_id = "session_xyz"

    # Flush initial state to store (done periodically in async thread)
    store.record_transition("site1", "office2", "video", tracker.video_state, tracker.video_reason,
                            tracker.stream_epoch, session_id=session_id, now_utc=1000.0)

    # 2. Real frames arrive in probe (in-memory only, 0 disk writes)
    for seq in range(10):
        tracker.record_frame(frame_seq=seq, now_mono=10.0 + seq * 0.1, now_utc=1000.0 + seq * 0.1)

    state, reason = tracker.update_video_state(now_mono=11.0)
    assert state == "healthy"
    assert reason == REASON_HEALTHY

    # Periodic background collector records transition
    store.record_transition("site1", "office2", "video", tracker.video_state, tracker.video_reason,
                            tracker.stream_epoch, session_id=session_id, now_utc=1001.0)

    # 3. Watchdog triggers source restart
    tracker.trigger_reconnect(now_mono=15.0, attempt=1)
    store.record_transition("site1", "office2", "video", tracker.video_state, tracker.video_reason,
                            tracker.stream_epoch, session_id=session_id, now_utc=1005.0)

    # 4. Stream recovers after reconnect
    is_new, epoch_reason = tracker.record_frame(frame_seq=0, now_mono=17.0, now_utc=1007.0)
    assert is_new and epoch_reason == "reconnect"
    assert tracker.stream_epoch == 1
    for seq in range(1, 10):
        tracker.record_frame(frame_seq=seq, now_mono=17.0 + seq * 0.1, now_utc=1007.0 + seq * 0.1)

    state, reason = tracker.update_video_state(now_mono=18.0)
    assert state == "healthy"
    store.record_transition("site1", "office2", "video", tracker.video_state, tracker.video_reason,
                            tracker.stream_epoch, session_id=session_id, now_utc=1008.0)

    # 5. Shutdown closes active intervals
    store.close_all("site1", now_utc=1010.0, reason="clean_shutdown")

    # Verify complete history was recorded accurately in SQLite
    intervals = store.query_overlapping("site1", "office2", "video", since=999.0, until=1015.0)
    assert len(intervals) == 4
    assert [i["state"] for i in intervals] == ["starting", "healthy", "reconnecting", "healthy"]
    assert intervals[-1]["stream_epoch"] == 1
    assert "clean_shutdown" in intervals[-1]["reason"]
