"""Audit D-1: the demo line must ship inside the package, or `plctrace` fails after `pip install`.

The full check (build the wheel, install it in a clean venv, run `plctrace why` from a temp folder)
is the `wheel` job in .github/workflows/tests.yml. These tests catch the usual way it breaks: a new
demo file that the package-data patterns do not cover."""
import fnmatch
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]

tomllib = pytest.importorskip("tomllib") if sys.version_info >= (3, 11) else pytest.importorskip("tomli")


def _setuptools():
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]


def test_every_demo_file_is_package_data():
    st = _setuptools()
    assert st["package-dir"]["plctrace.demo"] == "demo"
    assert "plctrace.demo" in st["packages"]
    patterns = st["package-data"]["plctrace.demo"]
    demo = ROOT / "demo"
    files = [p.relative_to(demo).as_posix() for p in demo.rglob("*") if p.is_file()]
    assert files
    missing = [f for f in files if not any(fnmatch.fnmatch(f, pat) for pat in patterns)]
    assert not missing, f"demo files the wheel would leave out: {missing}"


def test_every_subpackage_is_listed():
    listed = set(_setuptools()["packages"])
    found = {".".join(p.parent.relative_to(ROOT).parts) for p in (ROOT / "plctrace").rglob("__init__.py")}
    assert found <= listed, f"packages missing from pyproject: {found - listed}"


def test_installed_layout_falls_back_to_the_packaged_demo(tmp_path, monkeypatch):
    """Without a checkout around it, the CLI looks in plctrace/demo/line (where the wheel puts it)."""
    from plctrace import cli
    fake = tmp_path / "site-packages" / "plctrace" / "cli.py"
    fake.parent.mkdir(parents=True)
    monkeypatch.setattr(cli, "__file__", str(fake))
    assert cli._default_demo() == fake.parent / "demo" / "line"
