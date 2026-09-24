"""PhoneWatch-DS: DeepStream pipeline for real-time phone-usage detection.

  go2rtc RTSP x N -> nvurisrcbin (NVDEC) -> nvstreammux (batch N)
    -> nvinfer yolo26s@960 (person) -> nvtracker
    -> nvinfer yolo26s@640 on every PERSON CROP (phone; far people only become detectable this way)
    -> nvinfer yolo26s-pose@640 (raw tensor)
    -> nvvideoconvert RGBA  [probe: pose decode, phone-in-hand, 3 s rule, OSD colours]
    -> fakesink (video.publish_annotated: false - the UI plays the raw go2rtc stream and draws the boxes)
       or nvstreamdemux -> nvdsosd -> 720p NVENC -> rtspclientsink -> go2rtc (publish_annotated: true)

Frames are thinned in the decoder (video.drop_frame_interval): at 20 fps input and interval 10 the whole
pipeline - YOLO, tracker, pose, probe - runs at 2 fps. The VLM is paced separately by the Scheduler.

Alert snapshots, DB writes and Telegram hand-off run on a worker thread so an
alert never stalls the video. The web UI plays the annotated go2rtc streams
(boxes are burned in, so they can never drift from the video) and gets live
state over a WebSocket.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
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

from app.logic import (IDLE, IN_HAND, USAGE, UsageTracker, assign_phones, decode_pose,  # noqa: E402
                       dedupe_phones, match_pose)
from app.store import Store  # noqa: E402
from app.telegram import Alert, Telegram  # noqa: E402
from app.vlm import Scheduler, VlmClient  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.bench import Bench  # noqa: E402
from app.samples import SampleStore, should_keep  # noqa: E402
from app import server  # noqa: E402

log = logging.getLogger("phonewatch")

COLORS = {  # RGBA 0..1
    "person": (0.55, 0.62, 0.70, 0.9),
    IN_HAND: (1.0, 0.72, 0.1, 1.0),
    USAGE: (0.95, 0.15, 0.2, 1.0),
    "phone": (0.2, 0.75, 1.0, 1.0),
}
DET_GIE, PHONE_GIE, POSE_GIE = 1, 3, 2


def _same_box(a, b, tol=1.0) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class Camera:
    def __init__(self, idx, cfg):
        self.idx, self.name, self.stream = idx, cfg["name"], cfg["stream"]
        self.out_stream, self.alerts = cfg["out_stream"], bool(cfg.get("alerts", True))
        # vlm: false = video + boxes + YOLO only; this camera's people never use the shared VLM budget
        self.vlm = bool(cfg.get("vlm", True))
        self.tracker: UsageTracker | None = None    # YOLO phone-near-wrist judge (hint + shadow/fallback)
        self.vtracker: UsageTracker | None = None   # VLM judge (drives alerts)
        self.open_events: dict[tuple, dict] = {}    # (judge, track_id) -> {id, started_at}; worker thread only
        self.gate_seen: dict[int, float] = {}       # track_id -> last time FPI saw a phone on this person (VLM gate)
        self.boxes: dict[int, tuple] = {}           # track_id -> box in the current frame
        self.vlm_last: dict[int, tuple] = {}        # track_id -> (yes, t, answer)
        self.frames, self.fps, self._fps_t, self._fps_n = 0, 0.0, time.time(), 0
        self.last_frame_t = 0.0
        self.tracks_view: list[dict] = []
        self.people = 0
        self.phones = 0


class App:
    def __init__(self, cfg_path: str):
        # config.yaml = baseline; UI changes (data/settings.json) are merged on top
        self.settings = Settings(yaml.safe_load(Path(cfg_path).read_text()),
                                 os.environ.get("PW_SETTINGS", "data/settings.json"))
        self.cfg = self.settings.merged()
        r = self.cfg["rules"]
        # disabled cameras are not connected at all (indices stay contiguous: they are mux pad indices)
        self.cams = [Camera(i, c) for i, c in enumerate(c for c in self.cfg["cameras"] if c.get("enabled", True))]
        j = self.cfg.get("judge", {})
        self.judge_mode = j.get("mode", "yolo")            # "vlm" or "yolo"
        os.environ["PW_JUDGE"] = self.judge_mode           # Telegram /stats counts the alerting judge only
        for c in self.cams:
            c.tracker = UsageTracker(r["usage_seconds"], r["window_s"], r["on_ratio"], r["gap_s"], r["end_s"],
                                     handover_s=r.get("handover_s", 2.0))
            # VLM answers arrive at ~0.6-2 s spacing, not every frame -> wider window / gap
            c.vtracker = UsageTracker(r["usage_seconds"], j.get("window_s", 2.0), j.get("on_ratio", 0.5),
                                      j.get("gap_s", 2.0), r["end_s"], handover_s=r.get("handover_s", 2.0))
        self.vlm = VlmClient(j.get("url", "http://127.0.0.1:8765"), j.get("max_inflight", 2))
        self.sched = Scheduler(j.get("cold_s", 2.0), j.get("hot_s", 0.6))
        self.crop_margin, self.crop_max = j.get("crop_margin", 0.15), j.get("crop_max", 378)
        self._answers: dict[int, list] = {c.idx: [] for c in self.cams}
        # /api/trace: follow one live frame through every stage (armed by the API, filled by the probe)
        self.trace: dict | None = None
        self._alive = True
        st = self.cfg["storage"]
        Path(st["events_dir"]).mkdir(parents=True, exist_ok=True)
        self.store = Store(st["db"])
        self.tg = Telegram(self.store, self.cfg["alerting"]["max_alerts_per_hour"])
        self.bench = Bench("data/bench", j.get("url", "http://127.0.0.1:8765"))
        # training data: crops the VLM judged + its verdict; labelled in the Configurator / via feedback
        self.samples = SampleStore(st["db"], self.cfg.get("samples", {}).get("dir", "data/samples"))
        self._last_kept: dict = {}          # (camera_idx, track_id) -> (t, verdict) of the last kept sample
        self._sent_hint: dict = {}          # (camera_idx, track_id) -> YOLO/FPI rule reason when the crop was sent
        self.tg.on_feedback = self.on_feedback
        self._bench_pause = False          # live VLM checks pause while a bench run owns the VLM
        self._snap_req: dict | None = None  # /api/bench/snapshot: next frame of that camera -> bench items
        self.apply_live()
        self.W, self.H = self.cfg["video"]["width"], self.cfg["video"]["height"]
        self.started = time.time()
        self.loop = None
        self.pipeline = None
        # alert snapshots, DB writes and Telegram hand-off run here, never on the video thread
        self._jobs: queue.Queue = queue.Queue(maxsize=200)
        threading.Thread(target=self._worker, daemon=True, name="events").start()

    def apply_live(self):
        """Push the current self.cfg into the running objects (called at start and after UI changes)."""
        j, r = self.cfg["judge"], self.cfg["rules"]
        self.judge_mode = j.get("mode", "vlm")
        os.environ["PW_JUDGE"] = self.judge_mode
        for c in self.cams:
            for t, window, ratio, gap in ((c.tracker, r["window_s"], r["on_ratio"], r["gap_s"]),
                                         (c.vtracker, j["window_s"], j["on_ratio"], j["gap_s"])):
                t.usage_seconds, t.end_s = r["usage_seconds"], r["end_s"]
                t.window_s, t.on_ratio, t.gap_s = window, ratio, gap
        self.sched.cold_s, self.sched.hot_s = j["cold_s"], j["hot_s"]
        self.crop_margin, self.crop_max = j["crop_margin"], j["crop_max"]
        self.vlm.max_inflight = int(j["max_inflight"])
        self.vlm.question, self.vlm.max_tokens = j["prompt"], int(j["max_tokens"])
        self.tg.max_per_hour = int(self.cfg["alerting"]["max_alerts_per_hour"])

    def update_settings(self, changes: dict) -> dict:
        clean, restart = self.settings.update(changes)
        self.cfg = self.settings.merged()
        self.apply_live()
        log.info("settings changed: %s%s", clean, " (restart needed)" if restart else "")
        return {"applied": clean, "restart_needed": restart}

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
                             select_rtp_protocol=4, latency=v.get("jitter_ms", 100), cudadec_memtype=0,
                             drop_frame_interval=v.get("drop_frame_interval", 0))
            src.connect("pad-added", self._on_pad, mux.request_pad_simple(f"sink_{c.idx}"))
        det = self._make("nvinfer", "det", config_file_path="/app/models/config_det.txt")
        trk = self._make("nvtracker", "trk", tracker_width=960, tracker_height=544,
                         ll_lib_file="/opt/nvidia/deepstream/deepstream/lib/libnvds_nvmultiobjecttracker.so",
                         ll_config_file="/opt/nvidia/deepstream/deepstream/samples/configs/deepstream-app/"
                                        "config_tracker_NvDCF_perf.yml")
        phone = self._make("nvinfer", "phone", config_file_path="/app/models/config_phone.txt")
        pose = self._make("nvinfer", "pose", config_file_path="/app/models/config_pose.txt")
        conv = self._make("nvvideoconvert", "torgba", nvbuf_memory_type=3)
        caps = self._make("capsfilter", "rgba",
                          caps=Gst.Caps.from_string("video/x-raw(memory:NVMM), format=RGBA"))
        mux.link(det); det.link(trk); trk.link(phone); phone.link(pose)
        pose.link(conv); conv.link(caps)
        caps.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self._probe, None)
        demux = None
        if v.get("publish_annotated", True):
            demux = self._make("nvstreamdemux", "demux")
            caps.link(demux)
        else:
            sink = self._make("fakesink", "sink", sync=False)
            sink.set_property("async", False)
            caps.link(sink)

        for c in (self.cams if demux else []):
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
                if tm.unique_id == POSE_GIE:
                    layer = pyds.get_nvds_LayerInfo(tm, 0)
                    dims = layer.inferDims
                    shape = (dims.d[0], dims.d[1])
                    ptr = ctypes.cast(pyds.get_ptr(layer.buffer), ctypes.POINTER(ctypes.c_float))
                    raw = np.ctypeslib.as_array(ptr, shape=shape)
                    p = self.cfg["pose"]
                    # take the input size from the engine itself: a config.yaml value that
                    # disagrees with the engine silently misplaces every keypoint
                    try:
                        net = int(tm.network_info.width) or p["net_size"]
                    except AttributeError:
                        net = p["net_size"]
                    if net != p["net_size"] and not getattr(self, "_net_warned", False):
                        log.warning("pose engine input is %d but config says %d - using %d",
                                    net, p["net_size"], net)
                        self._net_warned = True
                    return decode_pose(raw, self.W, self.H, net, conf=p["conf"])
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

    def _submit_force(self, key, jpg, now) -> bool:
        """Trace only: wait (briefly) for a free VLM slot instead of skipping the person."""
        for _ in range(100):
            if self.vlm.submit(key, jpg, now):
                return True
            time.sleep(0.005)
        return False

    def _judge_is_vlm(self, now) -> bool:
        return self.judge_mode == "vlm" and self.vlm.healthy(now)

    def _drain_answers(self):
        while True:
            try:
                a = self.vlm.results.get_nowait()
            except Exception:
                return
            self._answers[a.key[0]].append(a)

    def _crop_jpeg(self, buf, fm, box):
        surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)       # RGBA view, no copy
        x1, y1, x2, y2 = box
        mx, my = (x2 - x1) * self.crop_margin, (y2 - y1) * self.crop_margin
        x1, y1 = max(0, int(x1 - mx)), max(0, int(y1 - my))
        x2, y2 = min(self.W, int(x2 + mx)), min(self.H, int(y2 + my))
        if x2 - x1 < 8 or y2 - y1 < 8:
            return None
        crop = cv2.cvtColor(np.ascontiguousarray(surf[y1:y2, x1:x2]), cv2.COLOR_RGBA2BGR)
        s = self.crop_max / max(crop.shape[:2])
        if abs(s - 1) > 0.02:     # always scale to crop_max: small far people are enlarged
            crop = cv2.resize(crop, (int(crop.shape[1] * s), int(crop.shape[0] * s)),
                              interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        ok, jpg = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
        return jpg.tobytes() if ok else None

    def _frame(self, buf, fm, cam: Camera, now, rules, det, min_area):
        cam.frames += 1; cam._fps_n += 1; cam.last_frame_t = now
        if now - cam._fps_t >= 2.0:
            cam.fps = cam._fps_n / (now - cam._fps_t); cam._fps_n = 0; cam._fps_t = now
        vlm_judge = self._judge_is_vlm(now)
        persons, phone_objs = [], []
        l_obj = fm.obj_meta_list
        while l_obj is not None:
            om = pyds.NvDsObjectMeta.cast(l_obj.data)
            r = om.rect_params
            box = (r.left, r.top, r.left + r.width, r.top + r.height)
            if om.unique_component_id == DET_GIE and om.class_id == det["person_class"]:
                persons.append((om, box))
            elif om.unique_component_id == PHONE_GIE and om.class_id == det["phone_class"]:
                phone_objs.append((om, box))
            l_obj = l_obj.next
        cam.boxes = {int(om.object_id): box for om, box in persons}
        tr_ = self.trace if (self.trace and self.trace["state"] == "armed"
                             and self.trace["camera"] == cam.name and persons) else None
        if tr_:
            t_probe = time.time()
            tr_.update(state="frame", frame=cam.frames, t_probe=t_probe,
                       t_mux=fm.ntp_timestamp / 1e9 if fm.ntp_timestamp else None,
                       people=[{"id": int(om.object_id), "box": [round(v) for v in b],
                                "det_conf": round(om.confidence, 2)} for om, b in persons])

        # ---- YOLO phone-near-wrist: hint for the scheduler + shadow / fallback judge
        pose_boxes, kpts = self._pose_for_frame(fm)
        phones = dedupe_phones([(b, om.confidence) for om, b in phone_objs])
        judged = [(om, box) for om, box in persons if (box[2] - box[0]) * (box[3] - box[1]) >= min_area]
        people = []
        for _, box in judged:
            j = match_pose(box, pose_boxes)
            people.append((box, kpts[j] if j >= 0 else None))
        checks = assign_phones(people, phones, self.cfg["pose"]["kp_conf"], rules["max_wrist_dist_sw"])
        hc_by_id = {}
        for (om, box), hc in zip(judged, checks):
            tid = int(om.object_id)
            hc_by_id[tid] = hc
            if tr_:
                for p_ in tr_["people"]:
                    if p_["id"] == tid:
                        p_["yolo_hint"] = hc.reason
            ph = phones[hc.phone_idx] if hc.in_hand else None
            for tr in cam.tracker.update(tid, hc.in_hand, now, box):
                self._transition(buf, fm, cam, tr, box, ph, "yolo", alert=not vlm_judge)
        for tr in cam.tracker.sweep(now):
            self._transition(buf, fm, cam, tr, None, None, "yolo", alert=not vlm_judge)

        # ---- VLM judge: apply answers that came back, then send the most overdue people
        self._drain_answers()
        for a in self._answers[cam.idx]:
            tid = a.key[1]
            self.sched.result(a.key, a.verdict, now)
            a.yolo_reason = self._sent_hint.pop(a.key, None)
            if a.verdict is None:
                continue
            cam.vlm_last[tid] = (a.verdict, a.t, a.answer)
            sc = self.cfg.get("samples", {})
            if sc.get("enabled", True) and a.jpeg and should_keep(
                    a.verdict, a.t, self._last_kept.get(a.key), sc.get("min_interval_s", 10.0),
                    sc.get("keep_no_rate", 0.08)):
                self._last_kept[a.key] = (a.t, a.verdict)
                try:
                    self._jobs.put_nowait((cam, a, None, None, None, a.t, "sample", False))
                except queue.Full:
                    pass
            tw = self.trace
            if tw and tw["state"] == "waiting" and tw["camera"] == cam.name and tid in tw.get("sent", {})                     and abs(a.t - tw["t_probe"]) < 0.5 and "answer" not in tw["sent"][tid]:
                snt = tw["sent"][tid]
                snt.update(answer=a.answer, verdict=a.verdict, vlm_ms=a.ms,
                           roundtrip_ms=round((time.time() - snt["t_sent"]) * 1000, 1))
            if a.verdict == "unknown":
                continue              # neither evidence for nor against; the scheduler re-checks soon
            for tr in cam.vtracker.update(tid, a.verdict == "yes", a.t, cam.boxes.get(tid)):
                self._transition(buf, fm, cam, tr, cam.boxes.get(tid), None, "vlm", alert=vlm_judge)
        self._answers[cam.idx] = []
        for tr in cam.vtracker.sweep(now):
            self._transition(buf, fm, cam, tr, None, None, "vlm", alert=vlm_judge)
        tw = self.trace
        if tw and tw["state"] == "waiting" and tw["camera"] == cam.name:
            snt = tw.get("sent", {})
            if snt and all("answer" in v for v in snt.values()):
                for tid, v in snt.items():
                    st = cam.vtracker.tracks.get(tid)
                    v["timer_state"] = st.state if st else IDLE
                    v["timer_s"] = round(cam.vtracker.duration(tid, now), 1)
                tw["t_done"] = time.time()
                tw["state"] = "done"
        snap = self._snap_req
        if snap and snap["camera"] == cam.name and not snap.get("done"):
            snap["done"] = True
            rgba = np.array(pyds.get_nvds_buf_surface(hash(buf), fm.batch_id), copy=True, order="C")
            boxes = [box for _, box in judged]
            try:
                self._jobs.put_nowait((cam, None, rgba, boxes, None, now, "snapshot", False))
            except queue.Full:
                snap["error"] = "busy"
        if self.judge_mode == "vlm" and not self._bench_pause and cam.vlm:
            # gate: the VLM only checks people where FPI sees a phone (held 2 s against flicker).
            # 415 labelled crops: false "yes" 318 -> 65 with this gate + the hands+screen prompt
            gate = self.cfg["judge"].get("gate", "fpi_phone")
            for om, _ in judged:
                hc = hc_by_id[int(om.object_id)]
                if (hc.in_hand if gate == "fpi_hand" else hc.reason != "no_phone"):
                    cam.gate_seen[int(om.object_id)] = now
            hold = self.cfg["judge"].get("gate_hold_s", 2.0)
            cands = [((cam.idx, int(om.object_id)), hc_by_id[int(om.object_id)].in_hand) for om, _ in judged
                     if gate == "off" or now - cam.gate_seen.get(int(om.object_id), -1e9) <= hold]
            picked = self.sched.pick(cands, now, self.vlm.free_slots())
            if tr_:
                # trace: send EVERY judged person in this frame, so the whole path is visible
                picked = [k for k, _ in cands if not self.sched.s.get(k) or not self.sched.s[k].inflight]
                tr_["t_sched"] = time.time()
            for key in picked:
                tc = time.time()
                jpg = self._crop_jpeg(buf, fm, cam.boxes[key[1]])
                if tr_ and jpg:
                    Path("data/trace").mkdir(parents=True, exist_ok=True)
                    Path(f"data/trace/crop_{key[1]}.jpg").write_bytes(jpg)
                    tr_.setdefault("sent", {})[key[1]] = {"crop_ms": round((time.time() - tc) * 1000, 1),
                                                          "jpeg_kb": round(len(jpg) / 1024, 1), "t_sent": time.time()}
                ok = jpg and (self.vlm.submit(key, jpg, now) if not tr_ else self._submit_force(key, jpg, now))
                if ok:
                    self.sched.sent(key, now)
                    self._sent_hint[key] = hc_by_id[key[1]].reason if key[1] in hc_by_id else None
            if tr_:
                tr_["state"] = "waiting"
            if cam.frames % 200 == 0:
                self.sched.prune(now)
                cam.vlm_last = {t: v for t, v in cam.vlm_last.items() if now - v[1] < 30}
                cam.gate_seen = {t: v for t, v in cam.gate_seen.items() if now - v < 30}

        # ---- drawing + UI
        active = cam.vtracker if vlm_judge else cam.tracker
        used = [phones[hc.phone_idx] for hc in checks if hc.in_hand]
        view = []
        for om, box in persons:
            tid = int(om.object_id)
            ts = active.tracks.get(tid)
            state = ts.state if ts else IDLE
            dur = active.duration(tid, now)
            last = cam.vlm_last.get(tid)
            self._style(om, state, dur, tid, last[0] == "yes" if last and now - last[1] < 5 else None)
            hc = hc_by_id.get(tid)
            ys = cam.tracker.tracks.get(tid)
            view.append({"id": tid, "state": state, "dur": round(dur, 1),
                         "box": [round(box[0] / self.W, 4), round(box[1] / self.H, 4),
                                 round(box[2] / self.W, 4), round(box[3] / self.H, 4)],
                         "h": round(box[3] - box[1]),
                         "vlm": None if not last else last[0],
                         "vlm_age": None if not last else round(now - last[1], 1),
                         "yolo_state": ys.state if ys else IDLE,
                         "reason": hc.reason if hc else "too_small"})
        for om, b in phone_objs:
            self._style_phone(om, any(_same_box(b, u) for u in used))
        cam.tracks_view, cam.people, cam.phones = view, len(persons), len(phones)
        if cam.frames % 4 == 0:          # ~5 Hz to the UI
            server.hub.publish({"type": "tracks", "camera": cam.name, "fps": round(cam.fps, 1),
                                "people": cam.people, "phones": cam.phones, "judge": "vlm" if vlm_judge else "yolo",
                                "tracks": view, "t": now})

    def _style(self, om, state, dur, tid, vlm_yes=None):
        rp, tp = om.rect_params, om.text_params
        tag = "" if vlm_yes is None else (" vlm:yes" if vlm_yes else "")
        if state == USAGE:
            col, width, label = COLORS[USAGE], 6, f"PHONE USE {dur:.1f}s"
        elif state == IN_HAND:
            col, width, label = COLORS[IN_HAND], 4, f"phone {dur:.1f}s{tag}"
        else:
            col, width, label = COLORS["person"], 2, f"#{tid}{tag}"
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
    @staticmethod
    def _encode(rgba, person_box, phone_box, label) -> bytes:
        img = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
        if person_box:
            x1, y1, x2, y2 = map(int, person_box)
            cv2.rectangle(img, (x1, y1), (x2, y2), (40, 40, 240), 6)
            cv2.putText(img, label, (x1, max(30, y1 - 12)), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (40, 40, 240), 3)
        if phone_box:
            x1, y1, x2, y2 = map(int, phone_box)
            cv2.rectangle(img, (x1 - 3, y1 - 3), (x2 + 3, y2 + 3), (255, 190, 50), 3)
        img = cv2.resize(img, (1600, int(1600 * img.shape[0] / img.shape[1])), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return jpg.tobytes() if ok else b""

    def _transition(self, buf, fm, cam: Camera, tr, person_box, phone_box, judge: str, alert: bool):
        """Runs on the video thread: copy only what is needed, the rest goes to the worker.

        judge = which judge produced it ("vlm" / "yolo"); alert = may it send Telegram
        (only the active judge does; the other is logged as shadow for comparison).
        """
        rgba = None
        if tr.kind == "usage_start":
            # one memcpy of the frame (~12 MB); drawing + JPEG encoding happen off-thread
            rgba = np.array(pyds.get_nvds_buf_surface(hash(buf), fm.batch_id), copy=True, order="C")
        try:
            self._jobs.put_nowait((cam, tr, rgba, person_box, phone_box, time.time(), judge, alert))
        except queue.Full:
            log.error("event queue full, dropping %s for %s", tr.kind, cam.name)

    def _worker(self):
        # single FIFO thread: start / handover / end of one episode are always handled in order
        while True:
            job = self._jobs.get()
            try:
                self._handle(*job)
            except Exception:
                log.exception("event worker failed on %s", job[1].kind)

    def _handle(self, cam: Camera, tr, rgba, person_box, phone_box, t, judge, alert):
        if judge == "sample":                          # tr is the VLM Answer
            j = self.cfg["judge"]
            self.samples.add(tr.t, cam.name, tr.key[1], tr.verdict, tr.answer, tr.ms,
                             j["prompt"], j["crop_margin"], j["crop_max"], tr.jpeg,
                             yolo_reason=getattr(tr, "yolo_reason", None))
            return
        if judge == "snapshot":                        # bench snapshot: person_box holds the list of boxes
            n = self.bench.add_snapshot(cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR), person_box, cam.name)
            if self._snap_req:
                self._snap_req["added"] = n
            return
        send = alert and cam.alerts and self.cfg["alerting"].get("telegram_enabled", True)
        if tr.kind == "usage_start":
            label = f"#{tr.track_id} phone {tr.duration:.1f}s" + (" (VLM)" if judge == "vlm" else "")
            jpeg = self._encode(rgba, person_box, phone_box, label)
            path = Path(self.cfg["storage"]["events_dir"]) / f"{cam.name}_{judge}_{int(t * 1000)}_{tr.track_id}.jpg"
            path.write_bytes(jpeg)
            eid = self.store.open_event(cam.name, tr.track_id, tr.started_at, str(path), judge)
            cam.open_events[(judge, tr.track_id)] = {"id": eid, "started_at": tr.started_at, "sent": send}
            log.info("USAGE START [%s%s] %s track=%d after %.1fs -> event %d (encode+db %.0f ms)",
                     judge, "" if alert else " shadow", cam.name, tr.track_id, tr.duration, eid,
                     (time.time() - t) * 1000)
            if send:
                self.tg.send_alert(Alert(eid, cam.name, tr.track_id, tr.started_at, tr.duration, jpeg))
            server.hub.publish({"type": "event", "camera": cam.name, "id": eid, "track_id": tr.track_id,
                                "judge": judge, "started_at": tr.started_at, "alerts": send, "t": time.time()})
        elif tr.kind == "handover":
            ev = cam.open_events.pop((judge, tr.old_id), None)
            log.info("HANDOVER [%s] %s track %d -> %d (timer %.1fs kept%s)", judge, cam.name, tr.old_id,
                     tr.track_id, tr.duration, f", event {ev['id']}" if ev else "")
            if ev:
                cam.open_events[(judge, tr.track_id)] = ev
        elif tr.kind == "usage_end":
            ev = cam.open_events.pop((judge, tr.track_id), None)
            if not ev:
                return
            ended = tr.started_at + tr.duration
            self.store.close_event(ev["id"], ended, tr.duration)
            log.info("USAGE END [%s] %s track=%d dur=%.1fs event %d", judge, cam.name, tr.track_id,
                     tr.duration, ev["id"])
            if ev.get("sent") and self.cfg["alerting"].get("send_end_message", True) \
                    and self.cfg["alerting"].get("telegram_enabled", True):
                self.tg.send_end(cam.name, tr.track_id, tr.started_at, ended, tr.duration)
            server.hub.publish({"type": "event_end", "camera": cam.name, "id": ev["id"],
                                "duration": round(tr.duration, 1)})

    # ------------------------------------------------------------------ housekeeping
    def on_feedback(self, event_id: int, kind: str, who: str = "") -> int:
        """✅/❌ on an incident (Telegram or dashboard) -> label that episode's crops."""
        ev = self.store.get(event_id)
        if not ev:
            return 0
        t1 = (ev.get("ended_at") or time.time()) + 1.0
        n = self.samples.propagate(ev["camera"], ev["track_id"], ev["started_at"] - 1.0, t1, kind, event_id)
        log.info("feedback %s on event %d by %s -> %d crop(s) labelled", kind, event_id, who or "?", n)
        return n

    def _purge(self):
        keep = self.cfg["storage"]["retention_days"] * 86400
        sc = self.cfg.get("samples", {})
        try:
            n = self.samples.purge(sc.get("max_gb", 20.0), sc.get("keep_days", 60))
            if n:
                log.info("samples: purged %d old unlabelled crops", n)
        except Exception:
            log.exception("sample purge failed")
        d = Path(self.cfg["storage"]["events_dir"])
        cut = time.time() - keep
        for f in d.glob("*.jpg"):
            try:
                if f.stat().st_mtime < cut:
                    f.unlink()
            except OSError:
                pass
        return True

    def _watchdog(self):
        """A camera can stall silently (no error, no EOS) and nvurisrcbin never reconnects:
        seen live - office1 delivered nothing for 15 min. Restarting the container is the
        reliable cure (docker restarts us in ~20 s)."""
        now = time.time()
        if now - self.started > 90:
            for c in self.cams:
                if c.last_frame_t and now - c.last_frame_t > 20:
                    log.error("WATCHDOG: %s has had no frame for %.0f s - exiting for a clean restart",
                              c.name, now - c.last_frame_t)
                    self.loop.quit()
                    return False
        return True

    def health(self):
        now = time.time()
        return {
            "status": "ok" if all(now - c.last_frame_t < 5 for c in self.cams) else "degraded",
            "uptime_s": round(now - self.started),
            "cameras": [{"name": c.name, "stream": c.stream, "out_stream": c.out_stream, "alerts": c.alerts,
                         "fps": round(c.fps, 1), "frames": c.frames, "people": c.people, "phones": c.phones,
                         "last_frame_age_s": round(now - c.last_frame_t, 2) if c.last_frame_t else None,
                         "active_usage": sum(1 for t in c.tracks_view if t["state"] == USAGE)}
                        for c in self.cams],
            "telegram": {"configured": self.tg.configured, "chats": len(self.tg.chat_ids),
                         "polling_alive": self.tg.polling_alive, "sent": self.tg.sent_count,
                         "last_error": self.tg.last_error},
            "event_queue": self._jobs.qsize(),
            "judge": {"mode": self.judge_mode, "active": "vlm" if self._judge_is_vlm(now) else "yolo",
                      "vlm": self.vlm.stats(), "scheduled_people": len(self.sched.s)},
            "rules": self.cfg["rules"],
        }

    def run(self):
        self.build()
        self.loop = GLib.MainLoop()
        server.start(self, self.cfg["api"]["port"])
        self.tg.start()
        GLib.timeout_add_seconds(3600, self._purge)
        GLib.timeout_add_seconds(5, self._watchdog)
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
