"""Every browser module must at least parse: one bad string literal breaks a whole page, and no other test loads the
front-end. Skipped when node is not installed."""
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted((ROOT / "ui/static/js").glob("*.js"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_js_module_parses(path):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / (path.stem + ".mjs")                    # parse as an ES module, like the browser does
        f.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"{path.name}: {r.stderr.strip()[:400]}"
