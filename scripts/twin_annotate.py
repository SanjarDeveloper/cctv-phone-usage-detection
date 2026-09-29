"""Annotated pictures for calibrating by people and chairs: every desk (D#) and chair (C#) drawn on each camera still with
the way each chair faces, the people currently tracked (#track id) and a compass, plus a top-down map of the layout.
Reads a JSON dump {"scene": {...layout...}, "cal": {camera: {"Hinv": 3x3 world->image}}, "still": {camera: base64 jpeg}}
and a people log line (the "people" block of the pipeline stats). Numbers come from app/spatial/layout_ids.py, the same
rule the twin uses. Nothing is written back to the layout.

  python scripts/twin_annotate.py dump.json people.txt out_dir
"""
import base64
import json
import math
import re
import sys

import cv2
import numpy as np

sys.path.insert(0, ".")
from app.spatial.layout_ids import assign_ids, chair_facing  # noqa: E402

BLUE, GREEN, YELLOW, RED = (200, 120, 30), (90, 200, 60), (0, 220, 255), (60, 60, 255)   # BGR


def footprint(o):
    th = math.radians(o.get("rot") or 0)
    c, s = math.cos(th), math.sin(th)
    pts = []
    for lx, lz in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        lx, lz = lx * o["w"] / 2, lz * o["d"] / 2
        pts.append((o["x"] + lx * c + lz * s, o["y"] + lx * s - lz * c))
    return pts


def text(im, s, org, col, scale=0.9, thick=2):
    cv2.putText(im, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 3, cv2.LINE_AA)
    cv2.putText(im, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, col, thick, cv2.LINE_AA)


def annotate_camera(cam, dump, people, out):
    im = cv2.imdecode(np.frombuffer(base64.b64decode(dump["still"][cam]), np.uint8), cv2.IMREAD_COLOR)
    Hw2i = np.array(dump["cal"][cam]["Hinv"], np.float64)
    P = lambda pts: cv2.perspectiveTransform(np.array(pts, np.float64)[None], Hw2i)[0]      # noqa: E731
    objs = dump["scene"]["objects"]
    ids = assign_ids(objs)
    inside = lambda p: -200 < p[0] < im.shape[1] + 200 and -200 < p[1] < im.shape[0] + 200   # noqa: E731
    over = im.copy()
    for o in objs:
        if o["type"] not in ("desk", "chair"):
            continue
        poly = P(footprint(o))
        if not any(inside(p) for p in poly):
            continue
        col = BLUE if o["type"] == "desk" else GREEN
        cv2.fillPoly(over, [poly.astype(np.int32)], col)
    im = cv2.addWeighted(over, 0.30, im, 0.70, 0)
    for o in objs:
        if o["type"] not in ("desk", "chair"):
            continue
        poly = P(footprint(o))
        c = P([(o["x"], o["y"])])[0]
        if not inside(c):
            continue
        col = BLUE if o["type"] == "desk" else GREEN
        cv2.polylines(im, [poly.astype(np.int32)], True, col, 3, cv2.LINE_AA)
        if o["type"] == "desk":
            text(im, ids["desks"][o["id"]], (int(c[0]) - 24, int(c[1]) + 10), (255, 200, 120), 1.5, 3)
        else:
            ch = ids["chairs"][o["id"]]
            fx, fy = chair_facing(o)
            a, b = P([(o["x"], o["y"]), (o["x"] + 0.7 * fx, o["y"] + 0.7 * fy)])
            cv2.arrowedLine(im, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (120, 255, 120), 4, cv2.LINE_AA, tipLength=0.35)
            text(im, ch["label"], (int(c[0]) - 20, int(c[1]) - 8), (170, 255, 170), 1.1, 2)
    for tid, x, y, state, src, foot, box in people.get(cam, []):
        cv2.rectangle(im, (box[0], box[1]), (box[2], box[3]), YELLOW, 4)
        text(im, f"#{tid}", (box[0] + 6, box[1] + 34), YELLOW, 1.3, 3)
        if foot:
            cv2.circle(im, tuple(foot), 9, RED, -1)
    # compass: world +X (east) and +Y (north) drawn from a floor point in the middle of the room
    o0 = np.array([4.0, 3.0]); pts = P([tuple(o0), tuple(o0 + [1.2, 0]), tuple(o0 + [0, 1.2])])
    for end, lab in ((pts[1], "E +x"), (pts[2], "N +y")):
        cv2.arrowedLine(im, tuple(pts[0].astype(int)), tuple(end.astype(int)), (255, 255, 255), 5, cv2.LINE_AA, tipLength=0.25)
        text(im, lab, (int(end[0]) + 8, int(end[1])), (255, 255, 255), 1.0, 2)
    text(im, f"{cam}: desks D, chairs C (green arrow = way the chair faces), yellow = tracked people, red dot = their foot point",
         (20, im.shape[0] - 24), (255, 255, 255), 0.9, 2)
    cv2.imwrite(f"{out}/{cam}_ids.png", cv2.resize(im, (1600, 900)))


def top_view(dump, people, out):
    k = 90
    W, Hh = 12 * k + 120, 8 * k + 120
    im = np.full((Hh, W, 3), 246, np.uint8)
    X = lambda x: int(60 + x * k)                 # noqa: E731
    Y = lambda y: int(Hh - 60 - y * k)            # noqa: E731
    for x in range(13):
        cv2.line(im, (X(x), Y(0)), (X(x), Y(8)), (225, 225, 225), 1)
        cv2.putText(im, str(x), (X(x) - 4, Y(0) + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (120, 120, 120), 1)
    for y in range(9):
        cv2.line(im, (X(0), Y(y)), (X(12), Y(y)), (225, 225, 225), 1)
        cv2.putText(im, str(y), (X(0) - 26, Y(y) + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (120, 120, 120), 1)
    cv2.rectangle(im, (X(0), Y(8)), (X(12), Y(0)), (150, 150, 150), 2)
    objs = dump["scene"]["objects"]
    ids = assign_ids(objs)
    for o in objs:
        pts = np.array([(X(x), Y(y)) for x, y in footprint(o)], np.int32)
        if o["type"] == "desk":
            cv2.fillPoly(im, [pts], (240, 215, 190)); cv2.polylines(im, [pts], True, BLUE, 2)
            cv2.putText(im, ids["desks"][o["id"]], (X(o["x"]) - 14, Y(o["y"]) + 6), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (150, 80, 20), 2, cv2.LINE_AA)
        elif o["type"] == "chair":
            cv2.fillPoly(im, [pts], (200, 240, 200)); cv2.polylines(im, [pts], True, (40, 150, 40), 2)
            fx, fy = chair_facing(o)
            cv2.arrowedLine(im, (X(o["x"]), Y(o["y"])), (X(o["x"] + 0.55 * fx), Y(o["y"] + 0.55 * fy)), (40, 150, 40), 2, cv2.LINE_AA, tipLength=0.4)
            cv2.putText(im, ids["chairs"][o["id"]]["label"], (X(o["x"]) - 12, Y(o["y"]) - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (20, 100, 20), 2, cv2.LINE_AA)
        else:
            cv2.polylines(im, [pts], True, (170, 170, 170), 1)
            cv2.putText(im, o["type"][:6], (X(o["x"]) - 14, Y(o["y"]) + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (140, 140, 140), 1, cv2.LINE_AA)
    for cam, col in (("office2", (0, 140, 255)), ("office1", (200, 60, 200))):
        for tid, x, y, state, src, foot, box in people.get(cam, []):
            cv2.circle(im, (X(x), Y(y)), 9, col, -1)
            cv2.putText(im, f"{cam} #{tid}", (X(x) + 12, Y(y) - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 2, cv2.LINE_AA)
    cv2.arrowedLine(im, (X(11.2), Y(7.2)), (X(11.9), Y(7.2)), (0, 0, 0), 3, cv2.LINE_AA, tipLength=0.3)
    cv2.arrowedLine(im, (X(11.2), Y(7.2)), (X(11.2), Y(7.9)), (0, 0, 0), 3, cv2.LINE_AA, tipLength=0.3)
    cv2.putText(im, "E +x", (X(11.35), Y(7.2) + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2, cv2.LINE_AA)
    cv2.putText(im, "N +y", (X(11.25), Y(7.95) - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2, cv2.LINE_AA)
    cv2.putText(im, "Layout (top view, metres). D = desk, C = chair, green arrow = way the chair faces, dots = people now",
                (X(0), 30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (60, 60, 60), 1, cv2.LINE_AA)
    cv2.imwrite(f"{out}/layout_ids.png", im)


def main():
    dump = json.load(open(sys.argv[1], encoding="utf-8"))
    line = open(sys.argv[2], encoding="utf-8").read().strip()
    people = json.loads("{" + re.sub(r',\s*"spatial"\s*$', "", line) + "}")["people"]
    out = sys.argv[3]
    for cam in dump["cal"]:
        annotate_camera(cam, dump, people, out)
    top_view(dump, people, out)
    ids = assign_ids(dump["scene"]["objects"])
    print(json.dumps(ids, indent=1))


if __name__ == "__main__":
    main()
