"""Analytics: exact arithmetic on the synthetic fixture, periods/timezones, evidence recording."""
import sqlite3
import time

import pytest

from app.analytics.identity import Identity, IdentityError
from app.analytics.periods import PeriodError, equivalent_elapsed, resolve, union_seconds
from app.analytics.queries import Access, Reports, Snapshot
from app.analytics.recorder import Recorder
from app.episodes import NEG, POS, EpisodeConfig, EpisodeManager
from analytics_fixture import AS_OF, CAMS, EXPECTED, SESSION, L, build

TZ = "Asia/Tashkent"


@pytest.fixture(scope="module")
def dbp(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("an") / "fx.db")
    build(p)
    return p


def rep(dbp, employee=True, cams=("office2", "office3", "office1")):
    s = Snapshot(dbp, AS_OF, SESSION)
    return s, Reports(s, Access("root", "superadmin", cams, employee), CAMS, TZ)


def P(kind, **kw):
    return resolve({"kind": kind, **kw}, AS_OF, TZ)


# ---------------------------------------------------------------- periods
def test_today_is_local_midnight_to_as_of():
    p = P("today")
    assert p.windows == [(L("today", "00:00:00"), AS_OF)] and p.partial
    y = P("yesterday")
    assert y.windows == [(L("yday", "00:00:00"), L("today", "00:00:00"))] and not y.partial


def test_same_elapsed_comparison_clips_yesterday():
    e = equivalent_elapsed(P("today"), P("yesterday"), AS_OF)
    assert e.windows == [(L("yday", "00:00:00"), L("yday", "11:40:00"))]


def test_utc_boundary_differs_from_local():
    # 2026-09-24 02:00 local is still 2026-09-23 in UTC: local "today" must include it
    p = P("today")
    assert p.windows[0][0] <= L("today", "02:00:00") < p.windows[0][1]
    assert time.gmtime(L("today", "02:00:00")).tm_mday == 23


def test_day_parts_and_work_schedule():
    m = P("today", part="morning")
    assert m.windows == [(L("today", "06:00:00"), AS_OF)]
    with pytest.raises(PeriodError) as e:
        P("today", part="work")
    assert e.value.code == "no_work_schedule"
    w = resolve({"kind": "last_week", "part": "work"}, AS_OF, TZ,
                work={"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"})
    assert len(w.windows) == 5 and all(b - a == 9 * 3600 for a, b in w.windows)


def test_period_bounds_and_future():
    with pytest.raises(PeriodError):
        P("last_n_days", n=400)
    with pytest.raises(PeriodError):
        P("date", date="2026-12-01")
    with pytest.raises(PeriodError):
        P("date", date="not-a-date")


def test_union_no_double_count():
    assert union_seconds([(0, 10), (5, 12), (20, 21)], [(0, 100)]) == 13
    assert union_seconds([(0, 10)], [(5, 7), (8, 20)]) == 4


# ---------------------------------------------------------------- summaries
def test_usage_today_exact(dbp):
    s, r = rep(dbp)
    with s:
        out = r.get_usage_summary(P("today"))
    ex = EXPECTED["today"]
    res = out["result"]
    assert res["supported_s"] == ex["supported_s"]
    assert res["incidents"] == ex["incidents"]
    assert res["anyone_using_s"] == ex["anyone_using_s"]
    assert res["per_camera"] == ex["per_camera"]
    for k, v in ex["completeness"].items():
        assert res["completeness"][k] == v, k
    # metadata every report must carry
    assert out["contract"] and out["as_of"] == AS_OF and out["timezone"] == TZ
    assert out["period"]["partial"] and out["filters"]["review"] == "default"
    assert out["cameras"]["excluded_view_only"] == ["office1"]
    assert {"unreviewed_included", "missing_durations", "boundary_ambiguous", "interrupted", "live_in_progress",
            "legacy_rules", "partial_period", "camera_observed_person_time"} <= set(out["limitations"])
    ids = set(out["evidence"]["incident_ids"])
    assert ids == {1, 2, 6, 7, 8, 9, 10, 15}
    assert not ids & {3, 4, 5, 16}                  # false alarm, shadow, detector-only, view-only


def test_yesterday_and_midnight_split(dbp):
    s, r = rep(dbp)
    with s:
        y = r.get_usage_summary(P("yesterday"))["result"]
    assert y["supported_s"] == EXPECTED["yesterday"]["supported_s"]
    assert y["incidents"] == EXPECTED["yesterday"]["incidents"]
    assert y["completeness"]["ambiguous"] == 1       # legacy total across midnight is never split


def test_compare_same_elapsed(dbp):
    s, r = rep(dbp)
    with s:
        c = r.compare_usage(P("today"), P("yesterday"))
    assert c["same_elapsed"] is True
    assert c["result"]["b"]["supported_s"] == EXPECTED["yesterday_same_elapsed"]["supported_s"]
    assert c["result"]["b"]["incidents"] == EXPECTED["yesterday_same_elapsed"]["incidents"]
    assert c["result"]["delta_supported_s"] == round(41.0 - 7.0, 1)


def test_review_filters_do_not_mix(dbp):
    s, r = rep(dbp)
    with s:
        fa = r.get_usage_summary(P("today"), review="false_alarm")["result"]
        ok = r.get_usage_summary(P("today"), review="confirmed")["result"]
        un = r.get_usage_summary(P("today"), review="unreviewed")["result"]
        det = r.get_usage_summary(P("today"), include_detector_only=True)["result"]
    assert (fa["incidents"], fa["supported_s"]) == (1, 4.0)
    assert (ok["incidents"], ok["supported_s"]) == (1, 6.0)
    assert un["incidents"] == 7 and un["supported_s"] == 35.0
    assert det["incidents"] == 9 and det["completeness"]["missing"] == 2   # detector row has no duration


def test_view_only_camera_only_when_requested(dbp):
    s, r = rep(dbp)
    with s:
        o1 = r.get_usage_summary(P("today"), cameras=["office1"])
    assert o1["result"]["supported_s"] == 3.0 and o1["cameras"]["view_only"] == ["office1"]


def test_unauthorised_camera_invisible(dbp):
    s, r = rep(dbp, cams=("office3",))
    with s:
        out = r.get_usage_summary(P("today"), cameras=["office2"])
        det = r.get_incident_details(1)
    assert out["result"]["incidents"] == 0 and out["result"]["supported_s"] == 0.0
    assert det.get("not_found")


# ---------------------------------------------------------------- rankings
def test_longest_incidents_ties_are_deterministic(dbp):
    s, r = rep(dbp)
    with s:
        out = r.find_incidents(P("today"), limit=20)
    keys = [x["key"] for x in out["rows"]]
    assert keys[:len(EXPECTED["longest_today"])] == EXPECTED["longest_today"]
    assert keys[-1] == 7 and out["rows"][-1]["supported_s"] is None


def test_camera_ranking(dbp):
    s, r = rep(dbp)
    with s:
        out = r.get_usage_ranking(P("today"), "camera")
    assert [(x["key"], x["supported_s"]) for x in out["rows"]] == [("office2", 36.0), ("office3", 5.0)]


def test_employee_ranking_dedup_and_unassigned(dbp):
    s, r = rep(dbp)
    with s:
        out = r.get_usage_ranking(P("today"), "employee")
    got = {x["label"]: x["supported_s"] for x in out["rows"]}
    assert got == EXPECTED["employees_today"]
    alice = next(x for x in out["rows"] if x["label"] == "Alice")
    assert alice["deduplicated_s"] == 5.0            # the same person on two cameras counted once
    assert out["unassigned"]["supported_s"] == EXPECTED["unassigned_today"]
    assert "assignments_reviewed_only" in out["limitations"]


def test_employee_ranking_requires_permission(dbp):
    s, r = rep(dbp, employee=False)
    with s:
        out = r.get_usage_ranking(P("today"), "employee")
        det = r.get_incident_details(1)
    assert out.get("denied") == "employee_reports" and "rows" not in out
    assert "employee" not in det["incident"]


def test_employee_ranking_insufficient_identity(dbp):
    s, r = rep(dbp)
    with s:
        out = r.get_usage_ranking(P("yesterday"), "employee")
    assert out["insufficient_identity"] and out["rows"] == []


# ---------------------------------------------------------------- notifications / coverage
def test_notifications_independent_of_incidents(dbp):
    s, r = rep(dbp)
    with s:
        out = r.get_notification_summary(P("today"))
    assert out["result"]["by_state"] == EXPECTED["notifications_today"]
    assert out["result"]["failed_ids"] == [2]
    assert out["result"]["suppressed_ids"] == [5]    # suppressed delivery, the incident still exists


def test_coverage_and_outage_vs_zero(dbp):
    s, r = rep(dbp)
    with s:
        c = r.get_monitoring_coverage(P("today"))["result"]["per_camera"]
        old = r.get_usage_summary(P("date", date="2026-09-20"))
    assert c["office2"]["monitored_s"] == EXPECTED["office2_monitored_today_s"]
    assert c["office2"]["video_down_s"] == 600.0
    assert c["office3"]["unknown_s"] == EXPECTED["office3_unknown_today_s"]
    assert old["result"]["incidents"] == 0
    assert old["result"]["coverage"]["monitored_share"] == 0.0     # zero incidents but NOT monitored
    assert old["result"]["coverage"]["unknown_share"] == 1.0


def test_trend_hourly(dbp):
    s, r = rep(dbp)
    with s:
        t = r.get_usage_trend(P("today"), "hour")["result"]
        h = r.get_usage_trend(P("today"), "hour_of_day")["result"]
    by = {x["bucket"]: x["supported_s"] for x in t["series"]}
    assert by["2026-09-24 09:00"] == 15.0 and by["2026-09-24 10:00"] == 6.0 and by["2026-09-24 11:00"] == 8.0
    assert by["2026-09-24 00:00"] == 2.0 and by["2026-09-24 06:00"] == 2.0 and by["2026-09-24 07:00"] == 8.0
    assert len(t["series"]) == 12                     # 00:00 .. 11:00, nothing after as_of 11:40
    assert t["unallocated_incidents"] == 2            # missing + ambiguous
    assert round(t["allocated_s"] + t["unallocated_s"], 1) == t["supported_s"] == 41.0
    assert {x["bucket"]: x["supported_s"] for x in h["series"]}[9] == 15.0


def test_live_becomes_interrupted_when_stale(dbp):
    s = Snapshot(dbp, AS_OF + 600, SESSION)          # checkpoint now 10 min old
    with s:
        r = Reports(s, Access("root", "superadmin", ("office2",), True), CAMS, TZ)
        d = r.get_incident_details(9)["incident"]
    assert d["status"] == "interrupted" and d["supported_s"] == 3.0   # no accumulation after the checkpoint


def test_snapshot_is_read_only(dbp):
    s = Snapshot(dbp, AS_OF, SESSION)
    with s, pytest.raises(sqlite3.OperationalError):
        s.db.execute("DELETE FROM events")


# ---------------------------------------------------------------- identity
def test_assignment_history_and_rules(tmp_path):
    p = str(tmp_path / "i.db")
    build(p)
    idn = Identity(p)
    h = idn.history(2)
    assert [x["display_name"] for x in h] == ["Bob", "Carol"] and h[0]["superseded_by"] == h[1]["id"]
    with pytest.raises(IdentityError):
        idn.assign(4, 1, "root")                      # shadow rows are not incidents
    with pytest.raises(IdentityError):
        idn.create("alice", "root")                   # duplicate active name
    with pytest.raises(IdentityError):
        idn.create("x" * 200, "root")
    e = idn.create("<script>alert(1)</script>\u0007", "root")
    assert e["display_name"] == "<script>alert(1)</script>"   # stored as text; control chars removed
    idn.assign(1, None, "root", note="wrong person")
    assert idn.current(1) is None and len(idn.history(1)) == 2
    assert idn.assign(1, None, "root")["changed"] is False


# ---------------------------------------------------------------- evidence recording (episode manager -> DB)
def _run_episode(m, k, t0, n, gap=0.5):
    for i in range(n):
        m.observe(k, POS, t0 + i * gap, 1000.0 + i * gap)


def test_segments_match_active_use_and_are_idempotent(tmp_path):
    from app.store import Store
    p = str(tmp_path / "r.db")
    Store(p)
    m = EpisodeManager(EpisodeConfig(), session="zz")
    k = m.sighting(0, 1, (0, 0, 10, 10), 0.0)
    _run_episode(m, k, 0.0, 20)                       # alert after 3 s credit, keeps counting
    m.observe(k, NEG, 10.2, 1010.2)
    m.observe(k, POS, 10.4, 1010.4)                   # interval ending in NEG credited nothing
    for t in range(12, 30):
        m.tick(float(t))
    rec = Recorder(p, "zz", {})
    db = rec.open()
    batch_ev = m.drain_evidence()
    assert len(batch_ev) == 1 and batch_ev[0]["final"]
    total = sum(x[3] for x in batch_ev[0]["segs"])
    assert abs(total - batch_ev[0]["supported_s"]) < 1e-9
    batch = {"now": 2000.0, "evidence": [{**d, "camera": "office2"} for d in batch_ev], "coverage": []}
    rec.write(db, batch)
    rec.write(db, batch)                              # re-sent batch: nothing doubles
    got = db.execute("SELECT COUNT(*), SUM(credit_s) FROM evidence_segments").fetchone()
    assert got[0] == len(batch_ev[0]["segs"]) and abs(got[1] - total) < 1e-9
    assert m.drain_evidence() == []


def test_candidate_evidence_retained_from_episode_start(tmp_path):
    m = EpisodeManager(EpisodeConfig(usage_s=3.0), session="yy")
    k = m.sighting(0, 1, None, 0.0)
    _run_episode(m, k, 0.0, 5)                        # 2.0 s credited, still a candidate
    assert m.drain_evidence() == []                   # not qualified yet: nothing leaves memory
    _run_episode(m, k, 2.5, 4)                        # crosses the threshold
    d = m.drain_evidence()
    assert d and d[0]["segs"][0][5] == "buildup"      # build-up evidence was kept
    assert abs(sum(x[3] for x in d[0]["segs"]) - d[0]["supported_s"]) < 1e-9


def test_discarded_candidate_leaves_no_evidence():
    m = EpisodeManager(EpisodeConfig(), session="xx")
    k = m.sighting(0, 1, None, 0.0)
    _run_episode(m, k, 0.0, 3)
    m.observe(k, NEG, 1.1, 1001.1)
    m.observe(k, NEG, 1.2, 1001.2)                    # sustained negatives reset
    m.tick(5.0)
    assert m.drain_evidence() == []


def test_buffer_is_bounded_and_totals_exact():
    m = EpisodeManager(EpisodeConfig(usage_s=1000.0, pause_max_s=10), session="ww")
    k = m.sighting(0, 1, None, 0.0)
    _run_episode(m, k, 0.0, 600, gap=0.01)
    ep = m.episode_of(k)
    assert len(ep.segs) <= EpisodeManager.MAX_BUFFER
    assert abs(sum(x[3] for x in ep.segs) - ep.active_use_s) < 1e-6


def test_interrupted_recovery_on_start(tmp_path):
    p = str(tmp_path / "c.db")
    build(p)
    rec = Recorder(p, "s2", {})
    rec.open().close()
    db = sqlite3.connect(p)
    assert db.execute("SELECT use_status FROM events WHERE id=9").fetchone()[0] == "interrupted"
    assert db.execute("SELECT state FROM episode_progress WHERE episode='s1-5'").fetchone()[0] == "interrupted"
    assert db.execute("SELECT use_status FROM events WHERE id=1").fetchone()[0] == "final"


def test_coverage_intervals_extend_and_split(tmp_path):
    from app.store import Store
    p = str(tmp_path / "v.db")
    Store(p)
    rec = Recorder(p, "s", {})
    db = rec.open()
    for t, st in [(0, "up"), (10, "up"), (20, "down"), (30, "down"), (40, "up"), (200, "up")]:
        rec.write(db, {"now": 1000.0 + t, "evidence": [], "coverage": [("office2", "video", st)]})
    rows = db.execute("SELECT state, start_wall, end_wall FROM coverage ORDER BY id").fetchall()
    assert rows == [("up", 1000.0, 1010.0), ("down", 1010.0, 1030.0), ("up", 1030.0, 1040.0), ("up", 1200.0, 1200.0)]
