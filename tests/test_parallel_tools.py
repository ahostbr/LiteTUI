"""T1455-C: with parallel_tool_calls on, a round's shell calls run side by side through the
existing background tasks (parallel_tools.background_plan + _execute_tool's T499 path)."""

import json
import threading
import time
from types import SimpleNamespace as NS

import pytest
from _owned_seat import owned_app

from litetui import parallel_tools, tasks, tool_policy
from litetui.plugins import core_tools
from litetui.settings import Settings

SHELLS = {"bash", "powershell", "slow", "subagent", "small_task"}


def plan(calls, writes=lambda n, a: n in {"write", "edit"}):
    return parallel_tools.background_plan(calls, backgroundable=lambda n: n in SHELLS, writes=writes)


# ── the plan (pure) ──────────────────────────────────────────────────────────

def test_all_but_the_last_shell_go_to_the_background():
    sh = ("bash", {"command": "x"})
    assert plan([sh, sh, sh]) == {0, 1}
    assert plan([("read", {"path": "a"}), sh, ("view_image", {"path": "a.png"}), sh]) == {1}
    assert plan([("powershell", {"command": "a"}), ("bash", {"command": "b"})]) == {0}


def test_nothing_to_overlap_below_two_shells():
    assert plan([("bash", {"command": "x"})]) == set()
    assert plan([("read", {"path": "a"}), ("bash", {"command": "x"}), ("view_image", {"path": "b"})]) == set()
    assert plan([]) == set()


def test_subagent_small_task_and_questions_are_never_planned():
    sh = ("bash", {"command": "x"})
    assert plan([("subagent", {"prompt": "p"}), ("small_task", {"prompt": "q"}), sh]) == set()
    assert plan([("subagent", {"prompt": "p"}), sh, sh]) == {1}


def fanout(calls, local=lambda a: True):
    return parallel_tools.local_fanout_plan(calls, backgroundable=lambda n: n in SHELLS, local=local)


def test_two_or_more_local_subagents_start_together_all_but_the_last():
    """Ryan 12-05: "Make sure that we're able to use this new parallelization technique that Basalt added"."""
    sub = ("subagent", {"prompt": "p"})
    assert fanout([sub, sub, sub]) == {0, 1}
    assert fanout([("read", {"path": "a"}), sub, ("bash", {"command": "x"}), sub]) == {1}   # shells are not its business
    assert fanout([sub]) == set() and fanout([]) == set()
    assert fanout([("subagent", {"prompt": "p", "background": True}), sub, sub]) == {1}       # already background
    assert fanout([("subagent", None), sub, sub]) == {1}                                       # unusable args
    assert fanout([("small_task", {"prompt": "q"}), ("small_task", {"prompt": "q"})]) == set()


def test_cloud_or_unsure_children_keep_todays_order():
    sub = ("subagent", {"prompt": "p"})
    cloud = ("subagent", {"prompt": "p", "backend": "codex", "model": "m"})
    assert fanout([sub, sub], local=lambda a: False) == set()
    assert fanout([cloud, sub, sub], local=lambda a: a.get("backend") != "codex") == {1}
    assert fanout([cloud, cloud], local=lambda a: a.get("backend") != "codex") == set()

    def boom(a):
        raise RuntimeError("route unreadable")
    assert fanout([sub, sub, sub], local=boom) == set()


def test_a_shell_followed_by_a_write_stays_in_the_foreground():
    sh = ("bash", {"command": "x"})
    w = ("edit", {"path": "a.py"})
    assert plan([sh, w, sh, sh]) == {2}          # shell 0 waits for nothing; the edit waits for it
    assert plan([sh, sh, w]) == set()
    assert plan([w, w, sh, sh]) == {2}           # writes before the shells finish before they start


def test_a_writes_check_that_raises_counts_as_a_write():
    def boom(n, a):
        raise RuntimeError("x")
    sh = ("bash", {"command": "x"})
    assert plan([sh, ("mcp_thing", {}), sh, sh], writes=boom) == {2}


def test_unusable_args_and_explicit_background_are_not_planned():
    sh = ("bash", {"command": "x"})
    assert plan([("bash", None), sh, sh]) == {1}
    assert plan([("bash", {"command": "x", "background": True}), sh, sh]) == {1}


def test_prompt_note_tells_the_model_to_split_and_not_chain():
    note = parallel_tools.PROMPT_NOTE
    assert "SEPARATE tool calls in ONE response" in note
    assert "Do not chain independent commands with && or ;" in note
    assert "cwd" in note and "[inbox from task]" in note


# ── the shell cwd argument ───────────────────────────────────────────────────

def test_shell_schemas_offer_cwd():
    from litetui import tool_schemas
    for name in ("bash", "powershell"):
        assert "cwd" in tool_schemas.load(name)["function"]["parameters"]["properties"], name


@pytest.mark.skipif(core_tools.powershell_exe() is None, reason="no PowerShell on PATH")
def test_powershell_runs_in_the_given_cwd(tmp_path):
    out = core_tools.tool_powershell({"command": "(Get-Location).Path", "cwd": str(tmp_path)})
    assert str(tmp_path).lower() in out.lower()


# ── the real agent loop ──────────────────────────────────────────────────────

class Stream:
    def __init__(self, content=None, calls=None):
        self.delta = NS(content=content, reasoning_content=None, tool_calls=calls)

    def __aiter__(self):
        async def chunks():
            yield NS(choices=[NS(delta=self.delta, finish_reason="stop")], usage=None)
        return chunks()

    async def close(self):
        pass


def call(index, name, args):
    return NS(index=index, id=f"call-{index}", function=NS(name=name, arguments=json.dumps(args)))


SLOW_S = 0.6
PROCESS_FIXTURE = tool_policy.ToolPolicy(frozenset({tool_policy.PROCESS_EXECUTION}), "fixture process")


@pytest.fixture
def app(monkeypatch):
    a = owned_app(initial_backend="lmstudio", initial_model="fixture")
    a._connect = lambda: None
    monkeypatch.setattr(a.backend, "_native_models", lambda: [
        {"id": "fixture", "loaded_context_length": 8192, "type": "llm"},
    ])
    a.settings = Settings(autocompact_enabled=False, wake_after_compact=False,
                          clear_screen_after_compact=False, tool_auto_background_s=0,
                          tool_policy_profile=tool_policy.AUTONOMOUS)
    a.conversation = [{"role": "system", "content": "Test agent"},
                      {"role": "user", "content": "check three things"}]
    a._system = lambda *args: None
    a.model_id = "fixture"
    a.available_models = ["fixture"]
    a._kick_card_summary = lambda *args: None

    async def ready(**kwargs):
        pass
    a._ensure_chat_ready = ready
    a.spans = []                         # (name, start, end) per slow call, in completion order
    lock = threading.Lock()

    def slow(args):
        t0 = time.monotonic()
        time.sleep(SLOW_S)
        with lock:
            a.spans.append((args["tag"], t0, time.monotonic()))
        return f"{args['tag']} done"
    spec = {"type": "function", "function": {"name": "slow", "description": "fixture",
            "parameters": {"type": "object", "properties": {"tag": {"type": "string"},
                                                            "background": {"type": "boolean"}}}}}
    a.plugins.add_tool("test", spec, slow, policy=tool_policy.READ_POLICY)
    real_bg = tasks.backgroundable
    monkeypatch.setattr(tasks, "backgroundable", lambda n: n == "slow" or real_bg(n))
    a.wakes = []
    a._deliver_inbox = a.wakes.append
    return a


async def run_round(app, monkeypatch, calls, *, wakes=0):
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        return Stream(calls=calls) if len(requests) == 1 else Stream("done")
    monkeypatch.setattr("litetui.app.model_transport.for_app", lambda a: NS(create=create))
    events = []
    app._rpc_emit = events.append
    async with app.run_test() as pilot:
        app._materialise_convo()
        app._stream()
        for _ in range(200):
            await pilot.pause(.05)
            if any(e.get("stopReason") for e in events) and len(app.wakes) >= wakes:
                break
    assert len(requests) == 2
    return [m for m in app.conversation if m.get("role") == "tool"], events


def overlapped(spans):
    """True when every call started before any of them finished."""
    return max(s for _, s, _ in spans) < min(e for _, _, e in spans)


@pytest.mark.asyncio
async def test_on_independent_shells_overlap_and_results_keep_call_order(app, monkeypatch):
    app.settings.parallel_tool_calls = True
    started = time.monotonic()
    results, events = await run_round(app, monkeypatch, [call(i, "slow", {"tag": f"s{i}"}) for i in range(3)],
                                      wakes=2)
    assert [m["tool_call_id"] for m in results] == ["call-0", "call-1", "call-2"]
    assert [m["content"].startswith("[task ") for m in results] == [True, True, False]
    assert results[2]["content"] == "s2 done"
    assert len(app.spans) == 3 and overlapped(app.spans)
    assert max(e for *_, e in app.spans) - min(s for _, s, _ in app.spans) < 3 * SLOW_S
    assert sorted("s0 done" in w["body"] or "s1 done" in w["body"] for w in app.wakes) == [True, True]
    assert {"type": "parallel_tools", "calls": 3, "backgrounded": 2} in events
    assert time.monotonic() - started > SLOW_S


@pytest.mark.asyncio
async def test_off_runs_one_at_a_time_exactly_as_before(app, monkeypatch):
    app.settings.parallel_tool_calls = False
    results, events = await run_round(app, monkeypatch, [call(i, "slow", {"tag": f"s{i}"}) for i in range(3)])
    assert [m["content"] for m in results] == ["s0 done", "s1 done", "s2 done"]
    spans = sorted(app.spans, key=lambda s: s[1])
    assert all(spans[k + 1][1] >= spans[k][2] for k in range(2))
    assert not app.wakes and not any(e.get("type") == "parallel_tools" for e in events)


@pytest.mark.asyncio
async def test_local_subagents_overlap_with_parallel_tool_calls_off(app, monkeypatch):
    """The fan-out does not wait for the shell trial's switch; `slow` stands in for a local subagent."""
    app.settings.parallel_tool_calls = False
    monkeypatch.setattr(parallel_tools, "LOCAL_FANOUT", frozenset({"slow"}))
    app._subagent_child_is_local = lambda args: True
    results, events = await run_round(app, monkeypatch, [call(i, "slow", {"tag": f"s{i}"}) for i in range(3)],
                                      wakes=2)
    assert [m["content"].startswith("[task ") for m in results] == [True, True, False]
    assert len(app.spans) == 3 and overlapped(app.spans)
    assert {"type": "parallel_tools", "calls": 3, "backgrounded": 2} in events


@pytest.mark.asyncio
async def test_non_local_subagents_still_run_one_at_a_time(app, monkeypatch):
    app.settings.parallel_tool_calls = False
    monkeypatch.setattr(parallel_tools, "LOCAL_FANOUT", frozenset({"slow"}))
    app._subagent_child_is_local = lambda args: False
    results, events = await run_round(app, monkeypatch, [call(i, "slow", {"tag": f"s{i}"}) for i in range(3)])
    assert [m["content"] for m in results] == ["s0 done", "s1 done", "s2 done"]
    spans = sorted(app.spans, key=lambda s: s[1])
    assert all(spans[k + 1][1] >= spans[k][2] for k in range(2))
    assert not any(e.get("type") == "parallel_tools" for e in events)


def test_a_child_is_local_only_with_the_toggle_on_and_a_local_route(app, monkeypatch):
    from litetui import settings_runtime, subagent_routing
    state = {"enabled": True, "route": {"backend": "basalt", "model": "Ektome"}}
    svc = NS(global_value=lambda key: (True, state["enabled"]) if key == "allow_local_subagents" else (False, None))
    monkeypatch.setattr(settings_runtime, "service_for", lambda a: svc)
    seen = []

    def route(a, explicit_model=None):
        seen.append(explicit_model)
        return dict(state["route"])
    monkeypatch.setattr(subagent_routing, "resolve_route", route)
    assert app._subagent_child_is_local({"prompt": "p"}) is True                       # follows the parent: basalt
    assert app._subagent_child_is_local({"prompt": "p", "backend": "codex", "model": "x"}) is False
    assert app._subagent_child_is_local({"prompt": "p", "model": "other"}) is True and seen[-1] == "other"
    state["route"] = {"backend": "codex", "model": "gpt"}
    assert app._subagent_child_is_local({"prompt": "p"}) is False                      # a cloud route
    state.update(enabled=False, route={"backend": "basalt", "model": "Ektome"})
    assert app._subagent_child_is_local({"prompt": "p"}) is False                      # the expert toggle off


@pytest.mark.asyncio
async def test_same_path_writes_keep_order_and_shells_after_them_still_overlap(app, monkeypatch, tmp_path):
    app.settings.parallel_tool_calls = True
    target = tmp_path / "same.txt"
    calls = [call(0, "write", {"path": str(target), "content": "A"}),
             call(1, "write", {"path": str(target), "content": "B"}),
             call(2, "slow", {"tag": "s2"}), call(3, "slow", {"tag": "s3"})]
    results, _ = await run_round(app, monkeypatch, calls, wakes=1)
    assert target.read_text(encoding="utf-8") == "B"
    assert [m["name"] for m in results] == ["write", "write", "slow", "slow"]
    assert results[2]["content"].startswith("[task ") and results[3]["content"] == "s3 done"
    assert overlapped(app.spans)


@pytest.mark.asyncio
async def test_a_write_after_shells_keeps_them_in_the_foreground(app, monkeypatch, tmp_path):
    app.settings.parallel_tool_calls = True
    target = tmp_path / "after.txt"
    calls = [call(0, "slow", {"tag": "s0"}), call(1, "slow", {"tag": "s1"}),
             call(2, "write", {"path": str(target), "content": "W"})]
    results, _ = await run_round(app, monkeypatch, calls)
    assert [m["content"] for m in results[:2]] == ["s0 done", "s1 done"]
    assert not app.wakes and target.read_text(encoding="utf-8") == "W"


@pytest.mark.asyncio
@pytest.mark.skipif(core_tools.powershell_exe() is None, reason="no PowerShell on PATH")
async def test_the_deny_floor_still_refuses_a_planned_background_call(app, monkeypatch):
    """No dangerous command runs: the floor refuses before any process starts (test_deny_floor's
    INCIDENT, whose path is an example folder)."""
    app.settings.parallel_tool_calls = True
    incident = (r"$home='C:\ExampleProjects\LiteTUI\temp-working-dir\t1018-main-red-home'; "
                r"Remove-Item $home -Recurse -Force -ErrorAction SilentlyContinue")
    calls = [call(0, "slow", {"tag": "s0"}), call(1, "powershell", {"command": incident}),
             call(2, "slow", {"tag": "s2"})]
    results, events = await run_round(app, monkeypatch, calls, wakes=1)
    assert {"type": "parallel_tools", "calls": 3, "backgrounded": 2} in events
    assert "DENY FLOOR" in results[1]["content"]
    assert results[0]["content"].startswith("[task ") and results[2]["content"] == "s2 done"


@pytest.mark.asyncio
async def test_each_planned_call_still_meets_its_own_approval(app, monkeypatch):
    from litetui.tool_approval import ONCE
    app.settings.parallel_tool_calls = True
    app._active_tool_profile = tool_policy.STRICT   # strict asks before process execution
    spec = {"type": "function", "function": {"name": "proc", "description": "fixture",
            "parameters": {"type": "object", "properties": {"tag": {"type": "string"},
                                                            "background": {"type": "boolean"}}}}}
    ran = []
    app.plugins.add_tool("test", spec, lambda args: ran.append(args["tag"]) or "ran", policy=PROCESS_FIXTURE)
    real_bg = tasks.backgroundable
    monkeypatch.setattr(tasks, "backgroundable", lambda n: n == "proc" or real_bg(n))
    asked = []

    async def approve(*args, **kwargs):
        asked.append(args)
        return ONCE
    monkeypatch.setattr("litetui.app.show_dialog", approve)
    results, _ = await run_round(app, monkeypatch, [call(i, "proc", {"tag": f"p{i}"}) for i in range(3)],
                                 wakes=2)
    assert len(asked) == 3
    assert sorted(ran) == ["p0", "p1", "p2"]
    assert [m["content"].startswith("[task ") for m in results] == [True, True, False]
