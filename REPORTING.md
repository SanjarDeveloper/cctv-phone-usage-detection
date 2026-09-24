# Numenor reporting contract (v1.0) and Assistant scope

This is what the Numenor Assistant and the analytics reports mean by every number they show. The
contract version is printed in every answer ("Reporting contract v1.0").

## 1. What the data is

| Source | Meaning | Caveat found in the audit (2026-09-24) |
|---|---|---|
| `events` row | One incident: one person's phone-use episode that reached the alert threshold | Sub-threshold candidates are never stored |
| `events.duration` | **Elapsed span**: first to last positive check, *including pauses* | Not phone-use time; never used as the metric |
| `events.active_use_s` | Supported use of the whole episode | Written **only when the episode ends**; missing for all legacy rows and for episodes a restart cut off |
| `events.track_id / track_ids` | Temporary tracker numbers | **Not identities.** Reset on restart, reused, one person can get several |
| `events.verified` | Legacy column, default 1 | Migrated default: **proves nothing** for old rows; not used |
| `events.judge` | `vlm` = model-verified authoritative; `yolo` = detector-only (legacy or outage mode); `fpi_shadow` = comparison detector | Shadow rows sit in the same table and must be filtered |
| `events.episode` | Episode id (v10+) | NULL on legacy rows (older rules) |
| `outbox` | Telegram delivery per recipient | Independent of incident existence |
| **new** `evidence_segments` | Every credited interval, immutable, `uid = <episode>:<seq>` | Written asynchronously from now on; no history is fabricated |
| **new** `episode_progress` | Periodic checkpoint of open episodes (supported, span, freshness) | Stale checkpoints never accumulate |
| **new** `coverage` | Video / verifier up-down intervals per camera | Only from deployment on; earlier time is *unknown* |
| **new** `sessions` | One row per process start with the counting rule in force | |

Measured on a backup copy of production (1,639 incidents): 345 of yesterday's 347 incidents have no
recorded supported duration (legacy), and 23 incidents had been left open by earlier restarts.

## 2. Default metric

**Recorded supported phone-use time in qualifying incidents**, reported as *camera-observed person-time*.

* **Supported use** = the time between *consecutive* positive "phone in use" checks of the same person,
  each gap capped at `episode.pos_ttl_s` (1.2 s). An interval ending in an uncertain or negative check is
  never credited. This is exactly the episode manager's own counting; the analytics layer records the
  same credited intervals, it does not re-derive them.
* **Qualifying incident** (default): `judge = 'vlm'` (model-verified, authoritative) and not reviewed as a
  false alarm. Unreviewed model detections are included and labelled; human-confirmed ones can be
  requested separately (`confirmed`), as can `unreviewed` and `false_alarm`. The meanings are never mixed.
  Shadow rows are never counted. Detector-only rows only when explicitly requested.
* **Counting**: an incident is *counted* in the period containing its start; its supported time is
  *allocated* to when the evidence happened (split exactly at midnight and at period boundaries).
* **Person-time**: two people using a phone for one minute each = two person-minutes. Without
  cross-camera identity, one person seen by two cameras can be counted twice; this is disclosed.
  "Time anyone was using a phone" (the union of intervals) is reported next to it.
* **Notification delivery never changes incident counts** (suppressed / failed alerts are still incidents).

### Timing-uncertainty / allocation policy
The episode manager credits `min(gap, 1.2 s)` for a gap between two positive checks but does not know
*where* inside the gap the use happened. Policy: the credited seconds are placed at the **end** of the
gap (ending at the positive check that closed it). The real gap is stored too (`gap_s`), so the
uncertainty is auditable. This only matters for allocation across a boundary and is at most 1.2 s per
interval.

### Incomplete data is never zero
| Status | Meaning | How it is reported |
|---|---|---|
| `exact` | segments recorded and consistent with `active_use_s` | counted exactly |
| `live` | open, owned by the running process, checkpoint < 60 s old | counted up to now, labelled |
| `interrupted` | open, but its process stopped or the checkpoint is stale | counted up to the last checkpoint, labelled |
| `total_only` | only a total (`active_use_s`) exists (pre-analytics rows) | counted only if the whole incident lies inside the period; otherwise **ambiguous** and left out, labelled |
| `missing` | no supported duration at all (legacy) | counted as an incident *without time*, labelled |

### Time
* Timezone `reporting.timezone` (default `Asia/Tashkent`); boundaries computed in backend code.
* "Today" = local midnight → one fixed `as_of` per answer. "Yesterday" = the previous local day.
* Comparisons with a running period use the **same elapsed time** (today until 11:40 vs yesterday until 11:40) and say so.
* "Morning/afternoon/evening" = `reporting.day_parts` (disclosed in the answer). "During work" needs
  `reporting.work_schedule`; without it the Assistant explains and asks for a different period.

### Coverage
Monitored for phone use = camera video up **and** verifier up, interval by interval. Time without any
record (before deployment, or while the service was down) is **unknown**, not "off". A zero with low or
unknown coverage is never presented as "no phone use".

### Every report carries
period + timezone, `as_of`, filters, metric + units, completeness counters, coverage (usage reports),
limitations, supporting incident ids (≤ 50) or a filtered incident link, contract version.

## 3. Employee identity (optional)
* People are created in the Assistant's **People** dialog; an incident is linked to a person **only**
  by someone who reviewed it, from the incident panel. One assignment = one incident.
* No face recognition, no inference, never extended by tracker id, session, restart or generation.
* Corrections add a new row that supersedes the old one (author + time kept; history never deleted).
* Employee rankings always show **unassigned** time. With no assignments in the period the Assistant
  says so and offers the longest incidents instead.
* Cross-camera de-duplication: for one person, overlapping evidence intervals (segment-based) are
  counted once (interval union). Incidents with only a total cannot be de-duplicated; this is disclosed.
* Named employee reports: `assistant.employee_report_roles` (default superadmin only). Managing people /
  assignments: `assistant.people_manage_roles` (default admin, superadmin).

## 4. Assistant scope and architecture
```
authenticated UI (session + CSRF)
  -> interpreter (local rules matcher by default; optional approved language model)
  -> Interpretation JSON (pydantic, extra=forbid): report | clarify | metric_help | out_of_scope
  -> policy: cameras ⊆ user's cameras, permissions from the session, periods resolved by the server
  -> approved report function (app/analytics/queries.py) on one read-only snapshot,
     run in a separate worker process (assistant.isolate_reports)
  -> deterministic localized answer (app/chat/responses.py, en/ru/uz)
```
Not implemented on purpose: model-generated SQL, database/shell/file/web tools, agents, vector store,
any chat command that changes data or sends messages.

Out of scope answer: "I can help with Numenor phone-usage incidents, reports, and monitoring status.
I can't answer unrelated questions." Judgements about motivation, productivity, conduct or discipline
are declined. Mixed questions: the Numenor part is answered and the rest declined.

Report functions: `get_usage_summary`, `compare_usage`, `get_usage_ranking` (camera / employee /
episode), `get_usage_trend` (hour / day), `find_incidents` (longest / latest), `get_incident_details`,
`get_notification_summary`, `get_monitoring_coverage`, plus metric definitions.

## 5. Privacy, retention, audit
* Conversations: private to the owner (another user's conversation id behaves as non-existent), 50 per
  user, 200 messages each, deleted after `assistant.retention_days` (90). Users can delete them.
* `query_audit`: user, role, interpreter, intent, report, validated spec, outcome, latency, token counts.
  **No question text, no results.** Kept `audit_retention_days` (180).
* Evidence segments / coverage: `analytics.retention_days` (400). Existing incident rows are untouched.
* Machine keys (`nmk_`) cannot use the Assistant or the people API.
* A language-model provider (if ever enabled) receives only: the question, today's date, the camera
  names the user may query, and the previous structured context. Never incident rows, images,
  recipients or employee names.
