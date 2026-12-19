"""T1475: a refused launch leaves its reason where the program that opened the terminal can read it.

The terminal of a spawned seat closes with its process, so the printed error lives for a few dozen
milliseconds. Real child processes: argument checks refuse before any agent home, window or engine.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
REFUSED = ["--backend", "basalt", "--model", "m", "--thinking-level", "high", "--create-agent", "Seat",
           "--agent-id", "11111111-1111-4111-8111-111111111111", "--model-path", "C:/m/x.basalt"]


def run(tmp_path, args, code="from litetui.cli import main; main()", handoff=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LITEHARNESS_", "LITETUI_"))}
    env.update(PYTHONPATH=str(SRC), LITETUI_DATA_ROOT=str(tmp_path))
    target = tmp_path / "handoff" / "seat.txt"
    if handoff:
        env["LITETUI_LAUNCH_REFUSAL_FILE"] = str(target)
    done = subprocess.run([sys.executable, "-c", code, *args], env=env, cwd=tmp_path, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)
    return done, target


def test_a_refused_launch_writes_its_reason_and_still_prints_it(tmp_path):
    done, target = run(tmp_path, REFUSED)
    reason = "--model-path for Basalt requires --start-server"
    assert done.returncode == 2 and reason in done.stderr
    assert target.read_text(encoding="utf-8") == reason
    assert not (tmp_path / ".agents").exists()


def test_an_unexpected_error_before_the_window_is_written_too(tmp_path):
    code = ("import litetui.settings as s\n"
            "def boom(): raise RuntimeError('settings are broken')\n"
            "s.load = boom\nfrom litetui.cli import main; main()")
    done, target = run(tmp_path, [], code)
    assert done.returncode == 1 and "Traceback" in done.stderr
    assert target.read_text(encoding="utf-8") == "RuntimeError: settings are broken"


@pytest.mark.parametrize("args", [REFUSED])
def test_CONTROL_no_handoff_path_changes_nothing(tmp_path, args):
    done, target = run(tmp_path, args, handoff=False)
    assert done.returncode == 2 and "requires --start-server" in done.stderr
    assert not target.exists()


def test_an_unwritable_handoff_path_never_hides_the_printed_error(tmp_path):
    (tmp_path / "handoff").write_text("a file where the folder should be", encoding="utf-8")
    done, _ = run(tmp_path, REFUSED)
    assert done.returncode == 2 and "requires --start-server" in done.stderr


def test_the_seats_own_children_do_not_inherit_the_path(tmp_path):
    code = ("import os, litetui.settings as s\n"
            "def probe(): raise RuntimeError(str('LITETUI_LAUNCH_REFUSAL_FILE' in os.environ))\n"
            "s.load = probe\nfrom litetui.cli import main; main()")
    _, target = run(tmp_path, [], code)
    assert target.read_text(encoding="utf-8") == "RuntimeError: False"
