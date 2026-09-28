# Staged identity trial - protocol (NOT started; needs approval of scope and retention)

Purpose: measure the anonymous same-day identity layer on real office footage with **consenting volunteers**,
using manual anonymous labels (V1, V2, ...), before any automatic matching is considered.

## Scope to approve

- 2-3 volunteers who consented in writing; other staff informed; sessions announced in advance.
- 4-6 sessions of about 10 minutes, on at least 2 different days (tuning vs evaluation are different sessions).
- Data kept: identity decisions + tracklet times + same-day embeddings (no images) exported by
  `scripts/identity_trial.py export`; for manual labelling, a short screen recording of the two camera views during
  the sessions only. Proposed retention: recordings deleted after labelling (max 14 days), exported trial data
  kept 90 days. Only the reviewer and the administrator can access them.
- Nothing from the trial changes phone incidents, alerts, analytics or employee assignments.

## Scripted situations (each session, in varying order)

1. V1 walks through the shared area seen by BOTH cameras, stops 20 s, leaves.
2. V1 leaves the office and returns 3-10 minutes later (same-day re-entry), sits at a desk.
3. V2 in similar clothing to V1 crosses V1's path; both stay separate.
4. V1 sits behind a monitor / desk (occlusion), stands up, walks on.
5. V1 front view, back view, sitting and standing at the same desk.
6. A person not enrolled (unknown) passes (a colleague who consented, or skipped).
7. One session includes a planned camera reconnect (the administrator restarts one source) while V1 is visible.

## Labelling

A reviewer watches the recording next to the exported tracklet list and assigns each tracklet a label V1/V2/.../
"unknown" (`labels.json`), marks conditions (occluded, seated, back view), and assigns each session to
"tune" or "eval". No names are recorded.

## Scoring

`python3 scripts/identity_trial.py evaluate --trial trial --labels labels.json` reports, for tune and eval
separately and for cross-camera and same-camera pairs separately: automatic-match precision and false merges,
coverage, possible-only and abstained true pairs, identities per person, identities with more than one person,
link delay p50/p95, encoder AUC with a person-level bootstrap interval, and the FAR-1% threshold chosen on tune
and applied to eval. Near-duplicate leakage is avoided by splitting by session.

## Acceptance (proposal - decided by you after evaluation)

- zero false merges in held-out sessions, with the interval reported (e.g. "0 of N links");
- useful coverage (e.g. >= 50 % of true cross-camera pairs within 30 s) - a system that abstains on everything
  does not pass;
- repeated over >= 2 held-out sessions. One successful demonstration is never enough.
