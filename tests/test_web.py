import json
import shutil
import subprocess
from pathlib import Path

import pytest

from plctrace.sim.run import load_demo
from plctrace.web import ansi_html, export

ROOT = Path(__file__).parents[1]


def test_ansi_to_html():
    assert ansi_html("\033[1;31mFAULT\033[0m a<b") == '<span class="a1 a31">FAULT</span> a&lt;b'
    # dim text with a bold part inside: the reset ends both, as in a terminal
    assert ansi_html("\033[2mx \033[1my\033[0m z") == '<span class="a2">x </span><span class="a2 a1">y</span> z'


def test_export_writes_every_scenario(tmp_path):
    demo = load_demo(ROOT / "demo" / "line")
    listing = export(demo, tmp_path)
    assert [s["name"] for s in listing] == ["normal", *demo.scenarios]
    jam = json.loads((tmp_path / "jam_pe3.json").read_text(encoding="utf-8"))
    path = jam["names"]["m1run"]
    assert jam["traces"][path]["causes"][0]["tag"] == "PE3"
    assert jam["names"]["c1"] == path and jam["names"]["pe3"]          # zones and devices resolve
    assert "Stmt" in jam["graph"]["nodes"] and all("expr" not in s for s in jam["graph"]["nodes"]["Stmt"])
    assert '<span class="a1 a31">FAULT' in jam["traces"][path]["html"]


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules" / "@relate" / "relate-wasm").exists(),
                    reason="needs node and `npm install` (the Relate WASM package)")
def test_web_data_loads_in_relate_wasm():
    """web/data as committed, loaded into Relate WASM with the page's own queries."""
    r = subprocess.run(["node", str(ROOT / "tests" / "web_smoke.mjs")], capture_output=True, text=True,
                       cwd=ROOT, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "web smoke test ok" in r.stdout
