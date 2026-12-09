"""T1049-B1 — a locked seat's CONFIRM goes to the agent that spawned it, by inbox.

Owner (04169351): "whatever agent spawned the light qi instance should be babysitting it".
Owner (6e280dd4): typed CONFIRM in an agent-launched seat -> "The launching agent";
an agent-launched LiteGUI's CONFIRM -> "No, launching agent".
Plan ab8969c2, approved by Dijkstra 5ef7612a; Marquee da3eb064 (E2, Q1), 26d5b28c.

Every arm drives the REAL door (`LiteTUI._authorize_action`) on a real LiteTUI with a
destructive argv under INTERACTIVE, so the decision is a CONFIRM. The seat's `send` is
stubbed (the harness is disabled in the suite); answers arrive through
`_receive_mail`, the monitor's per-message step.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

import pytest

from litetui import app as m
from litetui import approval_relay, harness, runtime_log, seat_authority, tool_policy
from litetui.tool_policy import INTERACTIVE
from _owned_seat import owned_app

SPAWNER = "leader-4f1e2d3c-0000-0000-0000-000000000001"
DESTRUCTIVE = {"command": "rm -rf ./build"}


@pytest.fixture(autouse=True)
def disposable_presence(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "AGENTS_DIR", tmp_path)


def _registered_parent(a, parent):
    a.seat.registered = True
    (harness.AGENTS_DIR / f"{a.seat.agent_id}.json").write_text(
        json.dumps({"agent_id": a.seat.agent_id, "spawned_by": parent}), encoding="utf-8")
    if parent:
        # T0340 (0166909e, 2026-10-03): agent answer authority requires a
        # REGISTERED approver — create() computes human_only from
        # _registered(approver), and can_answer refuses every answer of a
        # human_only authority, so an unregistered spawner's APPROVE mail
        # falls through as ordinary mail and the wait never resolves. In
        # production the spawner is in the registry; the fixture must put it
        # there too.
        (harness.AGENTS_DIR / f"{parent}.json").write_text(
            json.dumps({"agent_id": parent}), encoding="utf-8")


def _seat(spawner=SPAWNER, *, agent_launched=False, rpc=False, host=False):
    a = owned_app()
    a.settings.tool_policy_profile = INTERACTIVE
    a._active_tool_profile = INTERACTIVE
    # The relay's audit is fail-closed (c047ffa3, "verify repository audit
    # readiness"): create() records the request into the conversation store
    # BEFORE anyone is asked, and persistence_ready needs BOTH a materialised
    # store (an owned seat's is staged until something writes it) AND a
    # user-role message to bind the audit to (create() indexes the LAST one;
    # with no conversation the index is None and the audit raises). t0495's
    # ready() is the same two-line pattern; without it every arm here dies
    # 'audit-error' before a single message is sent.
    # 🔴 ORDER MATTERS — t0495 IMPORTS THIS FIXTURE: materialising before the
    # profile lines above would birth the conversation settings from the
    # GLOBAL default (autonomous), and chosen_tool_profile then resolves to
    # that instead of the fixture's INTERACTIVE — flipping seat ceilings in
    # every importer's tests (measured: t0495's extra0 relayed instead of
    # refusing at the level check).
    a._materialise_convo()
    a._append({"role": "user", "content": "relay fixture: give the audit a message to bind to"})
    a._spawned_seat = bool(spawner)
    a._owner_seat = False
    a._spawner_id = spawner
    _registered_parent(a, spawner)
    a._agent_launched = agent_launched
    a._rpc = rpc
    a._approval_host = host
    return a


def _ryans(a):
    a._spawned_seat, a._owner_seat, a._pty_term = False, True, None
    return a


@pytest.fixture
def wire(monkeypatch):
    """Record sends, log lines, system lines; booby-trap every human door."""
    state = {"sent": [], "log": [], "said": []}
    monkeypatch.setattr(runtime_log, "record",
                        lambda event, **kw: state["log"].append((event, kw)) or True)

    def no_dialog(*_a, **_k):
        raise AssertionError("a modal opened; the spawner owns this CONFIRM")

    monkeypatch.setattr(m, "show_dialog", no_dialog)

    def arm(a, *, send_ok=True, registered=True):
        a.seat.registered = registered

        def send(to, body, **metadata):
            state["sent"].append((to, body))
            return send_ok

        a.seat.send = send
        a._system = state["said"].append

        async def no_rpc(*_a, **_k):
            raise AssertionError("the rpc host was asked; the spawner owns this CONFIRM")

        monkeypatch.setattr(m.tool_approval, "approve_over_rpc", no_rpc)
        return state

    return arm


async def _door(a, tmp_path, source):
    a._hook_source = source
    return await a._authorize_action("bash", DESTRUCTIVE, tool_policy.SHELL_POLICY, workspace=tmp_path)


async def _until_sent(state, limit=5.0):
    """Bounded: where nothing is ever sent (the pre-B code), fail instead of hang."""
    for _ in range(int(limit / 0.01)):
        if state["sent"]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("nothing was sent to the spawner")


async def _answer(a, state, verb, sender=SPAWNER):
    await _until_sent(state)
    ident = re.search(r"appr-[0-9a-f]{12}", state["sent"][0][1]).group(0)
    delivered = []
    a._deliver_inbox = delivered.append
    # Real inbox mail carries the seat it is addressed to, and can_answer has
    # required `to == authority.requester` since 0166909e (2026-10-03): a bare
    # {"from","body"} answer is ineligible and falls through as ordinary mail,
    # so the waiting future never resolves. The T0210 arm below already sends
    # the field; this helper predates the check.
    a._receive_mail({"to": a.seat.agent_id, "from": sender, "body": f"{verb} {ident}"})
    return ident, delivered


def _relay_log(state):
    return [kw for event, kw in state["log"] if event == "approval_relay"]


# ── R3 (i) and M2: every source of a seat WITH a spawner goes to the spawner ─

@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["scheduled", "harness", "child-result", "goal", "typed", "rpc"])
async def test_RELAY_the_spawner_approves_and_the_turn_continues(wire, tmp_path, source):
    a = _seat()
    state = wire(a)
    answering = asyncio.create_task(_answer(a, state, "APPROVE"))
    refusal = await _door(a, tmp_path, source)
    ident, delivered = await answering
    assert refusal is None, refusal
    assert state["sent"][0][0] == SPAWNER
    body = state["sent"][0][1]
    assert body.startswith(f"[APPROVAL {ident}]") and f"APPROVE {ident}" in body and "rm -rf ./build" in body
    assert delivered == [], "the answer was delivered as a turn"
    assert _relay_log(state) == [dict(site="app.authorize", component="relay", operation=source,
                                      name="bash", id=ident, status="approved")]
    assert not a._stop_requested


@pytest.mark.asyncio
async def test_RELAY_a_spawner_DENY_stops_the_turn(wire, tmp_path):
    a = _seat()
    state = wire(a)
    answering = asyncio.create_task(_answer(a, state, "DENY"))
    text, ok = await _door(a, tmp_path, "scheduled")
    await answering
    assert ok is False and a._stop_requested
    assert a._stop_reason == "[stopped — the request's spawning agent denied bash]"
    assert _relay_log(state)[0]["status"] == "denied"


@pytest.mark.asyncio
async def test_RELAY_ii_an_absent_spawner_is_refused_logged_and_stops(wire, tmp_path):
    """`send` refused by the registry (the spawner is gone): no wait."""
    a = _seat()
    state = wire(a, send_ok=False)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert ok is False and a._stop_requested and "not reachable" in a._stop_reason
    assert [kw["status"] for kw in _relay_log(state)] == ["absent"]


@pytest.mark.asyncio
async def test_RELAY_ii_a_silent_spawner_times_out_logged_and_stops(wire, tmp_path):
    a = _seat()
    a.settings.relay_approval_timeout_s = 0.05
    state = wire(a)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert ok is False and a._stop_requested and "did not answer" in a._stop_reason
    assert [kw["status"] for kw in _relay_log(state)] == ["timeout"]


@pytest.mark.asyncio
async def test_RELAY_an_unregistered_seat_cannot_relay(wire, tmp_path):
    a = _seat()
    state = wire(a, registered=False)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert ok is False and state["sent"] == [] and [kw["status"] for kw in _relay_log(state)] == ["absent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hook_test, stops", [(False, True), (True, False)])
async def test_RELAY_stops_even_for_stop_on_denial_False_and_only_a_hook_test_is_exempt(
        wire, tmp_path, hook_test, stops):
    """Dijkstra K1(a), REPLACING B1's arm that pinned the opposite: the Claude bridge
    (claude_tools._decide) passes stop_on_denial=False, and a relay refusal must still
    end its turn (Marquee S1(b)). The hook Test button runs no turn, so it alone does not."""
    a = _seat()
    state = wire(a, send_ok=False)
    a._hook_source = "scheduled"
    text, ok = await a._authorize_action("bash", DESTRUCTIVE, tool_policy.SHELL_POLICY,
                                         workspace=tmp_path, stop_on_denial=False, hook_test=hook_test)
    assert ok is False and a._stop_requested is stops


# ── accidents are not answers ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ACCIDENT_a_reply_from_another_agent_or_to_an_unknown_id_is_ordinary_mail(wire, tmp_path):
    a = _seat()
    a.settings.relay_approval_timeout_s = 0.3
    state = wire(a)
    turn = asyncio.create_task(_door(a, tmp_path, "scheduled"))
    await _until_sent(state)
    ident = re.search(r"appr-[0-9a-f]{12}", state["sent"][0][1]).group(0)
    delivered = []
    a._deliver_inbox = delivered.append
    stray = {"from": "someone-else", "body": f"APPROVE {ident}"}
    unknown = {"from": SPAWNER, "body": "APPROVE appr-000000000000"}
    chatter = {"from": SPAWNER, "body": "hello"}
    for msg in (stray, unknown, chatter):
        a._receive_mail(msg)
    assert delivered == [stray, unknown, chatter]
    text, ok = await turn
    assert ok is False and [kw["status"] for kw in _relay_log(state)] == ["timeout"]
    late = {"from": SPAWNER, "body": f"APPROVE {ident}"}
    a._receive_mail(late)
    assert delivered[-1] is late, "a late answer to an expired id must reach the model as mail"


# ── no spawner ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["typed", "scheduled", "rpc"])
async def test_REFUSE_agent_launched_without_a_spawner_stops_and_logs_never_a_human(wire, tmp_path, source):
    """Owner 6e280dd4 (b): never the GUI human; typed or rpc, no modal and no host."""
    a = _seat(spawner=None, agent_launched=True, rpc=(source == "rpc"))
    state = wire(a)
    text, ok = await _door(a, tmp_path, source)
    assert ok is False and a._stop_requested and "without naming itself" in a._stop_reason
    assert state["sent"] == [] and [kw["status"] for kw in _relay_log(state)] == ["no_spawner"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, result_ok, stops", [
    (m.tool_approval.ONCE, True, False),     # a person said yes: the action proceeds
    (m.tool_approval.DENIED, False, True),   # DENY STOPS THE TURN (user, 2026-08-24)
])
async def test_HAND_ryans_unmarked_launch_asks_the_dialog_on_an_interactive_seat(
        wire, tmp_path, monkeypatch, answer, result_ok, stops):
    """Ryan 2026-12-08 ruling on the old reds: "D4(b) wins". Presence is a
    property of the SEAT, not of the message's origin: an INTERACTIVE seat with
    a local UI ASKS at the dialog on an unattended turn, Owner's unmarked
    launch included (route hand). Marquee Q1's in-words refuse-one-action
    survives HEADLESS only — pinned below. The route-hand no_spawner log is
    untouched by the ruling: it fires before the ask."""
    a = _seat(spawner=None, agent_launched=False)
    state = wire(a)
    asked = []

    async def dialog(_app, _body, **_k):
        asked.append(True)
        return answer

    monkeypatch.setattr(m, "show_dialog", dialog)
    result = await _door(a, tmp_path, "scheduled")
    assert asked == [True], "the interactive seat must ASK, not refuse in words"
    if result_ok:
        assert result is None
    else:
        text, ok = result
        assert ok is False and isinstance(text, str) and text
        assert a._stop_reason == "[stopped — you denied bash]"
    assert a._stop_requested is stops
    assert [kw["status"] for kw in _relay_log(state)] == ["no_spawner"]


@pytest.mark.asyncio
async def test_HAND_ryans_unmarked_launch_headless_refuses_in_words_and_goes_on(wire, tmp_path):
    """The Q1 arm where D4(b) does not reach: a HEADLESS seat has no keyboard,
    so the unattended turn keeps the in-words refusal and the rest of the turn
    goes on. (c, 2026-12-08): the refusal names the deciding signals."""
    a = _seat(spawner=None, agent_launched=False, rpc=True)
    state = wire(a)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert ok is False and not a._stop_requested
    assert "nobody is here to confirm" in text
    assert "source=scheduled" in text and "route=hand" in text
    assert state["sent"] == []
    assert [kw["status"] for kw in _relay_log(state)] == ["no_spawner"]


@pytest.mark.asyncio
async def test_CONTROL_HAND_typed_still_gets_the_modal(monkeypatch, tmp_path):
    a = _seat(spawner=None, agent_launched=False)
    opened = []

    async def dialog(*_a, **_k):
        opened.append(True)
        return None

    monkeypatch.setattr(m, "show_dialog", dialog)
    a._system = lambda *_: None
    await _door(a, tmp_path, "typed")
    assert opened == [True]


# ── Owner's own: unchanged, and out of B ─────────────────────────────────────

@pytest.mark.asyncio
async def test_CONTROL_ryans_own_interactive_asks_the_dialog_no_relay_no_log(wire, tmp_path, monkeypatch):
    """Ryan 2026-12-08 ruling on the old reds: "D4(b) wins". Owner's own seat
    (route own) with a local UI ASKS at the dialog on an unattended turn —
    presence is a property of the SEAT, and a 3 AM cron on such a seat waits
    on the dialog (the accepted trade-off, D4(b) comment). No relay send and
    no log: route own is neither hand nor host."""
    a = _ryans(_seat(spawner=SPAWNER))
    state = wire(a)
    asked = []

    async def dialog(_app, _body, **_k):
        asked.append(True)
        return m.tool_approval.DENIED

    monkeypatch.setattr(m, "show_dialog", dialog)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert asked == [True], "the interactive seat must ASK, not refuse in words"
    assert ok is False and isinstance(text, str) and text
    assert a._stop_requested
    assert a._stop_reason == "[stopped — you denied bash]"
    assert state["sent"] == [] and _relay_log(state) == []


@pytest.mark.asyncio
async def test_CONTROL_ryans_own_headless_refuses_in_words_no_relay_no_log(wire, tmp_path):
    """The headless arm D4(b) leaves alone: no keyboard, so the unattended
    turn keeps the in-words refusal and goes on — no stop, no relay, no log.
    (c, 2026-12-08): the refusal names the deciding signals."""
    a = _ryans(_seat(spawner=SPAWNER, rpc=True))
    state = wire(a)
    text, ok = await _door(a, tmp_path, "scheduled")
    assert ok is False and not a._stop_requested
    assert "nobody is here to confirm" in text
    assert "source=scheduled" in text and "route=own" in text
    assert state["sent"] == [] and _relay_log(state) == []


# ── (a) a supervised child's host ───────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("answer, status", [(True, "approved"), (None, "no_host")])
async def test_HOST_a_supervised_child_asks_its_host_for_every_source_and_logs(monkeypatch, tmp_path, answer, status):
    a = _seat(spawner=SPAWNER, rpc=True, host=True)
    log = []
    monkeypatch.setattr(runtime_log, "record", lambda event, **kw: log.append(kw) or True)
    asked = []

    async def host(app, name, args, decision, **_):
        asked.append(name)
        return m.tool_approval.ONCE if answer else None

    monkeypatch.setattr(m.tool_approval, "approve_over_rpc", host)
    result = await _door(a, tmp_path, "scheduled")
    assert asked == ["bash"]
    assert [kw["status"] for kw in log] == [status]
    assert (result is None) == bool(answer)
    assert a._stop_requested == (not answer)


# ── Owner (b): an agent-launched LiteGUI with the envelope ───────────────────

@pytest.mark.asyncio
async def test_LITEGUI_an_enveloped_gui_seat_asks_the_launching_agent_not_the_gui(wire, tmp_path):
    a = _seat(spawner=SPAWNER, rpc=True, host=False)
    state = wire(a)   # approve_over_rpc is booby-trapped: the GUI human is never asked
    answering = asyncio.create_task(_answer(a, state, "APPROVE"))
    assert await _door(a, tmp_path, "scheduled") is None
    await answering
    assert state["sent"][0][0] == SPAWNER


# ── E2: the startup record, and what it pops ───────────────────────────────

def _clear(monkeypatch):
    for name in ("LITETUI_SPAWN_IDENTITY", "LITEHARNESS_SPAWNED_BY", "LITETUI_APPROVAL_HOST",
                 "LITESUITE_LEAF_ID", "LITESUITE_CANVAS_SESSION", "CLAUDE_CODE_SESSION_ID",
                 *seat_authority.AGENT_SHELL_MARKERS):
        monkeypatch.delenv(name, raising=False)


def test_E2_the_spawner_comes_only_from_the_marker_and_both_vars_are_popped(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("LITETUI_SPAWN_IDENTITY", "1")
    monkeypatch.setenv("LITEHARNESS_SPAWNED_BY", SPAWNER)
    monkeypatch.setenv("LITETUI_APPROVAL_HOST", "1")
    monkeypatch.setenv("LITESUITE_LEAF_ID", "leaf0001")
    a = owned_app()
    assert a._spawner_id == SPAWNER and a._approval_host is True
    assert a.seat.spawned_by == SPAWNER
    # The launcher appends --leaf-id after --spawned-by (fcec6cf, T1150).
    assert a.seat._presence_argv()[-4:] == ["--spawned-by", SPAWNER, "--leaf-id", "leaf0001"]
    assert "LITEHARNESS_SPAWNED_BY" not in os.environ and "LITETUI_APPROVAL_HOST" not in os.environ


def test_E2_M1_no_marker_without_ancestry_proof_means_no_spawner(monkeypatch):
    """The measured stale case: an ambient SPAWNED_BY (a dead leader id) and the
    shell's CLAUDE_CODE_SESSION_ID name nobody without current ancestry proof."""
    _clear(monkeypatch)
    monkeypatch.setenv("LITEHARNESS_SPAWNED_BY", "27bec769-a21d-4219-a659-a3dd692260a9")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "e24ec61f-ee78-472e-931b-3ce4819c638e")
    a = owned_app()
    assert a._spawner_id is None
    assert a.seat.spawned_by is None
    assert "--spawned-by" not in a.seat._presence_argv()
    assert "LITEHARNESS_SPAWNED_BY" not in os.environ


@pytest.mark.parametrize("marker, expected", [(None, False), ("CLAUDECODE", True), ("CODEX_SANDBOX", True)])
def test_agent_launched_is_read_before_the_seat_exports_its_own_marker(monkeypatch, marker, expected):
    _clear(monkeypatch)
    if marker:
        monkeypatch.setenv(marker, "1")
    assert owned_app()._agent_launched is expected


# ── B5, D1, the setting ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_B5_steering_admit_re_asks_the_bridge_taint(monkeypatch):
    """codex_steering HostSteering.admit -> floor_refusal -> floor_applies ->
    is_ryans_own(recheck=True) -> is_owner -> pty_taint_clean (a proof, not a fix)."""
    from litetui.codex_steering import HostSteering
    a = _ryans(_seat(spawner=None))
    a._pty_term = "pty-1-1"
    a.hook_config = None
    asked = []
    monkeypatch.setattr(seat_authority, "pty_taint_clean", lambda term, **_: asked.append(term) or False)
    await HostSteering(a, None, "thread", "turn", {}, lambda: None).admit({"content": "x", "source": "harness"})
    assert asked == ["pty-1-1"] and a._owner_seat is False


def test_D1_one_turn_source_and_a_profile_write_does_not_touch_it():
    a = _seat()
    a._hook_source = "scheduled"
    a._active_tool_profile = INTERACTIVE   # a goal, a parent wake, a settings write
    assert a._hook_source == "scheduled"
    assert "_active_turn_source" not in Path(m.__file__).read_text(encoding="utf-8")


def test_the_relay_timeout_is_a_controlled_setting_read_by_the_relay():
    from litetui.settings import Settings
    from litetui.settings_scope import SETTING_SPECS
    from litetui.settings_ui_model import SETTINGS_SECTIONS
    assert Settings().relay_approval_timeout_s == 600
    assert "relay_approval_timeout_s" in SETTING_SPECS
    assert any(f.name == "relay_approval_timeout_s" for s in SETTINGS_SECTIONS for f in s.fields)
    a = _seat()
    a.settings.relay_approval_timeout_s = 42
    assert approval_relay.timeout_s(a) == 42.0


@pytest.mark.asyncio
async def test_T0210_explicit_resumed_startup_changes_authority_not_old_process(monkeypatch):
    from litetui import tool_approval
    old_leader, new_leader = "old-launcher", "new-launcher"
    _clear(monkeypatch)
    monkeypatch.setenv("LITETUI_SPAWN_IDENTITY", "1")
    monkeypatch.setenv("LITEHARNESS_SPAWNED_BY", old_leader)
    old = owned_app()
    _registered_parent(old, old_leader)
    # Same fail-closed audit contract as the _seat() fixture above: create()
    # needs a materialised store AND a user-role message to bind to, or it
    # raises ApprovalAuditError — approve_over_rpc then returns None having
    # popped its waiter, and `next(iter(old._approval_waiters))` below
    # raises StopIteration before any mail is exercised.
    old._materialise_convo()
    old._append({"role": "user", "content": "T0210 fixture: the audit needs a message to bind to"})
    old._rpc_emit = lambda *_: None
    old._deliver_inbox = lambda *_: None
    decision = tool_policy.PolicyDecision(tool_policy.CONFIRM, INTERACTIVE, frozenset(), "fixture")
    # The budget must outlast the SECOND owned_app() build below: it runs
    # synchronously on this loop (the waiter cannot poll meanwhile), and
    # can_answer refuses an answer once monotonic passes the deadline — at
    # 0.2 s the DENY mail below always arrived expired and the wait returned
    # None. The subject here is authority routing across a resumed startup,
    # not the 0.2 s race.
    waiting = asyncio.create_task(tool_approval.approve_over_rpc(old, "fixture", {}, decision, timeout=5.0))
    await asyncio.sleep(0)
    ident = next(iter(old._approval_waiters))
    # Model only the new process's supported launcher envelope, never launch a seat.
    monkeypatch.setenv("LITETUI_SPAWN_IDENTITY", "1")
    monkeypatch.setenv("LITEHARNESS_SPAWNED_BY", new_leader)
    resumed = owned_app()
    assert old._spawner_id == old_leader and resumed._spawner_id == new_leader
    assert resumed.seat.spawned_by == new_leader
    assert "LITEHARNESS_SPAWNED_BY" not in os.environ
    old._receive_mail({"to": old.seat.agent_id, "from": new_leader, "body": f"APPROVE {ident}"})
    assert not waiting.done()
    old._receive_mail({"to": old.seat.agent_id, "from": old_leader, "body": f"DENY {ident}"})
    assert await waiting is tool_approval.DENIED
