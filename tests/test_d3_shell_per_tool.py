"""D3 (harness review 2026-12-07): a tool that runs a command must NAME the
shell it runs through, and a shell that dies at once must report a visible
ERROR — never a 0-second result that reads like a finished probe returning
nothing.

The incident: PowerShell syntax placed in `monitor`'s `command=` died in
Git Bash at 0 s, and the end notice read exactly like an empty result. THE
ZERO lore arriving through a different door: an empty result is not absence
until the same search has found something known to be there — and a dead
shell must never be allowed to masquerade as one.

Two arms, per the review card:
  1. a command that FAILS (non-zero exit) gets an ERROR notice carrying the
     exit code and the tail of what the shell printed — proven both through
     a stand-in shell and, when the box has one, through the real Git Bash
     fed PowerShell-only syntax;
  2. a genuinely EMPTY SUCCESS (exit 0, no output) still reads as empty —
     the fix must not turn every quiet command into a failure.
"""
import sys
import time

import pytest

from litetui import agent_monitor as am


def py_argv(command):
    # `command` is Python source here, so the tests need no shell quoting.
    return [sys.executable, "-u", "-c", command], False


def wait_for(cond, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(am, "BATCH_S", 0.05)
    made = []

    def build(argv=py_argv, **kw):
        out = []
        service = am.MonitorService(
            deliver=kw.pop("deliver", out.append), convo_id=lambda: "c1",
            running=lambda: True, argv=argv, data_root=lambda: tmp_path, **kw)
        made.append(service)
        return service, out

    yield build
    for service in made:
        service.stop_all()


def mon_of(service, text):
    return service._monitors[text.split()[1]]


def bodies(out):
    return "\n".join(out)


# ── arm 1: a failure must read as a failure ─────────────────────────────────

def test_a_command_that_exits_non_zero_gets_an_error_notice_with_code_and_output(make):
    service, out = make()
    mon = mon_of(service, service.run({
        "command": "import sys; print('boom on stderr', file=sys.stderr); sys.exit(127)"}))
    assert wait_for(lambda: mon.state == am.ENDED)
    notice = out[-1]
    assert "ERROR" in notice, notice
    assert "127" in notice, notice
    # The shell's own words are quoted, so the seat can tell WHAT died.
    assert "boom on stderr" in notice, notice
    assert "not an empty result" in notice, notice


def test_a_command_that_fails_silently_still_gets_an_error_notice(make):
    """No output at all + non-zero exit: the notice must carry the code and
    say so, because there is nothing else to distinguish it from success."""
    service, out = make()
    mon = mon_of(service, service.run({"command": "import sys; sys.exit(3)"}))
    assert wait_for(lambda: mon.state == am.ENDED)
    notice = out[-1]
    assert "ERROR" in notice and "3" in notice, notice
    assert "last output" not in notice, notice  # nothing was printed: say nothing fake


def test_powershell_syntax_fed_to_the_real_shell_reads_as_a_loud_error(make, monkeypatch):
    """THE incident itself, reproduced: PowerShell-only syntax through the
    REAL default shell (Git Bash on this box). bash answers 'command not
    found' and exits 127 — the notice must be an ERROR naming both, never a
    neutral 'ended' that reads like a probe returning nothing.

    Skipped where the box has no bash: the cmd.exe fallback answers the same
    way, but asserting its exact words would test Windows, not D3."""
    from litetui.plugins import core_tools

    if core_tools.bash_exe() is None:
        pytest.skip("no bash on this box; the fallback arm would test cmd.exe's wording")
    service, out = make(argv=None)  # None -> the service's real _default_argv
    mon = mon_of(service, service.run({"command": "Get-Date -Format O"}))
    assert wait_for(lambda: mon.state == am.ENDED)
    assert mon.exit_code not in (0, None), "PowerShell syntax must not succeed in bash"
    notice = out[-1]
    assert "ERROR" in notice, notice
    assert str(mon.exit_code) in notice, notice
    assert "Get-Date" in bodies(out), "the shell's complaint must reach the seat"


# ── arm 2: a genuinely empty success still reads as empty ───────────────────

def test_a_silent_success_still_reads_as_an_empty_end_not_an_error(make):
    service, out = make()
    mon = mon_of(service, service.run({"command": "pass"}))
    assert wait_for(lambda: mon.state == am.ENDED)
    assert mon.exit_code == 0
    notice = out[-1]
    assert "ERROR" not in notice, notice
    assert "ended: the command exited with exit code 0" in notice, notice


def test_a_fast_empty_success_is_not_flagged_as_a_dead_shell(make):
    """The '~1 second with no stdout' shape from the review card: a command
    that finishes at once with exit 0 is a legitimate empty result. The fix
    keys on the EXIT CODE, not on speed — otherwise every fast grep-with-no-
    matches would cry ERROR."""
    service, out = make()
    mon = mon_of(service, service.run({"command": "import time; time.sleep(0.05)"}))
    assert wait_for(lambda: mon.state == am.ENDED)
    assert mon.seconds < 5.0  # fast, but the assertion that matters is below
    assert "ERROR" not in out[-1], out[-1]


# ── the doc arm: every shell-running tool names its shell ───────────────────

def test_the_monitor_description_names_the_shell_command_actually_runs_through():
    from litetui import tool_schemas
    from litetui.plugins import agent_monitor_plugin as amp
    from litetui.plugins import core_tools

    note = amp._shell_note()
    assert note, "the shell note must never be empty"
    exe = core_tools.bash_exe()
    if exe is not None:
        assert "bash" in note.lower(), note
    else:
        assert "cmd.exe" in note.lower(), note
    spec = tool_schemas.load("monitor", shell_note=note)
    desc = spec["function"]["description"]
    assert "{shell_note}" not in desc, "the placeholder reached the model unfilled"
    assert note in desc, "the description must carry the shell name, not just a pointer"


def test_the_plugin_registers_monitor_with_the_shell_note_filled():
    """Registration, not just the loader: the spec the app actually offers
    must carry the filled description (a bare load() would leave the
    placeholder for the model to read)."""
    from types import SimpleNamespace

    from litetui.plugins import agent_monitor_plugin as amp

    seen = {}
    ctx = SimpleNamespace(
        app=SimpleNamespace(_deliver_inbox=lambda m: None, call_from_thread=lambda fn: fn(),
                            convo_id="c1", is_running=True, _gui_quitting=False, seat=None),
        tool=lambda spec, fn, **kw: seen.update(spec=spec),
    )
    # MonitorService needs the app attributes above only at call time;
    # registration itself must not fail on a stub.
    amp._register(ctx)
    desc = seen["spec"]["function"]["description"]
    assert "{shell_note}" not in desc
    low = desc.lower()
    assert "bash" in low or "cmd.exe" in low, desc[:200]