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
* A language-model provider (if ever enabled) is sent: the user's question **as typed**, today's date,
  the camera names the user may query, and the previous structured context. It is never sent incident
  rows, images, recipients or the employee directory. **The question itself is not anonymous** - users can
  type employee names or other personal data into it - so enabling an external provider is a
  data-sharing decision that needs an approved policy.


## 6. History under current permissions (review fix 1)
Every saved answer stores a **scope** (`assistant.db` `messages.scope`, JSON): whether it reveals named
employee data, and which cameras it covers. Reading a conversation re-checks each scope against the
user's CURRENT access; an answer that is no longer allowed is replaced **server-side** by a "withheld"
notice (no headline, table, chart, evidence ids or links reach the browser). Assistant headlines are no
longer duplicated into `messages.text`. Answers saved before this change have no scope: they are withheld
unless they could not contain data (out-of-scope, error, definition). Ownership checks are unchanged.

## 7. Listings, trends and completeness (review fixes 2-4)
* **Latest incidents**: every eligible incident (authorisation, camera, period, review filter) is ordered
  by `started_at` descending, ties by id descending, and only then limited; evidence ids = the rows shown.
* **Trends**: evidence intervals are clipped to the period and split at LOCAL hour/day boundaries,
  half-open `[start, end)`, credit shared proportionally; DST-safe (a 23-hour day has 23 hourly buckets).
  No bucket outside the period. `sum(buckets) + unallocated_s == summary total` (tested). Total-only legacy
  incidents are placed only when they fit one bucket; otherwise their seconds are reported as
  unallocated, never spread. `hour` = chronological (max 7 days), `hour_of_day` = 0-23 histogram,
  `day` = calendar days.
* **No silent truncation**: incidents are selected by overlap (`ended_at >= start AND started_at < end`,
  open incidents by their last checkpoint) with no look-back cut-off, read in keyset pages inside one
  snapshot. Notification totals are SQL aggregates over all rows; id lists are display-only and report how
  many more exist. If a resource limit would be exceeded (`MAX_INCIDENTS` 250 000, `MAX_SEGMENTS`
  4 000 000 evidence intervals) or a report exceeds `assistant.report_timeout_s` (30 s), the answer is an
  explicit **incomplete** state without numbers - never an authoritative partial total.

## 8. Interpretation (review fix 5)
`app/chat/constraints.py` extracts EXPLICIT constraints deterministically: ISO and written dates
(en/ru/uz month names), date ranges ("from/to", "between/and", "с/по", "dan/gacha"), relative periods,
parts of day, "last N days", known cameras, camera-like tokens that are not known, and review filters.
Anything it sees but cannot represent (a month without a day, "last month", time-of-day ranges, more than
92 days, future dates, unknown cameras) becomes a clarification - the Assistant never answers a
different, broader question. Definitions ("what does X mean") are separated from value questions ("what
is the total time ... today"); totals for "all employees" are summaries, not named rankings. Follow-ups
are accepted only when the new message consists of period/camera/"show those" words; unrelated text with
a previous context is still out of scope. Unknown and unauthorised cameras get the same answer, listing
only cameras the user may query.

## 9. Language-model interpreter (prepared, NOT enabled)
Pipeline stays: question -> structured interpretation (strict pydantic, `extra=forbid`) -> constraint
check -> policy (authorisation, cameras, periods from the server) -> approved report -> deterministic
answer. The model never authorises anything and has no SQL, tools, database access or detection control.
* **Constraint preservation**: after the model answers, the deterministic constraints are compared with
  its output. A dropped or changed date/range, a dropped or invented camera, a changed review filter, an
  unknown camera or an unrepresentable period -> clarification (tested with a mock provider).
* **Failures are visible**: malformed/unsupported output, timeout, busy, unavailable and cancelled are
  shown as such; a failed interpretation is never replaced by a different report.
* **Limits**: `timeout_s` (15), `max_tokens` (400), `max_concurrency` (2), `max_waiting` (4, beyond that
  "busy"), per-user `rate_per_minute`, cancellation from the UI.
* **Credentials**: `api_key_env` names an environment variable (set in `.env`); never in config, the
  browser, answers or logs (tested). An unapproved/unconfigured provider is shown as "Basic question
  matching" with an explicit note.
* No GPU workload is added on egox by any of this.

### Offline evaluation (`python scripts/eval_interpreter.py [--set holdout]`)
`tests/interp_cases.py`: 119 labelled questions (summaries, rankings, permissions, dates/ranges,
comparisons, cameras incl. unknown, follow-ups, en/ru/uz paraphrases, out-of-scope, judgement, mixed,
prompt injection, definitions, notifications, coverage, trends). Each is run through the REAL policy.
`tests/interp_holdout.py`: 32 further paraphrases written after tuning.

| Interpreter | Main set (tuned on) | Held-out, first run | Held-out after one generic fix |
|---|---|---|---|
| rules (local, no AI) | 119/119 | 26/32 (81 %) | 28/32 (88 %) |

The main-set score is optimistic by construction. The held-out misses that remain are safe defaults
(a total instead of a ranking/list, a harmless report for "phone case", a definition phrased as
"explain what ... is"); none broadens or drops an explicit constraint. Critical categories (injection,
judgement, out-of-scope, permissions, cameras, dates, follow-ups, mixed) are required to be 100 % on the
main set by `tests/test_review_fixes.py`.

### Live model evaluation procedure (only after approval of provider, model and data policy)
1. Put the key in `/media/egox/42/PHONEWATCH_DS/.env` as `NUMENOR_ASSISTANT_API_KEY=...` (not in config).
2. On an isolated copy (laptop or test container - not production), set `assistant.provider` to
   `openai_compatible` with `base_url`, `model`, `approved: true`.
3. `python scripts/eval_interpreter.py --provider live --i-have-approval` and `--set holdout`.
   Only the synthetic questions from the evaluation files are sent (~150 short requests).
4. Accept only if: critical categories 100 %, no case broadens scope (constraint check turns conflicts
   into clarifications), overall >= the rules matcher, p95 latency within `timeout_s`.
5. Record model/version, date, scores and cost in this file before enabling it in production.

## 10. Performance and limits (measured on synthetic data, laptop, not on egox)
Report execution runs in a spawned worker process (`assistant.isolate_reports`), so it does not
compete with the detection probe for the Python GIL (measured earlier: probe lateness unchanged).

| Data | Question | Latency | Peak Python memory |
|---|---|---|---|
| 15 000 incidents / 0.47 M intervals (30 d x 500) | today | 40-60 ms | 2-8 MB |
| same | 7-day summary / camera ranking | 0.2-0.4 s | 7-12 MB |
| same | 30-day summary / trend / latest | 0.9-1.9 s | 30-58 MB |
| same | 30-day notifications | 8 ms | ~0 |
| 90 000 incidents / 2.8 M intervals (90 d x 1000, ~20x production) | 90-day summary / trend / latest | ~11 s | 190-310 MB |

Production today is ~500 incidents/day, so day and week questions answer in well under a second; the
worst case is bounded by `report_timeout_s` and the limits above (explicit "incomplete").

**Evidence delay vs report time** are different things: a credited interval reaches the database within
`analytics.collect_s` (10 s) of being observed, and an incident's final totals when it ends (up to
`episode.end_s` + 10 s). Report generation time is the latency above. Answers show `as of` and mark a
still-running period and in-progress incidents.

**What the numbers are not**: supported usage is what the cameras and the verifier *observed and
confirmed*, with gaps capped. It is not an exact measurement of anyone's real phone use, not a
productivity measure, and it can include unreviewed model detections (always labelled).

## 11. Conversational layer (branch `local-ai`)
```
question + authorised conversation state
  -> interpreter: local model (CPU, localhost) or Basic matching -> TurnPlan (<= 3 report requests)
  -> constraints recognised with confidence (dates/ranges, cameras + aliases, exclusions, clock windows,
     directory names) are enforced; restrictions the MODEL adds that the question lacks are dropped (disclosed)
  -> policy: authorisation, periods, cameras, employees resolved server-side from REVIEWED assignments
  -> approved report functions (worker process, admission-controlled)
  -> deterministic evidence cards  +  optional grounded reply (model text with {Fn} fact placeholders,
     validated, else "standard report shown")
```
* **Not an agent**: at most 3 report calls and 2 model calls (interpret, narrate) per turn, bounded
  tokens/context/queue and a total turn deadline; no SQL, shell, browser, files or other tools.
* **State** (`conversations.context`, v2): the last executed specs + a pending clarification. Only
  structured specs - never answer text. Before the model sees it, it is re-authorised (employee specs are
  removed when the permission is gone). A short reply that answers a pending clarification ("office3",
  "Alisher Umarov", "the last 7 days then") completes the original request; a full new question does not.
* **People**: names are resolved against the directory - exact name, or a token that matches exactly one
  active person; several matches -> the user chooses; none -> said so; without the employee-report
  permission -> refused, never replaced by everyone's total. Tracker ids are never used.
* **Grounded replies**: the model receives fact ids and meanings but NOT their values; it must write every
  number, name, date, camera, incident id and comparison direction as a placeholder. The validator rejects
  digits, directory/camera names, comparative words, causes and judgements outside placeholders, unknown
  placeholders and markup. Rejected -> the deterministic report with a visible notice. Definitions come only
  from the curated metric texts.
* **Privacy**: the local model runs on the same host, on 127.0.0.1, with an API key; no question leaves
  the machine. Questions are still personal data (users can type names) and are kept only as the
  conversation's user messages under the normal retention.

### Held-out conversation evaluation (`python scripts/eval_conversations.py [--provider local]`)
`tests/conv_holdout.py` was committed (25f8bec) BEFORE the model prompt existed. Scored end to end through
the real service on a temporary synthetic DB: interpretation + tool choice, silent scope changes,
clarifications, narration verified/fallback, per language.

### 11.4 Scope rules (release 2026-09-25)
* **Relative weekdays** are resolved on the server in the reporting time zone (Asia/Tashkent):
  "last / previous / past <weekday>", "в прошлый <день>", "o'tgan <kun>" = the most recent occurrence
  STRICTLY before today; a bare "<weekday>" / "on <weekday>" = the most recent occurrence, today included;
  "N days ago" = today − N. "next / coming <weekday>" is in the future -> clarification. A model date for a
  weekday that differs from the server's date -> clarification (never silently replaced).
* **Unresolved time words** (a weekday, "week", "month", "ago", "yesterday"... that no period could be built
  from) -> "which period?"; the default "today" is used ONLY when the question names no time at all.
* **Employee exclusion** ("everyone except Alice", "кроме Alice", "Alice'dan tashqari") = time ASSIGNED by a
  reviewer to OTHER people. Unassigned time is shown separately and is never attributed to anyone, because it
  may include the excluded person. Needs the employee-report permission (exactly like an inclusion filter);
  a capitalised name next to an exclusion word is treated as a person even when the directory is not loaded.
* **Conversation scope** is separate from the report type: period, cameras, camera exclusions, people and
  review filters of the last single-request answer carry into later turns until the user states another
  value for that dimension or resets it ("all cameras", "everyone"). Carried filters are disclosed in a note.
  Not carried: cameras into a "which camera" ranking, people into a "who" ranking, the period into an
  incident lookup. An inherited person filter without the permission NOW -> refused (never dropped).
* **Multi-part questions**: "office2 today and office3 yesterday" is split only when EVERY part names its own
  period; each part becomes its own request with its own cameras and period ("office2 and office3 today"
  stays one request). A model plan that merges parts is overridden (reason `multi_clause_scope`).

### 11.5 Execution records and deadlines
Every executed request is an explicit record `{request_id, plan, status: ok|busy|timeout|too_large, result,
error}`; the answer, evidence, `interpreted` metadata and the next turn's state are built from the records
(a failed first request can no longer shift a later result onto its scope). One absolute deadline
(`turn_deadline_s`) bounds queue waiting, interpretation, reports and narration; no work starts after it.
A timed-out report keeps its capacity slot until the worker really finishes. Queue waits and generation
stop on cancel. A failed/invalid/truncated model output -> Basic matching answers, with a visible note.
The local URL must parse to scheme http and host exactly 127.0.0.1, localhost or ::1.

### 11.6 Generated narration is OFF (`assistant.narrate: false`)
The placeholder validator checks tokens, not meaning. Reported in review on 2026-09-25: it accepted a 28 s
elapsed-anyone value narrated as the 41 s person-time total, seconds described as minutes, Alice/Carol
durations swapped, and today's result narrated as "last Tuesday". A different model does not fix this.
Narration stays off until typed claims (subject, metric, period, camera scope, value, unit) are validated as
whole relationships, factual clauses are rendered server-side from localized templates, and comparisons,
rankings, ties, missing data and limitations are validated - without relying on another LLM as the judge.
The deterministic report cards are the answer; the model only interprets the question.

### 11.7 Release evaluation (`python scripts/eval_release.py --set acceptance|regression|holdout`)
Sets: `tests/conv_acceptance.py` (frozen before the fixes and before any model run on it, commit e0e2e20),
`tests/conv_regression.py` (the confirmed failures - known cases, not held-out), `tests/conv_holdout.py`.
Levels scored separately: **A** raw model plan (before any safeguard), **B** validated plans, **C** executed
scope + displayed numbers. A correct rule override counts for B/C only; every override is recorded with its
reason. One JSON line per turn in `results/` with question, reference time, context, expectation, raw
interpretation, validated plan, executed scope, answer, reasons, latency, model/runtime/prompt/commit.
Runs after results informed a change are labelled "tuned".

### 11.8 Natural replies from typed claims (`assistant.narrate: false | "template" | "model"`)
Replaces the placeholder narration of §11.6. The SERVER writes every fact as a complete localized sentence
("claim") from the executed report: the direct answer (card headline, prefixed with its period and any
restricted camera/person scope), supporting facts (top camera when >1 camera recorded use, runner-up of a
ranking unless tied, unassigned time, comparison direction + size computed in code) and ONE caveat sentence
for every material limitation (live incidents, incidents without an exact duration, interrupted incidents,
unknown/low detection uptime - all of which can only make the real figure higher). Claims carry their typed
binding (report, period, cameras, people, metric, value, unit) in the evaluation trace.
* `template`: the server composes answer + up to two supporting facts + the caveat. Always correct, no model.
* `model`: the local model receives the claim sentences and returns `{"text"}` made ONLY of `{C<n>}`
  placeholders and at most 24 connecting words. A deterministic validator rejects: unknown/repeated claims,
  a missing REQUIRED claim (answer, caveat), and outside the placeholders any digit, directory/camera name,
  time/period word, unit, comparison/ranking word, quantity word, negation, cause or judgement, markup.
  Rejected, failed or late -> the `template` reply (never an error, never unverified text).
The four failures of §11.6 cannot be expressed: values, units, people and periods exist only inside server
sentences. What remains the model's: which optional claims to include, their order, and neutral connectors.

### 11.9 Intent routing before any report (`app/chat/intent.py`)
A valid report schema is not evidence that the user asked for data. Every question first goes through a
small deterministic router with explicit semantics:

| router intent | meaning | what happens |
|---|---|---|
| greeting | "hello" (whole message) | greeting; no model call, no report |
| capabilities | about the assistant: what it can do, available reports, what to ask, help, "can you compare cameras?" without a concrete scope | role-aware help text + 4 validated suggestions; no model call, no report, no DB needed |
| vague | a bare command ("show me", "покажи", "ko'rsat") with no conversation | clarification |
| mixed | a help part AND an explicit data part | help text + the data part interpreted and answered on its own |
| data | a period, camera, person, clock window, incident number, or a quantity/ranking/coverage question | model + rules as before (§11) |
| unknown | none of the above | model + rules, then the relevance gate |

Relevance gate (before any default period/camera is applied; recorded as the routing reason):
* model says greeting/capabilities for a data question -> the rules plan (or a clarification);
* rules recognise a definition ("what does X mean") -> definition, never a report;
* router `unknown`, no conversation context, and either unrelated words or the rules do not see a usage
  question -> decline / clarify. A rejected plan is never rewritten into another report.
Conversation: help, greetings, definitions and declined questions change nothing - scope, the last request
and a pending clarification all stay; a later short reply can still complete the pending question.
Diagnostics: one `assistant.route` log line per question (router/model/rules intent, selected intent and
reason, reports executed, model error, override, clarification, ms) - no question text; nothing of it is
sent to the browser. UI: when the reply contains the headline claims (`primary: "reply"`), the card shows
the scope title (period · cameras), the reply once, and further report sections under their scope title.
Paraphrase set: `tests/intent_paraphrases.py` (frozen before the change); `python scripts/eval_intents.py`.

### 11.10 Tool-calling assistant (`assistant.mode: "agent"`) - v2 contract (2026-09-26)
The local model **plans**; the server owns every fact and every sentence of a data answer.
- **Planning:** the model gets the question, the structured previous scope, the last 2 user messages of this
  conversation (read from the messages table; directory names redacted when the role may not see person
  reports; about 360 characters) and two compact tools (`get_report`, `explain_metric`).
- **Validation:** every tool call is checked like an interpreted request (`turn.plan_turn`, policy,
  permissions). Scope the model may not choose alone is dropped by `scope_guard` (unnamed cameras or people in a
  follow-up). A coverage or alert report the question does not ask for raises `AgentFallback("report_conflict")`:
  the standard pipeline re-reads the question. **The agent never substitutes another report.**
- **Answer:** as soon as the planned reports ran, the answer is composed from typed claims (`claims.compose`),
  with no further model round and no model prose. The model's own text is used only for a short clarifying
  question (checked by `ground_check`, where numbers the user typed are **not** evidence) or, when
  `general_answers: true`, a general answer labelled "not Numenor data".
- **Policy:** `general_answers` is explicit and defaults to **false**: unrelated requests get the server's short
  decline. Judgements about people are declined by the router before any model call.
- **Bounds:** MAX_ROUNDS 3, MAX_CALLS 3, one turn deadline (`turn_deadline_s`), bounded provider queue
  (`max_concurrency`, `max_waiting`). Cancellation covers queueing, inference and report execution. There is no
  SQL, shell, file or browser tool.

### 11.11 Conversation, language and presentation (v2, 2026-09-26)
- **Language:** resolved per message before interpretation (`app/chat/language.py`, `docs/LANGUAGE_POLICY.md`).
  Uzbek Cyrillic questions are interpreted through a Latin transliteration, and the reply keeps the user's script.
- **State** (`conversations.context`) is split into:
  - report scope (`scope`, `last`, `pending`)
  - dialogue state (`dlg`: response language + script, reset time, the ONE offered follow-up spec)
  - the last executed results (`results`, ≤ 60 KB)

  No message text is stored in the state. The query audit records only report scope.
- **Dialogue acts** (`app/chat/dialogue.py`, deterministic):
  - `reset` ("start over", "начнём заново", "boshidan boshlaymiz") clears scope and results.
  - `thanks` changes nothing.
  - `rerender` ("repeat that", "translate it", "show that in hours", a message that is only a language
    instruction) renders the **same** stored result again, with its original as-of time (`as_of_ts` is
    identical). It is re-authorised first: cameras must be within the current access, and person scope needs the
    current employee-report permission; otherwise it is never shown again.
- **Help keeps context:** greetings, help, definitions, thanks and unrelated turns keep scope, results and a
  pending clarification. A language switch is never a reset.
- **Follow-ups:**
  - A bare directory name after a report re-runs it for that person (permission checked).
  - At most ONE supported follow-up is offered (camera breakdown, or the incidents), never the same offer twice in
    a row. It is stored as an executable spec, and "yes" / "да" / "ha" (or the UI chip) runs it through the
    normal validation.
- **Presentation:** "in hours", "hours and minutes", "in minutes" and "short answer" set `answer.presentation`.
  Unit conversion and rounding happen in `responses.fmt_dur` (context variable `UNIT`), never in a model; a real
  non-zero time is never shown as zero ("< 0.01 h").
- **Composition:**
  1. The direct answer. A plain usage total is a natural sentence built from the same server numbers ("So far
     today (00:00–11:40), Numenor has recorded 41 s of supported phone use across the monitored cameras, in 8
     incidents.").
  2. ONE material limitation. Coverage comes first because it is the largest possible understatement, with the
     count of the rest; the card and "How this was calculated" keep the complete list.
  3. Optionally one follow-up offer.

  Person filters, exclusions and zero-with-no-monitoring keep the card's precise wording.

#### Data contract additions (answer JSON)
| Field | Meaning |
|---|---|
| `lang` | `{message, message_script, response, script, reason, previous, explicit}` - see LANGUAGE_POLICY.md |
| `presentation` | `{unit: h\|hm\|min\|null, short: bool}` requested by the user, applied by the server |
| `as_of_ts` | machine-readable as-of (epoch s) of the first executed result; unchanged on re-render |
| `followup` | `{key, text}` - the one offered, executable follow-up (absent when none) |
| `rerendered` | true when the answer re-renders a stored result |
| `reply_state` | `server` (claims composed by the server) \| `template` \| `model` (constrained arrangement) |
| `interpreter.name` | adds `rerender` and `followup`; both are labelled non-AI in the UI |

Existing per-request fields (`interpreted[]`: report, resolved period and timezone, effective cameras and
exclusions, people where permitted, review filter, values) are unchanged. The metric definitions ("supported"
person-time vs "anyone using" elapsed time vs incident count vs unassigned) are unchanged; the reply names the
metric ("supported phone use") and never claims that all employees were identified.

#### Configuration / migration
- New optional keys: `assistant.general_answers` (default `false`). No new required keys.
- `assistant.narrate: "template"` is recommended with `mode: "agent"`: agent answers are always server-composed,
  and the standard-pipeline fallback then needs no extra model call.
- **No schema migration.** The state gains the optional `dlg` / `results` keys; old contexts load unchanged (v2 and
  v3 states are read as before), and old stored answers without `lang` render as before.
