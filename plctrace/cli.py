"""plctrace command line.

    plctrace scenarios                          list the demo's fault scenarios
    plctrace why M1Run --scenario jam_pe3       run the scenario, load the graph, explain M1Run
    plctrace why C3 --scenario air_low --json   same, as JSON
    plctrace load --scenario jam_pe3 --db store/jam_pe3
                                                write the graph to a Relate store (for `relate` and MCP)
    plctrace why M1Run --db store/jam_pe3       explain from a stored graph, no simulation
    plctrace mcp --scenario jam_pe3             MCP server on stdio, for any MCP client
    plctrace cypher "MATCH (t:Tag {io:'DI'}) RETURN t.short, t.value" --scenario jam_pe3
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

from . import graph
from .plant import check
from .sim.run import load_demo, run_scenario
from .why import Tracer, render

def _default_demo() -> Path:
    """demo/line in a source checkout, else the copy installed with the package (plctrace/demo/line)."""
    repo = Path(__file__).resolve().parents[1] / "demo" / "line"
    return repo if repo.is_dir() else Path(__file__).resolve().parent / "demo" / "line"


DEFAULT_DEMO = _default_demo()


def _demo(args):
    folder = args.demo or DEFAULT_DEMO
    try:
        demo = load_demo(folder)
        for name, text in demo.notes.items():   # a bad note fails here, not as a traceback in the graph build
            graph.parse_note(name, text)
        for w in check(demo.plant, demo.program):   # wiring that loads but is probably wrong
            print(f"warning: {w}", file=sys.stderr)
        return demo
    except (OSError, ValueError, KeyError, yaml.YAMLError) as e:     # a broken folder: say what, no traceback
        msg = e.args[0] if isinstance(e, KeyError) and e.args else e
        sys.exit(f"cannot load the demo folder {folder}: {msg}")


def _conn(args):
    """A connection to a stored graph (--db) or a fresh in-memory graph for --scenario."""
    if args.db and not args.scenario:
        if not Path(args.db).exists():
            sys.exit(f"no Relate store at {args.db}: create it with `plctrace load --db {args.db}`")
        try:
            return graph.connect(args.db, read_only=True)    # reads only: no lock, nothing written
        except graph.StoreError as e:
            sys.exit(str(e))
    if args.db and args.cmd != "load":
        sys.exit(f"`{args.cmd}` reads a store and never rewrites it: drop --scenario, "
                 f"or write the store first with `plctrace load --scenario ... --db {args.db}`")
    demo = _demo(args)
    if args.scenario and args.scenario != "normal" and args.scenario not in demo.scenarios:
        sys.exit(f"unknown scenario {args.scenario!r}; try: {', '.join(demo.scenarios)}")
    name = None if args.scenario in (None, "normal") else args.scenario
    sim = run_scenario(demo, name)
    conn = graph.connect(args.db or ":memory:")
    graph.load(conn, demo, sim.engine, name)
    return conn


def cmd_scenarios(args):
    demo = _demo(args)
    print(f"{demo.plant.line} ({demo.folder})")
    for name, sc in demo.scenarios.items():
        print(f"  {name:15} {sc.get('title', '')}   (ask: {sc.get('ask', '')})")


def _use_color(args) -> bool:
    """Colour on a terminal, unless --no-color or NO_COLOR is set. Turns on ANSI codes on Windows."""
    if args.no_color or os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if sys.platform == "win32":                     # (mypy checks this block only for Windows)
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)                     # STD_OUTPUT_HANDLE
            mode = ctypes.c_uint32()
            if not k.GetConsoleMode(h, ctypes.byref(mode)):
                return False
            k.SetConsoleMode(h, mode.value | 4)         # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except (AttributeError, OSError):
            return False
    return True


def cmd_why(args):
    conn = _conn(args)
    try:
        t = Tracer(conn).why(args.name)
    except KeyError as e:
        sys.exit(str(e.args[0]))
    if args.json:
        print(json.dumps(t.to_dict(), indent=2, default=str))
    else:
        print(render(t, color=_use_color(args)))


def cmd_load(args):
    if not args.db:
        sys.exit("--db is required")
    conn = _conn(args)
    print(json.dumps(graph.counts(conn), indent=2))
    conn.close()
    print(f"graph written to {args.db}")


def cmd_cypher(args):
    conn = _conn(args)
    rows = [dict(r) for r in conn.execute(args.query)]
    print(json.dumps(rows, indent=2, default=str))


def cmd_web(args):
    from .web import export
    for s in export(_demo(args), args.out):
        print(f"  {s['file']:22} {s['title']}")
    print(f"browser data written to {args.out}")


def cmd_mcp(args):
    from .server import main as serve
    serve(args.demo, args.scenario, args.db)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="plctrace", description="Ask a PLC program why an output is off.")
    ap.add_argument("--demo", help="demo folder with .st, plant.yaml, scenarios.yaml (default: demo/line)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--scenario", "-s", help="fault scenario to simulate first (or 'normal')")
        p.add_argument("--db", help="Relate store (directory): read from it, or write to it with load")

    p = sub.add_parser("scenarios", help="list fault scenarios")
    p.set_defaults(fn=cmd_scenarios)
    p = sub.add_parser("why", help="explain a tag, device or zone")
    p.add_argument("name", help="tag (M1Run, C3.Fault), device (M1, PE3) or zone (C3)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-color", action="store_true", help="plain text (also when NO_COLOR is set)")
    common(p)
    p.set_defaults(fn=cmd_why)
    p = sub.add_parser("load", help="simulate and write the graph to a Relate store")
    common(p)
    p.set_defaults(fn=cmd_load)
    p = sub.add_parser("cypher", help="run a Cypher query on the graph")
    p.add_argument("query")
    common(p)
    p.set_defaults(fn=cmd_cypher)
    p = sub.add_parser("web", help="export every scenario for the browser view (web/)")
    repo_web = Path(__file__).resolve().parents[1] / "web"
    p.add_argument("--out", default=str((repo_web if repo_web.is_dir() else Path.cwd() / "web") / "data"),
                   help="where to write (default: web/data in the repo, else ./web/data)")
    p.set_defaults(fn=cmd_web)
    p = sub.add_parser("mcp", help="run the MCP server on stdio (for any MCP client)")
    common(p)
    p.set_defaults(fn=cmd_mcp)

    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args.fn(args)


if __name__ == "__main__":
    main()
