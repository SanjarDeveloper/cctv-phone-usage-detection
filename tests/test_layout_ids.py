"""Desk / chair numbering: deterministic, never stored in the layout, identical in the browser (JS) and in the scripts."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.spatial.layout_ids import assign_ids, chair_facing

ROOT = Path(__file__).resolve().parents[1]


def o(id, type, x, y, w, d, rot=0):
    return {"id": id, "type": type, "x": x, "y": y, "w": w, "d": d, "h": 1, "rot": rot}


LAYOUT = [o("dA", "desk", 4.05, 2.45, 3.2, 0.8, 90), o("dB", "desk", 0.45, 2.55, 3.2, 0.8, 90), o("dW", "desk", 3.3, 7.6, 3.6, 0.8, 0),
          o("c1", "chair", 4.75, 3.4, .55, .55, 275), o("c2", "chair", 4.75, 1.35, .55, .55, 275), o("c3", "chair", 1.2, 2.45, .55, .55, 275),
          o("cw", "chair", 3.6, 6.85, .55, .55, 0), o("cx", "chair", 2.15, 6.9, .55, .55, 0), o("far", "chair", 11, 6, .55, .55, 0),
          o("tv", "tv", 10, .5, 1.2, .5)]


def test_rows_left_to_right_then_the_window_desk_and_chairs_near_to_far():
    ids = assign_ids(LAYOUT)
    assert ids["desks"] == {"dB": "D1", "dA": "D2", "dW": "D3"}
    assert ids["chairs"]["c3"] == {"label": "C1", "desk": "D1"}
    assert ids["chairs"]["c2"] == {"label": "C2", "desk": "D2"} and ids["chairs"]["c1"]["label"] == "C3"      # near to far
    assert ids["chairs"]["cx"] == {"label": "C4", "desk": "D3"} and ids["chairs"]["cw"]["label"] == "C5"       # window row: left to right
    assert ids["chairs"]["far"] == {"label": "C6", "desk": None}                                                # no desk within 2.5 m


def test_numbering_does_not_depend_on_the_order_of_the_objects():
    assert assign_ids(list(reversed(LAYOUT))) == assign_ids(LAYOUT)


def test_chair_facing_is_the_front_of_the_chair():
    fx, fy = chair_facing(o("c", "chair", 0, 0, .5, .5, 270))
    assert round(fx, 3) == -1 and round(fy, 3) == 0                  # the layout's chairs on a desk's +x side face the desk (-x)
    fx, fy = chair_facing(o("c", "chair", 0, 0, .5, .5, 0))
    assert round(fx, 3) == 0 and round(fy, 3) == -1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_browser_and_script_assign_the_same_numbers():
    with tempfile.TemporaryDirectory() as d:
        js = Path(d) / "ids.mjs"
        js.write_text((ROOT / "ui/static/js/layout_ids.js").read_text(encoding="utf-8"), encoding="utf-8")
        run = Path(d) / "run.mjs"
        run.write_text("import {assignIds} from './ids.mjs'; import fs from 'fs';"
                       "console.log(JSON.stringify(assignIds(JSON.parse(fs.readFileSync(process.argv[2], 'utf8')))));", encoding="utf-8")
        lay = Path(d) / "layout.json"
        lay.write_text(json.dumps(LAYOUT), encoding="utf-8")
        r = subprocess.run(["node", str(run), str(lay)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[:300]
    assert json.loads(r.stdout) == assign_ids(LAYOUT)
