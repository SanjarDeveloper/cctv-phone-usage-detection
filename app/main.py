"""PhoneWatch-DS: DeepStream pipeline for real-time phone-usage detection.

  go2rtc RTSP x N -> nvurisrcbin (NVDEC) -> nvstreammux (batch N)
    -> nvinfer yolo26s@960 (person) -> nvtracker (NvDCF)
    -> nvinfer FPI yolo26s@640 on every PERSON CROP (phone; parent = that person)
    -> nvinfer yolo26s-pose@640 (raw tensor)
    -> nvvideoconvert RGBA  [probe: association, sightings, crop hand-off, overlay metadata]
    -> fakesink (UI plays raw go2rtc video and draws the boxes) | OSD + NVENC re-publish (optional)

Threads
  video (GStreamer probe)  cheap per-frame work only: metadata, association, pixel copies of the crops
                           the scheduler asked for, overlay publish. No JPEG, no HTTP, no disk.
  vlm-N (Verifier)         JPEG encode + POST /check, circuit breaker     -> results queue
  results                  applies verifier answers to the EpisodeManager (independent of frames)
  events                   persistence, alert images, Telegram outbox enqueue, UI events
  tg-send / tg-poll        outbox delivery, feedback buttons
  GLib timers              episode tick (0.25 s), watchdog (5 s), purge (1 h)

One authoritative EpisodeManager decides alerts (judge.mode "vlm": verifier answers; "yolo":
the detector rule). The other judge runs as a shadow for comparison and never alerts, except
judge.outage_policy "unverified", which lets the detector alert - clearly labelled UNVERIFIED -
while the verifier is down. Default "hold": no alerts, health says so.
"""
from __future__ import annotations

import ctypes
import json
import logging
import logging.handlers
import os
import queue
import signal
import sys
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import yaml

import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402
import pyds  # noqa: E402

from app.association import AMBIG, FAR, NEAR, NONE, UNSURE, PhoneDet, associate  # noqa: E402
from app.episodes import (ACTIVE, CANDIDATE, NEG, POS, UNK, EpisodeConfig,  # noqa: E402
                          EpisodeManager, Transition, alert_policy)
from app.logic import decode_pose, match_pose  # noqa: E402
from app.store import Store  # noqa: E402
from app.analytics.recorder import Recorder  # noqa: E402
from app.telegram import Alert, Telegram  # noqa: E402
from app.vlm import CropJob, Lat, Verifier  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.bench import Bench  # noqa: E402
from app.samples import SampleStore, should_keep  # noqa: E402
from app import server  # noqa: E402
from app.posture.service import FrameRef, PostureService  # noqa: E402
from app.posture.store import PostureStore  # noqa: E402
from app.streamhealth import epoch_change, fps_in_window, stream_state  # noqa: E402
from app.spatial.calibration import CalibrationStore, CameraCalibration  # noqa: E402
from app.spatial.service import SpatialService  # noqa: E402
from app.sleep_alerts import SleepNotifier  # noqa: E402
from app.spatial.service import parse_people_cameras  # noqa: E402
from app.zones.alerts import ZoneWorker, event_from_visit  # noqa: E402
from app.zones.engine import ZoneEngine  # noqa: E402
from app.zones.store import ZoneStore  # noqa: E402
from app.workspaces.store import WorkspaceStore  # noqa: E402
from app.workspaces.tracker import WorkspaceTracker, torso_points  # noqa: E402
from app.shifts.engine import ShiftEngine  # noqa: E402
from app.coverage import (  # noqa: E402
    CameraCoverageTracker, CoverageStore, REASON_HEALTHY, REASON_CONFIG_CHANGED,
    REASON_RECONNECTING, REASON_SHUTDOWN
)

log = logging.getLogger("phonewatch")
# compact JSON diagnostics (stats, stream epochs, watchdog) in data/logs/diag.jsonl: the docker log rotates within an
# hour because of GStreamer warning floods, this file keeps days of the app's own health history (5 MB x 4)
diag = logging.getLogger("phonewatch.diag")
diag.propagate = False


def _diag_file(path: str = "data/logs/diag.jsonl"):
    if diag.handlers:
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=4, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(message)s"))
        diag.addHandler(h)
        diag.setLevel(logging.INFO)
    except OSError:
        log.exception("diagnostics file unavailable")

COLORS = {"person": (0.55, 0.62, 0.70, 0.9), CANDIDATE: (1.0, 0.72, 0.1, 1.0),
          ACTIVE: (0.95, 0.15, 0.2, 1.0), "phone": (0.2, 0.75, 1.0, 1.0)}
DET_GIE, PHONE_GIE, POSE_GIE = 1, 3, 2
KIND_TO_VERDICT = {"pos": "yes", "neg": "no", "unk": "unknown"}
STREAM_GAP_S = 20.0         # no frame this long (= watchdog stall) is a stream discontinuity even without a reconnect
                            # signal; shorter jitter never changes the epoch
FPS_WINDOW_S = 5.0          # processed fps = frames in the last 5 s (0 when frames stop - never a stale value)


class Camera:
    def __init__(self, idx, cfg):
        self.idx, self.name, self.stream = idx, cfg["name"], cfg["stream"]
        self.out_stream, self.alerts = cfg["out_stream"], bool(cfg.get("alerts", True))
        self.vlm = bool(cfg.get("vlm", True))       # false: never uses the shared verifier budget
        self.frames = 0
        self._times: deque = deque(maxlen=400)     # monotonic arrival of processed frames (sliding-window fps)
        self.first_frame_mono = 0.0
        self.last_frame_mono = 0.0
        self.last_frame_wall = 0.0
        self.tracks_view: list[dict] = []
        self.people = self.phones = 0
        self.vlm_last: dict[int, tuple] = {}         # tid -> (label, capture_mono, answer)
        self.snap = None                             # (rgba, wall, mono) latest frame near a confirmation
        self.restarts = 0
        self.restart_mono = 0.0
        # stream epoch: +1 on every (re)connect - tracker ids and frame numbers restart with the stream, so
        # experimental layers (posture, identity) key everything by it; the phone episode manager is unaffected
        self.epoch = 0
        self.last_frame_num = -1
        self.reset_pending = False
        self.epoch_reasons: dict[str, int] = {}
        self.reconnect_warnings = 0
        self.coverage_tracker = CameraCoverageTracker(
            camera_id=self.name,
            site_id=cfg.get("site_id", "default"),
            stall_s=float(cfg.get("stall_s", 20.0))
        )

    def fps_now(self, now: float | None = None) -> float:
        """Frames processed in the last FPS_WINDOW_S - 0.0 as soon as frames stop (no stale value survives)."""
        return fps_in_window(self._times, time.monotonic() if now is None else now, self.first_frame_mono, FPS_WINDOW_S)

    @property
    def fps(self) -> float:
        return self.fps_now()

    def state(self, now: float, stall_s: float) -> str:
        return stream_state(now=now, first_frame=self.first_frame_mono, last_frame=self.last_frame_mono,
                            fps=self.fps_now(now), reconnecting=self.reset_pending, restarts=self.restarts,
                            restart_at=self.restart_mono, stall_s=stall_s)


def episode_cfg(e: dict, **over) -> EpisodeConfig:
    fields = EpisodeConfig.__dataclass_fields__
    return EpisodeConfig(**{k: v for k, v in {**e, **over}.items() if k in fields})


class App:
    def __init__(self, cfg_path: str):
        # config.yaml = baseline; UI changes (data/settings.json) are merged on top
        _diag_file()
        self.settings = Settings(yaml.safe_load(Path(cfg_path).read_text()),
                                 os.environ.get("PW_SETTINGS", "data/settings.json"))
        self.cfg = self.settings.merged()
        # disabled cameras are not connected at all (indices stay contiguous: they are mux pad indices)
        self.cams = [Camera(i, c) for i, c in enumerate(c for c in self.cfg["cameras"] if c.get("enabled", True))]
        j = self.cfg["judge"]
        self.mgr = EpisodeManager(episode_cfg(self.cfg["episode"]), name="vlm")
        # detector rule: evidence every frame, so it needs more negatives before a reset
        self.fpi = EpisodeManager(episode_cfg(self.cfg["episode"], **self.cfg.get("detector_rule", {})),
                                  session=self.mgr.session + "f", name="fpi")
        self.verifier = Verifier(j.get("url", "http://127.0.0.1:8765"), j)
        st = self.cfg["storage"]
        Path(st["events_dir"]).mkdir(parents=True, exist_ok=True)
        self.store = Store(st["db"])
        self.started_mono = time.monotonic()
        self.started = time.time()
        self.site_id = self.cfg.get("site_id", "default")
        self.coverage_store = CoverageStore(st["db"])
        self.coverage_store.reconcile_restart(
            site_id=self.site_id,
            current_session=self.mgr.session,
            restart_utc=self.started
        )
        for c in self.cams:
            c.coverage_tracker.site_id = self.site_id
        al = self.cfg["alerting"]
        self.shifts = ShiftEngine(storage_path=st.get("shifts_path", "data/shifts.json"))
        self.tg = Telegram(self.store, al["max_alerts_per_hour"], public_url=self.cfg.get("public_url", ""),
                           lang=al.get("language", "en"))
        self.tg.on_delivered = self._on_delivered
        self.bench = Bench("data/bench", self.verifier.bench)
        # training data: crops the VLM judged + its verdict; labelled in the Configurator / via feedback
        self.samples = SampleStore(st["db"], self.cfg.get("samples", {}).get("dir", "data/samples"))
        self._last_kept: dict = {}
        self.tg.on_feedback = self.on_feedback
        self._snap_req: dict | None = None
        self.W, self.H = self.cfg["video"]["width"], self.cfg["video"]["height"]
        self.loop = None
        self.pipeline = None
        self.lat = {k: Lat() for k in ("probe_ms", "frame_age_ms", "result_age_ms", "decide_ms", "persist_ms",
                                       "enqueue_ms", "telegram_ack_ms")}
        self.counts = {"stale_results": 0, "failed_results": 0, "event_queue_full": 0, "worker_errors": 0,
                       "held_alerts": 0, "unverified_alerts": 0}
        self._ep_db: dict[str, dict] = {}            # episode id -> {"db": event id, "sent": bool, ...}
        # EXPERIMENTAL possible-sleeping-posture analysis (dashboard only): own thread, own tables, no Telegram.
        # Any failure here leaves it disabled - it can never stop detection from starting.
        self.posture = None
        try:
            self.posture = PostureService(self.cfg.get("sleep_posture", {}),
                                          PostureStore(st["db"], self.cfg.get("sleep_posture", {}).get("image_dir",
                                                                                                     "data/posture")),
                                          publish=server.hub.publish)
        except Exception:
            log.exception("sleep_posture disabled: configuration or storage error")
        # Telegram alerts for possible-sleeping-posture events: a separate notifier OUTSIDE app/posture (that package
        # never imports Telegram); it only reads new rows and enqueues them as their own outbox kind
        self.sleep_notifier = None
        if self.posture is not None:
            try:
                self.sleep_notifier = SleepNotifier(self.posture.store, lambda: self.cfg.get("sleep_alerts") or {},
                                                    self.tg, server.hub.publish).start()
            except Exception:
                log.exception("sleep alerts disabled")
        self.reid = self._make_reid()                # same-day anonymous re-identification: SHADOW, off by default
        # spatial layer (one calibration per camera) + danger zones: own worker, own outbox kind, dashboard-only by
        # default; any failure leaves them off and never stops detection (docs/SPATIAL.md, docs/ZONES.md)
        self.spatial = self.zones = self.zone_worker = None
        self._spatial_pub: dict[str, float] = {}
        try:
            zc = self.cfg.get("zones") or {}
            self.calib_store = CalibrationStore(st["db"], "data/calib")
            self.zone_store = ZoneStore(st["db"], zc.get("image_dir", "data/zones"))
            self._import_legacy_alignments()
            self.spatial = SpatialService(self.calib_store, self.W, self.H, self.cfg.get("spatial") or {})
            self.zones = ZoneEngine(self.zone_store.load([c.name for c in self.cams]), zc)
            self.spatial.room = (self.zones.zs.room.width_m, self.zones.zs.room.depth_m)
            n = self.zone_store.reconcile_open()
            if n:
                log.info("danger zones: %d visit(s) left open by the previous process closed as 'restart'", n)
            self.zone_worker = ZoneWorker(self.zone_store, lambda: self.cfg.get("zones") or {}, self.tg,
                                          server.hub.publish).start()
            if self.reid is not None:
                self.reid.spatial = self.spatial          # identity geometry uses the same calibration layer
        except Exception:
            self.spatial = self.zones = self.zone_worker = None
            log.exception("spatial / danger zones disabled: storage or configuration error")
        # per-desk workspace occupancy (desk zones; dashboard only, docs/WORKSPACES.md) - failure never stops detection
        self.workspaces = self.workspace_store = None
        self._ws_diag: dict[str, float] = {}
        try:
            self.workspace_store = WorkspaceStore(st["db"])
            self.workspaces = WorkspaceTracker(self.cfg.get("workspaces") or {}, self.workspace_store.add)
            if self.zones is not None:
                self.workspaces.set_desks(self.zones.zs.zones, time.time())
        except Exception:
            self.workspaces = self.workspace_store = None
            log.exception("workspaces disabled: storage or configuration error")
        self.apply_live()
        # alert snapshots, DB writes and Telegram hand-off run here, never on the video thread
        self._jobs: queue.Queue = queue.Queue(maxsize=500)
        threading.Thread(target=self._worker, daemon=True, name="events").start()
        threading.Thread(target=self._results_loop, daemon=True, name="results").start()

    @property
    def judge_mode(self) -> str:
        return self.cfg["judge"].get("mode", "vlm")

    @property
    def phone_enabled(self) -> bool:
        """Settings / assistant switch: off = no phone verification, no phone episodes or alerts (tracking, posture,
        identity and zones keep running). Open episodes end by their normal timeout."""
        return bool((self.cfg.get("phone") or {}).get("enabled", True))

    def apply_live(self):
        """Push the current self.cfg into the running objects (called at start and after UI changes)."""
        os.environ["PW_JUDGE"] = self.judge_mode
        e = self.cfg["episode"]
        self.mgr.cfg = episode_cfg(e)
        self.fpi.cfg = episode_cfg(e, **self.cfg.get("detector_rule", {}))
        self.verifier.apply(self.cfg["judge"])
        self.tg.max_per_hour = int(self.cfg["alerting"]["max_alerts_per_hour"])
        if self.posture is not None:
            try:
                self.posture.configure(self.cfg.get("sleep_posture", {}))
            except Exception as e:
                log.error("sleep_posture settings rejected: %s", e)
        if getattr(self, "zones", None) is not None:
            self.zones.configure(self.cfg.get("zones") or {})
        if getattr(self, "spatial", None) is not None:
            self.spatial.configure(self.cfg.get("spatial") or {})
        reid = getattr(self, "reid", None)
        if reid is not None:                         # live identity switches (Settings); read by the next step()
            eng = (self.cfg.get("reid") or {}).get("engine") or {}
            with reid.engine.lock:
                reid.engine.cfg.appearance_auto_confirm = bool(eng.get("appearance_auto_confirm", False))
                reid.engine.cfg.app_confirm = min(0.95, max(0.6, float(eng.get("app_confirm", 0.75))))
            log.info("identity: automatic cross-camera merge %s (min similarity %.2f)",
                     "ON (experimental)" if reid.engine.cfg.appearance_auto_confirm else "off",
                     reid.engine.cfg.app_confirm)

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
        self.mux = mux
        for c in self.cams:
            self._add_source(c, f"src{c.idx}", mux.request_pad_simple(f"sink_{c.idx}"))
        det = self._make("nvinfer", "det", config_file_path="/app/models/config_det.txt",
                         interval=int(v.get("det_interval", 0)))
        trk = self._make("nvtracker", "trk", tracker_width=960, tracker_height=544,
                         ll_lib_file="/opt/nvidia/deepstream/deepstream/lib/libnvds_nvmultiobjecttracker.so",
                         ll_config_file="/opt/nvidia/deepstream/deepstream/samples/configs/deepstream-app/"
                                        "config_tracker_NvDCF_perf.yml")
        # the phone stage must run on every processed frame: a skipped frame would look like "no phone"
        phone = self._make("nvinfer", "phone", config_file_path="/app/models/config_phone.txt")
        pose = self._make("nvinfer", "pose", config_file_path="/app/models/config_pose.txt",
                          interval=int(v.get("pose_interval", 0)))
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

    def _add_source(self, c, name: str, mux_pad):
        v = self.cfg["video"]
        src = self._make("nvurisrcbin", name, uri=f"{self.cfg['go2rtc']['rtsp']}/{c.stream}", rtsp_reconnect_interval=5,
                         select_rtp_protocol=4, latency=v.get("jitter_ms", 100), cudadec_memtype=0,
                         drop_frame_interval=v.get("drop_frame_interval", 0))
        src.connect("pad-added", self._on_pad, mux_pad)
        c.src_name = name
        return src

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
            # a camera / go2rtc hiccup is handled by nvurisrcbin reconnect / the watchdog; anything else is fatal
            if not src.startswith("src") and not src.startswith("sink"):          # src1 / src1_r3 (rebuilt)
                self.loop.quit()
        elif t == Gst.MessageType.WARNING:
            w, _ = msg.parse_warning()
            name = msg.src.get_name() if msg.src else "?"
            log.warning("GST WARN from %s: %s", name, w)
            # nvurisrcbin reconnecting on its own: the next frame of that camera starts a new stream epoch
            base = name.split("_")[0]
            if "reconnection" in str(w).lower() and base.startswith("src") and base[3:].isdigit():
                idx = int(base[3:])
                if 0 <= idx < len(self.cams):
                    self.cams[idx].reset_pending = True
                    self.cams[idx].reconnect_warnings += 1
        elif t == Gst.MessageType.EOS:
            log.error("EOS - quitting so the container restarts")
            self.loop.quit()
        return True

    # ------------------------------------------------------------------ per-batch logic (video thread)
    def _pose_for_frame(self, frame_meta):
        l_user = frame_meta.frame_user_meta_list
        while l_user is not None:
            um = pyds.NvDsUserMeta.cast(l_user.data)
            if um.base_meta.meta_type == pyds.NvDsMetaType.NVDSINFER_TENSOR_OUTPUT_META:
                tm = pyds.NvDsInferTensorMeta.cast(um.user_meta_data)
                if tm.unique_id == POSE_GIE:
                    layer = pyds.get_nvds_LayerInfo(tm, 0)
                    dims = layer.inferDims
                    ptr = ctypes.cast(pyds.get_ptr(layer.buffer), ctypes.POINTER(ctypes.c_float))
                    raw = np.ctypeslib.as_array(ptr, shape=(dims.d[0], dims.d[1]))
                    p = self.cfg["pose"]
                    try:        # the engine's own input size: a disagreeing config misplaces every keypoint
                        net = int(tm.network_info.width) or p["net_size"]
                    except AttributeError:
                        net = p["net_size"]
                    return decode_pose(raw, self.W, self.H, net, conf=p["conf"])
            l_user = l_user.next
        return None                                  # pose not run on this frame (interval) - NOT "no pose"

    def _probe(self, pad, info, _):
        buf = info.get_buffer()
        if not buf:
            return Gst.PadProbeReturn.OK
        batch = pyds.gst_buffer_get_nvds_batch_meta(hash(buf))
        l_frame = batch.frame_meta_list
        while l_frame is not None:
            fm = pyds.NvDsFrameMeta.cast(l_frame.data)
            cam = self.cams[fm.pad_index]
            t0 = time.perf_counter()
            try:
                self._frame(buf, fm, cam)
            except Exception:
                log.exception("probe error on %s", cam.name)
            self.lat["probe_ms"].add((time.perf_counter() - t0) * 1000)
            l_frame = l_frame.next
        return Gst.PadProbeReturn.OK

    @staticmethod
    def _parent_id(om):
        try:
            p = om.parent
            if p is not None and p.unique_component_id == DET_GIE:
                return int(p.object_id)
        except Exception:
            pass
        return None

    def _frame(self, buf, fm, cam: Camera):
        mono, wall = time.monotonic(), time.time()
        fnum = int(fm.frame_num)
        why = epoch_change(reset_pending=cam.reset_pending, frame_num=fnum, last_frame_num=cam.last_frame_num,
                           gap_s=mono - cam.last_frame_mono, gap_limit_s=STREAM_GAP_S)
        if why:
            self._new_epoch(cam, why)
        cam.last_frame_num = fnum
        cam.frames += 1
        cam._times.append(mono)
        if not cam.first_frame_mono:
            cam.first_frame_mono = mono
            log.info("%s: first frame", cam.name)
        cam.last_frame_mono, cam.last_frame_wall = mono, wall
        if hasattr(cam, "coverage_tracker"):
            cam.coverage_tracker.record_frame(frame_seq=fnum, now_mono=mono, now_utc=wall)
        frame_ts = fm.ntp_timestamp / 1e9 if fm.ntp_timestamp else None
        if frame_ts:
            self.lat["frame_age_ms"].add((wall - frame_ts) * 1000)
        det, rules = self.cfg["detector"], self.cfg["rules"]
        min_area = rules["min_person_area"] * self.W * self.H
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
        judged = {int(om.object_id): box for om, box in persons
                  if (box[2] - box[0]) * (box[3] - box[1]) >= min_area}

        # ---- identity: every visible person gets its (camera, session, id, generation) key
        keys = {tid: self.mgr.sighting(cam.idx, tid, box, mono) for tid, box in judged.items()}
        fkeys = {tid: self.fpi.sighting(cam.idx, tid, box, mono) for tid, box in judged.items()}

        # ---- phone -> person association (parent metadata first, wrists as support)
        pose = self._pose_for_frame(fm)
        kp = {}
        if pose is not None:
            pose_boxes, kpts = pose
            for tid, box in judged.items():
                j = match_pose(box, pose_boxes)
                kp[tid] = kpts[j] if j >= 0 else None
        rlabels = self._reid_frame(buf, fm, cam, judged, keys, kp, frame_ts, wall, mono) if self.reid else {}
        detb = {int(om.object_id): float(om.confidence) >= 0 for om, _ in persons}   # tracker-only boxes: conf < 0
        zview = self._spatial_frame(buf, fm, cam, judged, keys, kp, detb, pose is not None, rlabels, mono, wall) \
            if self.spatial is not None else {}
        dets = [PhoneDet(b, float(om.confidence), self._parent_id(om)) for om, b in phone_objs]
        ev = associate(judged, kp, dets, self.cfg["pose"]["kp_conf"], rules["max_wrist_dist_sw"])
        if self.posture is not None and self.posture.enabled:
            self._posture_offer(buf, fm, cam, FrameRef(fnum, int(buf.pts), mono), judged, kp, ev, pose is not None)

        phone_on = self.phone_enabled
        # ---- detector rule (authoritative in judge.mode "yolo", otherwise shadow)
        for tid, e in (ev.items() if phone_on else ()):
            # pose skipped on this frame (pose_interval) -> a phone owner is UNSURE, never NEG
            kind = POS if e.level == NEAR else UNK if e.level in (UNSURE, AMBIG) else NEG
            trs = self.fpi.observe(fkeys[tid], kind, mono, wall)
            if trs:
                if any(t.kind == "alert" for t in trs) and self._fpi_authoritative():
                    self._snapshot(buf, fm, cam, mono, wall, force=True)
                self._on_transitions(trs, "fpi")

        # ---- verifier scheduling: copy pixels only for people the scheduler wants now
        if phone_on and self.judge_mode == "vlm" and cam.vlm:
            self._schedule(buf, fm, cam, judged, keys, ev, mono, wall, frame_ts)

        # ---- alert snapshot kept fresh while someone is close to confirmation
        need = any(ep.camera == cam.idx and (ep.state == ACTIVE or ep.credit >= self.mgr.cfg.usage_s - 1.5)
                   for ep in self.mgr.episodes())
        if need:
            self._snapshot(buf, fm, cam, mono, wall)
        snap = self._snap_req
        if snap and snap["camera"] == cam.name and not snap.get("done"):
            snap["done"] = True
            rgba = np.array(pyds.get_nvds_buf_surface(hash(buf), fm.batch_id), copy=True, order="C")
            try:
                self._jobs.put_nowait(("snapshot", cam, rgba, list(judged.values())))
            except queue.Full:
                snap["error"] = "busy"

        # ---- overlay metadata, every processed frame
        auth = self.mgr if self.judge_mode == "vlm" else self.fpi
        kpc = self.cfg["pose"].get("kp_conf", 0.3)
        torso = {tid: torso_points(box, kp.get(tid), self.W, self.H, kpc) for tid, box in judged.items()
                 if detb.get(tid, True)} if pose is not None else {}
        # ^ pose not run on this frame: no desk evidence at all; tracker-only (shadow) boxes are never desk evidence
        view = []
        for om, box in persons:
            tid = int(om.object_id)
            k = (keys if auth is self.mgr else fkeys).get(tid)
            epi = auth.episode_of(k) if k else None
            e = ev.get(tid)
            last = cam.vlm_last.get(tid)
            fresh = last if last and mono - last[1] < 3.0 else None
            state = epi.state if epi else "idle"
            self._style(om, state, epi.credit if epi else 0.0, tid)
            view.append({"id": tid, "state": state, "ep": epi.id if epi else None,
                         "credit": round(epi.credit, 1) if epi else 0.0,
                         "use": round(epi.active_use_s, 1) if epi else 0.0,
                         "box": [round(box[0] / self.W, 4), round(box[1] / self.H, 4),
                                 round(box[2] / self.W, 4), round(box[3] / self.H, 4)],
                         "evidence": e.level if e else "too_small",
                         "vlm": fresh[0] if fresh else None,
                         "vlm_age": round(mono - fresh[1], 1) if fresh else None,
                         "person": rlabels.get(tid), "zone": zview.get(tid),
                         "torso": [[round(x, 4), round(y, 4)] for x, y in torso[tid][0]] if tid in torso else None,
                         "torso_src": torso[tid][1] if tid in torso else None})
        used = [e.phone_box for e in ev.values() if e.level == NEAR]
        for om, b in phone_objs:
            self._style_phone(om, any(u == b or u == tuple(float(x) for x in b) for u in used))
        cam.tracks_view, cam.people, cam.phones = view, len(persons), len(phone_objs)
        if self.workspaces is not None and pose is not None and cam.name in self.workspaces.cameras:
            self._workspace_frame(cam, view, torso, wall)
        owners = {e.phone_box: tid for tid, e in ev.items() if e.phone_box is not None and e.has_phone}
        phones_view = []
        for om, b in phone_objs:
            bb = tuple(float(x) for x in b)
            owner = next((t for pb, t in owners.items() if abs(pb[0] - bb[0]) < 2 and abs(pb[1] - bb[1]) < 2), None)
            phones_view.append({"box": [round(bb[0] / self.W, 4), round(bb[1] / self.H, 4),
                                        round(bb[2] / self.W, 4), round(bb[3] / self.H, 4)],
                                "owner": owner, "in_hand": owner is not None and ev[owner].level == NEAR})
        server.hub.publish({"type": "tracks", "camera": cam.name, "fps": round(cam.fps, 1),
                            "people": cam.people, "phones": cam.phones, "t": wall, "frame_ts": frame_ts,
                            "frame": cam.frames, "epoch": cam.epoch, "tracks": view, "phone_boxes": phones_view[:40]})
        if hasattr(cam, "coverage_tracker"):
            cam.coverage_tracker.update_module("phone", "healthy", REASON_HEALTHY, now_mono=mono, now_utc=wall)

    def _workspace_frame(self, cam, view, torso, wall):
        try:
            sleep = {t["id"] for m in (self.posture.view() if self.posture is not None else [])
                     if m.get("camera") == cam.name for t in m.get("tracks", [])
                     if t.get("state") == "possible_sleeping_posture"}
            people = [(v["id"], torso[v["id"]][0], v["state"] == ACTIVE, v["id"] in sleep, torso[v["id"]][2])
                      for v in view if v["id"] in torso]
            self.workspaces.update(cam.name, people, wall)
            if wall - self._ws_diag.get(cam.name, 0.0) >= 30:          # evidence trail for checking desk decisions
                self._ws_diag[cam.name] = wall
                diag.info(json.dumps({"event": "workspaces", "camera": cam.name, "t": round(wall, 1),
                                      "desks": [{"id": d["id"], "label": d["label"], "occ": d["occupants"]}
                                                for d in self.workspaces.view(cam.name)],
                                      "people": [{"id": p[0], "src": torso[p[0]][1],
                                                  "pts": [[round(x, 3), round(y, 3)] for x, y in p[1]]}
                                                 for p in people]}))
        except Exception:
            self.counts["workspace_errors"] = self.counts.get("workspace_errors", 0) + 1
            if self.counts["workspace_errors"] in (1, 100, 10000):
                log.exception("workspace hook failed (%d) - detection unaffected", self.counts["workspace_errors"])

    def _new_epoch(self, cam: Camera, why: str):
        """The camera's stream restarted: experimental layers must not carry tracker-id state across it."""
        cam.epoch += 1
        cam.reset_pending = False
        if hasattr(cam, "coverage_tracker"):
            cam.coverage_tracker.stream_epoch = cam.epoch
        cam.epoch_reasons[why] = cam.epoch_reasons.get(why, 0) + 1
        log.info("%s: stream epoch %d (%s)", cam.name, cam.epoch, why)
        diag.info(json.dumps({"event": "stream_epoch", "camera": cam.name, "epoch": cam.epoch, "why": why}))
        for layer in (self.posture, getattr(self, "reid", None), getattr(self, "zones", None),
                      getattr(self, "spatial", None)):
            if layer is not None:
                try:
                    layer.camera_reset(cam.name)
                except Exception:
                    self.counts["epoch_hook_errors"] = self.counts.get("epoch_hook_errors", 0) + 1

    def _spatial_frame(self, buf, fm, cam, judged, keys, kp, detb, pose_ran, rlabels, mono, wall) -> dict:
        """Video thread: observations (arithmetic), zone state machine (dict updates), non-blocking admission of
        qualified / ended visits to the zone worker; a half-size frame is copied only when something is admitted."""
        try:
            t0 = time.perf_counter()
            people = [(tid, keys[tid].gen, box, kp.get(tid), detb.get(tid, True)) for tid, box in judged.items()]
            obs = self.spatial.frame(cam.name, self.mgr.session, cam.epoch, int(fm.frame_num), mono, wall, people,
                                     pose_ran, rlabels)
            view = {}
            if self.zones is not None:
                for o in obs:
                    self.zones.observe(o, mono)
                pend = [v for v in self.zones.pending() if v.key[0][0] == cam.name]
                if pend:
                    surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)
                    rgba = np.array(surf[::2, ::2], copy=True, order="C")
                    zmap = {z.id: z for z in self.zones.zs.zones}
                    cal = (self.spatial.cals.get(cam.name) or {}).get("validated")
                    for v in pend:
                        z = zmap.get(v.zone_id)
                        if z is not None and self.zone_worker.offer(("qualified", event_from_visit(v, z, cal, {}), rgba)):
                            self.zones.ack(v)
                for v, reason, ew in self.zones.take_ended():
                    o = v.last_obs
                    item = ("ended", {"event_key": v.id, "camera": o.camera, "reason": reason, "ended_at": ew,
                                      "last_supported_at": o.wall})
                    if not self.zone_worker.offer(item):
                        self.zones.ended.append((v, reason, ew))        # retried next frame, counted as overflow
                for (okey, zid), vv in list(self.zones.visits.items()):
                    if okey[0] == cam.name:
                        view.setdefault(okey[3], {"zones": [], "states": []})
                        view[okey[3]]["zones"].append(zid)
                        view[okey[3]]["states"].append(vv.state)
                for (okey, zid), pz in list(self.zones.possible.items()):
                    if okey[0] == cam.name:
                        view.setdefault(okey[3], {"zones": [], "states": []})
                        view[okey[3]]["zones"].append(zid)
                        view[okey[3]]["states"].append("possible_estimated")
            shown = parse_people_cameras((self.cfg.get("spatial") or {}).get("people_cameras", "all"))
            if (shown is None or cam.name.lower() in shown) and mono - self._spatial_pub.get(cam.name, 0.0) >= 0.2:   # <= 5 Hz per camera to the twin
                self._spatial_pub[cam.name] = mono
                pv = self.spatial.view(obs)
                pose = {t["id"]: t["state"] for m in (self.posture.view() if self.posture is not None else [])
                        if m.get("camera") == cam.name for t in m.get("tracks", [])}
                for p in pv:                                               # what the detectors say about this person now
                    k = keys.get(p["tid"])
                    ep = self.mgr.episode_of(k) if k is not None else None
                    p["phone"] = ep.state if ep is not None and ep.state in (ACTIVE, CANDIDATE) else None
                    p["rest"] = pose.get(p["tid"]) if pose.get(p["tid"]) in ("possible_sleeping_posture", "recovering") else None
                server.hub.publish({"type": "spatial", "camera": cam.name, "t": wall, "epoch": cam.epoch,
                                    "frame": int(fm.frame_num), "people": pv})
            self.lat.setdefault("spatial_ms", Lat()).add((time.perf_counter() - t0) * 1000)
            if hasattr(cam, "coverage_tracker"):
                cam.coverage_tracker.update_module("zones", "healthy", REASON_HEALTHY, now_mono=mono, now_utc=wall)
            return view
        except Exception:
            self.counts["zone_errors"] = self.counts.get("zone_errors", 0) + 1
            if self.counts["zone_errors"] in (1, 100, 10000):
                log.exception("spatial / zone hook failed (%d) - detection unaffected", self.counts["zone_errors"])
            return {}

    def _import_legacy_alignments(self):
        """The previous release stored click-alignments inside the twin: keep them as APPROXIMATE preview only."""
        have = self.calib_store.active()
        for cam, a in self.zone_store.legacy_alignments().items():
            if cam in have or len(a.get("img_pts") or []) < 4:
                continue
            c = CameraCalibration(cam, "approximate", 0, {"src_w": self.W, "src_h": self.H, "dst_w": self.W,
                                                          "dst_h": self.H}, a["img_pts"], a["floor_pts"]).fit()
            self.calib_store.save(c, "migration")
            log.info("spatial: imported the old %s alignment as an APPROXIMATE preview (not used for monitoring)", cam)

    def _posture_offer(self, buf, fm, cam, frame, judged, kp, ev, pose_ran):
        """Hand the pose observations to the posture worker (dict/array copies only; never blocks, never raises)."""
        try:
            self.posture.offer(cam.name, frame, judged, kp, {t for t, e in ev.items() if e.level == NEAR}, pose_ran)
            want = self.posture.crop_wanted(cam.name)
            if want:                                  # one evidence image per QUALIFIED event, encoded off-thread
                surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)
                for tid in want:
                    if tid in judged:
                        t0 = time.perf_counter()
                        x1, y1, x2, y2 = (int(v) for v in judged[tid])
                        roi = np.array(surf[max(0, y1):min(self.H, y2), max(0, x1):min(self.W, x2)], copy=True, order="C")
                        self.posture.give_crop(cam.name, tid, roi, judged[tid], frame.number, frame.mono,
                                               (time.perf_counter() - t0) * 1000)
            if hasattr(cam, "coverage_tracker"):
                cam.coverage_tracker.update_module("posture", "healthy", REASON_HEALTHY, now_mono=frame.mono, now_utc=time.time())
        except Exception:
            self.counts["posture_hook_errors"] = self.counts.get("posture_hook_errors", 0) + 1

    # ------------------------------------------------------------------ global identity (SHADOW / dashboard, docs/REID.md)
    def _make_reid(self):
        r = self.cfg.get("reid") or {}
        if not r.get("enabled"):
            return None
        try:
            from app.reid.embedder import HttpEmbedder
            from app.reid.runtime import ReidRuntime
            from app.reid.store import ReidStore
            store = ReidStore(r.get("db", "data/reid.db"), model=r.get("model", "osnet_x0_25_msmt17"),
                              gallery_grace_h=float(r.get("gallery_grace_h", 2)), keep_days=int(r.get("keep_days", 30)))
            store.encoder_sha = str(r.get("model_sha256", ""))
            embed = HttpEmbedder(r.get("url", "http://127.0.0.1:8768/embed"), r.get("key_file"))
            rt = ReidRuntime(r, self.W, self.H, embed=embed, store=store)
            self.counts["reid_errors"] = 0
            self.lat["reid_copy_ms"] = Lat()
            log.info("global identity ENABLED (%s): calibration %s", "dashboard" if rt.dashboard else "shadow",
                     rt.health().get("calibration"))
            return rt
        except Exception:
            log.exception("re-identification could not start - continuing without it")
            return None

    def _reid_frame(self, buf, fm, cam, judged, keys, kp, frame_ts, wall, mono) -> dict:
        """Never raises: re-identification is shadow-only and must not affect detection."""
        try:
            people = [(tid, keys[tid].gen, box, kp.get(tid)) for tid, box in judged.items()]
            labels, want = self.reid.frame(cam.name, self.mgr.session, cam.epoch, frame_ts or wall, wall, people,
                                           self.cfg["pose"]["kp_conf"])
            if want or self.reid.wants_movement_check(cam.name, mono):
                surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)      # RGBA view, no copy
                for tid, key, q in want[:4]:                                  # bounded copies per frame
                    x1, y1, x2, y2 = (int(v) for v in judged[tid])
                    X1, Y1, X2, Y2 = max(0, x1), max(0, y1), min(self.W, x2), min(self.H, y2)
                    if X2 - X1 >= 16 and Y2 - Y1 >= 32:
                        # an OWNED copy: the buffer is released when the probe returns
                        t0 = time.perf_counter()
                        self.reid.offer(key, cam.name, frame_ts or wall, np.array(surf[Y1:Y2, X1:X2], copy=True), q)
                        self.lat["reid_copy_ms"].add((time.perf_counter() - t0) * 1000)
                if cam.name in self.reid.health_by_cam and self.reid._last_move_check.get(cam.name) == mono:
                    small = np.array(surf[::12, ::12, 1], copy=True)          # green channel, 192 x 108
                    threading.Thread(target=self.reid.check_movement, args=(cam.name, small), daemon=True).start()
            # labels always travel with the frame; the WebSocket hub strips them for non-superadmins
            if hasattr(cam, "coverage_tracker"):
                cam.coverage_tracker.update_module("reid", "healthy", REASON_HEALTHY, now_mono=mono, now_utc=wall)
            return {tid: v for tid, v in labels.items() if v}
        except Exception:
            self.counts["reid_errors"] = self.counts.get("reid_errors", 0) + 1
            if self.counts["reid_errors"] in (1, 100, 10000):
                log.exception("re-identification frame hook failed (%d) - detection unaffected", self.counts["reid_errors"])
            return {}

    def _schedule(self, buf, fm, cam, judged, keys, ev, mono, wall, frame_ts):
        surf = None
        m = float(self.cfg["judge"].get("crop_margin", 0.3))
        for tid, box in judged.items():
            key = keys[tid]
            ep = self.mgr.episode_of(key)
            e = ev[tid]
            cls = ("confirm" if ep else "new" if e.level in (NEAR, UNSURE, AMBIG) else
                   "far" if e.level == FAR else "discovery")
            if not self.verifier.wants(key, cls, mono):
                continue
            if surf is None:
                surf = pyds.get_nvds_buf_surface(hash(buf), fm.batch_id)      # RGBA view, no copy
            x1, y1, x2, y2 = box
            mx, my = (x2 - x1) * m, (y2 - y1) * m
            X1, Y1 = max(0, int(x1 - mx)), max(0, int(y1 - my))
            X2, Y2 = min(self.W, int(x2 + mx)), min(self.H, int(y2 + my))
            if X2 - X1 < 8 or Y2 - Y1 < 8:
                continue
            roi = np.array(surf[Y1:Y2, X1:X2], copy=True, order="C")         # the only per-crop cost here
            others = [(b[0] - X1, b[1] - Y1, b[2] - X1, b[3] - Y1) for t, b in judged.items()
                      if t != tid and b[0] < X2 and b[2] > X1 and b[1] < Y2 and b[3] > Y1]
            self.verifier.offer(CropJob(key, cls, cam.name, mono, wall, frame_ts, roi,
                                        (x1 - X1, y1 - Y1, x2 - X1, y2 - Y1), others,
                                        credit=ep.credit if ep else 0.0, hint=e.level))

    def _snapshot(self, buf, fm, cam, mono, wall, force=False):
        if force or not cam.snap or mono - cam.snap[2] > 0.5:
            cam.snap = (np.array(pyds.get_nvds_buf_surface(hash(buf), fm.batch_id), copy=True, order="C"),
                        wall, mono)

    def _style(self, om, state, credit, tid):
        rp, tp = om.rect_params, om.text_params
        if state == ACTIVE:
            col, width, label = COLORS[ACTIVE], 6, f"PHONE USE #{tid}"
        elif state == CANDIDATE:
            col, width, label = COLORS[CANDIDATE], 4, f"#{tid} phone {credit:.1f}s"
        else:
            col, width, label = COLORS["person"], 2, f"#{tid}"
        rp.border_color.set(*col)
        rp.border_width = width
        rp.has_bg_color = 0
        tp.display_text = label
        tp.font_params.font_name = "Sans"
        tp.font_params.font_size = 14 if state != "idle" else 10
        tp.font_params.font_color.set(1.0, 1.0, 1.0, 1.0)
        tp.set_bg_clr = 1
        tp.text_bg_clr.set(col[0] * 0.8, col[1] * 0.8, col[2] * 0.8, 0.85)

    def _style_phone(self, om, in_hand):
        om.rect_params.border_color.set(*COLORS["phone"])
        om.rect_params.border_width = 3 if in_hand else 1
        om.text_params.display_text = "phone" if in_hand else ""
        om.text_params.set_bg_clr = 0

    # ------------------------------------------------------------------ verifier answers (own thread)
    def _results_loop(self):
        while True:
            r = self.verifier.results.get()
            try:
                self._apply_result(r)
            except Exception:
                log.exception("result handling failed")

    def _apply_result(self, r):
        job = r.job
        if r.kind is None:
            self.counts["failed_results"] += 1
            return
        now = time.monotonic()
        age = now - job.capture_mono
        self.lat["result_age_ms"].add(age * 1000)
        if age > float(self.cfg["judge"].get("max_result_age_s", 3.0)) or not self.mgr.is_live(job.key)                 or not self.phone_enabled:                 # switched off while the request was in flight
            self.counts["stale_results"] += 1
            return
        cam = self.cams[job.key.cam]
        cam.vlm_last[job.key.tid] = (r.label, job.capture_mono, r.answer)
        verdict = KIND_TO_VERDICT[r.kind]
        sc = self.cfg.get("samples", {})
        skey = (job.key.cam, job.key.tid, job.key.gen)
        if sc.get("enabled", True) and r.jpeg and should_keep(
                verdict, job.capture_wall, self._last_kept.get(skey), sc.get("min_interval_s", 10.0),
                sc.get("keep_no_rate", 0.08)):
            self._last_kept[skey] = (job.capture_wall, verdict)
            self._put(("sample", cam, r, verdict))
        trs = self.mgr.observe(job.key, r.kind, job.capture_mono, job.capture_wall)
        self._on_transitions(trs, "vlm")

    # ------------------------------------------------------------------ episode transitions
    def verification_ok(self) -> bool:
        return self.verifier.healthy()

    def _fpi_authoritative(self) -> bool:
        return alert_policy("fpi", self.judge_mode, self.verification_ok(),
                            self.cfg["judge"].get("outage_policy", "hold"))[0]

    def _tick(self):
        now = time.monotonic()
        try:
            self._on_transitions(self.mgr.tick(now), "vlm")
            self._on_transitions(self.fpi.tick(now), "fpi")
            if self.zones is not None:
                self.zones.tick(now, time.time())
            if self.workspaces is not None:
                self.workspaces.tick(time.time())
            if getattr(self, "spatial", None) is not None:
                self.spatial.maybe_reload(now)
            if now - getattr(self, "_forget_t", 0.0) > 30:
                self._forget_t = now
                alive = {ep.key for ep in self.mgr.episodes()} | {
                    self.mgr.key_for(c.idx, t["id"]) for c in self.cams for t in c.tracks_view}
                self.verifier.forget(alive)
        except Exception:
            log.exception("tick failed")
        return True

    def _on_transitions(self, trs: list[Transition], source: str):
        for tr in trs:
            ep = tr.episode
            authoritative, verified = alert_policy(source, self.judge_mode, self.verification_ok(),
                                                   self.cfg["judge"].get("outage_policy", "hold"))
            if (source == "fpi" and tr.kind == "alert" and self.judge_mode == "vlm"
                    and not self.verification_ok() and not authoritative):
                self.counts["held_alerts"] += 1
                log.warning("verifier DOWN: detector-only episode on %s track %d NOT alerted (outage_policy=hold)",
                            self.cams[ep.camera].name, ep.key.tid)
            self._put((tr.kind, source, ep, tr, authoritative, verified))

    def _put(self, job):
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            self.counts["event_queue_full"] += 1
            log.error("event queue full, dropping %s", job[0])

    # ------------------------------------------------------------------ events (worker thread)
    @staticmethod
    def _encode(rgba, person_box, label) -> bytes:
        img = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
        if person_box:
            x1, y1, x2, y2 = map(int, person_box)
            cv2.rectangle(img, (x1, y1), (x2, y2), (40, 40, 240), 6)
            cv2.putText(img, label, (x1, max(30, y1 - 12)), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (40, 40, 240), 3)
        img = cv2.resize(img, (1600, int(1600 * img.shape[0] / img.shape[1])), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return jpg.tobytes() if ok else b""

    def _worker(self):
        # single FIFO thread: alert / handover / end of one episode are always handled in order
        while True:
            job = self._jobs.get()
            try:
                self._handle(job)
            except Exception:
                self.counts["worker_errors"] += 1
                log.exception("event worker failed on job %r", job[0] if job else None)

    def _handle(self, job):
        kind = job[0]
        if kind == "sample":
            _, cam, r, verdict = job
            j = self.cfg["judge"]
            self.samples.add(r.job.capture_wall, cam.name, r.job.key.tid, verdict, r.answer, r.ms,
                             j["prompt"], j["crop_margin"], j["crop_max"], r.jpeg, yolo_reason=r.job.hint)
            return
        if kind == "snapshot":
            _, cam, rgba, boxes = job
            n = self.bench.add_snapshot(cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR), boxes, cam.name)
            if self._snap_req:
                self._snap_req["added"] = n
            return
        _, source, ep, tr, authoritative, verified = job
        cam = self.cams[ep.camera]
        judge = "vlm" if source == "vlm" else ("yolo" if authoritative else "fpi_shadow")
        rec = self._ep_db.get(ep.id)
        if kind == "alert":
            t_dec = time.time()
            if ep.threshold_mono is not None and ep.alert_mono is not None:
                self.lat["decide_ms"].add((ep.alert_mono - ep.threshold_mono) * 1000)
            path, jpeg = None, b""
            if authoritative:
                snap = cam.snap
                if snap is not None:
                    label = f"#{ep.key.tid} phone {ep.credit:.1f}s" + ("" if verified else " UNVERIFIED")
                    jpeg = self._encode(snap[0], ep.box, label)
                    path = Path(self.cfg["storage"]["events_dir"]) / f"{cam.name}_{judge}_{int(t_dec * 1000)}_{ep.key.tid}.jpg"
                    path.write_bytes(jpeg)
            timing = {"threshold_capture_wall": round(ep.alert_wall - (ep.alert_mono - ep.threshold_mono), 3)
                      if ep.threshold_mono is not None else None,
                      "decided_wall": round(ep.alert_wall, 3), "snapshot_age_s":
                      round(t_dec - cam.snap[1], 2) if (authoritative and cam.snap) else None}
            timing.update(supported_s=round(ep.credit, 2), span_s=round(ep.span_s, 2))
            # Factory Evolution: Shifts, Breaks, and Zone Check
            in_break, break_name = self.shifts.is_in_break(ep.alert_wall)
            in_break_zone = False
            if self.zones and cam.name and ep.box:
                x1, y1, x2, y2 = ep.box
                foot = [(x1 + x2) / (2.0 * self.W), y2 / float(self.H)]
                for z in getattr(self.zones.zs, "zones", []):
                    if z.enabled and getattr(z, "zone_type", "hazard") == "break_area":
                        if z.space == "image" and cam.name in (z.cameras or []):
                            if z.contains(foot):
                                in_break_zone = True
                                break

            excused = in_break or in_break_zone
            excuse_reason = f"Break ({break_name})" if in_break else ("Break area" if in_break_zone else None)
            use_status = "excused_break" if excused else "live"
            review_status = "excused" if excused else "unreviewed"

            eid = self.store.open_event(cam.name, ep.key.tid, ep.first_pos_wall, str(path) if path else None,
                                        judge, episode=ep.id, verified=verified, timing=timing,
                                        session=self.mgr.session, use_status=use_status,
                                        review_status=review_status, review_reason=excuse_reason)
            t_pers = time.time()
            self.lat["persist_ms"].add((t_pers - ep.alert_wall) * 1000)
            send = authoritative and cam.alerts and self.cfg["alerting"].get("telegram_enabled", True) and not excused
            outcome = "not_sent"
            if send:
                if not verified:
                    self.counts["unverified_alerts"] += 1
                outcome = self.tg.enqueue_alert(Alert(eid, cam.name, ep.key.tid, ep.first_pos_wall, ep.credit,
                                                      str(path) if path else "", verified, ep.span_s))
                self.lat["enqueue_ms"].add((time.time() - ep.alert_wall) * 1000)
            self.store.add_timing(eid, persisted_wall=round(t_pers, 3), enqueued_wall=round(time.time(), 3),
                                  outbox=outcome)
            self._ep_db[ep.id] = {"db": eid, "sent": send, "alert_wall": ep.alert_wall}
            log.info("ALERT [%s%s] %s track=%d episode=%s credit=%.1fs -> event %d (%s, decide %.0f ms)",
                     judge, "" if authoritative else " shadow", cam.name, ep.key.tid, ep.id, ep.credit, eid,
                     outcome, (ep.alert_mono - ep.threshold_mono) * 1000 if ep.threshold_mono else -1)
            server.hub.publish({"type": "event", "camera": cam.name, "id": eid, "track_id": ep.key.tid,
                                "episode": ep.id, "judge": judge, "verified": verified,
                                "started_at": ep.first_pos_wall, "alerts": send, "t": time.time()})
        elif kind == "handover":
            log.info("HANDOVER [%s] %s track %d -> %d episode %s", source, cam.name, tr.old_key.tid,
                     ep.key.tid, ep.id)
            if rec:
                ev = self.store.get(rec["db"])
                self.store.update_event(rec["db"], track_ids=f"{ev['track_ids']},{ep.key.tid}" if ev else None)
        elif kind == "end":
            rec = self._ep_db.pop(ep.id, None)
            if not rec:
                return
            ended = ep.first_pos_wall + (ep.last_pos - ep.first_pos)
            self.store.close_event(rec["db"], ended, ended - ep.first_pos_wall, ep.active_use_s)
            log.info("END [%s] %s track=%d episode=%s active use %.1fs over %.1fs (%s) event %d", judge, cam.name,
                     ep.key.tid, ep.id, ep.active_use_s, ended - ep.first_pos_wall, tr.reason, rec["db"])
            if rec["sent"] and self.cfg["alerting"].get("send_end_message", True) \
                    and self.cfg["alerting"].get("telegram_enabled", True):
                self.tg.enqueue_end(rec["db"], cam.name, ep.key.tid, ep.first_pos_wall, ended, ep.active_use_s)
            server.hub.publish({"type": "event_end", "camera": cam.name, "id": rec["db"],
                                "duration": round(ended - ep.first_pos_wall, 1), "use": round(ep.active_use_s, 1)})

    def _on_delivered(self, event_id, chat_id, t_ack):
        rec = next((r for r in self._ep_db.values() if r["db"] == event_id), None)
        ev = self.store.get(event_id)
        if ev:
            self.store.add_timing(event_id, **{f"ack_{chat_id[-4:]}": round(t_ack, 3)})
            aw = rec["alert_wall"] if rec else ev["alert_at"]
            self.lat["telegram_ack_ms"].add((t_ack - aw) * 1000)

    # ------------------------------------------------------------------ housekeeping
    def on_feedback(self, event_id: int, kind: str, who: str = "") -> int:
        """✅/❌ on an incident (Telegram or dashboard) -> label that episode's crops."""
        ev = self.store.get(event_id)
        if not ev:
            return 0
        t1 = (ev.get("ended_at") or time.time()) + 1.0
        n = 0
        for tid in str(ev.get("track_ids") or ev["track_id"]).split(","):
            n += self.samples.propagate(ev["camera"], int(tid), ev["started_at"] - 1.0, t1, kind, event_id)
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
        if self.workspace_store is not None:
            try:
                self.workspace_store.purge(time.time() - keep)
            except Exception:
                log.exception("desk segment purge failed")
        d = Path(self.cfg["storage"]["events_dir"])
        cut = time.time() - keep
        for f in d.glob("*.jpg"):
            try:
                if f.stat().st_mtime < cut:
                    f.unlink()
            except OSError:
                pass
        return True

    # ------------------------------------------------------------------ analytics (async; never blocks video)
    def _start_analytics(self):
        e = self.cfg["episode"]
        snap = {"rule": {k: e.get(k) for k in ("usage_s", "pos_ttl_s", "pause_max_s", "end_s")},
                "judge_mode": self.judge_mode,
                "cameras": [{"name": c.name, "alerts": c.alerts, "vlm": c.vlm} for c in self.cams]}
        a = self.cfg.get("analytics", {}) or {}
        self.analytics = Recorder(self.cfg["storage"]["db"], self.mgr.session, snap,
                                  retention_days=int(a.get("retention_days", 400)))
        self.analytics.start()
        GLib.timeout_add_seconds(int(a.get("collect_s", 10)), self._collect_analytics)

    def _collect_analytics(self):
        try:
            now = time.monotonic()
            ver = "up" if (self.judge_mode == "vlm" and self.verification_ok()) else "down"
            cov = []
            for c in self.cams:
                ok = bool(c.last_frame_mono) and now - c.last_frame_mono < 5
                cov.append((c.name, "video", "up" if ok else "down"))
                if c.vlm:
                    cov.append((c.name, "verification", ver))
            self.analytics.collect([self.mgr, self.fpi], cov, [c.name for c in self.cams])
            if hasattr(self, "coverage_store") and self.coverage_store is not None:
                site_id = getattr(self, "site_id", "default")
                config_ver = str(getattr(self.settings, "version", self.cfg.get("config_version", "1")))
                now_m = time.monotonic()
                now_w = time.time()
                for c in self.cams:
                    if hasattr(c, "coverage_tracker"):
                        state, reason = c.coverage_tracker.update_video_state(now_mono=now_m)
                        self.coverage_store.record_transition(
                            site_id=site_id,
                            camera_id=c.name,
                            module="video",
                            new_state=state,
                            reason=reason,
                            stream_epoch=c.coverage_tracker.stream_epoch,
                            session_id=self.mgr.session,
                            config_version=config_ver,
                            now_utc=now_w
                        )
                self.coverage_store.heartbeat(site_id=site_id, session_id=self.mgr.session, now_utc=now_w)
        except Exception:
            log.exception("analytics collect failed")
        return True

    def _restart_source(self, c: Camera) -> bool:
        if hasattr(c, "coverage_tracker"):
            c.coverage_tracker.trigger_reconnect(now_mono=time.monotonic(), attempt=c.restarts + 1)
        src = self.pipeline.get_by_name(getattr(c, "src_name", f"src{c.idx}"))
        if src is None:
            return False
        log.error("WATCHDOG: restarting source of %s (attempt %d)", c.name, c.restarts + 1)
        diag.info(json.dumps({"event": "source_restart", "t": time.time(), "camera": c.name, "attempt": c.restarts + 1,
                              "frame_age_s": round(time.monotonic() - c.last_frame_mono, 1) if c.last_frame_mono else None}))
        # REPLACE the source bin (DeepStream runtime source add/delete pattern). Restarting the same nvurisrcbin
        # (NULL -> PLAYING) re-adds its ghost pad "vsrc_0" and fails ("Padname vsrc_0 is not unique"), so it never
        # links to the muxer again - observed 2026-09-28 (office1: 13 restarts, no frames; office2: 179 earlier).
        mux_pad = self.mux.get_static_pad(f"sink_{c.idx}")
        src.set_state(Gst.State.NULL)
        if mux_pad is not None:
            mux_pad.send_event(Gst.Event.new_flush_stop(False))
            peer = mux_pad.get_peer()
            if peer is not None:
                peer.unlink(mux_pad)
            self.mux.release_request_pad(mux_pad)
        self.pipeline.remove(src)
        c.rebuilds = getattr(c, "rebuilds", 0) + 1
        new = self._add_source(c, f"src{c.idx}_r{c.rebuilds}", self.mux.request_pad_simple(f"sink_{c.idx}"))
        ok = new.sync_state_with_parent()
        c.reset_pending = True                       # the next frame starts a new stream epoch
        c.restarts += 1
        c.restart_mono = time.monotonic()
        return ok

    def _watchdog(self):
        """Per-camera recovery: a camera that never delivers a first frame, or stalls, gets its own
        source restarted while the other cameras keep running. After `max_source_restarts` quick tries
        it is marked failed (health shows it) and retried with a growing backoff (up to 5 min) - a
        permanently broken camera never takes the working ones down. Only when NO camera delivers
        frames does the process exit, so docker rebuilds the whole pipeline."""
        now = time.monotonic()
        wd = self.cfg.get("watchdog", {})
        first_s, stall_s = wd.get("first_frame_s", 60), wd.get("stall_s", 20)
        dead = []
        for c in self.cams:
            ref = c.last_frame_mono or self.started_mono
            limit = stall_s if c.last_frame_mono else first_s
            if now - ref <= limit:
                if c.restarts and c.last_frame_mono > c.restart_mono:
                    log.info("WATCHDOG: %s recovered after %d source restart(s)", c.name, c.restarts)
                    diag.info(json.dumps({"event": "source_recovered", "t": time.time(), "camera": c.name, "restarts": c.restarts}))
                    c.restarts = 0
                continue
            dead.append(c)
            quick = wd.get("max_source_restarts", 2)
            wait = 30 if c.restarts < quick else min(300, 30 * 2 ** (c.restarts - quick + 1))
            if now - c.restart_mono < wait:
                continue
            if c.restarts == quick:
                log.error("WATCHDOG: %s still has no frames after %d restarts - marked failed, retrying every "
                          "%d s; other cameras keep running", c.name, c.restarts, wait)
            try:
                self._restart_source(c)
            except Exception:
                log.exception("source restart failed")
        if dead and len(dead) == len(self.cams) and now - self.started_mono > first_s * 3:
            log.error("WATCHDOG: no camera delivers frames - exiting for a clean container restart")
            self.loop.quit()
            return False
        return True

    def health(self):
        now = time.monotonic()
        cams = []
        for c in self.cams:
            age = now - c.last_frame_mono if c.last_frame_mono else None
            cams.append({"name": c.name, "stream": c.stream, "out_stream": c.out_stream, "alerts": c.alerts,
                         "vlm": c.vlm, "fps": round(c.fps_now(now), 1), "fps_window_s": FPS_WINDOW_S,
                         "state": c.state(now, self.cfg.get("watchdog", {}).get("stall_s", 20)),
                         "epoch": c.epoch, "epoch_reasons": dict(c.epoch_reasons),
                         "reconnect_warnings": c.reconnect_warnings, "frames": c.frames, "people": c.people,
                         "phones": c.phones, "first_frame": bool(c.first_frame_mono),
                         "last_frame_age_s": round(age, 2) if age is not None else None,
                         "source_restarts": c.restarts,
                         "failed": c.restarts >= self.cfg.get("watchdog", {}).get("max_source_restarts", 2),
                         "ok": age is not None and age < 5})
        video_ok = all(c["ok"] for c in cams)
        vs = self.verifier.stats()
        ver_state = ("off" if self.judge_mode != "vlm" else "ok" if self.verification_ok() else "down")
        eps = [e for e in self.mgr.episodes()]
        tg = self.tg.stats()
        tg_ok = (not tg["configured"]) or (tg["polling_alive"] and not
                                           (tg["outbox"]["oldest_pending_age_s"] or 0) > 120)
        return {
            "status": "ok" if video_ok and ver_state != "down" and tg_ok else "degraded",
            "uptime_s": round(time.time() - self.started),
            "video": {"ok": video_ok, "cameras": cams, "frame_age_ms": self.lat["frame_age_ms"].summary()},
            "detection": {"ok": video_ok, "probe_ms": self.lat["probe_ms"].summary()},
            "phone_detection": {"enabled": self.phone_enabled},
            "verification": {"state": ver_state, "mode": self.judge_mode,
                             "outage_policy": self.cfg["judge"].get("outage_policy", "hold"),
                             "result_age_ms": self.lat["result_age_ms"].summary(),
                             "stale_results": self.counts["stale_results"] + self.mgr.stats["stale_results"],
                             "failed_results": self.counts["failed_results"], **vs},
            "episodes": {"candidates": sum(e.state == CANDIDATE for e in eps),
                         "active": sum(e.state == ACTIVE for e in eps), **self.mgr.stats,
                         "held_alerts": self.counts["held_alerts"],
                         "unverified_alerts": self.counts["unverified_alerts"],
                         "event_queue": self._jobs.qsize(), "event_queue_full": self.counts["event_queue_full"],
                         "worker_errors": self.counts["worker_errors"],
                         "decide_ms": self.lat["decide_ms"].summary(), "persist_ms": self.lat["persist_ms"].summary(),
                         "enqueue_ms": self.lat["enqueue_ms"].summary()},
            "telegram": {"ok": tg_ok, **tg, "ack_ms": self.lat["telegram_ack_ms"].summary()},
            # EXPERIMENTAL, never part of the overall status: its failure must not mark detection degraded
            "sleep_posture": ({**self.posture.health(), "alerts": self.sleep_notifier.health() if self.sleep_notifier else None}
                              if self.posture is not None else {"state": "unavailable"}),
            "zones": (self.zone_health() if self.zones is not None else {"enabled": False, "state": "unavailable"}),
            # EXPERIMENTAL, never part of the overall status
            "reid": ({**self.reid.health(), "hook_errors": self.counts.get("reid_errors", 0),
                      "copy_ms": self.lat["reid_copy_ms"].summary()} if self.reid else {"enabled": False}),
            # kept for older clients
            "cameras": cams,
            "judge": {"mode": self.judge_mode, "active": ver_state},
        }

    def zone_health(self, cameras=None) -> dict:
        """'monitoring' means usable coverage NOW: zones on, camera fresh, validated calibration, worker alive."""
        now = time.monotonic()
        stall = self.cfg.get("watchdog", {}).get("stall_s", 20)
        cams = {c.name: (c.state(now, stall) == "healthy" and self.spatial.calibration_status(c.name)["monitoring"])
                for c in self.cams if cameras is None or c.name in cameras}
        fresh = {c.name: c.state(now, stall) == "healthy" for c in self.cams if cameras is None or c.name in cameras}
        return {"enabled": self.zones.enabled, "zones": self.zones.status(cams, fresh),
                "cameras": {c: self.spatial.calibration_status(c) | {"fresh_and_calibrated": ok} for c, ok in cams.items()},
                "engine": dict(self.zones.stats), "worker": self.zone_worker.health() if self.zone_worker else None,
                "spatial": dict(self.spatial.stats), "notifications": {
                    "telegram_enabled": bool((self.cfg.get("zones") or {}).get("telegram_enabled")),
                    "approved": bool((self.cfg.get("zones") or {}).get("notifications_approved"))}}

    def _log_stats(self):
        """One compact line per minute: the numbers used to compare posture analysis off vs on (no names, no ids)."""
        try:
            vs = self.verifier.stats()
            now = time.monotonic()
            stall = self.cfg.get("watchdog", {}).get("stall_s", 20)
            line = {"fps": {c.name: round(c.fps_now(now), 1) for c in self.cams},
                    "cameras": {c.name: {"state": c.state(now, stall), "age_s": round(now - c.last_frame_mono, 1)
                                         if c.last_frame_mono else None, "epoch": c.epoch} for c in self.cams},
                    "frame_age_ms": self.lat["frame_age_ms"].summary(), "probe_ms": self.lat["probe_ms"].summary(),
                    "result_age_ms": self.lat["result_age_ms"].summary(),
                    "verifier": {k: vs.get(k) for k in ("rtt_ms", "vlm_ms", "wait_ms", "breaker") if k in vs},
                    "decide_ms": self.lat["decide_ms"].summary(), "posture_hook_errors": self.counts.get("posture_hook_errors", 0),
                    "posture": ({k: v for k, v in self.posture.health().items()
                                 if k in ("state", "counts", "stale_drop_rate", "process_ms_p50", "process_ms_max")}
                                if self.posture is not None else None),
                    "reid": ({k: v for k, v in self.reid.health().items() if k in ("state", "queue", "done", "dropped_full",
                               "dropped_stale", "queue_age_ms_p95", "embed_ms_p50", "tracklets_active", "identities", "possible",
                               "appearance_links", "errors")} if self.reid else None),
                    "reid_copy_ms": self.lat["reid_copy_ms"].summary() if "reid_copy_ms" in self.lat else None,
                    "spatial_ms": self.lat["spatial_ms"].summary() if "spatial_ms" in self.lat else None,
                    "zones": ({"spatial": dict(self.spatial.stats), "people": dict(self.spatial.last_people),
                               "engine": dict(self.zones.stats),
                               "worker": self.zone_worker.health() if self.zone_worker else None,
                               "coverage": {z["id"]: z["coverage"] for z in self.zone_health()["zones"]}}
                              if self.zones is not None else None)}
            log.info("pipeline.stats %s", json.dumps(line, sort_keys=True, default=str))
            diag.info(json.dumps({"event": "stats", "t": time.time(), **line}, sort_keys=True, default=str))
        except Exception:
            log.exception("stats line failed")
        return True

    def _check_daily_report(self):
        try:
            from zoneinfo import ZoneInfo
            from datetime import datetime
            now_dt = datetime.now(ZoneInfo("Asia/Tashkent"))
            # Shift ends at 21:00 (Asia/Tashkent). Dispatch daily report at 21:00 (within 2-minute window)
            today_str = now_dt.strftime("%Y-%m-%d")
            if now_dt.hour == 21 and now_dt.minute <= 2:
                if getattr(self, "_last_daily_report_date", None) != today_str:
                    self._last_daily_report_date = today_str
                    log.info("Triggering scheduled 21:00 daily shift report for %s...", today_str)
                    self.send_daily_report(date_str=today_str)
        except Exception:
            log.exception("Daily report check failed")
        return True

    def send_daily_report(self, date_str=None, shift_name="Day Shift") -> dict:
        try:
            from app.zones.daily_report import (
                build_daily_report_data,
                generate_all_reports,
                send_daily_report_to_telegram,
            )
            if not getattr(self, "zone_store", None) or not getattr(self, "zones", None):
                return {"ok": False, "error": "Zone store not initialized"}
            data = build_daily_report_data(
                zone_store=self.zone_store,
                zone_set=self.zones.zs,
                date_str=date_str,
                shift_name=shift_name,
            )
            # Generate PDF reports in 3 languages (UZ, RU, EN)
            pdf_paths = {}
            try:
                pdf_paths = generate_all_reports(data, "data/reports")
            except Exception as e:
                log.exception("PDF generation failed: %s", e)

            # Send via Telegram
            token = self.tg.token
            chat_ids = self.tg.chat_ids
            public_url = getattr(self.tg, "public_url", "")
            res = send_daily_report_to_telegram(
                token=token,
                chat_ids=chat_ids,
                report_data=data,
                public_url=public_url,
                pdf_paths=pdf_paths,
            )
            log.info("Daily reports (3 languages) dispatched to Telegram: %s", res)
            return {"ok": True, "report_data": data, "dispatch": res, "pdf_paths": pdf_paths}
        except Exception as e:
            log.exception("send_daily_report failed: %s", e)
            return {"ok": False, "error": str(e)}

    def run(self):
        self.build()
        self.loop = GLib.MainLoop()
        server.start(self, self.cfg["api"]["port"])
        self.verifier.start()
        self.tg.start()
        if self.reid:
            self.reid.start()
        GLib.timeout_add_seconds(3600, self._purge)
        GLib.timeout_add_seconds(5, self._watchdog)
        GLib.timeout_add_seconds(60, self._log_stats)
        GLib.timeout_add_seconds(30, self._check_daily_report)
        GLib.timeout_add(250, self._tick)
        self._start_analytics()
        self._purge()
        for s in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, s, lambda *a: (self.loop.quit(), False)[1])
        self.pipeline.set_state(Gst.State.PLAYING)
        log.info("pipeline PLAYING with %d cameras (session %s, judge %s)", len(self.cams), self.mgr.session,
                 self.judge_mode)
        try:
            self.loop.run()
        finally:
            self.pipeline.set_state(Gst.State.NULL)
            if self.workspaces is not None:          # open desk segments end at shutdown (next start: unknown)
                try:
                    self.workspaces.close_all(time.time())
                    self.workspace_store.flush()
                except Exception:
                    log.exception("workspace flush failed")
            if hasattr(self, "coverage_store") and self.coverage_store is not None:
                try:
                    self.coverage_store.close_all(
                        site_id=getattr(self, "site_id", "default"),
                        now_utc=time.time(),
                        reason=REASON_SHUTDOWN
                    )
                except Exception:
                    log.exception("coverage close_all failed on shutdown")
            log.info("shutdown complete")
        sys.exit(1)   # any loop exit is abnormal -> docker restarts us


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    App(os.environ.get("PW_CONFIG", "/app/config.yaml")).run()
