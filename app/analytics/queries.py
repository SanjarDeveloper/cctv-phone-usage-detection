"""Approved report functions. The ONLY place numbers for the Assistant are computed.

Every function takes an `Access` (built from the authenticated session, never from model output),
a resolved spec, and returns a plain dict with the data AND its metadata (period, as_of, filters,
cameras, completeness, limitations, supporting incident ids). All SQL is parameterised; dynamic
choices (group_by, metric, order) come from server-side allowlists.

Reads go through `Snapshot`: a separate read-only connection inside one transaction, so one answer
sees one consistent state and never takes the production Store lock.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field

from app.analytics import CONTRACT_VERSION
from app.analytics.periods import Period, clip, equivalent_elapsed, local_day, local_hour, union_seconds, within

REVIEWS = ("default", "confirmed", "unreviewed", "false_alarm")
GROUPS = ("camera", "employee", "episode")
METRICS = ("supported_duration", "incident_count")
BUCKETS = ("hour", "day")
MAX_LIMIT = 50
MAX_IDS = 50
LIVE_FRESH_S = 60.0
AUTHORITATIVE_JUDGES = ("vlm", "yolo")     # never fpi_shadow


@dataclass
class Access:
    """What the authenticated user may see. Built by the route from the session only."""
    username: str
    role: str
    cameras: tuple                     # camera names this user may query
    employee_reports: bool = False     # may see named employee rankings / assignments


@dataclass
class Incident:
    id: int
    camera: str
    started_at: float
    ended_at: float | None
    judge: str
    episode: str | None
    feedback: str | None
    active_use_s: float | None
    span_s: float | None
    use_status: str | None
    session: str | None
    track_ids: str
    segs: list = field(default_factory=list)          # [(start, end, credit)]
    progress: dict | None = None
    klass: str = ""                                   # model_verified | legacy_model | detector_only | shadow
    status: str = ""                                  # exact | live | interrupted | total_only | missing
    employee_id: int | None = None

    @property
    def seg_total(self) -> float:
        return sum(s[2] for s in self.segs)


class Snapshot:
    """One read-only, consistent view of the database for one answer."""

    def __init__(self, db_path: str, as_of: float | None = None, current_session: str | None = None):
        self.as_of = as_of or time.time()
        self.current_session = current_session
        self.db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA query_only=1")
        self.db.execute("BEGIN")                      # WAL: every read below sees the same snapshot

    def close(self):
        try:
            self.db.rollback()
        finally:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def q(self, sql: str, args=()) -> list:
        return self.db.execute(sql, args).fetchall()

    def has_table(self, name: str) -> bool:
        return bool(self.q("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


# ---------------------------------------------------------------- incident facts
def _classify(ev: Incident, now: float, current_session: str | None):
    ev.klass = ("shadow" if ev.judge == "fpi_shadow" else "detector_only" if ev.judge == "yolo"
                else "model_verified" if ev.episode else "legacy_model")
    if ev.ended_at is None:
        fresh = ev.progress and ev.progress["state"] == "live" and now - ev.progress["updated_at"] <= LIVE_FRESH_S
        if ev.use_status == "live" and ev.session == current_session and (fresh or not ev.progress):
            ev.status = "live"
        else:
            ev.status = "interrupted"                 # the process that owned it stopped; no more accumulation
    elif ev.segs and ev.active_use_s is not None and ev.seg_total >= ev.active_use_s - 0.05:
        ev.status = "exact"
    elif ev.active_use_s is not None:
        ev.status = "total_only"                      # legacy row, or some segments were not recorded
    else:
        ev.status = "missing"


def load_incidents(s: Snapshot, windows: list, cameras, *, judges=AUTHORITATIVE_JUDGES) -> list[Incident]:
    """Incidents that started in, or have evidence in, the windows (bounded look-back of one day)."""
    if not windows or not cameras:
        return []
    lo, hi = windows[0][0], windows[-1][1]
    cams = list(cameras)
    rows = s.q(f"""SELECT id, camera, started_at, ended_at, judge, episode, feedback, active_use_s, duration,
                   use_status, session, COALESCE(track_ids, CAST(track_id AS TEXT)) track_ids
                   FROM events WHERE started_at < ? AND started_at >= ? AND COALESCE(ended_at, ?) >= ?
                   AND camera IN ({','.join('?' * len(cams))}) AND judge IN ({','.join('?' * len(judges))})
                   ORDER BY id LIMIT 20000""",
               (hi, lo - 86400, s.as_of, lo, *cams, *judges))
    evs = [Incident(r["id"], r["camera"], r["started_at"], r["ended_at"], r["judge"], r["episode"], r["feedback"],
                    r["active_use_s"], r["duration"], r["use_status"], r["session"], r["track_ids"]) for r in rows]
    eps = [e.episode for e in evs if e.episode]
    if eps and s.has_table("evidence_segments"):
        by = {e.episode: e for e in evs if e.episode}
        for i in range(0, len(eps), 500):
            chunk = eps[i:i + 500]
            for r in s.q(f"SELECT episode, start_wall, end_wall, credit_s FROM evidence_segments "
                         f"WHERE episode IN ({','.join('?' * len(chunk))}) AND end_wall <= ?", (*chunk, s.as_of)):
                by[r["episode"]].segs.append((r["start_wall"], r["end_wall"], r["credit_s"]))
            for r in s.q(f"SELECT * FROM episode_progress WHERE episode IN ({','.join('?' * len(chunk))})", chunk):
                by[r["episode"]].progress = dict(r)
    if s.has_table("assignments"):
        ids = [e.id for e in evs]
        amap = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in s.q(f"SELECT event_id, employee_id FROM assignments WHERE superseded_by IS NULL "
                         f"AND event_id IN ({','.join('?' * len(chunk))})", chunk):
                amap[r["event_id"]] = r["employee_id"]
        for e in evs:
            e.employee_id = amap.get(e.id)
    for e in evs:
        _classify(e, s.as_of, s.current_session)
    return evs


def qualifies(ev: Incident, review: str, include_detector_only: bool) -> bool:
    if ev.klass == "shadow":
        return False
    if ev.klass == "detector_only" and not include_detector_only:
        return False
    if review == "default":
        return ev.feedback != "false_alarm"
    if review == "confirmed":
        return ev.feedback == "correct"
    if review == "unreviewed":
        return ev.feedback is None
    if review == "false_alarm":
        return ev.feedback == "false_alarm"
    return False


def supported_in(ev: Incident, windows: list) -> tuple[float | None, str]:
    """Supported seconds of this incident inside the windows -> (seconds or None, basis).
    basis: segments | total | ambiguous | missing | none (no evidence in the windows)."""
    if ev.segs and ev.status in ("exact", "live", "interrupted"):
        v = sum(c * clip(a, b, windows) / (b - a) if b > a else (c if within(b, windows) else 0.0)
                for a, b, c in ev.segs)
        return v, "segments" if v > 0 else "none"
    end = ev.ended_at if ev.ended_at is not None else ev.started_at
    inside = clip(ev.started_at, max(end, ev.started_at + 1e-6), windows)
    if inside <= 0 and not within(ev.started_at, windows):
        return 0.0, "none"
    if ev.status == "missing" or (ev.status == "interrupted" and not ev.segs):
        return None, "missing"
    if ev.active_use_s is None:
        return None, "missing"
    whole = within(ev.started_at, windows) and (ev.ended_at is None or clip(ev.started_at, ev.ended_at, windows)
                                                  >= (ev.ended_at - ev.started_at) - 1e-6)
    return (ev.active_use_s, "total") if whole else (None, "ambiguous")


# ---------------------------------------------------------------- metadata
def _cam_meta(cfg_cams: list[dict], access: Access, requested) -> dict:
    allowed = [c for c in cfg_cams if c["name"] in access.cameras]
    if requested:
        use = [c for c in allowed if c["name"] in requested]
        return {"included": [c["name"] for c in use], "view_only": [c["name"] for c in use if not c.get("vlm", True)],
                "requested": list(requested), "excluded_view_only": []}
    return {"included": [c["name"] for c in allowed if c.get("vlm", True)],
            "view_only": [], "requested": [],
            "excluded_view_only": [c["name"] for c in allowed if not c.get("vlm", True)]}


class Reports:
    """Approved report functions over one Snapshot."""

    def __init__(self, s: Snapshot, access: Access, cfg_cams: list[dict], tz: str):
        self.s, self.access, self.cfg_cams, self.tz = s, access, cfg_cams, tz
        self._memo: dict = {}                     # (incident id, windows) -> supported_in(); one answer = one snapshot

    def _sup(self, e: "Incident", windows: list):
        k = (e.id, tuple(windows))
        if k not in self._memo:
            self._memo[k] = supported_in(e, windows)
        return self._memo[k]

    # ------------------------------------------------------------ helpers
    def _base(self, period: Period, cameras, review, include_detector_only, report: str) -> dict:
        cams = _cam_meta(self.cfg_cams, self.access, cameras)
        return {"report": report, "contract": CONTRACT_VERSION, "as_of": self.s.as_of, "timezone": self.tz,
                "period": period.as_dict(),
                "filters": {"review": review, "include_detector_only": include_detector_only,
                            "cameras": cams["included"] or []},
                "cameras": cams, "limitations": [], "evidence": {}}

    def _query_cams(self, cameras) -> list[str]:
        """Authorised cameras; view-only cameras (no phone monitoring) only when asked for by name."""
        allowed = set(self.access.cameras)
        cams = [c for c in self.cfg_cams if c["name"] in allowed]
        if cameras:
            return [c["name"] for c in cams if c["name"] in cameras]
        return [c["name"] for c in cams if c.get("vlm", True)]

    def _collect(self, period: Period, cameras, review, include_detector_only):
        evs = load_incidents(self.s, period.windows, self._query_cams(cameras))
        return [e for e in evs if qualifies(e, review, include_detector_only)]

    def _evidence(self, out: dict, ids: list[int], period: Period, cameras, review):
        ids = sorted(set(ids), reverse=True)
        out["evidence"] = {"incident_ids": ids[:MAX_IDS], "more": max(0, len(ids) - MAX_IDS),
                           "link": {"date_from": period.days[0] if period.days else None,
                                    "date_to": period.days[-1] if period.days else None,
                                    "camera": cameras[0] if cameras and len(cameras) == 1 else None,
                                    "review": review if review in ("confirmed", "unreviewed", "false_alarm") else None}}

    def _limits(self, out: dict, evs: list[Incident], period: Period, review: str, stats: dict):
        L = out["limitations"]
        if review == "default" and any(e.feedback is None for e in evs):
            L.append("unreviewed_included")
        if stats.get("missing"):
            L.append("missing_durations")
        if stats.get("ambiguous"):
            L.append("boundary_ambiguous")
        if stats.get("interrupted"):
            L.append("interrupted")
        if stats.get("live"):
            L.append("live_in_progress")
        if any(e.klass == "legacy_model" for e in evs):
            L.append("legacy_rules")
        if period.partial:
            L.append("partial_period")
        if len(out["cameras"]["included"]) > 1:
            L.append("camera_observed_person_time")
        L.append("no_identity_by_default")

    def _sum(self, evs: list[Incident], windows: list) -> dict:
        """Totals over the windows. Incidents are COUNTED by start time; supported time is ALLOCATED
        by when its evidence happened. Completeness counters describe incidents started in the windows,
        except `ambiguous` (any incident whose time could not be placed in or out of the windows)."""
        st = {"supported_s": 0.0, "incidents": 0, "exact": 0, "total_only": 0, "ambiguous": 0, "missing": 0,
              "interrupted": 0, "live": 0, "ids": [], "intervals": []}
        for e in evs:
            v, basis = self._sup(e, windows)
            started = within(e.started_at, windows)
            if basis == "none" and not started:
                continue
            if started:
                st["incidents"] += 1
                st["ids"].append(e.id)
                if e.status in ("exact", "total_only", "missing", "interrupted", "live"):
                    st[e.status] += 1
            if v is not None:
                st["supported_s"] += v
                if basis == "segments":
                    st["intervals"] += [(a, b) for a, b, c in e.segs if c > 0]
            elif basis == "ambiguous":
                st["ambiguous"] += 1
        st["supported_s"] = round(st["supported_s"], 1)
        return st

    # ------------------------------------------------------------ report functions
    def get_usage_summary(self, period: Period, cameras=None, review="default", include_detector_only=False) -> dict:
        out = self._base(period, cameras, review, include_detector_only, "usage_summary")
        evs = self._collect(period, cameras, review, include_detector_only)
        st = self._sum(evs, period.windows)
        per = {}
        for cam in self._query_cams(cameras):
            cs = self._sum([e for e in evs if e.camera == cam], period.windows)
            per[cam] = {"supported_s": cs["supported_s"], "incidents": cs["incidents"]}
        anyone = round(union_seconds(st["intervals"], period.windows), 1)
        out["result"] = {
            "supported_s": st["supported_s"], "incidents": st["incidents"], "per_camera": per,
            "anyone_using_s": anyone,     # elapsed time with >= 1 person using (segment-based incidents only)
            "completeness": {k: st[k] for k in ("exact", "total_only", "ambiguous", "missing", "interrupted", "live")},
            "coverage": self.coverage_brief(period, cameras)}
        self._limits(out, evs, period, review, st)
        self._evidence(out, st["ids"], period, cameras, review)
        return out

    def compare_usage(self, a: Period, b: Period, cameras=None, review="default", include_detector_only=False,
                      same_elapsed=True) -> dict:
        if same_elapsed:
            b = equivalent_elapsed(a, b, self.s.as_of)
        ra = self.get_usage_summary(a, cameras, review, include_detector_only)
        rb = self.get_usage_summary(b, cameras, review, include_detector_only)
        out = self._base(a, cameras, review, include_detector_only, "compare_usage")
        out["compare_period"] = b.as_dict()
        out["same_elapsed"] = same_elapsed and b.label.endswith("@same_elapsed")
        ds = round(ra["result"]["supported_s"] - rb["result"]["supported_s"], 1)
        out["result"] = {"a": ra["result"], "b": rb["result"], "delta_supported_s": ds,
                         "delta_incidents": ra["result"]["incidents"] - rb["result"]["incidents"]}
        out["limitations"] = sorted(set(ra["limitations"]) | set(rb["limitations"]))
        ids = ra["evidence"]["incident_ids"] + rb["evidence"]["incident_ids"]
        out["evidence"] = {"incident_ids": sorted(set(ids), reverse=True)[:MAX_IDS], "more": 0,
                           "link": ra["evidence"]["link"]}
        return out

    def get_usage_ranking(self, period: Period, group_by="camera", metric="supported_duration", limit=10,
                          cameras=None, review="default", include_detector_only=False) -> dict:
        if group_by not in GROUPS or metric not in METRICS:
            raise ValueError("unsupported ranking")
        limit = max(1, min(int(limit), MAX_LIMIT))
        out = self._base(period, cameras, review, include_detector_only, "usage_ranking")
        out["ranking"] = {"group_by": group_by, "metric": metric, "limit": limit,
                          "tie_break": "earlier start, then lower incident id" if group_by == "episode" else "name"}
        evs = self._collect(period, cameras, review, include_detector_only)
        st = self._sum(evs, period.windows)
        rows = []
        if group_by == "camera":
            for cam in self._query_cams(cameras):
                cs = self._sum([e for e in evs if e.camera == cam], period.windows)
                rows.append({"key": cam, "label": cam, "supported_s": cs["supported_s"], "incidents": cs["incidents"],
                             "incomplete": cs["missing"] + cs["ambiguous"]})
            key = (lambda r: (-r["supported_s"], -r["incidents"], r["label"])) if metric == "supported_duration" \
                else (lambda r: (-r["incidents"], -r["supported_s"], r["label"]))
            rows.sort(key=key)
        elif group_by == "episode":
            for e in evs:
                if not within(e.started_at, period.windows):
                    continue
                v, basis = supported_in(e, [(e.started_at - 86400, self.s.as_of + 1)])   # whole incident
                rows.append({"key": e.id, "label": f"#{e.id}", "camera": e.camera, "started_at": e.started_at,
                             "supported_s": round(v, 1) if v is not None else None, "status": e.status,
                             "span_s": round(e.span_s, 1) if e.span_s is not None else None,
                             "review": e.feedback, "klass": e.klass})
            rows.sort(key=lambda r: (r["supported_s"] is None, -(r["supported_s"] or 0), r["started_at"], r["key"]))
        else:  # employee
            if not self.access.employee_reports:
                out["denied"] = "employee_reports"
                return out
            names = {r["id"]: r["display_name"] for r in self.s.q("SELECT id, display_name FROM employees")} \
                if self.s.has_table("employees") else {}
            by: dict = {}
            unassigned = {"supported_s": 0.0, "incidents": 0}
            for e in evs:
                v, basis = supported_in(e, period.windows)
                started = within(e.started_at, period.windows)
                tgt = unassigned if e.employee_id is None else by.setdefault(
                    e.employee_id, {"supported_s": 0.0, "incidents": 0, "intervals": [], "undeduped_s": 0.0,
                                    "incomplete": 0})
                if started:
                    tgt["incidents"] += 1
                if v is None:
                    if e.employee_id is not None and started:
                        tgt["incomplete"] += 1
                    continue
                if e.employee_id is None:
                    unassigned["supported_s"] += v
                elif basis == "segments":
                    tgt["intervals"] += [(a, b) for a, b, c in e.segs]
                    tgt["seg_credit"] = tgt.get("seg_credit", 0.0) + v
                else:
                    tgt["undeduped_s"] += v
            for emp, d in by.items():
                # cross-camera de-duplication: the same person's overlapping evidence counts once
                raw = d.pop("seg_credit", 0.0)
                iv = d.pop("intervals")
                union = union_seconds(iv, period.windows)
                d["supported_s"] = round(min(raw, union) + d["undeduped_s"], 1)
                d["deduplicated_s"] = round(max(0.0, raw - union), 1)
                rows.append({"key": emp, "label": names.get(emp, f"employee {emp}"), **d})
            rows.sort(key=lambda r: (-r["supported_s"], -r["incidents"], r["label"])) if metric == "supported_duration" \
                else rows.sort(key=lambda r: (-r["incidents"], -r["supported_s"], r["label"]))
            unassigned["supported_s"] = round(unassigned["supported_s"], 1)
            out["unassigned"] = unassigned
            total = st["supported_s"] or 0.0
            out["assigned_share"] = round(1 - unassigned["supported_s"] / total, 3) if total else 0.0
            if not by:
                out["insufficient_identity"] = True
        out["rows"] = rows[:limit]
        out["total_rows"] = len(rows)
        out["result"] = {"supported_s": st["supported_s"], "incidents": st["incidents"],
                         "completeness": {k: st[k] for k in ("exact", "total_only", "ambiguous", "missing",
                                                             "interrupted", "live")}}
        self._limits(out, evs, period, review, st)
        if group_by == "employee":
            out["limitations"] = [x for x in out["limitations"] if x != "no_identity_by_default"] + ["assignments_reviewed_only"]
        self._evidence(out, [r["key"] for r in rows[:limit]] if group_by == "episode" else st["ids"], period, cameras, review)
        return out

    def get_usage_trend(self, period: Period, bucket="hour", cameras=None, review="default",
                        include_detector_only=False) -> dict:
        if bucket not in BUCKETS:
            raise ValueError("unsupported bucket")
        out = self._base(period, cameras, review, include_detector_only, "usage_trend")
        evs = self._collect(period, cameras, review, include_detector_only)
        buckets: dict = {}

        def key(t):
            return local_hour(t, self.tz) if bucket == "hour" else local_day(t, self.tz)
        if bucket == "hour":
            for h in range(24):
                buckets[h] = {"supported_s": 0.0, "incidents": 0}
        else:
            for d in period.days:
                buckets[d] = {"supported_s": 0.0, "incidents": 0}
        unallocated = 0
        for e in evs:
            if within(e.started_at, period.windows):
                buckets.setdefault(key(e.started_at), {"supported_s": 0.0, "incidents": 0})["incidents"] += 1
            if e.segs and e.status in ("exact", "live", "interrupted"):
                for a, b, c in e.segs:
                    inside = clip(a, b, period.windows)
                    if inside > 0:
                        buckets.setdefault(key(b), {"supported_s": 0.0, "incidents": 0})["supported_s"] += \
                            c * inside / (b - a) if b > a else c
            else:
                v, basis = supported_in(e, period.windows)
                if basis == "total" and key(e.started_at) == key(e.ended_at or e.started_at):
                    buckets[key(e.started_at)]["supported_s"] += v
                elif basis in ("total", "ambiguous", "missing"):
                    unallocated += 1
        series = [{"bucket": k, "supported_s": round(v["supported_s"], 1), "incidents": v["incidents"]}
                  for k, v in buckets.items()]
        out["result"] = {"bucket": bucket, "series": series, "unallocated_incidents": unallocated}
        st = self._sum(evs, period.windows)
        self._limits(out, evs, period, review, st)
        if unallocated:
            out["limitations"].append("trend_unallocated")
        self._evidence(out, st["ids"], period, cameras, review)
        return out

    def find_incidents(self, period: Period, cameras=None, review="default", include_detector_only=False,
                       order="longest", limit=10) -> dict:
        if order not in ("longest", "latest"):
            raise ValueError("unsupported order")
        r = self.get_usage_ranking(period, "episode", "supported_duration", MAX_LIMIT if order == "latest" else limit,
                                   cameras, review, include_detector_only)
        if order == "latest":
            r["rows"] = sorted(r["rows"], key=lambda x: (-x["started_at"], -x["key"]))[:max(1, min(limit, MAX_LIMIT))]
        r["report"] = "find_incidents"
        r["order"] = order
        return r

    def get_incident_details(self, incident_id: int) -> dict:
        rows = self.s.q("SELECT camera FROM events WHERE id=?", (int(incident_id),))
        if not rows or rows[0]["camera"] not in self.access.cameras:
            return {"report": "incident_details", "contract": CONTRACT_VERSION, "as_of": self.s.as_of,
                    "not_found": True, "incident_id": int(incident_id)}
        r = self.s.q("""SELECT id, camera, started_at, ended_at, judge, episode, feedback, active_use_s, duration,
                     use_status, session, COALESCE(track_ids, CAST(track_id AS TEXT)) track_ids FROM events WHERE id=?""",
                     (int(incident_id),))[0]
        ev = Incident(r["id"], r["camera"], r["started_at"], r["ended_at"], r["judge"], r["episode"], r["feedback"],
                      r["active_use_s"], r["duration"], r["use_status"], r["session"], r["track_ids"])
        if ev.episode and self.s.has_table("evidence_segments"):
            ev.segs = [(x["start_wall"], x["end_wall"], x["credit_s"]) for x in
                       self.s.q("SELECT start_wall, end_wall, credit_s FROM evidence_segments WHERE episode=?",
                                (ev.episode,))]
            p = self.s.q("SELECT * FROM episode_progress WHERE episode=?", (ev.episode,))
            ev.progress = dict(p[0]) if p else None
        _classify(ev, self.s.as_of, self.s.current_session)
        v, basis = supported_in(ev, [(ev.started_at - 86400, self.s.as_of + 1)])
        d = self.s.q("SELECT state, COUNT(*) n FROM outbox WHERE event_id=? AND kind='alert' GROUP BY state",
                     (ev.id,))
        out = {"report": "incident_details", "contract": CONTRACT_VERSION, "as_of": self.s.as_of, "timezone": self.tz,
               "incident": {"id": ev.id, "camera": ev.camera, "started_at": ev.started_at, "ended_at": ev.ended_at,
                            "supported_s": round(v, 1) if v is not None else None, "basis": basis,
                            "span_s": round(ev.span_s, 1) if ev.span_s is not None else None,
                            "status": ev.status, "klass": ev.klass, "review": ev.feedback,
                            "tracks": len(ev.track_ids.split(",")),
                            "delivery": {x["state"]: x["n"] for x in d}},
               "limitations": ["track_not_identity"], "evidence": {"incident_ids": [ev.id], "more": 0, "link": None}}
        if self.access.employee_reports and self.s.has_table("assignments"):
            a = self.s.q("SELECT a.employee_id, e.display_name FROM assignments a LEFT JOIN employees e "
                         "ON e.id=a.employee_id WHERE a.event_id=? AND a.superseded_by IS NULL", (ev.id,))
            out["incident"]["employee"] = a[0]["display_name"] if a and a[0]["employee_id"] else None
        return out

    def get_notification_summary(self, period: Period, cameras=None) -> dict:
        out = self._base(period, cameras, "default", True, "notification_summary")
        cams = self._query_cams(cameras)
        if not cams or not period.windows:
            out["result"] = {"alerts": 0, "by_state": {}, "failed_ids": []}
            return out
        where = " OR ".join("(e.started_at >= ? AND e.started_at < ?)" for _ in period.windows)
        args = [x for w in period.windows for x in w]
        rows = self.s.q(f"""SELECT e.id, d.n, d.sent, d.pending, d.suppressed, d.failed FROM events e
            JOIN (SELECT event_id, COUNT(*) n, SUM(state='sent') sent, SUM(state IN ('pending','sending')) pending,
                  SUM(state='suppressed') suppressed, SUM(state IN ('failed','expired')) failed
                  FROM outbox WHERE kind='alert' GROUP BY event_id) d ON d.event_id=e.id
            WHERE ({where}) AND e.camera IN ({','.join('?' * len(cams))}) AND e.judge != 'fpi_shadow'
            ORDER BY e.id DESC LIMIT 20000""", (*args, *cams))
        by = {"delivered": 0, "partial": 0, "failed": 0, "pending": 0, "suppressed": 0}
        failed, suppressed = [], []
        for r in rows:
            st = ("suppressed" if r["suppressed"] else "pending" if r["pending"] else "delivered"
                  if r["sent"] == r["n"] else "partial" if r["sent"] else "failed")
            by[st] += 1
            if st in ("failed", "partial"):
                failed.append(r["id"])
            if st == "suppressed":
                suppressed.append(r["id"])
        out["result"] = {"alerts": len(rows), "by_state": by, "failed_ids": failed[:MAX_IDS],
                         "suppressed_ids": suppressed[:MAX_IDS]}
        out["limitations"] = ["delivery_independent_of_incidents"]
        out["evidence"] = {"incident_ids": (failed or suppressed)[:MAX_IDS], "more": 0,
                           "link": {"date_from": period.days[0], "date_to": period.days[-1], "delivery": "failed"}
                           if failed else None}
        return out

    # ------------------------------------------------------------ coverage
    def _coverage_rows(self, cams: list[str], lo: float, hi: float) -> list:
        if not self.s.has_table("coverage") or not cams:
            return []
        return self.s.q(f"SELECT camera, kind, state, start_wall, end_wall FROM coverage WHERE end_wall >= ? "
                        f"AND start_wall < ? AND camera IN ({','.join('?' * len(cams))})", (lo, hi, *cams))

    def get_monitoring_coverage(self, period: Period, cameras=None) -> dict:
        out = self._base(period, cameras, "default", False, "monitoring_coverage")
        cams = self._query_cams(cameras)
        vlm = {c["name"]: c.get("vlm", True) for c in self.cfg_cams}
        rows = self._coverage_rows(cams, period.start, period.end)
        total = period.seconds
        first = None
        if self.s.has_table("coverage"):
            f = self.s.q("SELECT MIN(start_wall) m FROM coverage")
            first = f[0]["m"] if f else None
        res = {}
        for cam in cams:
            up = [(r["start_wall"], r["end_wall"]) for r in rows if r["camera"] == cam and r["kind"] == "video" and r["state"] == "up"]
            down = [(r["start_wall"], r["end_wall"]) for r in rows if r["camera"] == cam and r["kind"] == "video" and r["state"] == "down"]
            vup = [(r["start_wall"], r["end_wall"]) for r in rows if r["camera"] == cam and r["kind"] == "verification" and r["state"] == "up"]
            video_up = union_seconds(up, period.windows)
            video_down = union_seconds(down, period.windows)
            # monitored for phone use = video up AND verification up, measured interval by interval
            both = [(max(a, c), min(b, d)) for a, b in up for c, d in vup if min(b, d) > max(a, c)]
            monitored = union_seconds(both, period.windows) if vlm.get(cam, True) else 0.0
            res[cam] = {"period_s": round(total, 1), "video_up_s": round(video_up, 1),
                        "video_down_s": round(video_down, 1),
                        "unknown_s": round(max(0.0, total - video_up - video_down), 1),
                        "monitored_s": round(monitored, 1), "phone_monitoring": bool(vlm.get(cam, True)),
                        "monitored_share": round(monitored / total, 3) if total and vlm.get(cam, True) else 0.0}
        restarts = self.s.q("SELECT COUNT(*) n FROM sessions WHERE started_at >= ? AND started_at < ?",
                            (period.start, period.end))[0]["n"] if self.s.has_table("sessions") else None
        out["result"] = {"per_camera": res, "restarts": restarts, "coverage_data_since": first}
        if first is None or first > period.start:
            out["limitations"].append("coverage_unknown_before")
        if period.partial:
            out["limitations"].append("partial_period")
        return out

    def coverage_brief(self, period: Period, cameras=None) -> dict:
        c = self.get_monitoring_coverage(period, cameras)["result"]
        mon = [v for v in c["per_camera"].values() if v["phone_monitoring"]]
        tot = sum(v["period_s"] for v in mon)
        return {"monitored_share": round(sum(v["monitored_s"] for v in mon) / tot, 3) if tot else 0.0,
                "unknown_share": round(sum(v["unknown_s"] for v in mon) / tot, 3) if tot else 1.0,
                "coverage_data_since": c["coverage_data_since"]}
