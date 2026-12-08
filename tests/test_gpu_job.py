"""T1461 gpu_job: the always-ask door, the VRAM hard refuse, the seat
suspend/resume contract and the tree-kill timeout.

Mocked everywhere: nvidia-smi (gpu_gate.nvidia_smi + ttyguard.run), the engine
backend (seat_snapshot/seat_suspend/seat_resume) and the approval door
(_authorize_action on a real loop in a thread, so the worker-thread bridge is
exercised for real). NO live GPU and no real modal in any test. The ONE real
subprocess is the timeout test, and its sleeper self-limits to 20 s so a
hypothetical missed kill cannot orphan anything long.
"""
from __future__ import annotations

import asyncio
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui import gpu_gate, paths, seat_guard, tool_policy, ttyguard
from litetui.plugins import PLUGIN_LOAD_ORDER
from litetui.plugins import gpu_job_plugin as gj

MODEL = "Ektome-Qwen4-35B-A3B-NVFP4"
ECHO = "echo gpu_job hello"


# ── doubles ─────────────────────────────────────────────────────────────────


class FakeBackend:
    """The seat verbs StrataBackend owns, in the shape seat_guard calls them."""

    name = "basalt"

    def __init__(self, events, *, loaded=True, lying_resume=False, no_seat=False,
                 log_path=None):
        self.events = events
        self.loaded = loaded
        self.lying_resume = lying_resume
        self.no_seat = no_seat
        self.model = MODEL
        self.ctx = 500000
        self._owned = SimpleNamespace(log_path=log_path) if log_path else None

    def host(self):
        return "http://127.0.0.1:8091"

    def seat_snapshot(self, model_id):
        self.events.append("snapshot")
        if self.no_seat or not self.loaded:
            return None
        return {"identifier": model_id, "context": self.ctx, "parallel": 1,
                "status": "idle", "queued": 0}

    def seat_suspend(self, rec):
        self.events.append("suspend")
        self.loaded = False

    def seat_resume(self, rec):
        self.events.append("resume")
        if not self.lying_resume:
            self.loaded = True


class BusyBackend(FakeBackend):
    """A seat that is NOT idle: serving, with a queue behind it."""

    def seat_snapshot(self, model_id):
        self.events.append("snapshot")
        return {"identifier": model_id, "context": self.ctx, "parallel": 1,
                "status": "serving", "queued": 2}


class FakeApp:
    """The app surface run() touches: _loop, model_id, backend, the profile and
    the authorization door. Every door answer is recorded on the shared event
    list so ORDER (door before suspend, suspend before resume) is testable.

    `standing_rules` turns on the ruling-(c) rig: the fake door then runs the
    REAL tool_policy.evaluate with those standing allow rules, so a rule that
    silenced gpu_job would be recorded as decision "allow" instead of
    "confirm" — the suppression path is measured, not asserted about."""

    def __init__(self, loop, backend, events, decision="approve", profile=None):
        self._loop = loop
        self.backend = backend
        self.model_id = backend.model
        self.is_running = True
        self._active_tool_profile = profile
        self.decision = decision
        self.events = events
        self.door_calls = []
        self.standing_rules = None
        self.workspace = None

    def run_worker(self, work, name="", **kw):
        # T1461 fix: the bridge hops the door into a Textual worker
        # (`_ask_in_worker`). Doubled faithfully for what THESE tests measure
        # -- the thread -> worker -> door ordering and the answer mapping --
        # by running the coroutine on the app's loop. A bare task is enough
        # here because the fake door never pushes a screen; the real worker's
        # contexts (active_worker, active_app) are measured against the real
        # app in test_gpu_job_door_bridge.py, not here.
        return self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(work()))

    async def _authorize_action(self, name, args, policy, *, profile=None, **kw):
        self.events.append("door")
        entry = {"name": name, "args": dict(args), "profile": profile,
                 "policy": policy}
        self.door_calls.append(entry)
        if self.standing_rules is not None:
            decision = tool_policy.evaluate(
                profile or tool_policy.INTERACTIVE, policy, args,
                self.workspace or Path.cwd(), tool_name=name,
                always_allow=self.standing_rules)
            entry["decision"] = decision.action
            if decision.action == tool_policy.ALLOW:
                return None    # a standing rule silenced it — the rig shows how
        if self.decision == "approve":
            return None
        return (f"[denied] {self.decision}", False)


@pytest.fixture
def data_root(monkeypatch, tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(paths, "data_root", lambda: root)
    monkeypatch.setattr(seat_guard, "BREADCRUMB", root / "suspended_seat.json")
    return root


@pytest.fixture
def loop():
    lp = asyncio.new_event_loop()
    th = threading.Thread(target=lp.run_forever, daemon=True)
    th.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    th.join(timeout=5)
    lp.close()


@pytest.fixture
def smi(monkeypatch):
    """nvidia-smi, mocked. `apps` is the compute-apps CSV body; `broken` makes
    every query raise; `no_smi` removes the instrument; `gpu_empty` makes the
    GPU query answer with nothing."""
    state = {"apps": "", "gpu": "NVIDIA GeForce RTX 5090, 512", "broken": False,
             "no_smi": False, "gpu_empty": False, "calls": []}

    def fake_smi():
        return None if state["no_smi"] else r"C:\fake\nvidia-smi.exe"

    def fake_run(cmd, **kw):
        state["calls"].append([str(c) for c in cmd])
        if state["broken"]:
            raise OSError("smi died")
        joined = " ".join(str(c) for c in cmd)
        if "--query-gpu=" in joined:
            body = "" if state["gpu_empty"] else state["gpu"] + "\n"
            return SimpleNamespace(stdout=body, returncode=0)
        if "--query-compute-apps=" in joined:
            return SimpleNamespace(stdout=state["apps"], returncode=0)
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(gpu_gate, "nvidia_smi", fake_smi)
    monkeypatch.setattr(ttyguard, "run", fake_run)
    return state


def make_app(loop, events, backend=None, **kw):
    backend = backend if backend is not None else FakeBackend(events)
    return FakeApp(loop, backend, events, **kw), backend


def log_files(data_root: Path) -> list[Path]:
    d = data_root / "output" / "gpu_jobs"
    return sorted(d.glob("*.log")) if d.is_dir() else []


# ── registration and policy shape ───────────────────────────────────────────


def test_gpu_job_is_in_the_load_order_and_registers_under_its_own_id():
    assert "litetui.plugins.gpu_job_plugin" in PLUGIN_LOAD_ORDER
    seen = []
    ctx = SimpleNamespace(app=object(), tool=lambda spec, fn, **kw: seen.append((spec, kw)))
    gj._register(ctx)
    spec, kw = seen[0]
    assert spec["function"]["name"] == "gpu_job"
    assert kw["policy"] is tool_policy.GPU_JOB_POLICY


def test_the_registered_policy_stays_quiet_outside_strict():
    """Door one (_execute_tool) must NOT ask under interactive/autonomous —
    the tool's own enriched door does, in every mode except strict. The
    enriched door's fresh policy is the one with confirm_always."""
    pol = tool_policy.GPU_JOB_POLICY
    assert pol.capabilities == frozenset({tool_policy.PROCESS_EXECUTION})
    assert pol.confirm_always is False
    assert gj._ASK_POLICY.confirm_always is True


def test_a_standing_rule_never_silences_gpu_job(tmp_path):
    """Ruling (c), Claude Sentinel 2026-12-07: every job asks, every time, in
    every profile — a recorded always-allow click is not an explicit yes for a
    NEW specific VRAM load. Both doors keep confirming WITH the rule present,
    and the control proves the rig is meaningful: an identical policy WITHOUT
    always_ask IS silenced by the same rule (existing semantics preserved)."""
    caps = tool_policy.GPU_JOB_POLICY.classify({"command": ECHO}, tmp_path)
    rules = frozenset({tool_policy.rule_key("gpu_job", caps)})
    # Door one under strict: the rule is present and STILL confirms.
    d = tool_policy.evaluate(tool_policy.STRICT, tool_policy.GPU_JOB_POLICY,
                             {"command": ECHO}, tmp_path, tool_name="gpu_job",
                             always_allow=rules)
    assert d.action == tool_policy.CONFIRM
    # The tool-side enriched door under interactive: same.
    d = tool_policy.evaluate(tool_policy.INTERACTIVE, gj._ASK_POLICY,
                             {"command": ECHO}, tmp_path, tool_name="gpu_job",
                             always_allow=rules)
    assert d.action == tool_policy.CONFIRM
    # CONTROL: the rule silences a policy that did not opt out of it.
    control = tool_policy.ToolPolicy(
        frozenset({tool_policy.PROCESS_EXECUTION}), "control",
        confirm_always=True)
    ckey = tool_policy.rule_key("control", control.classify({}, tmp_path))
    d = tool_policy.evaluate(tool_policy.INTERACTIVE, control, {}, tmp_path,
                             tool_name="control", always_allow=frozenset({ckey}))
    assert d.action == tool_policy.ALLOW


def test_run_door_asks_even_with_a_standing_rule(loop, data_root, smi, tmp_path):
    """The whole path, not just evaluate: with the gpu_job rule recorded, the
    real evaluate inside the door still says CONFIRM, the human is asked, and
    the approved job runs."""
    caps = tool_policy.GPU_JOB_POLICY.classify({"command": ECHO}, tmp_path)
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    app.standing_rules = frozenset({tool_policy.rule_key("gpu_job", caps)})
    app.workspace = tmp_path
    out = gj.run({"command": ECHO}, app)
    assert app.door_calls[0]["decision"] == "confirm"
    assert "[gpu_job] completed" in out


def test_the_schema_contract_the_drift_gate_checks():
    spec = gj.SPEC
    assert spec["type"] == "function"
    fn = spec["function"]
    assert fn["name"] == "gpu_job"          # file name == tool name
    assert fn["description"]
    assert fn["parameters"]["required"] == ["command"]


# ── the always-ask door ─────────────────────────────────────────────────────


def test_autonomous_seat_is_still_asked_with_the_enriched_card(loop, data_root, smi):
    """Ryan's hard rule: autonomous ("auto-approve") never skips the yes, and
    the card carries the command line, the timeout and the log path."""
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    out = gj.run({"command": ECHO, "name": "gate_pr"}, app)
    assert "door" in events and events.index("door") < events.index("suspend")
    assert len(app.door_calls) == 1
    call = app.door_calls[0]
    assert call["name"] == "gpu_job"
    assert call["profile"] == tool_policy.INTERACTIVE   # the forced judgment
    assert call["args"]["command"] == ECHO
    assert call["args"]["timeout_s"] == 1800            # (iv) the 30-min default
    assert call["args"]["log_path"].endswith("gate_pr.log")
    # (ii) the log landed next to where output/tasks lives, under data_root.
    files = log_files(data_root)
    assert len(files) == 1
    assert re.match(r"^\d{8}T\d{6}Z_gate_pr\.log$", files[0].name)
    text = files[0].read_text(encoding="utf-8")
    assert text.startswith("# gpu_job started")
    assert f"# command: {ECHO}" in text
    assert "gpu_job hello" in text                      # the job's own stdout
    # the result: status, path, tail, seat restored + health OK.
    assert "[gpu_job] completed" in out
    assert str(files[0]) in out
    assert "gpu_job hello" in out
    assert "health read-back OK" in out
    assert events.index("suspend") < events.index("resume")


def test_interactive_seat_asks_exactly_once(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.INTERACTIVE)
    out = gj.run({"command": ECHO}, app)
    assert len(app.door_calls) == 1                      # run()'s door is THE prompt
    assert app.door_calls[0]["policy"].confirm_always is True
    assert "[gpu_job] completed" in out


def test_strict_seat_defers_to_the_standard_door(loop, data_root, smi):
    """Under strict, _execute_tool's own door already confirms PROCESS_EXECUTION
    one moment before run() — a second modal would be noise, not safety, so
    run() does not ask again."""
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.STRICT)
    out = gj.run({"command": ECHO}, app)
    assert app.door_calls == []
    assert "[gpu_job] completed" in out


def test_denied_approval_never_runs_anything(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS,
                            decision="denied by user")
    out = gj.run({"command": ECHO}, app)
    assert out == "[denied] denied by user"
    assert "suspend" not in events
    assert log_files(data_root) == []


def test_no_event_loop_fails_closed(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    app._loop = None
    out = gj.run({"command": ECHO}, app)
    assert "event loop is not running" in out
    assert "NOT started" in out
    assert "suspend" not in events
    assert log_files(data_root) == []


# ── (iii) the VRAM hard refuse ──────────────────────────────────────────────


def test_vram_hard_refuse_names_pids_and_mib_and_resumes(loop, data_root, smi):
    smi["apps"] = "4242, 20480\n99, 512\n"
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    out = gj.run({"command": ECHO}, app)
    assert "refused" in out
    assert "pid 4242" in out and "20480 MiB" in out
    assert "pid 99" not in out                           # under the floor: not named
    assert "suspend" in events and "resume" in events    # the engine came back
    assert events.index("suspend") < events.index("resume")
    assert log_files(data_root) == []                    # the job never started


def test_unverifiable_gpu_is_a_refuse_not_a_pass(loop, data_root, smi):
    """THE ZERO: an empty result from a broken instrument is not absence — an
    unreadable nvidia-smi refuses instead of waving the job through."""
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    smi["no_smi"] = True
    out = gj.run({"command": ECHO}, app)
    assert "no nvidia-smi" in out and "NOT started" in out
    assert log_files(data_root) == []

    smi["no_smi"] = False
    smi["broken"] = True
    out = gj.run({"command": ECHO}, app)
    assert "did not answer" in out and "NOT started" in out

    smi["broken"] = False
    smi["gpu_empty"] = True
    out = gj.run({"command": ECHO}, app)
    assert "no GPU at all" in out and "NOT started" in out
    assert log_files(data_root) == []


def test_seat_not_idle_refuses_before_suspend_and_before_the_door(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS,
                            backend=BusyBackend(events))
    out = gj.run({"command": ECHO}, app)
    assert "refused before suspending" in out
    assert "not idle" in out
    assert app.door_calls == []                          # the yes is not spent
    assert "suspend" not in events
    assert log_files(data_root) == []


# ── (iv) the timeout and the tree kill ──────────────────────────────────────


def test_timeout_kills_only_the_job_tree_and_resumes(loop, data_root, smi, monkeypatch, tmp_path):
    sleeper = tmp_path / "sleeper.py"
    sleeper.write_text("import time\nprint('sleeper up', flush=True)\ntime.sleep(20)\n",
                       encoding="utf-8")
    real_kill = ttyguard.kill_tree
    seen = []

    def spy(pid, proc=None):
        seen.append((pid, proc))
        return real_kill(pid, proc)

    monkeypatch.setattr(ttyguard, "kill_tree", spy)
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    t0 = time.monotonic()
    out = gj.run({"command": f"{sys.executable} {sleeper}", "timeout_s": 1}, app)
    assert time.monotonic() - t0 < 40                    # killed, not waited out
    assert "TIMED OUT" in out
    assert "tree death CONFIRMED" in out or "tree death NOT confirmed" in out
    assert len(seen) == 1 and isinstance(seen[0][0], int) and seen[0][0] > 0
    assert "resume" in events                            # the seat came back anyway
    files = log_files(data_root)
    assert len(files) == 1
    assert "# gpu_job started" in files[0].read_text(encoding="utf-8")


def test_spawn_failure_still_resumes_the_seat(loop, data_root, smi, monkeypatch):
    def boom(*a, **kw):
        raise OSError("spawn exploded")

    monkeypatch.setattr(ttyguard, "popen", boom)
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    out = gj.run({"command": ECHO}, app)
    assert "could not be started" in out and "OSError" in out
    assert "suspend" in events and "resume" in events    # the finally held


# ── resume + health read-back ───────────────────────────────────────────────


def test_health_readback_failure_is_loud_and_never_success(loop, data_root, smi, tmp_path):
    engine_log = tmp_path / "engine.log"
    engine_log.write_text("engine up\nmodel loaded\nengine boom line\n", encoding="utf-8")
    events: list = []
    backend = FakeBackend(events, lying_resume=True, log_path=engine_log)
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS, backend=backend)
    out = gj.run({"command": ECHO}, app)
    assert out.startswith("⚠ gpu_job")
    assert "SEAT NOT CONFIRMED HEALTHY" in out
    assert "NOT a success" in out
    assert "SEAT HEALTH READ-BACK FAILED" in out
    assert "engine boom line" in out                     # the engine log tail
    assert f"/load {MODEL}" in out
    assert "health read-back OK" not in out              # never a success
    assert "[gpu_job] completed" in out                  # the job itself DID finish —
    # ...and the banner says the CALL is not a success anyway.


# ── no local seat (remote backend / model not loaded) ───────────────────────


def test_no_seat_still_runs_the_vram_gate(loop, data_root, smi):
    events: list = []
    backend = FakeBackend(events, no_seat=True)
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS, backend=backend)
    out = gj.run({"command": ECHO}, app)
    assert "[gpu_job] completed" in out
    assert "nothing to suspend" in out
    assert "suspend" not in events and "resume" not in events

    smi["apps"] = "777, 4096\n"
    out = gj.run({"command": ECHO}, app)
    assert "refused" in out and "pid 777" in out and "4096 MiB" in out
    assert len(log_files(data_root)) == 1                # only the first, clean run


# ── arguments ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [0, -5, 20000, 14401, "abc", True, None, False])
def test_timeout_validation_rejects_everything_out_of_bounds(bad, loop, data_root, smi):
    if bad is None:
        pytest.skip("None means 'use the default' — covered by the happy path")
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    out = gj.run({"command": ECHO, "timeout_s": bad}, app)
    assert out.startswith("[error] gpu_job")
    assert "timeout_s" in out
    assert "door" not in events                          # rejected before the door


@pytest.mark.parametrize("bad", [None, "", "   ", 123, ["echo"]])
def test_command_is_required_and_must_be_a_string(bad, loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    args = {"command": bad} if bad is not None else {}
    out = gj.run(args, app)
    assert out.startswith("[error] gpu_job")
    assert "command" in out
    assert "door" not in events


def test_max_timeout_is_accepted(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    out = gj.run({"command": ECHO, "timeout_s": 14400}, app)
    assert "[gpu_job] completed" in out
    assert app.door_calls[0]["args"]["timeout_s"] == 14400


def test_slug_comes_from_name_or_the_command(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    gj.run({"command": ECHO, "name": "gate pr!!"}, app)
    gj.run({"command": f"{sys.executable} C:\\scratch\\gate_pr.py --fp6"}, app)
    gj.run({"command": ECHO, "name": "x" * 60}, app)
    names = [p.name for p in log_files(data_root)]
    assert len(names) == 3
    assert names[0].endswith("_gate-pr.log")
    assert names[1].endswith("_gate_pr.log")             # interpreter token skipped
    assert len(names[2].rsplit("_", 1)[-1][:-4]) <= 40   # bounded


def test_missing_arguments_never_reach_the_door(loop, data_root, smi):
    events: list = []
    app, _ = make_app(loop, events, profile=tool_policy.AUTONOMOUS)
    assert gj.run("not-a-dict", app).startswith("[error]")
    assert "door" not in events and "suspend" not in events