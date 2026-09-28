"""The browser's world<->render conversion (ui/static/js/spatial.js) must equal app/spatial/frames.py."""
import json
import pathlib
import shutil
import subprocess

import numpy as np
import pytest

from app.spatial.frames import apply_h, world_to_render

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_and_python_conversions_agree(tmp_path):
    H = [[0.004, 0.0005, -1.0], [0.0002, 0.006, -2.0], [0.00001, 0.0002, 1.0]]
    pts = [(0, 0, 0), (3.5, 2.0, 1.7), (-1, 9, 0.2)]
    src = (ROOT / "ui/static/js/spatial.js").read_text(encoding="utf-8").replace("export ", "")
    js = src + f"\nconsole.log(JSON.stringify({{r: {json.dumps(pts)}.map(p => worldToRender(...p)), " \
               f"h: [[100, 800], [2000, 1200]].map(([x, y]) => projectH({json.dumps(H)}, x, y))}}));"
    f = tmp_path / "t.js"
    f.write_text(js, encoding="utf-8")
    out = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, timeout=30).stdout)
    assert np.allclose(out["r"], [world_to_render(p) for p in pts])
    assert np.allclose(out["h"], [apply_h(H, p) for p in [(100, 800), (2000, 1200)]])
