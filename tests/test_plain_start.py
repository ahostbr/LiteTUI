"""A new customer and a small local window get a short first request (2026-12-30); an existing profile does not."""
import json
from types import SimpleNamespace

import pytest
from test_card_summary import _Chunk, _Stream

from litetui import app as app_mod
from litetui import codex_mcp, paths, plain_start, settings
from litetui.textfmt import reading_text
from _owned_seat import owned_app

#: Words that only make sense on the PC LiteTUI is developed on.
OURS = ("worktree", "junction", "your leader", "orchestrator", "Sentinel", "Litetui source", "BUILDER ROLE", "seat")


def _size(messages, tools) -> int:
    return (len(messages[0]["content"]) + len(json.dumps(tools))) // 4


async def _request(app, pilot):
    await pilot.pause(0.5)
    app.conversation.append({"role": "user", "content": "hello"})
    messages = app._request_messages()
    return messages, app._remember_chat_tools()


def test_a_new_profile_is_marked_and_an_existing_one_never(tmp_path, monkeypatch):
    monkeypatch.delenv("LITETUI_TEST_USER_NAME_ASKED", raising=False)
    assert settings.plain_profile(tmp_path) is True
    settings.save(settings.load(tmp_path), tmp_path)
    assert settings.plain_profile(tmp_path) is True, "the mark stays once the file exists"
    other = tmp_path / "old"
    other.mkdir()
    settings.settings_path(other).write_text(json.dumps({"user_name_asked": True}), encoding="utf-8")
    assert settings.plain_profile(other) is False
    settings.save(settings.load(other), other)
    assert settings.plain_profile(other) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("window, limit", [(131072, 3000), (8192, 2730), (4096, 1365)])
async def test_a_new_customers_first_request_is_short_and_has_nothing_of_ours(window, limit, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # "Working folder" must not carry this checkout's path
    app = owned_app()
    app._connect = lambda: None
    async with app.run_test(size=(120, 40)) as pilot:
        app._plain_profile = True
        app.ctx_max, app.ctx_loaded = window, True
        messages, tools = await _request(app, pilot)
        system = messages[0]["content"]
        assert app._request_mode == ("plain" if window > 100000 else "small")
        assert [t["function"]["name"] for t in tools if t["function"]["name"] not in plain_start.CORE] == []
        assert {"read", "write", "edit", "grep", plain_start.SHELL, "tool_search"} <= {t["function"]["name"] for t in tools}
        assert _size(messages, tools) < limit, _size(messages, tools)
        sent = system + json.dumps(tools)
        assert [word for word in OURS if word.lower() in sent.lower()] == []
        assert "tool_search" in system and "delete" in system, "the others are named"
        # loading one brings it in, and it stays
        app.plugins.search_tools("select:delete")
        assert "delete" in [t["function"]["name"] for t in app._remember_chat_tools()]


@pytest.mark.asyncio
async def test_an_existing_profile_on_a_big_window_sends_what_it_always_sent():
    app = owned_app()
    app._connect = lambda: None
    async with app.run_test(size=(120, 40)) as pilot:
        app.ctx_max, app.ctx_loaded = 1_000_000, True
        messages, tools = await _request(app, pilot)
        assert getattr(app, "_request_mode", None) is None and app.plugins.only is None
        assert "## Engineering practices" in messages[0]["content"] and len(tools) > 12


@pytest.mark.asyncio
async def test_compaction_on_a_small_window_sends_the_short_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = owned_app()
    app._connect = lambda: None
    sent = []

    async def ready(**kwargs):
        pass

    async def create(**kwargs):
        sent.append(kwargs)
        return _Stream([_Chunk(content="Summary: they said hello twice.")])

    monkeypatch.setattr(app_mod.model_transport, "for_app", lambda _: SimpleNamespace(create=create))
    async with app.run_test(size=(100, 40)) as pilot:
        app._ensure_chat_ready = ready
        app._kick_card_summary = lambda *args: None
        app._fetch_ctx_window = lambda: None
        app.settings.compact_keep_recent = 0
        app.ctx_max, app.ctx_loaded = 8192, True
        for n in range(3):
            app.conversation.append({"role": "user", "content": f"hello {n}"})
            app.conversation.append({"role": "assistant", "content": f"hi {n}"})
        app._request_messages()
        app._remember_chat_tools()
        app.settings.prefix_cache_backends = []  # the request built from the stored conversation
        app.model_id = "fixture"
        app._compact()
        for _ in range(100):
            await pilot.pause(0.05)
            if sent and not app._chat_running():
                break
    assert sent, "a compaction request was made"
    first = sent[0]
    assert "## Engineering practices" not in first["messages"][0]["content"]
    assert [t["function"]["name"] for t in first["tools"] if t["function"]["name"] not in plain_start.CORE] == []
    assert (len(first["messages"][0]["content"]) + len(json.dumps(first["tools"]))) // 4 < 2730


def test_an_unknown_window_changes_nothing_for_an_existing_profile():
    """LM Studio before it reports a loaded size: the model's maximum, or nothing, is not the window."""
    for window in (None, 4096, 131072):
        app = SimpleNamespace(backend=SimpleNamespace(name="lmstudio"), ctx_max=window, ctx_loaded=False)
        assert plain_start._small(app) is False


def test_a_small_loaded_window_is_short_for_every_profile():
    for window, small in ((8192, True), (16384, True), (16385, False), (131072, False)):
        app = SimpleNamespace(backend=SimpleNamespace(name="llamacpp"), ctx_max=window, ctx_loaded=True)
        assert plain_start._small(app) is small, window


def _profile_of_2_0_1(root):
    """A profile with the files 2.0.1 seeded: the memory seeds and an unchanged rule file."""
    from litetui.agent_store import AGENT_SEED_FILES

    home = root / ".agents" / "LiteTUI"
    (home / "prompts").mkdir(parents=True)
    for name, text in AGENT_SEED_FILES.items():
        (home / name).write_bytes(text.encode("utf-8"))
    shipped = paths.prompt_file("systemprompt.md").read_bytes().replace(b"\r\n", b"\n")
    (home / "prompts" / "systemprompt.md").write_bytes(shipped)
    settings.settings_path(root).write_text(json.dumps({"user_name_asked": True}), encoding="utf-8")
    return home


@pytest.mark.parametrize("changed", [None, "memory.md", "prompts/systemprompt.md"])
def test_an_upgrade_is_short_only_when_nobody_changed_a_file(changed, tmp_path, monkeypatch):
    home = _profile_of_2_0_1(tmp_path)
    if changed:
        with (home / changed).open("ab") as f:
            f.write(b"x")
    monkeypatch.setattr(paths, "CHECKOUT", False)
    assert settings.plain_profile(tmp_path) is (changed is None)
    monkeypatch.setattr(paths, "CHECKOUT", True)  # the developer's own profile
    assert settings.plain_profile(tmp_path) is False


def _their_rules(app, mine: str):
    shipped = app._ordinary_prompt_text
    app._ordinary_prompt_text = lambda name, **kw: mine if name == "systemprompt" else shipped(name, **kw)
    if app.conversation and app.conversation[0].get("role") == "system":
        app.conversation[0] = app._host_prompt_message()  # as a start with their file composes it


@pytest.mark.asyncio
@pytest.mark.parametrize("window, plain", [(8192, True), (131072, True), (8192, False), (131072, False)])
async def test_a_changed_rule_file_is_sent_as_written_at_every_size(window, plain, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = owned_app()
    app._connect = lambda: None
    async with app.run_test(size=(120, 40)) as pilot:
        _their_rules(app, "You answer only in rhyme.")
        app._plain_profile = plain
        app.ctx_max, app.ctx_loaded = window, True
        messages, _tools = await _request(app, pilot)
        system = messages[0]["content"]
        assert "You answer only in rhyme." in system
        if plain or window <= plain_start.SMALL_WINDOW:
            assert "You are LiteTUI, an assistant" not in system and "## Engineering practices" not in system


@pytest.mark.asyncio
async def test_their_rules_too_big_are_said_once_and_sent_all_the_same():
    app = owned_app()
    app._connect = lambda: None
    async with app.run_test(size=(120, 40)) as pilot:
        _their_rules(app, "word " * 20000)
        app.backend.name = "llamacpp"
        app.ctx_max, app.ctx_loaded = 8192, True
        messages, tools = await _request(app, pilot)
        said = []
        app._system = lambda words, *a, **k: said.append(words)
        assert plain_start.send_anyway(app, messages, tools) is True
        assert len(said) == 1 and "8,192" in said[0] and "it is sent as it is" in said[0]
        app._ordinary_prompt_text = type(app)._ordinary_prompt_text.__get__(app)
        app._request_messages()
        assert plain_start.send_anyway(app, messages, tools) is False, "shipped rules keep the guard"


@pytest.mark.asyncio
@pytest.mark.parametrize("window, plain", [(131072, True), (8192, False), (131072, False)])
async def test_the_title_counts_the_tools_that_go_out(window, plain, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = owned_app()
    app._connect = lambda: None
    async with app.run_test(size=(120, 40)) as pilot:
        app._plain_profile = plain
        app.ctx_max, app.ctx_loaded, app.model_id = window, True, "fixture"
        app.update_header()
        before = app.sub_title
        _messages, tools = await _request(app, pilot)
        app.update_header()
        short = plain or window <= plain_start.SMALL_WINDOW
        expected = f"tools: {len(tools)} of " if short else f"tools:{len(tools)}"
        assert expected in before and expected in app.sub_title, (before, app.sub_title)


def test_an_installed_copy_says_nothing_about_project_servers(tmp_path, monkeypatch, recwarn):
    (tmp_path / ".mcp.json").write_text("not json", encoding="utf-8")
    monkeypatch.setattr(paths, "CHECKOUT", False)
    assert codex_mcp.config_overrides(tmp_path) == ()
    assert [str(w.message) for w in recwarn if "MCP" in str(w.message)] == []


def test_the_line_while_it_reads():
    assert reading_text(0, 5, (0.36, 4200, 11640), 12000) == "5.0s … reading 4,200 of 11,640 tokens · Esc stops"
    assert reading_text(0, 5, (0.0, 0, 1250), 1300) == "5.0s … reading 1,250 tokens · Esc stops"
    assert reading_text(0, 5, None, 1700).endswith("reading about 1,700 tokens · Esc stops")
