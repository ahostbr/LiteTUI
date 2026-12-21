"""Git Bash drive paths (`/c/Projects/x`) reach the SAME file in the guard and in every file tool.

On Windows `Path("/c/Projects/x").is_absolute()` is False, so the tools' old resolver joined it
onto the cwd and wrote `C:\\c\\Projects\\x` (creating the folders) while the deny floor judged the
translated `C:\\Projects\\x`: the guard and the tool acted on different paths (T1488, found by
BasaltCascade's A/B). Now every tool and the guard resolve through `tool_paths.resolve_tool_path`.

The arms below use the msys spelling of a pytest tmp folder, so nothing outside tmp_path is ever
meant to be touched; each also asserts that no `<drive>:\\<drive-letter>` folder was created.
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

@windows_only
def test_write_lands_on_the_translated_path(tmp_path, no_stray):
    target = tmp_path / "made" / "f.txt"
    out = core_tools.tool_write({"path": _msys(target), "content": "hi"})
    assert target.read_text(encoding="utf-8") == "hi", out


@windows_only
def test_read_reads_the_translated_path(tmp_path, no_stray):
    (tmp_path / "f.txt").write_text("needle line\n", encoding="utf-8")
    assert "needle line" in core_tools.tool_read({"path": _msys(tmp_path / "f.txt")})


@windows_only
def test_edit_edits_the_translated_path(tmp_path, no_stray):
    target = tmp_path / "f.txt"
    msys = _msys(target)
    core_tools.tool_write({"path": msys, "content": "alpha beta\n"})   # also records the read edit requires
    out = file_tools.tool_edit({"path": msys, "old_string": "beta", "new_string": "gamma"})
    assert target.read_text(encoding="utf-8") == "alpha gamma\n", out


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
