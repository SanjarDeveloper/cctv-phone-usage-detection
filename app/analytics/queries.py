"""Approved report functions. The ONLY place numbers for the Assistant are computed.

Every function takes an `Access` (built from the authenticated session, never from model output),
a resolved spec, and returns a plain dict with the data AND its metadata (period, as_of, filters,
cameras, completeness, limitations, supporting incident ids). All SQL is parameterised; dynamic
choices (group_by, metric, order) come from server-side allowlists.

Reads go through `Snapshot`: a separate read-only connection inside one transaction, so one answer
sees one consistent state and never takes the production Store lock.
"""
from __future__ import annotations

import bisect
from array import array
import math
import sqlite3
import time
from datetime import datetime, time as dtime, timedelta
from dataclasses import dataclass, field

from app.analytics import CONTRACT_VERSION
from app.analytics.periods import Period, clip, equivalent_elapsed, get_tz, union_seconds, within

REVIEWS = ("default", "confirmed", "unreviewed", "false_alarm")
GROUPS = ("camera", "employee", "episode")
METRICS = ("supported_duration", "incident_count")
BUCKETS = ("hour", "day", "hour_of_day")   # hour = chronological; hour_of_day = 0-23 histogram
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
    phone_cameras: tuple = ()          # the subset of `cameras` that monitors phone use (defaults for exclusions)


class SegList:
    """Evidence intervals of one incident in three typed arrays (24 bytes per interval instead of a
    ~270-byte tuple); iterates as (start, end, credit) tuples like the list it replaces."""
    __slots__ = ("a", "b", "c")

    def __init__(self, items=()):
        self.a, self.b, self.c = array("d"), array("d"), array("d")
        for x in items:
            self.append(x)

    def append(self, x):
        self.a.append(x[0])
        self.b.append(x[1])
        self.c.append(x[2])

    def __iter__(self):
        return zip(self.a, self.b, self.c)

    def __len__(self):
        return len(self.c)

    def __bool__(self):
        return len(self.c) > 0

    def total(self) -> float:
        return sum(self.c)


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
    segs: SegList = field(default_factory=SegList)    # (start, end, credit) intervals
    progress: dict | None = None
    klass: str = ""                                   # model_verified | legacy_model | detector_only | shadow
    status: str = ""                                  # exact | live | interrupted | total_only | missing
    employee_id: int | None = None

    @property
    def seg_total(self) -> float:
        return self.segs.total()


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


class TooLarge(Exception):
    """A resource limit would be exceeded. Callers must report an explicit incomplete state, never a
    partial total presented as authoritative."""

    def __init__(self, what: str, n: int, limit: int):
        super().__init__(f"{what}: {n} > {limit}")
        self.what, self.n, self.limit = what, n, limit

    def __reduce__(self):
        return (TooLarge, (self.what, self.n, self.limit))


MAX_INCIDENTS = 250_000          # per answer (see REPORTING.md, "Performance and limits")
MAX_SEGMENTS = 4_000_000         # evidence intervals per answer (measured: 2.8 M -> ~310 MB peak in the worker)
PAGE = 2_000


def _rows_to_incident(r) -> Incident:
    return Incident(r["id"], r["camera"], r["started_at"], r["ended_at"], r["judge"], r["episode"], r["feedback"],
                    r["active_use_s"], r["duration"], r["use_status"], r["session"], r["track_ids"])


def union_of(seglists: list, windows: list) -> float:
    """Length of the union of all intervals of several SegLists inside the windows (each moment once).
    Vectorised with numpy when available; memory ~16 bytes per interval."""
    try:
        import numpy as np
    except ImportError:                                   # pragma: no cover - numpy ships with the image
        return union_seconds([(a, b) for sl in seglists for a, b, _ in sl], windows)
    if not seglists:
        return 0.0
    A = np.concatenate([np.frombuffer(sl.a, dtype=np.float64) for sl in seglists])
    B = np.concatenate([np.frombuffer(sl.b, dtype=np.float64) for sl in seglists])
    total = 0.0
    for lo, hi in windows:
        a, b = np.maximum(A, lo), np.minimum(B, hi)
        keep = b > a
        if not keep.any():
            continue
        a, b = a[keep], b[keep]
        order = np.argsort(a, kind="stable")
        a, b = a[order], b[order]
        run_end = np.maximum.accumulate(b)
        starts_new = np.empty(len(a), dtype=bool)
        starts_new[0] = True
        starts_new[1:] = a[1:] > run_end[:-1]
        idx = np.flatnonzero(starts_new)
        ends = np.append(idx[1:], len(a)) - 1
        total += float(np.sum(run_end[ends] - a[idx]))
    return total


def load_incidents(s: Snapshot, windows: list, cameras, *, judges=AUTHORITATIVE_JUDGES,
                   max_incidents: int | None = None) -> list[Incident]:
    """EVERY incident whose evidence can overlap the windows - no look-back cut-off, no silent LIMIT.

    Overlap uses each incident's effective end: `ended_at`; for an open incident the live process
    (`as_of`), else its last checkpoint, else its start (an interrupted incident without checkpoints has
    no known evidence after its start). Rows are read in keyset pages inside the caller's snapshot.
    Raises TooLarge instead of returning a truncated set."""
    if not windows or not cameras:
        return []
    lo, hi = windows[0][0], windows[-1][1]
    cams, jud = list(cameras), list(judges)
    cols = """id, camera, started_at, ended_at, judge, episode, feedback, active_use_s, duration, use_status,
              session, COALESCE(track_ids, CAST(track_id AS TEXT)) track_ids"""
    filt = f"camera IN ({','.join('?' * len(cams))}) AND judge IN ({','.join('?' * len(jud))})"
    n = s.q(f"SELECT COUNT(*) FROM events WHERE ended_at >= ? AND started_at < ? AND {filt}", (lo, hi, *cams, *jud))[0][0]
    n += s.q(f"SELECT COUNT(*) FROM events WHERE ended_at IS NULL AND started_at < ? AND {filt}", (hi, *cams, *jud))[0][0]
    max_incidents = MAX_INCIDENTS if max_incidents is None else max_incidents
    if n > max_incidents:
        raise TooLarge("incidents", n, max_incidents)
    evs: list[Incident] = []
    for where, args in ((f"ended_at >= ? AND started_at < ? AND {filt}", (lo, hi, *cams, *jud)),
                        (f"ended_at IS NULL AND started_at < ? AND {filt}", (hi, *cams, *jud))):
        last = 0
        while True:
            page = s.q(f"SELECT {cols} FROM events WHERE {where} AND id > ? ORDER BY id LIMIT {PAGE}", (*args, last))
            if not page:
                break
            evs += [_rows_to_incident(r) for r in page]
            last = page[-1]["id"]
    evs.sort(key=lambda e: e.id)
    eps = [e.episode for e in evs if e.episode]
    by = {e.episode: e for e in evs if e.episode}
    if eps and s.has_table("evidence_segments"):
        nseg = 0
        for i in range(0, len(eps), 500):
            chunk = eps[i:i + 500]
            cur = s.db.execute(f"SELECT episode, start_wall, end_wall, credit_s FROM evidence_segments "
                               f"WHERE episode IN ({','.join('?' * len(chunk))}) AND end_wall <= ?", (*chunk, s.as_of))
            for ep, a, b, c in cur:                   # tuples, not Row objects: less per-row overhead
                by[ep].segs.append((a, b, c))
                nseg += 1
            if nseg > MAX_SEGMENTS:
                raise TooLarge("evidence intervals", nseg, MAX_SEGMENTS)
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
    out = []
    for e in evs:
        _classify(e, s.as_of, s.current_session)
        if e.ended_at is None:                    # open: keep only if its effective end reaches the windows
            if e.status == "live":
                eff = s.as_of
            elif e.progress and e.progress.get("last_pos_wall"):
                eff = e.progress["last_pos_wall"]
            else:
                eff = max([e.started_at] + [x[1] for x in e.segs])
            if eff < lo:
                continue
        out.append(e)
    return out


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
        lo_a, hi_b = min(ev.segs.a), max(ev.segs.b)          # C-speed on typed arrays
        for lo, hi in windows:
            if lo <= lo_a and hi_b <= hi:                     # wholly inside one window (the usual case)
                v = ev.segs.total()
                return v, "segments" if v > 0 else "none"
        if all(hi_b <= lo or lo_a >= hi for lo, hi in windows):
            return 0.0, "none"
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
        # optional filter resolved server-side from REVIEWED assignments: {employee_id: display_name}
        self.employees: dict | None = None
        # "everyone except X": {employee_id: display_name}. Only time ASSIGNED to other people is counted;
        # unassigned time is reported separately (it may include X) and never attributed to anyone.
        self.exclude_employees: dict | None = None
        self._memo: dict = {}                     # (incident id, windows) -> supported_in(); one answer = one snapshot

    def _sup(self, e: "Incident", windows: list):
        k = (e.id, tuple(windows))
        if k not in self._memo:
            self._memo[k] = supported_in(e, windows)
        return self._memo[k]

    # ------------------------------------------------------------ helpers
    def _base(self, period: Period, cameras, review, include_detector_only, report: str) -> dict:
        cams = _cam_meta(self.cfg_cams, self.access, cameras)
        out = {"report": report, "contract": CONTRACT_VERSION, "as_of": self.s.as_of, "timezone": self.tz,
               "period": period.as_dict(),
               "filters": {"review": review, "include_detector_only": include_detector_only,
                           "cameras": cams["included"] or []},
               "cameras": cams, "limitations": [], "evidence": {}}
        if self.employees is not None:
            out["filters"]["employees"] = sorted(self.employees.values())
        if self.exclude_employees:
            out["filters"]["exclude_employees"] = sorted(self.exclude_employees.values())
        return out

    def _query_cams(self, cameras) -> list[str]:
        """Authorised cameras; view-only cameras (no phone monitoring) only when asked for by name."""
        allowed = set(self.access.cameras)
        cams = [c for c in self.cfg_cams if c["name"] in allowed]
        if cameras:
            return [c["name"] for c in cams if c["name"] in cameras]
        return [c["name"] for c in cams if c.get("vlm", True)]

    def _collect(self, period: Period, cameras, review, include_detector_only):
        evs = load_incidents(self.s, period.windows, self._query_cams(cameras))
        evs = [e for e in evs if qualifies(e, review, include_detector_only)]
        if self.employees is not None:
            if not self.access.employee_reports:          # defence in depth: policy already refuses this
                return []
            evs = [e for e in evs if e.employee_id in self.employees]
        if self.exclude_employees:
            if not self.access.employee_reports:
                return []
            evs = [e for e in evs if e.employee_id is not None and e.employee_id not in self.exclude_employees]
        return evs

    def _unassigned(self, period: Period, cameras, review, include_detector_only) -> dict:
        """Time/incidents with NO reviewed assignment in scope (disclosed next to an exclusion total)."""
        evs = load_incidents(self.s, period.windows, self._query_cams(cameras))
        evs = [e for e in evs if qualifies(e, review, include_detector_only) and e.employee_id is None]
        st = self._sum(evs, period.windows)
        return {"supported_s": st["supported_s"], "incidents": st["incidents"]}

    def _evidence(self, out: dict, ids: list[int], period: Period, cameras, review):
        ids = sorted(set(ids), reverse=True)
        out["evidence"] = {"incident_ids": ids[:MAX_IDS], "more": max(0, len(ids) - MAX_IDS),
                           "link": {"date_from": period.days[0] if period.days else None,
                                    "date_to": period.days[-1] if period.days else None,
                                    "camera": cameras[0] if cameras and len(cameras) == 1 else None,
                                    "review": review if review in ("confirmed", "unreviewed", "false_alarm") else None}}

    def _limits(self, out: dict, evs: list[Incident], period: Period, review: str, stats: dict):
        L = out["limitations"]
        if self.employees is not None:
            L.append("employee_filter_assigned_only")
        if self.exclude_employees:
            L.append("employee_exclusion_assigned_only")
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
        if self.employees is None and not self.exclude_employees:
            L.append("no_identity_by_default")

    def _sum(self, evs: list[Incident], windows: list, union: bool = False) -> dict:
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
                if basis == "segments" and union:
                    st["intervals"].append(e.segs)
            elif basis == "ambiguous":
                st["ambiguous"] += 1
        st["supported_s"] = round(st["supported_s"], 1)
        return st

    # ------------------------------------------------------------ report functions
    def get_usage_summary(self, period: Period, cameras=None, review="default", include_detector_only=False) -> dict:
        out = self._base(period, cameras, review, include_detector_only, "usage_summary")
        evs = self._collect(period, cameras, review, include_detector_only)
        st = self._sum(evs, period.windows, union=True)
        per = {}
        for cam in self._query_cams(cameras):
            cs = self._sum([e for e in evs if e.camera == cam], period.windows)
            per[cam] = {"supported_s": cs["supported_s"], "incidents": cs["incidents"]}
        anyone = round(union_of(st["intervals"], period.windows), 1)
        dedup = 0.0
        if self.employees is not None or self.exclude_employees:
            # a person filter: that person's overlapping evidence on several cameras is ONE person's time
            by: dict = {}
            for e in evs:
                v, basis = self._sup(e, period.windows)
                if v is None or e.employee_id is None:
                    continue
                d = by.setdefault(e.employee_id, {"segs": [], "raw": 0.0, "other": 0.0})
                if basis == "segments":
                    d["segs"].append(e.segs)
                    d["raw"] += v
                else:
                    d["other"] += v
            total = 0.0
            for d in by.values():
                u = union_of(d["segs"], period.windows)
                total += min(d["raw"], u) + d["other"]
                dedup += max(0.0, d["raw"] - u)
            st["supported_s"] = round(total, 1)
        out["result"] = {
            "supported_s": st["supported_s"], "incidents": st["incidents"], "per_camera": per,
            "anyone_using_s": anyone,     # elapsed time with >= 1 person using (segment-based incidents only)
            "person_overlap_removed_s": round(dedup, 1),
            "completeness": {k: st[k] for k in ("exact", "total_only", "ambiguous", "missing", "interrupted", "live")},
            "coverage": self.coverage_brief(period, cameras)}
        if self.exclude_employees:
            out["result"]["unassigned"] = self._unassigned(period, cameras, review, include_detector_only)
            out["result"]["excluded"] = sorted(self.exclude_employees.values())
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
                          cameras=None, review="default", include_detector_only=False, order="longest") -> dict:
        if group_by not in GROUPS or metric not in METRICS:
            raise ValueError("unsupported ranking")
        limit = max(1, min(int(limit), MAX_LIMIT))
        out = self._base(period, cameras, review, include_detector_only, "usage_ranking")
        if order not in ("longest", "latest", "earliest"):
            raise ValueError("unsupported order")
        out["ranking"] = {"group_by": group_by, "metric": metric, "limit": limit, "order": order,
                          "tie_break": ("newer id first" if order == "latest" else "earlier start, then lower incident id")
                          if group_by == "episode" else "name"}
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
                v, basis = supported_in(e, [(0.0, self.s.as_of + 1)])   # whole incident
                rows.append({"key": e.id, "label": f"#{e.id}", "camera": e.camera, "started_at": e.started_at,
                             "supported_s": round(v, 1) if v is not None else None, "status": e.status,
                             "span_s": round(e.span_s, 1) if e.span_s is not None else None,
                             "review": e.feedback, "klass": e.klass})
            # every eligible incident is ordered first; the limit is applied only afterwards
            if order == "latest":
                rows.sort(key=lambda r: (-r["started_at"], -r["key"]))
            elif order == "earliest":
                rows.sort(key=lambda r: (r["started_at"], r["key"]))
            else:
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
                    tgt["intervals"].append(e.segs)
                    tgt["seg_credit"] = tgt.get("seg_credit", 0.0) + v
                else:
                    tgt["undeduped_s"] += v
            for emp, d in by.items():
                # cross-camera de-duplication: the same person's overlapping evidence counts once
                raw = d.pop("seg_credit", 0.0)
                iv = d.pop("intervals")
                union = union_of(iv, period.windows)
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

    def _edges(self, lo: float, hi: float, bucket: str) -> list[float]:
        """Local bucket boundaries inside [lo, hi): day = local midnights (DST-safe via zoneinfo); hour =
        instants whose LOCAL time is hh:00 (15-minute UTC grid covers every real-world offset)."""
        tz = get_tz(self.tz)
        edges = [lo]
        if bucket == "day":
            d = datetime.fromtimestamp(lo, tz).date()
            while True:
                d += timedelta(days=1)
                t = datetime.combine(d, dtime(0, 0), tz).timestamp()
                if t >= hi:
                    break
                if t > edges[-1]:
                    edges.append(t)
        else:
            t = math.floor(lo / 900) * 900 + 900
            while t < hi:
                lt = datetime.fromtimestamp(t, tz)
                if lt.minute == 0 and lt.second == 0 and t > edges[-1]:
                    edges.append(t)
                t += 900
        edges.append(hi)
        return edges

    @staticmethod
    def _allocate(seg_lists: list, spans: list, starts: list, vals: list):
        """Add each interval's credit to the buckets it overlaps, proportionally, half-open. Intervals
        inside one bucket are summed vectorised; only boundary-crossing ones are split one by one."""
        if not seg_lists or not spans:
            return
        try:
            import numpy as np
        except ImportError:                               # pragma: no cover
            np = None
        if np is None:
            items = [x for sl in seg_lists for x in sl]
        else:
            A = np.concatenate([np.frombuffer(sl.a, dtype=np.float64) for sl in seg_lists])
            B = np.concatenate([np.frombuffer(sl.b, dtype=np.float64) for sl in seg_lists])
            C = np.concatenate([np.frombuffer(sl.c, dtype=np.float64) for sl in seg_lists])
            S = np.asarray(starts)
            E = np.asarray([x[1] for x in spans])
            ia = np.searchsorted(S, A, side="right") - 1
            ib = np.searchsorted(S, np.where(B > A, np.nextafter(B, -np.inf), B), side="right") - 1
            ok_a = (ia >= 0) & (A < E[np.clip(ia, 0, len(E) - 1)])
            simple = (ia == ib) & ok_a & (B <= E[np.clip(ia, 0, len(E) - 1)])
            acc = np.zeros(len(spans))
            np.add.at(acc, ia[simple], C[simple])
            for i, v in enumerate(acc):
                vals[i] += float(v)
            rest = ~simple
            items = list(zip(A[rest].tolist(), B[rest].tolist(), C[rest].tolist()))
        for a, b, c in items:                             # crossing a boundary / partly outside the period
            if b <= a:
                i = bisect.bisect_right(starts, a) - 1
                if i >= 0 and a < spans[i][1]:
                    vals[i] += c
                continue
            i = max(0, bisect.bisect_right(starts, a) - 1)
            while i < len(spans) and spans[i][0] < b:
                ov = min(b, spans[i][1]) - max(a, spans[i][0])
                if ov > 0:
                    vals[i] += c * ov / (b - a)
                i += 1

    def get_usage_trend(self, period: Period, bucket="hour", cameras=None, review="default",
                        include_detector_only=False) -> dict:
        """Supported time per local bucket. Evidence intervals are clipped to the period and SPLIT at bucket
        boundaries (half-open [start, end)), so time is conserved: sum(buckets) + unallocated_s equals the
        summary total. Total-only (legacy) incidents are placed only when they lie inside one bucket;
        otherwise their seconds are reported as unallocated - never spread by guesswork."""
        if bucket not in BUCKETS:
            raise ValueError("unsupported bucket")
        out = self._base(period, cameras, review, include_detector_only, "usage_trend")
        evs = self._collect(period, cameras, review, include_detector_only)
        tz = get_tz(self.tz)
        base = "day" if bucket == "day" else "hour"
        spans = []                                    # chronological buckets [(start, end)] inside the period
        for a, b in period.windows:
            e = self._edges(a, b, base)
            spans += list(zip(e[:-1], e[1:]))
        starts = [x[0] for x in spans]
        vals = [0.0] * len(spans)
        incs = [0] * len(spans)

        def idx(t):                                   # bucket containing t (half-open), or None
            i = bisect.bisect_right(starts, t) - 1
            return i if i >= 0 and t < spans[i][1] else None
        unalloc_s, unalloc_n = 0.0, 0
        seg_lists: list = []
        for e in evs:
            if within(e.started_at, period.windows):
                i = idx(e.started_at)
                if i is not None:
                    incs[i] += 1
            if e.segs and e.status in ("exact", "live", "interrupted"):
                seg_lists.append(e.segs)
                continue
            v, basis = supported_in(e, period.windows)
            if basis == "total":
                i = idx(e.started_at)
                end = e.ended_at if e.ended_at is not None else e.started_at
                if i is not None and end <= spans[i][1]:
                    vals[i] += v
                else:
                    unalloc_s += v
                    unalloc_n += 1
            elif basis in ("ambiguous", "missing"):
                unalloc_n += 1

        self._allocate(seg_lists, spans, starts, vals)

        def label(t0):
            lt = datetime.fromtimestamp(t0, tz)
            if base == "day":
                return lt.date().isoformat()
            return lt.strftime("%Y-%m-%d %H:00") + ("" if lt.utcoffset() == datetime.fromtimestamp(t0 + 3600, tz).utcoffset()
                                                    and lt.utcoffset() == datetime.fromtimestamp(t0 - 3600, tz).utcoffset()
                                                    else lt.strftime(" (UTC%z)"))
        if bucket == "hour_of_day":
            hist: dict = {}
            for (t0, _), v, n in zip(spans, vals, incs):
                h = datetime.fromtimestamp(t0, tz).hour
                d = hist.setdefault(h, {"supported_s": 0.0, "incidents": 0})
                d["supported_s"] += v
                d["incidents"] += n
            series = [{"bucket": h, "supported_s": round(d["supported_s"], 1), "incidents": d["incidents"]}
                      for h, d in sorted(hist.items())]
        else:
            series = [{"bucket": label(t0), "start": t0, "end": t1, "supported_s": round(v, 1), "incidents": n}
                      for (t0, t1), v, n in zip(spans, vals, incs)]
        st = self._sum(evs, period.windows)
        out["result"] = {"bucket": bucket, "series": series, "allocated_s": round(sum(vals), 1),
                         "unallocated_s": round(unalloc_s, 1), "unallocated_incidents": unalloc_n,
                         "supported_s": st["supported_s"]}
        self._limits(out, evs, period, review, st)
        if unalloc_n:
            out["limitations"].append("trend_unallocated")
        self._evidence(out, st["ids"], period, cameras, review)
        return out

    def find_incidents(self, period: Period, cameras=None, review="default", include_detector_only=False,
                       order="longest", limit=10) -> dict:
        r = self.get_usage_ranking(period, "episode", "supported_duration", limit, cameras, review,
                                   include_detector_only, order=order)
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
            ev.segs = SegList((x["start_wall"], x["end_wall"], x["credit_s"]) for x in
                              self.s.q("SELECT start_wall, end_wall, credit_s FROM evidence_segments WHERE episode=?",
                                       (ev.episode,)))
            p = self.s.q("SELECT * FROM episode_progress WHERE episode=?", (ev.episode,))
            ev.progress = dict(p[0]) if p else None
        _classify(ev, self.s.as_of, self.s.current_session)
        v, basis = supported_in(ev, [(0.0, self.s.as_of + 1)])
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
        """Delivery outcome per alerted incident, aggregated in SQL over every row (no display limit
        applied to the counts). Id lists are display-only and say how many more exist."""
        out = self._base(period, cameras, "default", True, "notification_summary")
        cams = self._query_cams(cameras)
        empty = {"delivered": 0, "partial": 0, "failed": 0, "pending": 0, "suppressed": 0}
        if not cams or not period.windows:
            out["result"] = {"alerts": 0, "by_state": empty, "failed_ids": [], "suppressed_ids": [],
                             "failed_more": 0, "suppressed_more": 0}
            return out
        where = " OR ".join("(e.started_at >= ? AND e.started_at < ?)" for _ in period.windows)
        args = [x for w in period.windows for x in w] + cams
        cte = f"""WITH d AS (SELECT event_id, COUNT(*) n, SUM(state='sent') sent, SUM(state IN ('pending','sending')) pending,
                         SUM(state='suppressed') suppressed FROM outbox WHERE kind='alert' GROUP BY event_id),
                  x AS (SELECT e.id, CASE WHEN d.suppressed > 0 THEN 'suppressed' WHEN d.pending > 0 THEN 'pending'
                         WHEN d.sent = d.n THEN 'delivered' WHEN d.sent > 0 THEN 'partial' ELSE 'failed' END st
                         FROM events e JOIN d ON d.event_id = e.id
                         WHERE ({where}) AND e.camera IN ({','.join('?' * len(cams))}) AND e.judge != 'fpi_shadow')"""
        by = dict(empty)
        for r in self.s.q(cte + " SELECT st, COUNT(*) n FROM x GROUP BY st", args):
            by[r["st"]] = r["n"]
        failed = [r["id"] for r in self.s.q(cte + f" SELECT id FROM x WHERE st IN ('failed','partial') ORDER BY id DESC LIMIT {MAX_IDS}", args)]
        suppressed = [r["id"] for r in self.s.q(cte + f" SELECT id FROM x WHERE st='suppressed' ORDER BY id DESC LIMIT {MAX_IDS}", args)]
        nf, ns = by["failed"] + by["partial"], by["suppressed"]
        out["result"] = {"alerts": sum(by.values()), "by_state": by, "failed_ids": failed, "suppressed_ids": suppressed,
                         "failed_more": max(0, nf - len(failed)), "suppressed_more": max(0, ns - len(suppressed))}
        out["limitations"] = ["delivery_independent_of_incidents"]
        shown = failed or suppressed
        out["evidence"] = {"incident_ids": shown, "more": max(0, (nf or ns) - len(shown)),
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

    def get_sleep_summary(self, period: Period, cameras=None) -> dict:
        cams = self._query_cams(cameras)
        out = self._base(period, cameras, "default", False, "sleep_summary")
        if not self.s.has_table("posture_events") or not cams:
            out["result"] = {"incidents": 0, "supported_s": 0.0, "by_camera": {}, "by_category": {}}
            out["rows"] = []
            return out
        windows = period.windows
        if not windows:
            out["result"] = {"incidents": 0, "supported_s": 0.0, "by_camera": {}, "by_category": {}}
            out["rows"] = []
            return out
        lo, hi = windows[0][0], windows[-1][1]
        q = ",".join("?" * len(cams))
        rows = self.s.q(f"""
            SELECT id, camera, onset_at, ended_at, supported_s, category
            FROM posture_events
            WHERE ended_at >= ? AND onset_at < ? AND camera IN ({q})
            ORDER BY onset_at DESC
        """, (lo, hi, *cams))
        total_s = sum(r["supported_s"] or 0.0 for r in rows)
        by_cam = {}
        by_cat = {}
        for r in rows:
            c = r["camera"]
            by_cam[c] = by_cam.get(c, 0) + 1
            cat = r["category"] or "posture"
            by_cat[cat] = by_cat.get(cat, 0) + 1
        out["result"] = {
            "incidents": len(rows),
            "supported_s": round(total_s, 1),
            "by_camera": by_cam,
            "by_category": by_cat,
        }
        out["rows"] = [{"id": r["id"], "camera": r["camera"], "supported_s": r["supported_s"], "category": r["category"]} for r in rows[:10]]
        return out

    def get_zone_summary(self, period: Period, cameras=None) -> dict:
        cams = self._query_cams(cameras)
        out = self._base(period, cameras, "default", False, "zone_summary")
        if not self.s.has_table("zone_events") or not cams:
            out["result"] = {"visits": 0, "dwell_s": 0.0, "by_zone": {}, "by_camera": {}}
            out["rows"] = []
            return out
        windows = period.windows
        if not windows:
            out["result"] = {"visits": 0, "dwell_s": 0.0, "by_zone": {}, "by_camera": {}}
            out["rows"] = []
            return out
        lo, hi = windows[0][0], windows[-1][1]
        q = ",".join("?" * len(cams))
        rows = self.s.q(f"""
            SELECT id, zone, camera, at, dwell_s
            FROM zone_events
            WHERE at >= ? AND at <= ? AND camera IN ({q}) AND duplicate = 0
            ORDER BY at DESC
        """, (lo, hi, *cams))
        total_dwell = sum(r["dwell_s"] or 0.0 for r in rows)
        by_zone = {}
        by_cam = {}
        for r in rows:
            zn = r["zone"] or "unnamed"
            c = r["camera"]
            by_zone[zn] = round(by_zone.get(zn, 0.0) + (r["dwell_s"] or 0.0), 1)
            by_cam[c] = round(by_cam.get(c, 0.0) + (r["dwell_s"] or 0.0), 1)
        out["result"] = {
            "visits": len(rows),
            "dwell_s": round(total_dwell, 1),
            "by_zone": by_zone,
            "by_camera": by_cam,
        }
        out["rows"] = [{"zone": r["zone"], "camera": r["camera"], "dwell_s": r["dwell_s"]} for r in rows[:10]]
        return out

    def get_shift_summary(self, period: Period) -> dict:
        out = self._base(period, None, "default", False, "shift_summary")
        phone_rep = self.get_usage_summary(period)
        sleep_rep = self.get_sleep_summary(period)
        zone_rep = self.get_zone_summary(period)
        
        out["result"] = {
            "shift_name": "Kunduzgi smena (08:00 - 17:00)",
            "phone_incidents": phone_rep["result"]["incidents"],
            "phone_duration_s": round(phone_rep["result"]["supported_s"], 1),
            "sleep_incidents": sleep_rep["result"]["incidents"],
            "sleep_duration_s": sleep_rep["result"]["supported_s"],
            "zone_visits": zone_rep["result"]["visits"],
            "zone_dwell_s": zone_rep["result"]["dwell_s"],
        }
        return out
