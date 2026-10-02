"""UI development / test server: the REAL app.server (auth, API, WebSocket) on a FAKE core.

Everything it serves is a SYNTHETIC FIXTURE (never production data): two fake cameras, moving fake tracks,
generated incidents with "SYNTHETIC" snapshots, a mock outbox. Telegram is never contacted; there is no video
(the WebRTC endpoint returns 502 unless DEV_GO2RTC points at a real go2rtc).

    DEV_ADMIN_PW=... DEV_VIEWER_PW=... python scripts/dev_server.py [--port 8030] [--incidents 240]
    scenario switch (admin session): POST /dev/scenario {"name": "normal|verifier_down|camera_down|telegram_failed|no_incidents"}
Binds 127.0.0.1 only.
"""
import argparse
import math
import os
import random
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import yaml  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import Body, Depends  # noqa: E402

from app import server  # noqa: E402
from app.auth import Auth  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.store import Store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def fixture_image(path: Path, label: str):
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    img = np.zeros((720, 1280, 3), np.uint8)
    img[:] = (28, 24, 21)
    for x in range(0, 1280, 64):
        cv2.line(img, (x, 0), (x, 720), (40, 36, 32), 1)
    for y in range(0, 720, 64):
        cv2.line(img, (0, y), (1280, y), (40, 36, 32), 1)
    cv2.rectangle(img, (520, 200), (700, 620), (60, 60, 230), 4)
    cv2.putText(img, "SYNTHETIC FIXTURE", (380, 110), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (120, 200, 180), 3)
    cv2.putText(img, label, (430, 680), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (200, 200, 200), 2)
    cv2.imwrite(str(path), img)
    return str(path)


class DevCore:
    def __init__(self, data: Path, n_incidents: int):
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        cfg["go2rtc"]["api"] = os.environ.get("DEV_GO2RTC", "http://127.0.0.1:1")
        self.settings = Settings(cfg, str(data / "settings.json"))
        self.cfg = self.settings.merged()
        self.cams = [types.SimpleNamespace(name=c["name"], stream=c["stream"], out_stream=c["out_stream"],
                                           alerts=bool(c.get("alerts", True)), vlm=bool(c.get("vlm", True)))
                     for c in cfg["cameras"] if c.get("enabled", True)]
        self.judge_mode = "vlm"
        self.store = Store(str(data / "dev.db"))
        self.tg = types.SimpleNamespace(token="")
        self.scenario = "normal"
        self.started = time.time()
        self.loop = types.SimpleNamespace(quit=lambda: None)
        self.bench = types.SimpleNamespace(items=[], status={}, runs=[], runs_with_metrics=lambda: [])
        self.samples = types.SimpleNamespace(queue=lambda *a: [], stats=lambda: {}, get=lambda i: None)
        self.seed(data, n_incidents)
        # zones + workspaces: the REAL stores / engines on the dev database (desk occupancy from synthetic tracks)
        from app.shifts.engine import ShiftEngine
        from app.workspaces.store import WorkspaceStore
        from app.workspaces.tracker import WorkspaceTracker
        from app.zones.engine import ZoneEngine
        from app.zones.store import ZoneStore
        self.W, self.H = self.cfg["video"]["width"], self.cfg["video"]["height"]
        self.zone_store = ZoneStore(str(data / "dev.db"), str(data / "zones"))
        self.zones = ZoneEngine(self.zone_store.load([c.name for c in self.cams]), {})
        self.spatial = types.SimpleNamespace(cals={}, room=None)
        self.shifts = ShiftEngine(storage_path=str(data / "shifts.json"))
        self.workspace_store = WorkspaceStore(str(data / "dev.db"))
        self.workspaces = WorkspaceTracker(self.cfg.get("workspaces") or {}, self.workspace_store.add)
        self.workspaces.set_desks(self.zones.zs.zones, time.time())

    def zone_health(self, cameras=None):
        return {"enabled": True, "zones": self.zones.status({c.name: False for c in self.cams}, {c.name: True for c in self.cams}),
                "cameras": {}, "engine": dict(self.zones.stats), "worker": None, "spatial": {}, "notifications": {}}

    def seed(self, data: Path, n: int):
        if self.store.db.execute("select count(*) from events").fetchone()[0]:
            return
        rng = random.Random(4)
        now = time.time()
        img = fixture_image(data / "fixture.jpg", "dev fixture - not a real incident")
        for i in range(n):
            t = now - (n - i) * rng.uniform(300, 1500)
            cam = "office2"
            eid = self.store.open_event(cam, rng.randint(1, 60), t, img, "vlm", episode=f"dev-{i}",
                                        timing={"supported_s": 3.2, "span_s": round(rng.uniform(3.2, 5), 2)})
            if i < n - 2:
                d = rng.uniform(5, 90)
                self.store.close_event(eid, t + d, d, d * rng.uniform(.5, .95))
            if rng.random() < .35:
                self.store.set_feedback(eid, rng.choice(["correct", "false_alarm"]), "dev")
            st = rng.choices(["sent", "sent", "sent", "failed", "pending", "suppressed"], k=1)[0]
            self.store.outbox_add(eid, ["50958661", "470725764"], "alert", 0, {"caption": "dev"},
                                  state="suppressed" if st == "suppressed" else "pending")
            rows = self.store.db.execute("select id, chat_id from outbox where event_id=?", (eid,)).fetchall()
            for oid, chat in rows:
                if st == "sent" or (st == "failed" and chat.endswith("661")):
                    self.store.outbox_done(oid, 1)
                elif st == "failed":
                    self.store.outbox_set(oid, "failed", "Forbidden: bot was blocked by the user")
            self.store.update_event(eid, delivered=f"{sum(1 for _ in rows)}/2", alerted=1)
        self.store.db.commit()

    # -------- what the real App provides
    def health(self):
        s = self.scenario
        lat = lambda a, b: {"n": 500, "p50": a, "p90": b, "p99": b * 1.3}  # noqa: E731
        cams = [{"name": c.name, "stream": c.stream, "alerts": c.alerts, "vlm": c.vlm, "fps": 10.0, "frames": 12345,
                 "people": 3, "phones": 1, "first_frame": True, "last_frame_age_s": 0.1, "source_restarts": 0,
                 "failed": False, "ok": True} for c in self.cams]
        if s == "camera_down":
            cams[-1].update(ok=False, fps=0.0, last_frame_age_s=42.0, source_restarts=2, failed=True)
        ver = "down" if s == "verifier_down" else "ok"
        tg_ok = s != "telegram_failed"
        eps_active = 1 if s == "normal" else 0
        return {
            "status": "ok" if s == "normal" else "degraded", "uptime_s": int(time.time() - self.started),
            "video": {"ok": s != "camera_down", "cameras": cams, "frame_age_ms": lat(74, 112)},
            "detection": {"ok": s != "camera_down", "probe_ms": lat(0.1, 2.4)},
            "verification": {"state": ver, "mode": "vlm", "outage_policy": "hold", "breaker": "open" if ver == "down" else "closed",
                             "breaker_opened": 3 if ver == "down" else 0, "last_ok_age_s": 95.0 if ver == "down" else 0.4,
                             "pending": {"confirm": 0, "new": 1, "far": 0, "discovery": 0}, "inflight": 1, "workers": 1,
                             "sent": 1817, "ok": 1817, "errors": 12 if ver == "down" else 0, "malformed": 0,
                             "dropped_stale": 0, "dropped_full": 0, "replaced": 40, "by_class": {"confirm": 900, "new": 700, "far": 50, "discovery": 167},
                             "wait_ms": lat(2, 280), "rtt_ms": lat(310, 340), "vlm_ms": lat(300, 330), "result_age_ms": lat(330, 360),
                             "stale_results": 0, "failed_results": 12 if ver == "down" else 0,
                             "last_error": "ConnectError('[Errno 111] Connection refused')" if ver == "down" else "",
                             "prompt_format": "yesno", "crop_max": 756, "mark_target": False},
            "episodes": {"candidates": 1, "active": eps_active, "alerts": 13, "handovers": 1, "stale_results": 0, "out_of_order": 0,
                         "held_alerts": 2 if ver == "down" else 0, "unverified_alerts": 0, "event_queue": 0, "event_queue_full": 0,
                         "worker_errors": 0, "decide_ms": lat(310, 380), "persist_ms": lat(28, 31), "enqueue_ms": lat(30, 33)},
            "telegram": {"ok": tg_ok, "configured": True, "chats": 2, "polling_alive": tg_ok, "sent": 26, "suppressed": 0,
                         "last_error": "" if tg_ok else "ConnectError('network unreachable')",
                         "outbox": {"by_kind": {"alert": {"sent": 26, **({"failed": 3, "pending": 2} if not tg_ok else {})},
                                                "end": {"sent": 26}},
                                    "oldest_pending_age_s": 380.0 if not tg_ok else None, "possible_duplicates": 0},
                         "ack_ms": lat(900, 5900)},
            "cameras": cams, "judge": {"mode": "vlm", "active": ver},
        }

    def update_settings(self, changes):
        clean, restart = self.settings.update(changes)
        self.cfg = self.settings.merged()
        return {"applied": clean, "restart_needed": restart}

    def apply_live(self):
        pass

    def on_feedback(self, eid, kind, who):
        return 0


def tracks_loop(core: DevCore):
    """Synthetic moving people; person 7 on office2 builds up to 'active' and back every ~40 s."""
    k = 0
    while True:
        now = time.time()
        for ci, c in enumerate(core.cams):
            tr = []
            for j in range(3 if ci == 0 else 1):
                x = .12 + .25 * j + .02 * math.sin(now / 3 + j)
                y = .30 + .03 * math.cos(now / 4 + j)
                st, credit, use = "idle", 0.0, 0.0
                if ci == 0 and j == 1 and core.scenario == "normal":
                    ph = (now % 40)
                    if 8 < ph < 11:
                        st, credit = "candidate", ph - 8
                    elif 11 <= ph < 30:
                        st, credit, use = "active", 3.0, ph - 8
                box = [round(x, 4), round(y, 4), round(x + .08, 4), round(y + .42, 4)]
                tr.append({"id": 5 + j + 2 * ci, "state": st, "ep": None, "credit": round(credit, 1), "use": round(use, 1),
                           "box": box, "evidence": "no_phone", "vlm": None, "vlm_age": None,
                           "torso": [[round(box[0] + .02, 4), round(box[1] + .12, 4)], [round(box[2] - .02, 4), round(box[1] + .12, 4)],
                                     [round(box[0] + .025, 4), round(box[1] + .3, 4)], [round(box[2] - .025, 4), round(box[1] + .3, 4)]],
                           "torso_src": "pose"})
            # person 2 of each camera leaves for 90 s every 3 minutes (away), person 1 has phone episodes (above)
            if (now % 180) < 90 and len(tr) > 2:
                tr.pop(2)
            core.workspaces.update(c.name, [(t["id"], [tuple(p) for p in t["torso"]], t["state"] == "active", False) for t in tr], now)
            core.workspaces.tick(now)
            if not (core.scenario == "camera_down" and ci == len(core.cams) - 1):
                server.hub.publish({"type": "tracks", "camera": c.name, "fps": 10.0, "people": len(tr), "phones": 0,
                                    "t": now, "frame_ts": now - .07, "frame": k, "tracks": tr})
        k += 1
        time.sleep(0.1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8030)
    ap.add_argument("--incidents", type=int, default=240)
    ap.add_argument("--data", default=str(Path(tempfile.gettempdir()) / "numenor_dev"))
    a = ap.parse_args()
    data = Path(a.data); data.mkdir(parents=True, exist_ok=True)
    core = DevCore(data, a.incidents)
    server._core = core
    server._auth = Auth(str(data / "auth.db"))
    for user, role, env in (("super", "superadmin", "DEV_SUPER_PW"), ("admin", "admin", "DEV_ADMIN_PW"), ("viewer", "viewer", "DEV_VIEWER_PW")):
        if os.environ.get(env) and not any(u["username"] == user for u in server._auth.users()):
            server._auth.create_user(user, os.environ[env], role)

    @server.app.post("/dev/scenario")
    def scenario(body: dict = Body(...), p=Depends(server.admin)):
        core.scenario = body.get("name", "normal")
        if core.scenario == "no_incidents":
            core.store.db.execute("delete from events"); core.store.db.execute("delete from outbox"); core.store.db.commit()
        return {"scenario": core.scenario}

    threading.Thread(target=tracks_loop, args=(core,), daemon=True).start()
    print(f"DEV server (synthetic fixtures) on http://127.0.0.1:{a.port}  data={data}")
    uvicorn.run(server.app, host="127.0.0.1", port=a.port, log_level="warning", ws="websockets")


if __name__ == "__main__":
    main()
