"""Editable settings for the web configurator.

config.yaml stays the baseline; anything changed in the UI is stored as an override in
data/settings.json and merged on top at start-up. `live` settings are applied to the running
pipeline immediately, the others need a restart (the UI offers one).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

DEFAULT_PROMPT = "Is the person holding a mobile phone in their hand AND looking at its screen? Answer yes or no."

# group, key path, label, type, extra, live, help
SCHEMA = [
    # ---- VLM judge
    ("VLM judge", "judge.mode", "Who decides", "select", {"options": ["vlm", "yolo"]}, True,
     "vlm = moondream2 answers drive alerts; yolo = phone-near-wrist rule"),
    ("VLM judge", "judge.gate", "Ask the VLM only when", "select", {"options": ["fpi_phone", "fpi_hand", "off"]}, True,
     "fpi_phone = FPI sees a phone on the person (recommended); fpi_hand = phone near a wrist; off = ask about everyone"),
    ("VLM judge", "judge.prompt", "Question sent to the VLM", "text", {}, True,
     "Answers starting with yes / no / unknown are understood; activity answers containing 'phone' count as yes"),
    ("VLM judge", "judge.max_tokens", "Max answer tokens", "int", {"min": 1, "max": 32}, True,
     "4 is enough for one word; activity-style prompts need ~8"),
    ("VLM judge", "judge.crop_margin", "Crop margin around person", "float", {"min": 0, "max": 1, "step": 0.05}, True,
     "0.5 = person box +50% on every side"),
    ("VLM judge", "judge.crop_max", "Crop long side (px)", "select", {"options": [224, 378, 512, 756, 1024]}, True,
     "<=378 = one moondream tile (~160 ms); larger = several tiles (~480 ms at 756)"),
    ("VLM judge", "judge.cold_s", "Check every person every (s)", "float", {"min": 0.3, "max": 10, "step": 0.1}, True, ""),
    ("VLM judge", "judge.hot_s", "...with a phone hint / recent yes (s)", "float", {"min": 0.3, "max": 10, "step": 0.1}, True, ""),
    ("VLM judge", "judge.max_inflight", "Requests at a time", "int", {"min": 1, "max": 3}, True,
     "1 = lowest latency per answer; 2 = ~8% more throughput, answers wait in line"),
    # ---- decision rule
    ("Decision rule", "rules.usage_seconds", "Alert after continuous use of (s)", "float", {"min": 0.5, "max": 30, "step": 0.5}, True, ""),
    ("Decision rule", "judge.window_s", "VLM smoothing window (s)", "float", {"min": 0.5, "max": 10, "step": 0.5}, True, ""),
    ("Decision rule", "judge.on_ratio", "Share of 'yes' needed in window", "float", {"min": 0.1, "max": 1, "step": 0.05}, True, ""),
    ("Decision rule", "judge.gap_s", "Tolerated gap between yes answers (s)", "float", {"min": 0.5, "max": 10, "step": 0.5}, True,
     "keep > the check interval, or one 'no' restarts the clock"),
    ("Decision rule", "rules.end_s", "Episode ends after no phone for (s)", "float", {"min": 1, "max": 60, "step": 1}, True, ""),
    ("Decision rule", "rules.min_person_area", "Ignore people smaller than (frame fraction)", "float",
     {"min": 0, "max": 0.1, "step": 0.001}, True, ""),
    ("Decision rule", "rules.max_wrist_dist_sw", "YOLO rule: phone within N shoulder-widths of wrist", "float",
     {"min": 0.2, "max": 5, "step": 0.1}, True, "only for the YOLO judge / hint"),
    # ---- alerts
    ("Alerts", "alerting.telegram_enabled", "Send Telegram alerts", "bool", {}, True, "off = still logged + shown in the UI"),
    ("Alerts", "alerting.send_end_message", "Send 'resolved' message", "bool", {}, True, ""),
    ("Alerts", "alerting.max_alerts_per_hour", "Max alerts per hour", "int", {"min": 1, "max": 1000}, True, ""),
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
     "10 at a 20 fps camera = 2 fps detection"),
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
        for k, v in self.overrides.items():
            set_path(cfg, k, v)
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
        return [{"group": g, "key": k, "label": lab, "type": t, **extra, "live": live, "help": h,
                 "value": get_path(cfg, k), "default": get_path(self.base, k),
                 "overridden": k in self.overrides} for g, k, lab, t, extra, live, h in SCHEMA]
