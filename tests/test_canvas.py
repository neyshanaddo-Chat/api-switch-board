"""The app's workflow canvas files: shipped, cached for offline use, and rotation is presentation only."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "app"
BUILTIN = Path(__file__).resolve().parent.parent / "switchboard" / "workflows" / "builtin"


def test_canvas_files_are_loaded_and_cached_offline():
    files = sorted(p.relative_to(APP).as_posix() for p in (APP / "workflows").iterdir())
    assert files, "no canvas files"
    sw = (APP / "sw.js").read_text()
    index = (APP / "index.html").read_text()
    for f in files:
        assert f"'{f}'" in sw, f"{f} missing from sw.js FILES"
        assert f'"{f}"' in index, f"{f} not loaded by index.html"


def test_app_version_matches_everywhere():
    version = json.loads((APP / "version.json").read_text())["version"]
    assert f"const APP_VERSION = '{version}';" in (APP / "app.js").read_text()
    assert f"const CACHE = 'switchboard-v{version}';" in (APP / "sw.js").read_text()


def test_canvas_never_uses_inner_html():
    for f in (APP / "workflows").glob("*.js"):
        assert not re.search(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|\beval\(", f.read_text()), f.name


def test_css_is_served_as_css(tmp_path):
    from switchboard.status import TYPES
    assert TYPES[".css"].startswith("text/css")


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_rotation_changes_only_the_picture():
    script = """
    global.window = {};
    require(process.argv[1]);
    const g = window.SB.graph;
    const out = {};
    for (const file of process.argv.slice(2)) {
      const defn = JSON.parse(require('fs').readFileSync(file, 'utf8'));
      const before = JSON.stringify(defn);
      out[defn.id] = g.ROTATIONS.map((r) => {
        const lay = g.layout(defn, r, {});
        return { r, nodes: lay.nodes.map((n) => [n.id, n.x, n.y]), edges: lay.edges.map((e) => [e.from, e.to, e.color]),
                 same: JSON.stringify(defn) === before };
      });
    }
    console.log(JSON.stringify(out));
    """
    files = sorted(str(p) for p in BUILTIN.glob("*.json"))
    res = subprocess.run(["node", "-e", script, str(APP / "workflows" / "graph.js"), *files],
                         capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    assert set(data) == {"health-check", "approval-alerts", "daily-check-in"}
    for wid, rots in data.items():
        defn = json.loads((BUILTIN / f"{wid}.json").read_text())
        for r in rots:
            assert r["same"], "layout must not change the definition"
            assert [n[0] for n in r["nodes"]] == [n["id"] for n in defn["nodes"]]
            assert [e[:2] for e in r["edges"]] == [[c["from"], c["to"]] for c in defn["connections"]]
            assert all(x % 24 == 0 and y % 24 == 0 for _, x, y in r["nodes"]), "snapped to the 24 grid"
            assert "#39ff14" not in json.dumps(r).lower(), "real-money green is never used"
        # Each rotation is a turn of the same picture: positions differ, order and links don't.
        assert len({json.dumps(r["nodes"]) for r in rots}) == 4


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_a_dragged_node_lands_where_it_was_dropped_in_every_rotation():
    script = """
    global.window = {};
    require(process.argv[1]);
    const g = window.SB.graph;
    const bad = [];
    for (const r of g.ROTATIONS) for (const [x, y] of [[0, 0], [192, 144], [-384, 432], [216, -288], [48, 72]]) {
      const cell = g.cellAt(x, y, r);
      const lay = g.layout({ nodes: [{ id: 'a', type: 'flow.end' }], connections: [], layout: { positions: { a: cell } } }, r, {});
      const n = lay.nodes[0];
      if (Math.abs(n.x - g.snap(x)) > 1 || Math.abs(n.y - g.snap(y)) > 1) bad.push([r, x, y, n.x, n.y]);
    }
    console.log(JSON.stringify(bad));
    """
    res = subprocess.run(["node", "-e", script, str(APP / "workflows" / "graph.js")], capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == []
