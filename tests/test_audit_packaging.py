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


def test_source_paths_do_not_depend_on_where_the_demo_is(monkeypatch):
    """The web data is committed and compared in CI: a file path in it must not carry the local folder
    (it carried C:/Projects/... once, which failed CI on every other machine and published the path)."""
    from plctrace.sim.run import load_demo
    absolute = load_demo((ROOT / "demo" / "line").resolve())
    monkeypatch.chdir(ROOT)
    relative = load_demo(Path("demo") / "line")
    files = {t.file for t in absolute.program.tags.values() if t.file}
    assert files == {"line.st"}
    assert files == {t.file for t in relative.program.tags.values() if t.file}


def test_committed_web_data_holds_no_local_paths():
    for f in (ROOT / "web" / "data").glob("*.json"):
        text = f.read_text(encoding="utf-8")
        assert ":/" not in text.replace("https://", "").replace("http://", ""), f"{f.name} holds an absolute path"
        assert str(ROOT.as_posix()) not in text and "\\\\" not in text


def test_a_linked_st_file_keeps_its_name_in_the_folder(tmp_path):
    """A .st file that is a link to a file elsewhere: named as it is in the demo folder, no ValueError."""
    import shutil

    from plctrace.sim.run import load_demo
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    folder = tmp_path / "line"
    shutil.copytree(Path(__file__).parents[1] / "demo" / "line", folder)
    (folder / "line.st").replace(outside / "real.st")
    try:
        (folder / "line.st").symlink_to(outside / "real.st")
    except OSError:
        pytest.skip("this account cannot make symbolic links (Windows without developer mode)")
    demo = load_demo(folder)
    assert {w.file for w in demo.program.writes} == {"line.st"}
