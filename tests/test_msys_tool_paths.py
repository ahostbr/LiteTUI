"""Git Bash drive paths (`/c/Projects/x`) reach the SAME file in the guard and in every file tool.

On Windows `Path("/c/Projects/x").is_absolute()` is False, so the tools' old resolver joined it
onto the cwd and wrote `C:\\c\\Projects\\x` (creating the folders) while the deny floor judged the
translated `C:\\Projects\\x`: the guard and the tool acted on different paths (T1488, found by
BasaltCascade's A/B). Now every tool and the guard resolve through `tool_paths.resolve_tool_path`.

The arms use the msys spelling of a pytest tmp folder. No arm writes outside tmp_path even with
the fix switched off: the writing tools (write, edit) are spied on and the arm asserts the path they
were about to touch; the rest are read-only or need an existing target.
"""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from litetui import deny_floor, file_state, file_tools, tool_paths, tool_policy  # noqa: E402
from litetui.plugins import core_tools, delete_plugin  # noqa: E402

windows_only = pytest.mark.skipif(os.name != "nt", reason="Git Bash /c/ spelling is a Windows path form")


@pytest.fixture(autouse=True)
def _clean_read_tracker():
    file_state.forget_all()
    yield
    file_state.forget_all()


def _msys(path: Path) -> str:
    """`C:\\Users\\x\\t` -> `/c/Users/x/t`."""
    drive, rest = os.path.splitdrive(str(path))
    return "/" + drive[0].lower() + rest.replace("\\", "/")


def _stray_folder(path: Path) -> Path:
    """Where the old resolver would have landed: `<drive>:\\<letter>` (e.g. `C:\\c`)."""
    drive = os.path.splitdrive(str(path))[0]
    return Path(drive + "\\" + drive[0].lower())


@pytest.fixture()
def no_stray(tmp_path):
    stray = _stray_folder(tmp_path)
    if stray.exists():
        pytest.skip(f"{stray} already exists on this machine; the arm could not tell who made it")
    yield stray
    assert not stray.exists(), f"a tool wrote outside its target: {stray} now exists"


# ── the translation itself ──────────────────────────────────────────────────

@windows_only
@pytest.mark.parametrize("text,expected", [
    ("/c/Projects/x", "c:/Projects/x"),   # the drive letter keeps its case, exactly as the deny floor always did
    ("/C/Projects/x", "C:/Projects/x"),
    ("/d/a/b.txt", "d:/a/b.txt"),
    ("/c", "c:/"),
    ("/c/", "c:/"),
])
def test_git_bash_drive_spellings_become_windows_paths(text, expected):
    assert tool_paths.msys_drive_path(text) == expected


@pytest.mark.parametrize("text", [
    "C:\\Projects\\x", "C:/Projects/x", "Projects/x", "c/Projects", "/cc/Projects", "/Projects/x", "", "~/x",
])
def test_anything_else_is_left_alone(text):
    assert tool_paths.msys_drive_path(text) == text


@windows_only
def test_the_resolver_does_not_join_a_drive_path_onto_the_cwd(tmp_path):
    got = tool_paths.resolve_tool_path("/c/Projects/x/f.py")
    assert got == Path("C:/Projects/x/f.py")
    assert "\\c\\Projects" not in str(got)


def test_a_relative_path_still_joins_the_base_or_the_cwd(tmp_path):
    assert tool_paths.resolve_tool_path("a/b.txt", tmp_path) == tmp_path / "a" / "b.txt"
    assert tool_paths.resolve_tool_path("a/b.txt") == Path.cwd() / "a" / "b.txt"
    assert tool_paths.resolve_tool_path(None, tmp_path) == tmp_path


# ── each tool lands on the translated path ──────────────────────────────────
#
# No arm may write outside pytest's tmp_path, even with the fix switched off (Sentinel, 2026-12-21:
# a mutation run of the first design really created C:\\c). The tools that WRITE are therefore spied
# on: the arm records the path they are about to open or lock and asserts it, and nothing real is
# written anywhere. The read-only tools (read, grep) and the ones that need an existing target
# (delete, shell cwd) stay real: with the fix off they find nothing at the wrong path and fail.

def _same(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


@windows_only
def test_write_targets_the_translated_path(tmp_path, no_stray, monkeypatch):
    opened_for_write, made = [], []
    real_open = Path.open

    class _Sink:
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def write(self, text):
            return len(text)

    def spy_open(self, mode="r", *a, **k):
        if "w" in mode or "a" in mode or "x" in mode:
            opened_for_write.append(self)
            return _Sink()
        return real_open(self, mode, *a, **k)

    monkeypatch.setattr(Path, "open", spy_open)
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: made.append(self))
    target = tmp_path / "f.txt"          # its folder exists, so a correct resolution makes no folder
    out = core_tools.tool_write({"path": _msys(target), "content": "hi"})
    assert len(opened_for_write) == 1 and _same(opened_for_write[0], target), (out, opened_for_write)
    assert made == [], made


@windows_only
def test_read_reads_the_translated_path(tmp_path, no_stray):
    (tmp_path / "f.txt").write_text("needle line\n", encoding="utf-8")
    assert "needle line" in core_tools.tool_read({"path": _msys(tmp_path / "f.txt")})


@windows_only
def test_edit_targets_the_translated_path(tmp_path, no_stray, monkeypatch):
    import contextlib
    from litetui import shared_state
    locked, edited = [], []

    @contextlib.contextmanager
    def spy_lock(path, *a, **k):
        locked.append(Path(path))
        yield

    monkeypatch.setattr(shared_state, "coordinated_write", spy_lock)
    monkeypatch.setattr(file_tools, "_edit_locked", lambda args: edited.append(args["path"]) or "edited")
    target = tmp_path / "f.txt"
    out = file_tools.tool_edit({"path": _msys(target), "old_string": "a", "new_string": "b"})
    assert out == "edited" and len(locked) == 1 and _same(locked[0], target), (out, locked)


@windows_only
def test_grep_searches_the_translated_path(tmp_path, no_stray):
    (tmp_path / "f.txt").write_text("a needle here\n", encoding="utf-8")
    out = file_tools.tool_grep({"pattern": "needle", "path": _msys(tmp_path)})
    assert "needle" in out and "[error]" not in out, out


@windows_only
def test_delete_removes_the_translated_path(tmp_path, no_stray):
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    app = types.SimpleNamespace(_active_tool_profile=tool_policy.STRICT)
    out = delete_plugin.run({"paths": [_msys(victim)]}, app)
    assert "removed" in out and not victim.exists(), out


@windows_only
def test_a_shell_cwd_is_the_translated_folder(tmp_path, no_stray):
    out = core_tools._run_shell(["cmd", "/c", "cd"], shell=False, timeout=30, cwd=_msys(tmp_path))
    assert os.path.normcase(str(tmp_path.resolve())) in os.path.normcase(out), out


@windows_only
def test_the_app_binds_the_translated_path_for_write_and_cwd(tmp_path):
    """app.py's write-path and shell-cwd binding use the shared resolver, not a private copy."""
    source = (Path(core_tools.__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert source.count("from litetui.tool_paths import resolve_tool_path as _resolve_path") == 2
    assert "from litetui.file_tools import _resolve_path" not in source


# ── the guard and the tool agree ────────────────────────────────────────────

@windows_only
def test_the_guard_and_the_tool_resolve_a_git_bash_path_to_the_same_file(tmp_path):
    msys = _msys(tmp_path / "sub" / "f.txt")
    tool_side = deny_floor.resolve_path(tool_paths.resolve_tool_path(msys))
    floor_side = deny_floor._resolve(msys, tmp_path, Path.home())
    policy_side = tool_policy._resolve_path(msys, tmp_path)
    assert tool_side == floor_side == policy_side == (tmp_path / "sub" / "f.txt").resolve()


@windows_only
def test_a_git_bash_path_inside_the_workspace_is_judged_inside_it(tmp_path):
    """The write classifier used to see `<workspace>\\c\\...` (outside) for a path the tool then
    wrote at the real location; both now name the real location."""
    target = tmp_path / "f.txt"
    assert tool_policy._resolve_path(_msys(target), tmp_path) == target.resolve()
