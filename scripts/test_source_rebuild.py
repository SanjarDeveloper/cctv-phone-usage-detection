"""Isolated check of the watchdog source-REBUILD sequence (app/main.py _restart_source) against a live go2rtc stream.

    docker run --rm --gpus all --network host -v /media/egox/42/PHONEWATCH_DS:/app phonewatch-ds:1 \
        python3 /app/scripts/test_source_rebuild.py --stream c302_2k [--cycles 3]

Decode only (nvurisrcbin -> nvstreammux -> fakesink), no inference, ~20 s per phase, nothing stored. For each cycle:
frames before, the OLD restart (NULL -> sync_state, expected to stop frames) and the NEW rebuild (release mux pad,
remove bin, fresh nvurisrcbin) - frames must resume after the rebuild.
"""
import argparse
import sys
import time

import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

COUNT = {"n": 0}


def probe(pad, info, _):
    COUNT["n"] += 1
    return Gst.PadProbeReturn.OK


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream", default="c302_2k")
    ap.add_argument("--rtsp", default="rtsp://127.0.0.1:8554")
    ap.add_argument("--phase-s", type=float, default=20)
    ap.add_argument("--old-first", action="store_true", help="also try the old in-place restart first")
    a = ap.parse_args()
    Gst.init(None)
    pipe = Gst.Pipeline.new("t")
    mux = Gst.ElementFactory.make("nvstreammux", "mux")
    for k, v in dict(batch_size=1, width=2304, height=1296, live_source=1, batched_push_timeout=40000).items():
        mux.set_property(k.replace("_", "-"), v)
    sink = Gst.ElementFactory.make("fakesink", "sink")
    sink.set_property("sync", False)
    pipe.add(mux)
    pipe.add(sink)
    mux.link(sink)
    mux.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, probe, None)
    state = {"n": 0}

    def on_pad(src, pad, mux_pad):
        caps = pad.get_current_caps() or pad.query_caps()
        if caps.get_structure(0).get_name().startswith("video") and not mux_pad.is_linked():
            print("linked", src.get_name(), pad.link(mux_pad), flush=True)

    def add(name):
        s = Gst.ElementFactory.make("nvurisrcbin", name)
        for k, v in dict(uri=f"{a.rtsp}/{a.stream}", rtsp_reconnect_interval=5, select_rtp_protocol=4, latency=100,
                         cudadec_memtype=0).items():
            s.set_property(k.replace("_", "-"), v)
        pipe.add(s)
        s.connect("pad-added", on_pad, mux.request_pad_simple("sink_0"))
        return s

    src = add("src0")
    pipe.set_state(Gst.State.PLAYING)
    loop = GLib.MainLoop()
    results = []

    def measure(label, then):
        n0 = COUNT["n"]

        def done():
            results.append((label, COUNT["n"] - n0))
            print(f"{label}: {COUNT['n'] - n0} frames in {a.phase_s:.0f} s", flush=True)
            then()
            return False
        GLib.timeout_add(int(a.phase_s * 1000), done)

    def rebuild():
        nonlocal src
        mp = mux.get_static_pad("sink_0")
        src.set_state(Gst.State.NULL)
        mp.send_event(Gst.Event.new_flush_stop(False))
        peer = mp.get_peer()
        if peer is not None:
            peer.unlink(mp)
        mux.release_request_pad(mp)
        pipe.remove(src)
        state["n"] += 1
        src = add(f"src0_r{state['n']}")
        print("rebuild sync:", src.sync_state_with_parent(), flush=True)

    def old_restart():
        src.set_state(Gst.State.NULL)
        print("old restart sync:", src.sync_state_with_parent(), flush=True)

    steps = [lambda: measure("baseline", steps.pop(0))]
    if a.old_first:
        steps += [lambda: (old_restart(), measure("after OLD in-place restart", steps.pop(0)))]
    steps += [lambda: (rebuild(), measure("after rebuild 1", steps.pop(0))),
              lambda: (rebuild(), measure("after rebuild 2", steps.pop(0))),
              lambda: loop.quit()]
    GLib.timeout_add(3000, lambda: (steps.pop(0)(), False)[1])
    GLib.timeout_add(int(a.phase_s * 1000 * 6 + 20000), lambda: (loop.quit(), False)[1])
    loop.run()
    pipe.set_state(Gst.State.NULL)
    ok = all(n > a.phase_s * 5 for label, n in results if label.startswith(("baseline", "after rebuild")))
    print("RESULT", "PASS" if ok else "FAIL", results, flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
