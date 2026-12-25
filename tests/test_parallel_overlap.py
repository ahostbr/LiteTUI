"""Independent calls of one round run side by side for everybody (parallel_tools.overlap_waves),
results still in call order; and the LiteSuite bridge is reached without the """

# ruff: noqa: F811 - the `app` fixture is imported and then named as a parameter
import asyncio
import threading
import time

import pytest
from test_parallel_tools import (  # noqa: F401 - `app` fixture
    SLOW_S,
    app,
    call,
    overlapped,
    run_round,
)

from litetui import parallel_tools, tasks, tool_policy, ttyguard
from litetui.plugins import core_tools

TOOL = "mcp__fake__slow"


def waves(*calls, hints=None, writes=False):
    return parallel_tools.overlap_waves(
        list(calls), lambda n, a: parallel_tools.describe(n, a, writes=writes and n == "powershell",
                                                          hints=(hints or {}).get(n)))


def browser(sid, **extra):
    return ("mcp__litesuite-tools__browser", {"action": "click", "session_id": sid, **extra})


SHELL = ("powershell", {"command": "a"})
SHELL2 = ("powershell", {"command": "b"})


def test_ryans_round_of_browser_tool_search_and_powershell_is_one_run():
    assert waves(browser("a"), ("tool_search", {"query": "x"}), SHELL) == [[0, 1, 2]]


def test_the_same_session_is_one_after_another_and_different_sessions_overlap():
    assert waves(browser("a"), browser("a", x=1), browser("b")) == [[0], [1, 2]]
    create = ("mcp__litesuite-tools__browser", {"action": "create", "url": "u"})
    assert waves(create, (create[0], {"action": "create", "url": "v"})) == [[0], [1]]


def test_writes_and_tools_that_wait_for_a_person_run_alone():
    for alone in (("write", {"path": "a"}), ("edit", {"path": "a"}), ("ask_user_question", {}),
                  ("self_compact", {}), ("subagent", {"prompt": "p"}), ("unknown_tool", {})):
        assert waves(browser("a"), alone, browser("b")) == [[0], [1], [2]], alone
    assert waves(SHELL, SHELL2, writes=True) == [[0], [1]]
    assert waves(browser("a", path="shot.png"), ("read", {"path": "shot.png"})) == [[0], [1]]


def test_a_local_read_waits_for_whatever_may_have_written():
    read = ("read", {"path": "log"})
    assert waves(SHELL, read) == [[0], [1]]
    assert waves(browser("a"), ("grep", {"pattern": "x"})) == [[0], [1]]
    assert waves(("web_fetch", {"url": "u"}), read, SHELL, SHELL2) == [[0, 1, 2, 3]]


def test_mcp_hints_decide_where_a_server_gives_them():
    a, b = ("mcp__s__get", {"q": 1}), ("mcp__s__get", {"q": 2})
    assert waves(a, b) == [[0], [1]]                                    # no hint: one at a time per tool
    assert waves(a, b, hints={"mcp__s__get": {"readOnlyHint": True}}) == [[0, 1]]
    assert waves(a, browser("z"), hints={"mcp__s__get": {"destructiveHint": True}}) == [[0], [1]]


def test_identical_calls_and_unusable_args_do_not_overlap():
    assert waves(SHELL, SHELL) == [[0], [1]]
    assert waves(("powershell", None), SHELL) == [[0], [1]]


# ── the real agent loop ──────────────────────────────────────────────────────

def add(app, policy=tool_policy.READ_POLICY):
    spec = {"type": "function", "function": {"name": TOOL, "description": "fixture",
            "parameters": {"type": "object", "properties": {"tag": {"type": "string"},
                                                            "session_id": {"type": "string"}}}}}
    lock = threading.Lock()

    def slow(args):
        t0 = time.monotonic()
        time.sleep(float(args.get("s", SLOW_S)))
        with lock:
            app.spans.append((args["tag"], t0, time.monotonic()))
        return f"{args['tag']} done"
    app.plugins.add_tool("test", spec, slow, policy=policy)


def calls(*tags, **seconds):
    return [call(i, TOOL, {"tag": t, "session_id": t, "s": seconds.get(t, SLOW_S)}) for i, t in enumerate(tags)]


@pytest.mark.asyncio
async def test_with_no_setting_independent_calls_overlap_and_results_keep_call_order(app, monkeypatch):
    assert app.settings.parallel_tool_calls is False
    add(app)
    results, _ = await run_round(app, monkeypatch, calls("a", "b", "c", a=SLOW_S * 2))  # a finishes LAST
    assert [m["content"] for m in results] == ["a done", "b done", "c done"]
    assert [t for t, *_ in app.spans][-1] == "a" and overlapped(app.spans)


@pytest.mark.asyncio
async def test_approvals_are_asked_one_at_a_time_and_a_denial_stops_the_rest(app, monkeypatch):
    from litetui.tool_approval import ONCE
    add(app, tool_policy.ToolPolicy(frozenset({tool_policy.PROCESS_EXECUTION}), "fixture"))
    app._active_tool_profile = tool_policy.STRICT
    asked, open_now = [], []

    async def approve(*args, **kwargs):
        open_now.append(1)
        assert len(open_now) == 1, "two approval dialogs at once"
        await asyncio.sleep(.05)
        open_now.pop()
        asked.append(1)
        return ONCE if len(asked) == 1 else None          # the second is denied
    monkeypatch.setattr("litetui.app.show_dialog", approve)
    requests = []

    async def create(**kwargs):
        from test_parallel_tools import Stream
        requests.append(kwargs)
        return Stream(calls=calls("a", "b", "c")) if len(requests) == 1 else Stream("done")
    monkeypatch.setattr("litetui.app.model_transport.for_app", lambda a: __import__("types").SimpleNamespace(create=create))
    events = []
    app._rpc_emit = events.append
    async with app.run_test() as pilot:
        app._materialise_convo()
        app._stream()
        for _ in range(200):
            await pilot.pause(.05)
            if any(e.get("stopReason") for e in events):
                break
    results = [m["content"] for m in app.conversation if m.get("role") == "tool"]
    assert len(asked) == 2 and [t for t, *_ in app.spans] == ["a"]
    assert results[0] == "a done" and "denied" in results[1].lower() and "cancelled" in results[2]


@pytest.mark.asyncio
async def test_the_loop_breaker_records_in_call_order(app, monkeypatch):
    add(app)
    await run_round(app, monkeypatch, calls("a", "b", a=SLOW_S * 2))
    assert [r for _, _, r in app._loop_history] == ["a done", "b done"]


@pytest.mark.skipif(core_tools.powershell_exe() is None, reason="no PowerShell on PATH")
def test_cancel_reaches_both_of_two_shells_running_side_by_side():
    ttyguard.CANCELLABLE.update(proc=None, cancelled=False, kill_confirmed=True, beside=[])
    out = {}

    def run(tag):
        out[tag] = core_tools.tool_powershell({"command": "Start-Sleep 30"})
    threads = [threading.Thread(target=run, args=(t,)) for t in ("a", "b")]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not ttyguard.CANCELLABLE.get("beside"):
        time.sleep(.05)
    live = [ttyguard.CANCELLABLE["proc"], *ttyguard.CANCELLABLE["beside"]]
    assert len(live) == 2
    ttyguard.CANCELLABLE["cancelled"] = True              # what action_cancel_tool does
    for other in ttyguard.CANCELLABLE["beside"][:]:
        other.cancelled_by_user = True
    for proc in live:
        ttyguard.kill_tree(proc.pid, proc)
    for t in threads:
        t.join(25)
    assert all("cancel" in out[t].lower() for t in ("a", "b")), out
    assert ttyguard.CANCELLABLE["proc"] is None and not ttyguard.CANCELLABLE["beside"]
    assert ttyguard.CANCELLABLE["cancelled"] is False


def test_a_promoted_shell_hands_the_cancel_slot_back_to_the_one_beside_it():
    class P:
        pass
    a, b, slot_a, slot_b, fg = P(), P(), tasks.ProcessSlot(), tasks.ProcessSlot(), {"proc": None}
    tasks.publish_process(slot_a, a, fg)
    tasks.publish_process(slot_b, b, fg)
    tasks.promote_process(slot_b, tasks.new_task("powershell", {}, "c"), fg)
    assert fg["proc"] is a and not fg["beside"]


def test_the_prompt_says_independent_calls_belong_in_one_response():
    assert "one response" in parallel_tools.OVERLAP_NOTE and "later one" in parallel_tools.OVERLAP_NOTE
