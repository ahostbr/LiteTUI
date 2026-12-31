"""A new customer is asked before LiteTUI runs or changes anything (Ryan 2026-12-30); an existing
settings file keeps what it has, and a bare "hello" is nothing to go and read for."""
import json

import pytest
from textual.app import App

from litetui import appsvc, settings, tool_policy
from litetui.agent_store import AGENT_SEED_FILES
from litetui.textfmt import profile_text
from litetui.tool_approval import ALWAYS, DENIED, ONCE, ToolApprovalScreen, plain_question
from litetui.tool_policy import (ASK, AUTONOMOUS, READ_POLICY, SHELL_POLICY, NETWORK_READ_POLICY, WRITE_POLICY,
                                 evaluate)


@pytest.fixture
def a_person(monkeypatch):
    monkeypatch.delenv("LITETUI_TEST_USER_NAME_ASKED", raising=False)


def test_a_new_profile_asks_first_and_stays_so_after_its_first_save(tmp_path, a_person):
    s = settings.load(tmp_path)
    assert s.tool_policy_profile == ASK
    s.user_name = "someone"
    settings.save(s, tmp_path)
    on_disk = json.loads(settings.settings_path(tmp_path).read_text(encoding="utf-8"))
    assert on_disk["tool_policy_profile"] == ASK
    assert settings.load(tmp_path).tool_policy_profile == ASK


@pytest.mark.parametrize("on_disk, level", [({}, AUTONOMOUS), ({"user_name_asked": True}, AUTONOMOUS),
                                            ({"tool_policy_profile": "interactive"}, "interactive")])
def test_an_existing_settings_file_keeps_what_it_has(tmp_path, a_person, on_disk, level):
    settings.settings_path(tmp_path).write_text(json.dumps(on_disk), encoding="utf-8")
    assert settings.load(tmp_path).tool_policy_profile == level


@pytest.mark.parametrize("policy, args, action", [
    (READ_POLICY, {"path": "a.txt"}, "allow"),
    (WRITE_POLICY, {"path": "a.txt", "content": "x"}, "confirm"),
    (SHELL_POLICY, {"command": "ls -la"}, "confirm"),
    (NETWORK_READ_POLICY, {"url": "https://example.com"}, "confirm"),
])
def test_what_asks_first_asks_about(tmp_path, policy, args, action):
    assert evaluate(ASK, policy, args, tmp_path, tool_name="t").action == action


def test_one_press_from_asks_first_and_the_words_at_the_bottom():
    assert tool_policy.PROFILE_NAMES[0] == ASK
    assert tool_policy.cycle(ASK) == AUTONOMOUS
    assert profile_text(ASK) == "|| asks first"
    assert profile_text(AUTONOMOUS) == ">> acts without asking"


def test_the_question_is_one_sentence_with_the_whole_thing_under_it(tmp_path):
    long = "echo " + "x" * 900
    assert plain_question("powershell", {"command": long, "cwd": str(tmp_path)}) == (
        "Run this command?", f"{long}\n\nin {tmp_path}")
    assert plain_question("write", {"path": str(tmp_path / "a.txt")}) == ("Change this file?", str(tmp_path / "a.txt"))
    assert plain_question("delete", {"paths": [str(tmp_path / "a")]}) == ("Delete this file?", str(tmp_path / "a"))
    assert plain_question("web_fetch", {"url": "https://example.com/x"})[0] == "Send this to example.com?"


def _decision(tmp_path):
    return evaluate(ASK, SHELL_POLICY, {"command": "ls"}, tmp_path, tool_name="powershell")


@pytest.mark.asyncio
@pytest.mark.parametrize("key, answer", [("y", ONCE), ("n", DENIED), ("a", ALWAYS), ("enter", DENIED)])
async def test_a_key_answers_only_after_a_pause_and_enter_is_no(tmp_path, key, answer):
    got = []
    app = App()
    async with app.run_test(size=(110, 40)) as pilot:
        app.push_screen(ToolApprovalScreen("powershell", {"command": "ls"}, _decision(tmp_path)), got.append)
        await pilot.pause()
        await pilot.press("h", "e", "y", "a", "n", "space", "enter")  # still typing the message
        await pilot.pause()
        assert got == [], "typed keys must not answer"
        await pilot.pause(1.2)
        await pilot.press(key)
        await pilot.pause()
    assert got == [answer]


@pytest.mark.asyncio
async def test_a_dangerous_action_is_never_offered_for_the_whole_session(tmp_path):
    args = {"command": "rm -rf build"}
    decision = evaluate(ASK, SHELL_POLICY, args, tmp_path, tool_name="bash")
    got = []
    app = App()
    async with app.run_test(size=(110, 40)) as pilot:
        app.push_screen(ToolApprovalScreen("bash", args, decision), got.append)
        await pilot.pause(1.3)
        assert not app.screen.query("#tool-approval-always")
        await pilot.press("a")
        await pilot.pause()
        assert got == []


def test_a_blank_store_says_there_is_nothing_to_read():
    class Seat:
        store = dict(AGENT_SEED_FILES)
        _owner_memory_dir = None

        def _read_store_file(self, name, cap):
            return self.store[name]

    blank = appsvc.store_block(Seat())
    assert appsvc.STORE_BLANK in blank and appsvc.store_block_start(blank) == 0
    Seat.store = {**AGENT_SEED_FILES, "memory.md": AGENT_SEED_FILES["memory.md"] + "- a memory"}
    assert appsvc.STORE_BLANK not in appsvc.store_block(Seat())


@pytest.mark.asyncio
async def test_no_lets_the_model_go_on_and_always_is_only_for_this_session(monkeypatch):
    from test_tool_approval import _probe_app, _run_tool

    tui, calls, saved = _probe_app(monkeypatch)
    tui.settings.tool_policy_profile = tui._active_tool_profile = ASK
    async with tui.run_test(size=(100, 35)) as pilot:
        asked, result = await _run_tool(tui, pilot, {"command": "git status"}, DENIED)
        assert asked and calls == []
        assert "said no" in result[0] and not getattr(tui, "_stop_requested", False)
        first, _ = await _run_tool(tui, pilot, {"command": "git status"}, ALWAYS)
        second, again = await _run_tool(tui, pilot, {"command": "git log"}, DENIED)
    assert first and not second and again == ("ran", True)
    assert tui.settings.tool_always_allow == [] and saved == [], "written down"


@pytest.mark.asyncio
async def test_a_click_on_the_words_at_the_bottom_changes_the_level(monkeypatch):
    from test_tool_approval import _probe_app

    tui, _calls, _saved = _probe_app(monkeypatch)
    tui.settings.tool_policy_profile = tui._active_tool_profile = ASK
    async with tui.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        tui._refresh_ctx_label()
        await pilot.pause()
        x = tui.permission_label_text.plain.index("asks first")
        label = tui.query_one(".permission-label")
        await pilot.click(".permission-label", offset=(label.styles.padding.left + x + 1, 0))
        await pilot.pause()
        assert tui.settings.tool_policy_profile == AUTONOMOUS
