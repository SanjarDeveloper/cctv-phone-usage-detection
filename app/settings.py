"""Editable settings for the web configurator.

config.yaml stays the baseline; anything changed in the UI is stored as an override in
data/settings.json and merged on top at start-up. `live` settings are applied to the running
pipeline immediately, the others need a restart (the UI offers one).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DEFAULT_PROMPT = "Is the person holding a mobile phone in their hand AND looking at its screen? Answer yes or no."

# group, key path, label, type, extra, live, help
SCHEMA = [
    # ---- services (also switchable by admins through the assistant, with a confirm button)
    ("Services", "phone.enabled", "Phone detection", "bool", {}, True,
     "off = no phone checks, no phone incidents or alerts; tracking, posture, identity and danger zones keep running"),
    # ---- verifier
    ("Verifier (VLM)", "judge.mode", "Who decides", "select", {"options": ["vlm", "yolo"]}, True,
     "vlm = verifier answers drive alerts, detector rule is a shadow; yolo = detector rule alone"),
    ("Verifier (VLM)", "judge.outage_policy", "When the verifier is down", "select",
     {"options": ["hold", "unverified"]}, True,
     "hold = no alerts, health shows it; unverified = detector-only alerts, clearly labelled UNVERIFIED"),
    ("Verifier (VLM)", "judge.prompt", "Question sent to the VLM", "text", {}, True,
     "must make the model answer with ONE label; anything else counts as uncertain"),
    ("Verifier (VLM)", "judge.answer_format", "Expected answer format", "select",
     {"options": ["categories", "yesno"]}, True,
     "categories = screen_use / phone_call / not_using / uncertain; yesno = yes / no. Parsing is strict"),
    ("Verifier (VLM)", "judge.max_tokens", "Max answer tokens", "int", {"min": 1, "max": 32}, True, ""),
    ("Verifier (VLM)", "judge.crop_margin", "Crop margin around person", "float", {"min": 0, "max": 1, "step": 0.05}, True,
     "0.3 = person box +30% on every side (hands and phone context, fewer neighbours)"),
    ("Verifier (VLM)", "judge.crop_max", "Crop long side (px)", "select", {"options": [224, 378, 512, 756, 1024]}, True,
     "<=378 = one moondream tile (~160 ms); 756 = several tiles (~300 ms)"),
    ("Verifier (VLM)", "judge.mark_target", "Draw a box around the target person", "bool", {}, True,
     "only with a prompt that refers to the box"),
    ("Verifier (VLM)", "judge.confirm_s", "Re-check a candidate every (s)", "float", {"min": 0, "max": 5, "step": 0.1}, True,
     "people with an open episode; keep < episode.pos_ttl_s"),
    ("Verifier (VLM)", "judge.far_s", "Re-check people with a desk phone every (s)", "float",
     {"min": 0.2, "max": 30, "step": 0.1}, True, ""),
    ("Verifier (VLM)", "judge.discovery_s", "Check people without a detected phone every (s)", "float",
     {"min": 1, "max": 120, "step": 1}, True, "so detector misses never exclude anyone for good"),
    ("Verifier (VLM)", "judge.max_crop_age_s", "Discard crops older than (s) before sending", "float",
     {"min": 0.2, "max": 5, "step": 0.1}, True, ""),
    ("Verifier (VLM)", "judge.max_result_age_s", "Ignore answers older than (s)", "float",
     {"min": 0.5, "max": 10, "step": 0.5}, True, "age = answer arrival minus crop capture"),
    ("Verifier (VLM)", "judge.max_inflight", "Requests at a time", "int", {"min": 1, "max": 3}, True,
     "measure first: more requests only help if vlm-service batches them"),
    # ---- episode rule
    ("Episode rule", "episode.usage_s", "Alert after verified use of (s)", "float", {"min": 0.5, "max": 3600, "step": 0.5}, True, ""),
    ("Episode rule", "episode.pos_ttl_s", "A positive answer counts for at most (s)", "float",
     {"min": 0.3, "max": 5, "step": 0.1}, True, "credit runs from a positive to the next answer, capped here"),
    ("Episode rule", "episode.pause_max_s", "Reset a candidate after no positive for (s)", "float",
     {"min": 0.5, "max": 100, "step": 0.5}, True, "unknown answers pause the clock up to this long"),
    ("Episode rule", "episode.neg_reset_n", "Reset a candidate after N negatives in a row", "int", {"min": 1, "max": 100}, True, ""),
    ("Episode rule", "episode.neg_debounce_n", "Isolated negatives tolerated per window", "int",
     {"min": 0, "max": 100}, True, "negative debounce: filters a single misread; never credited"),
    ("Episode rule", "episode.neg_window_s", "...window (s)", "float", {"min": 0.5, "max": 100, "step": 0.5}, True,
     "more negatives than tolerated inside this window reset the candidate"),
    ("Episode rule", "episode.end_s", "Episode ends after no positive for (s)", "float", {"min": 1, "max": 100, "step": 1}, True,
     "also the de-duplication window: shorter pauses stay one alert"),
    ("Episode rule", "rules.min_person_area", "Ignore people smaller than (frame fraction)", "float",
     {"min": 0, "max": 0.1, "step": 0.001}, True, ""),
    ("Episode rule", "rules.max_wrist_dist_sw", "Phone 'in hand' within N shoulder-widths of a wrist", "float",
     {"min": 0.2, "max": 5, "step": 0.1}, True, "supporting evidence / detector rule"),
    # ---- EXPERIMENTAL possible sleeping posture (dashboard only, never Telegram)
    ("Possible sleeping posture (experimental)", "sleep_posture.enabled", "Analyse posture on office2",
     "bool", {}, True, "off = no posture analysis at all; person tracking and phone detection are not affected"),
    ("Possible sleeping posture (experimental)", "sleep_alerts.telegram_enabled", "Send possible-sleeping-posture alerts to Telegram",
     "bool", {}, True, "one message per event with a snapshot; wording stays 'possible sleeping posture' (a heuristic, "
                       "not proof of sleep). Off = events stay on the Incidents page only"),
    ("Possible sleeping posture (experimental)", "sleep_alerts.max_alerts_per_hour", "Sleeping-posture Telegram alerts per hour (max)",
     "int", {"min": 1, "max": 500}, True, "beyond it events are recorded on the Incidents page but not sent"),
    ("Possible sleeping posture (experimental)", "sleep_alerts.min_gap_s", "Minimum time between alerts per camera (s)",
     "float", {"min": 0, "max": 3600, "step": 30}, True,
     "events closer together stay on the Incidents page (marked Suppressed) - protects the chat from repeats"),
    ("Possible sleeping posture (experimental)", "sleep_posture.episode.threshold_s", "Show after supported evidence of (s)",
     "float", {"min": 3, "max": 120, "step": 1}, True, "experimental heuristic, not a sleep measurement"),
    # ---- EXPERIMENTAL anonymous identity (admin-only shadow; never changes phone incidents or alerts)
    ("Identity across cameras (experimental)", "reid.engine.appearance_auto_confirm",
     "Automatically merge cross-camera matches into one ID", "bool", {}, True,
     "EXPERIMENTAL and not validated: appearance only (no calibration), so two similarly dressed people can be "
     "merged. Undo a wrong merge with 'Split' on the Identities page. Off = possible matches wait for review"),
    ("Identity across cameras (experimental)", "reid.engine.app_confirm", "Minimum appearance similarity to merge",
     "float", {"min": 0.6, "max": 0.95, "step": 0.01}, True,
     "higher = fewer wrong merges, more people left unmerged. Not a probability"),
    # ---- danger zones (digital twin) - supplementary monitoring, NOT a safety system
    ("Danger zones", "zones.enabled", "Watch danger zones", "bool", {}, True,
     "per-zone timing is set on the Digital twin page; only cameras with a VALIDATED calibration monitor zones"),
    ("Danger zones", "zones.telegram_enabled", "Send danger-zone alerts to Telegram", "bool", {}, True,
     "needs explicit approval (zones.notifications_approved in config) and a zone set to 'telegram'; "
     "otherwise events stay on the dashboard"),
    ("Danger zones", "zones.max_alerts_per_hour", "Danger-zone Telegram alerts per hour (max)", "int", {"min": 1, "max": 500}, True,
     "beyond it zone events are recorded but not sent"),
    ("Danger zones", "spatial.viewer_3d", "3D office view on the Digital twin page", "bool", {}, True,
     "off = 2D floor plan (also used automatically when the browser has no WebGL)"),
    ("Danger zones", "spatial.people_cameras", "Cameras whose people appear in the twin", "text", {}, True,
     "'all', or camera names separated by commas (e.g. office2). Display only: detections, zones and alerts are unaffected"),
    ("Danger zones", "spatial.posture_states", "Show estimated sitting / reclining on 3D people", "bool", {}, True,
     "body-geometry estimate, NOT validated; off = those people show as 'unknown'. Walking/standing come from measured motion"),
    # ---- alerts
    ("Alerts", "alerting.telegram_enabled", "Send Telegram alerts", "bool", {}, True, "off = still logged + shown in the UI"),
    ("Alerts", "alerting.send_end_message", "Send 'resolved' message", "bool", {}, True, ""),
    ("Alerts", "alerting.max_alerts_per_hour", "Overload threshold (alerts per hour)", "int", {"min": 1, "max": 1000}, True,
     "beyond it alerts are stored as 'suppressed' (visible), plus one notice per hour"),
    # ---- training data
    ("Training data", "samples.enabled", "Collect VLM crops for training", "bool", {}, True,
     "every yes/unknown crop + a share of no; labelled in the Label queue tab"),
    ("Training data", "samples.keep_no_rate", "Share of 'no' crops kept", "float", {"min": 0, "max": 1, "step": 0.01}, True,
     "'no' is ~60% of checks; 0.08 keeps enough negatives without flooding the queue"),
    ("Training data", "samples.min_interval_s", "At most one crop per person every (s)", "float",
     {"min": 0, "max": 120, "step": 1}, True, "unless the verdict changed - neighbouring crops are near-duplicates"),
    ("Training data", "samples.max_gb", "Disk cap for UNLABELLED crops (GB)", "float", {"min": 0.5, "max": 500, "step": 0.5}, True,
     "labelled crops are never deleted automatically"),
    ("Training data", "samples.keep_days", "Delete unlabelled crops after (days)", "int", {"min": 1, "max": 365}, True, ""),
    # ---- pipeline (restart)
    ("Pipeline (restart)", "video.drop_frame_interval", "Keep every Nth camera frame", "int", {"min": 1, "max": 20}, False,
     "2 at a 20 fps camera = 10 fps tracking"),
    ("Pipeline (restart)", "video.pose_interval", "Run pose on every (N+1)th frame", "int", {"min": 0, "max": 4}, False,
     "1 = pose at half the tracking rate"),
    ("Pipeline (restart)", "video.jitter_ms", "RTSP jitter buffer (ms)", "int", {"min": 0, "max": 500}, False, ""),
    ("Pipeline (restart)", "video.publish_annotated", "Re-encode annotated video on the GPU", "bool", {}, False,
     "off = UI plays the raw camera stream and draws boxes itself"),
]
KEYS = {k for _, k, *_ in SCHEMA}
LIVE = {k for _, k, _, _, _, live, _ in SCHEMA if live}


def get_path(d: dict, path: str, default=None):
    for part in path.split("."):
        if not isinstance(d, dict) or part not in d:
            return default
        d = d[part]
    return d


def set_path(d: dict, path: str, value):
    parts = path.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def coerce(key: str, value):
    for _, k, _, typ, extra, _, _ in SCHEMA:
        if k != key:
            continue
        if typ == "int":
            v = int(value)
        elif typ == "float":
            v = float(value)
        elif typ == "bool":
            v = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
        elif typ == "select":
            opts = extra["options"]
            v = type(opts[0])(value)
            if v not in opts:
                raise ValueError(f"{key}: {value!r} not in {opts}")
            return v
        else:
            v = str(value).strip()
            if not v:
                raise ValueError(f"{key}: empty")
            return v
        if "min" in extra and v < extra["min"] or "max" in extra and v > extra["max"]:
            raise ValueError(f"{key}: {v} outside {extra.get('min')}..{extra.get('max')}")
        return v
    raise KeyError(key)


class Settings:
    def __init__(self, cfg: dict, path: str = "data/settings.json"):
        self.base = copy.deepcopy(cfg)
        self.path = Path(path)
        self.overrides: dict = {}
        if self.path.exists():
            try:
                self.overrides = {k: v for k, v in json.loads(self.path.read_text()).items() if k in KEYS}
            except Exception:
                self.overrides = {}

    def merged(self) -> dict:
        cfg = copy.deepcopy(self.base)
        set_path(cfg, "judge.prompt", get_path(cfg, "judge.prompt", DEFAULT_PROMPT))
        set_path(cfg, "judge.max_tokens", get_path(cfg, "judge.max_tokens", 4))
        set_path(cfg, "alerting.telegram_enabled", get_path(cfg, "alerting.telegram_enabled", True))
        for k, v in (("sleep_alerts.telegram_enabled", True), ("sleep_alerts.max_alerts_per_hour", 20),
                     ("sleep_alerts.min_gap_s", 300.0), ("phone.enabled", True), ("sleep_posture.episode.threshold_s", 10.0),     # = code defaults, shown
                     ("reid.engine.appearance_auto_confirm", False), ("reid.engine.app_confirm", 0.75),
                     ("zones.enabled", True), ("zones.telegram_enabled", False), ("zones.max_alerts_per_hour", 30),
                     ("spatial.posture_states", False), ("spatial.viewer_3d", False),
                     ("spatial.people_cameras", "all")):
            set_path(cfg, k, get_path(cfg, k, v))
        for k, v in self.overrides.items():
            set_path(cfg, k, v)
        # quick Cloudflare tunnel: scripts/tunnel_url.sh writes its (changing) URL here; it becomes the
        # primary public address (Telegram button), and the configured one stays accepted as an alternative
        try:
            t = Path(os.environ.get("PW_TUNNEL_URL_FILE", "data/tunnel_url")).read_text().strip()
        except OSError:
            t = ""
        if t.startswith("https://") and t != cfg.get("public_url"):
            cfg["public_url_alt"] = cfg.get("public_url", "")
            cfg["public_url"] = t
        return cfg

    def update(self, changes: dict) -> tuple[dict, bool]:
        """-> (validated changes, restart_needed). Raises ValueError on a bad value."""
        clean = {k: coerce(k, v) for k, v in changes.items()}
        self.overrides.update(clean)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.overrides, indent=1))
        return clean, any(k not in LIVE for k in clean)

    def reset(self, keys=None):
        for k in list(keys or self.overrides):
            self.overrides.pop(k, None)
        self.path.write_text(json.dumps(self.overrides, indent=1))

    def describe(self, cfg: dict) -> list:
        dflt = Settings.__new__(Settings)                     # baseline + code defaults, without the UI overrides
        dflt.base, dflt.overrides = self.base, {}
        base = dflt.merged()
        return [{"group": g, "key": k, "label": lab, "type": t, **extra, "live": live, "help": h,
                 "value": get_path(cfg, k), "default": get_path(base, k),
                 "overridden": k in self.overrides} for g, k, lab, t, extra, live, h in SCHEMA]
