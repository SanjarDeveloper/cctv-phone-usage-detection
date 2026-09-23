"""PhoneWatch-DS: DeepStream pipeline for real-time phone-usage detection.

  go2rtc RTSP x N -> nvurisrcbin (NVDEC) -> nvstreammux (batch N)
    -> nvinfer yolo11s@1280 (person + phone) -> nvtracker -> nvinfer yolo11s-pose (raw tensor)
    -> nvvideoconvert RGBA  [probe: pose decode, phone-in-hand, 3 s rule, alerts, OSD colours]
    -> nvstreamdemux -> per camera: nvdsosd -> scale 720p -> NVENC H.264 -> rtspclientsink -> go2rtc

The web UI plays the annotated go2rtc streams (boxes are burned in, so they can
never drift from the video) and gets live state over a WebSocket.
"""
from __future__ import annotations

import ctypes
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import yaml

import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402
import pyds  # noqa: E402

from app.logic import IDLE, IN_HAND, USAGE, UsageTracker, decode_pose, match_pose, phone_in_hand  # noqa: E402
from app.store import Store  # noqa: E402
from app.telegram import Alert, Telegram  # noqa: E402
from app import server  # noqa: E402

log = logging.getLogger("phonewatch")

COLORS = {  # RGBA 0..1
    "person": (0.55, 0.62, 0.70, 0.9),
    IN_HAND: (1.0, 0.72, 0.1, 1.0),
    USAGE: (0.95, 0.15, 0.2, 1.0),
    "phone": (0.2, 0.75, 1.0, 1.0),
}


class Camera:
    def __init__(self, idx, cfg):
        self.idx, self.name, self.stream = idx, cfg["name"], cfg["stream"]
        self.out_stream, self.alerts = cfg["out_stream"], bool(cfg.get("alerts", True))
        self.tracker: UsageTracker | None = None
        self.open_events: dict[int, dict] = {}   # track_id -> {id, started_at}
        self.frames, self.fps, self._fps_t, self._fps_n = 0, 0.0, time.time(), 0
        self.last_frame_t = 0.0
        self.tracks_view: list[dict] = []
        self.people = 0


class App:
    def __init__(self, cfg_path: str):
        self.cfg = yaml.safe_load(Path(cfg_path).read_text())
        r = self.cfg["rules"]
        self.cams = [Camera(i, c) for i, c in enumerate(self.cfg["cameras"])]
        for c in self.cams:
            c.tracker = UsageTracker(r["usage_seconds"], r["window_s"], r["on_ratio"], r["gap_s"], r["end_s"])
        st = self.cfg["storage"]
        Path(st["events_dir"]).mkdir(parents=True, exist_ok=True)
        self.store = Store(st["db"])
        self.tg = Telegram(self.store, self.cfg["alerting"]["max_alerts_per_hour"])
        self.W, self.H = self.cfg["video"]["width"], self.cfg["video"]["height"]
        self.started = time.time()
        self.loop = None
        self.pipeline = None

    # ------------------------------------------------------------------ pipeline
    def _make(self, factory, name, **props):
        e = Gst.ElementFactory.make(factory, name)
        if e is None:
            raise RuntimeError(f"cannot create {factory}")
        for k, v in props.items():
            e.set_property(k.replace("_", "-"), v)
        self.pipeline.add(e)
        return e

    def build(self):
        Gst.init(None)
        self.pipeline = Gst.Pipeline.new("phonewatch")
        n = len(self.cams)
        v = self.cfg["video"]
        mux = self._make("nvstreammux", "mux", batch_size=n, width=self.W, height=self.H, live_source=1,
                         batched_push_timeout=40000, nvbuf_memory_type=3, attach_sys_ts=1)
        g2r = self.cfg["go2rtc"]["rtsp"]
        for c in self.cams:
            src = self._make("nvurisrcbin", f"src{c.idx}", uri=f"{g2r}/{c.stream}", rtsp_reconnect_interval=5,
                             select_rtp_protocol=4, latency=100, cudadec_memtype=0)
            src.connect("pad-added", self._on_pad, mux.request_pad_simple(f"sink_{c.idx}"))
        det = self._make("nvinfer", "det", config_file_path="/app/models/config_det.txt")
        trk = self._make("nvtracker", "trk", tracker_width=960, tracker_height=544,
                         ll_lib_file="/opt/nvidia/deepstream/deepstream/lib/libnvds_nvmultiobjecttracker.so",
                         ll_config_file="/opt/nvidia/deepstream/deepstream/samples/configs/deepstream-app/"
                                        "config_tracker_NvDCF_perf.yml")
        pose = self._make("nvinfer", "pose", config_file_path="/app/models/config_pose.txt")
        conv = self._make("nvvideoconvert", "torgba", nvbuf_memory_type=3)
        caps = self._make("capsfilter", "rgba",
                          caps=Gst.Caps.from_string("video/x-raw(memory:NVMM), format=RGBA"))
        demux = self._make("nvstreamdemux", "demux")
        mux.link(det); det.link(trk); trk.link(pose); pose.link(conv); conv.link(caps); caps.link(demux)
        caps.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self._probe, None)

        for c in self.cams:
            i = c.idx
            q = self._make("queue", f"q{i}", leaky=2, max_size_buffers=4)
            osd = self._make("nvdsosd", f"osd{i}", process_mode=1)
            scale = self._make("nvvideoconvert", f"scale{i}")
            cf = self._make("capsfilter", f"cf{i}", caps=Gst.Caps.from_string(
                f"video/x-raw(memory:NVMM), format=NV12, width={v['out_width']}, height={v['out_height']}"))
            enc = self._make("nvv4l2h264enc", f"enc{i}", bitrate=v["out_bitrate"], iframeinterval=20,
                             idrinterval=20, insert_sps_pps=1)
            try:
                enc.set_property("tuning-info-id", 2)      # low latency (dGPU only)
                enc.set_property("preset-id", 1)
            except Exception:
                pass
            parse = self._make("h264parse", f"parse{i}", config_interval=-1)
            sink = self._make("rtspclientsink", f"sink{i}",
                              location=f"{g2r}/{c.out_stream}", protocols=4, latency=0)
            demux.request_pad_simple(f"src_{i}").link(q.get_static_pad("sink"))
            q.link(osd); osd.link(scale); scale.link(cf); cf.link(enc); enc.link(parse); parse.link(sink)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus)

    def _on_pad(self, src, pad, mux_pad):
        caps = pad.get_current_caps() or pad.query_caps()
        if caps.get_structure(0).get_name().startswith("video") and not mux_pad.is_linked():
            if pad.link(mux_pad) != Gst.PadLinkReturn.OK:
                log.error("failed to link %s to mux", src.get_name())
            else:
                log.info("%s linked", src.get_name())

    def _on_bus(self, bus, msg):
        t = msg.type
        if t == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            src = msg.src.get_name() if msg.src else "?"
            log.error("GST ERROR from %s: %s | %s", src, err, dbg)
            # a camera / go2rtc hiccup is handled by nvurisrcbin reconnect; anything else is fatal
            if not src.startswith("src") and not src.startswith("sink"):
                self.loop.quit()
        elif t == Gst.MessageType.WARNING:
            w, _ = msg.parse_warning()
            log.warning("GST WARN from %s: %s", msg.src.get_name() if msg.src else "?", w)
        elif t == Gst.MessageType.EOS:
            log.error("EOS - quitting so the container restarts")
            self.loop.quit()
        return True

    # ------------------------------------------------------------------ per-batch logic
    def _pose_for_frame(self, frame_meta):
        l_user = frame_meta.frame_user_meta_list
        while l_user is not None:
            um = pyds.NvDsUserMeta.cast(l_user.data)
            if um.base_meta.meta_type == pyds.NvDsMetaType.NVDSINFER_TENSOR_OUTPUT_META:
                tm = pyds.NvDsInferTensorMeta.cast(um.user_meta_data)
                if tm.unique_id == 2:
                    layer = pyds.get_nvds_LayerInfo(tm, 0)
                    dims = layer.inferDims
                    shape = (dims.d[0], dims.d[1])
                    ptr = ctypes.cast(pyds.get_ptr(layer.buffer), ctypes.POINTER(ctypes.c_float))
                    raw = np.ctypeslib.as_array(ptr, shape=shape)
                    p = self.cfg["pose"]
                    return decode_pose(raw, self.W, self.H, p["net_size"], conf=p["conf"])
            l_user = l_user.next
        return np.zeros((0, 4), np.float32), np.zeros((0, 17, 3), np.float32)

    def _probe(self, pad, info, _):
        buf = info.get_buffer()
        if not buf:
            return Gst.PadProbeReturn.OK
        batch = pyds.gst_buffer_get_nvds_batch_meta(hash(buf))
        now = time.time()
        rules, det = self.cfg["rules"], self.cfg["detector"]
        min_area = rules["min_person_area"] * self.W * self.H
        l_frame = batch.frame_meta_list
        while l_frame is not None:
            fm = pyds.NvDsFrameMeta.cast(l_frame.data)
            cam = self.cams[fm.pad_index]
            try:
                self._frame(buf, fm, cam, now, rules, det, min_area)
            except Exception:
                log.exception("probe error on %s", cam.name)
            l_frame = l_frame.next
        return Gst.PadProbeReturn.OK

    def _frame(self, buf, fm, cam: Camera, now, rules, det, min_area):
        cam.frames += 1; cam._fps_n += 1; cam.last_frame_t = now
        if now - cam._fps_t >= 2.0:
            cam.fps = cam._fps_n / (now - cam._fps_t); cam._fps_n = 0; cam._fps_t = now
        persons, phones = [], []
        l_obj = fm.obj_meta_list
        while l_obj is not None:
            om = pyds.NvDsObjectMeta.cast(l_obj.data)
            r = om.rect_params
            box = (r.left, r.top, r.left + r.width, r.top + r.height)
            if om.class_id == det["person_class"]:
                persons.append((om, box))
            elif om.class_id == det["phone_class"]:
                phones.append((om, box))
            l_obj = l_obj.next
        pose_boxes, kpts = self._pose_for_frame(fm)
        phone_boxes = [b for _, b in phones]
        used_phones = set()
        view = []
        for om, box in persons:
            tid = int(om.object_id)
            area = (box[2] - box[0]) * (box[3] - box[1])
            hc = None
            if area >= min_area:
                j = match_pose(box, pose_boxes)
                hc = phone_in_hand(box, kpts[j] if j >= 0 else None, phone_boxes,
                                   self.cfg["pose"]["kp_conf"], rules["max_wrist_dist_sw"])
                for tr in cam.tracker.update(tid, hc.in_hand, now):
                    self._transition(buf, fm, cam, tr, box, phone_boxes[hc.phone_idx] if hc.in_hand else None)
                if hc.in_hand:
                    used_phones.add(hc.phone_idx)
            ts = cam.tracker.tracks.get(tid)
            state = ts.state if ts else IDLE
            dur = cam.tracker.duration(tid, now)
            self._style(om, state, dur, tid)
            view.append({"id": tid, "state": state, "dur": round(dur, 1),
                         "box": [round(box[0] / self.W, 4), round(box[1] / self.H, 4),
                                 round(box[2] / self.W, 4), round(box[3] / self.H, 4)],
                         "reason": hc.reason if hc else "too_small"})
        for k, (om, _) in enumerate(phones):
            self._style_phone(om, k in used_phones)
        for tr in cam.tracker.sweep(now):
            self._transition(buf, fm, cam, tr, None, None)
        cam.tracks_view, cam.people = view, len(persons)
        if cam.frames % 4 == 0:          # ~5 Hz to the UI
            server.hub.publish({"type": "tracks", "camera": cam.name, "fps": round(cam.fps, 1),
                                "people": cam.people, "tracks": view, "t": now})

    def _style(self, om, state, dur, tid):
        rp, tp = om.rect_params, om.text_params
        if state == USAGE:
            col, width, label = COLORS[USAGE], 6, f"PHONE USE {dur:.1f}s"
        elif state == IN_HAND:
            col, width, label = COLORS[IN_HAND], 4, f"phone {dur:.1f}s"
        else:
            col, width, label = COLORS["person"], 2, f"#{tid}"
        rp.border_color.set(*col)
        rp.border_width = width
        rp.has_bg_color = 0
        tp.display_text = label
        tp.font_params.font_name = "Sans"
        tp.font_params.font_size = 14 if state != IDLE else 10
        tp.font_params.font_color.set(1.0, 1.0, 1.0, 1.0)
        tp.set_bg_clr = 1
        tp.text_bg_clr.set(col[0] * 0.8, col[1] * 0.8, col[2] * 0.8, 0.85)

    def _style_phone(self, om, in_hand):
        om.rect_params.border_color.set(*COLORS["phone"])
        om.rect_params.border_width = 3 if in_hand else 1
        om.text_params.display_text = "phone" if in_hand else ""
        om.text_params.set_bg_clr = 0

    # ------------------------------------------------------------------ events
    def _snapshot(self, buf, fm, person_box, phone_box, label) -> bytes:
        surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)
        img = cv2.cvtColor(np.array(surf, copy=True, order="C"), cv2.COLOR_RGBA2BGR)
        if person_box:
            x1, y1, x2, y2 = map(int, person_box)
            cv2.rectangle(img, (x1, y1), (x2, y2), (40, 40, 240), 6)
            cv2.putText(img, label, (x1, max(30, y1 - 12)), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (40, 40, 240), 3)
        if phone_box:
            x1, y1, x2, y2 = map(int, phone_box)
            cv2.rectangle(img, (x1, y1), (x2, y2), (255, 190, 50), 4)
        img = cv2.resize(img, (1600, int(1600 * img.shape[0] / img.shape[1])))
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return jpg.tobytes() if ok else b""

    def _transition(self, buf, fm, cam: Camera, tr, person_box, phone_box):
        if tr.kind == "usage_start":
            jpeg = self._snapshot(buf, fm, person_box, phone_box, f"#{tr.track_id} phone {tr.duration:.1f}s")
            path = Path(self.cfg["storage"]["events_dir"]) / f"{cam.name}_{int(time.time()*1000)}_{tr.track_id}.jpg"
            path.write_bytes(jpeg)
            eid = self.store.open_event(cam.name, tr.track_id, tr.started_at, str(path))
            cam.open_events[tr.track_id] = {"id": eid, "started_at": tr.started_at}
            log.info("USAGE START %s track=%d after %.1fs -> event %d (alerts=%s)",
                     cam.name, tr.track_id, tr.duration, eid, cam.alerts)
            if cam.alerts:
                self.tg.send_alert(Alert(eid, cam.name, tr.track_id, tr.started_at, tr.duration, jpeg))
            server.hub.publish({"type": "event", "camera": cam.name, "id": eid, "track_id": tr.track_id,
                                "started_at": tr.started_at, "alerts": cam.alerts, "t": time.time()})
        elif tr.kind == "usage_end":
            ev = cam.open_events.pop(tr.track_id, None)
            if not ev:
                return
            ended = tr.started_at + tr.duration
            self.store.close_event(ev["id"], ended, tr.duration)
            log.info("USAGE END %s track=%d dur=%.1fs event %d", cam.name, tr.track_id, tr.duration, ev["id"])
            if cam.alerts and self.cfg["alerting"].get("send_end_message", True):
                self.tg.send_end(cam.name, tr.track_id, tr.started_at, ended, tr.duration)
            server.hub.publish({"type": "event_end", "camera": cam.name, "id": ev["id"],
                                "duration": round(tr.duration, 1)})

    # ------------------------------------------------------------------ housekeeping
    def _purge(self):
        keep = self.cfg["storage"]["retention_days"] * 86400
        d = Path(self.cfg["storage"]["events_dir"])
        cut = time.time() - keep
        for f in d.glob("*.jpg"):
            try:
                if f.stat().st_mtime < cut:
                    f.unlink()
            except OSError:
                pass
        return True

    def health(self):
        now = time.time()
        return {
            "status": "ok" if all(now - c.last_frame_t < 5 for c in self.cams) else "degraded",
            "uptime_s": round(now - self.started),
            "cameras": [{"name": c.name, "stream": c.stream, "out_stream": c.out_stream, "alerts": c.alerts,
                         "fps": round(c.fps, 1), "frames": c.frames, "people": c.people,
                         "last_frame_age_s": round(now - c.last_frame_t, 2) if c.last_frame_t else None,
                         "active_usage": sum(1 for t in c.tracks_view if t["state"] == USAGE)}
                        for c in self.cams],
            "telegram": {"configured": self.tg.configured, "chats": len(self.tg.chat_ids),
                         "polling_alive": self.tg.polling_alive, "sent": self.tg.sent_count,
                         "last_error": self.tg.last_error},
            "rules": self.cfg["rules"],
        }

    def run(self):
        self.build()
        self.loop = GLib.MainLoop()
        server.start(self, self.cfg["api"]["port"])
        self.tg.start()
        GLib.timeout_add_seconds(3600, self._purge)
        self._purge()
        for s in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, s, lambda *a: (self.loop.quit(), False)[1])
        self.pipeline.set_state(Gst.State.PLAYING)
        log.info("pipeline PLAYING with %d cameras", len(self.cams))
        try:
            self.loop.run()
        finally:
            self.pipeline.set_state(Gst.State.NULL)
            log.info("shutdown complete")
        sys.exit(1)   # any loop exit is abnormal -> docker restarts us


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    App(os.environ.get("PW_CONFIG", "/app/config.yaml")).run()
