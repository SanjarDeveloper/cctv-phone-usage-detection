"""Camera-picture zone geometry (ui/static/js/zone_geom.js) must agree with the server's polygon rules."""
import json
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.zones.model import polygon_area, simple_polygon, validate

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def polys():
    rnd = random.Random(7)
    out = [[[.1, .1], [.5, .1], [.5, .5], [.1, .5]],                                  # square
           [[.1, .1], [.5, .5], [.5, .1], [.1, .5]],                                  # bow-tie
           [[.1, .1], [.9, .1], [.5, .8]],                                            # triangle
           [[.1, .1], [.9, .1], [.9, .9], [.5, .3], [.1, .9]],                        # concave
           [[.1, .1], [.9, .1], [.9, .10015]],                                        # sliver
           [[.5 + .4 * __import__("math").cos(i / 33 * 6.283), .5 + .4 * __import__("math").sin(i / 33 * 6.283)] for i in range(33)]]
    for _ in range(200):
        out.append([[rnd.random(), rnd.random()] for _ in range(rnd.randint(3, 9))])
    return out


def run_js(cases, fn):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "g.mjs").write_text((ROOT / "ui/static/js/zone_geom.js").read_text(encoding="utf-8"), encoding="utf-8")
        (Path(d) / "run.mjs").write_text(
            "import * as g from './g.mjs'; import fs from 'fs';"
            "const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));"
            f"console.log(JSON.stringify(cases.map(c => {fn})));", encoding="utf-8")
        (Path(d) / "in.json").write_text(json.dumps(cases), encoding="utf-8")
        r = subprocess.run(["node", str(Path(d) / "run.mjs"), str(Path(d) / "in.json")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[:400]
    return json.loads(r.stdout)


def test_simple_and_area_agree_with_the_server():
    cases = polys()
    js = run_js(cases, "[g.isSimple(g.round4(c)), g.area(g.round4(c))]")
    for c, (simple, area) in zip(cases, js):
        r = [[round(x, 4), round(y, 4)] for x, y in c]
        assert simple == simple_polygon(r), c
        assert abs(area - polygon_area(r)) < 1e-9


def test_a_shape_the_editor_accepts_is_accepted_by_the_server():
    cases = polys()
    ok = run_js(cases, "g.validatePoly(c)")
    for c, reason in zip(cases, ok):
        zone = {"id": "z", "name": "Z", "polygon": c, "space": "image", "cameras": ["office1"]}
        try:
            validate({"zones": [zone]}, ["office1", "office2"])
            server_ok = True
        except ValueError:
            server_ok = False
        assert (reason is None) == server_ok, (c, reason)


def test_freehand_is_simplified_to_at_most_32_points_and_point_in_polygon():
    import math
    stroke = [[.5 + .3 * math.cos(i / 400 * 6.283), .5 + .3 * math.sin(i / 400 * 6.283)] for i in range(400)]
    res = run_js([stroke], "[g.freehandToPolygon(c).length, g.validatePoly(g.freehandToPolygon(c))]")[0]
    assert 6 <= res[0] <= 32 and res[1] is None
    inside = run_js([[[.5, .5], [.1, .1]]], "[g.pointInPolygon(c[0], [[.2,.2],[.8,.2],[.8,.8],[.2,.8]]), g.pointInPolygon(c[1], [[.2,.2],[.8,.2],[.8,.8],[.2,.8]])]")[0]
    assert inside == [True, False]
    assert run_js([[[.9, .2], [.1, .7]]], "g.rectPoly(c[0], c[1])")[0] == [[.1, .2], [.9, .2], [.9, .7], [.1, .7]]
