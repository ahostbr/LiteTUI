"""A new plain window starts with the last used backend + model, else blank (Ryan 2026-12-30).

Temporary data roots only (conftest); LM Studio's calls are replaced, so nothing is contacted or loaded.
"""
import json
from types import SimpleNamespace

import pytest

from _owned_seat import control_external_effects, release_all
from litetui import agent_launch_context, context_choice, engine_detect, llm_backend, paths, window_offer
from litetui import settings as st
from litetui.agent_store import StoreError
from litetui.app import LiteTUI
from litetui.plugins import model_switch

BLANK = "No model chosen yet. Pick a backend with /backend, then a model with /model."
ENV = ("LITETUI_BACKEND", "LITETUI_MODEL", "LITETUI_THINKING")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LITETUI_TEST_USER_NAME_ASKED", "1")
    # settings.json holds Ryan's impossible pair: it must never be used on its own.
    st.save(st.Settings(backend="basalt", default_model="gpt-6.1-sol", thinking_level="low"))
    yield
    release_all()


def root():
    return paths.data_root()


def record(backend="codex", model="used", thinking="high"):
    (root() / "last_used.json").write_text(
        json.dumps({"backend": backend, "model": model, "thinking_level": thinking}), encoding="utf-8")


def recorded():
    path = root() / "last_used.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def home(backend="llamacpp", model="own", thinking="medium"):
    """The default agent, closed, with its own saved pair."""
    settings = st.Settings(backend=backend, default_model=model, thinking_level=thinking)
    agent_launch_context.ordinary(root(), settings, notice=lambda _: None).release()


def window(plain=True, **explicit):
    return agent_launch_context.ordinary(root(), st.load(), notice=lambda _: None, plain=plain, **explicit)


def pair(session):
    a = session.authority
    return (a.backend, a.model, a.thinking_level, a.backend_unchosen)


# ── 1, 4: last used, default and busy; open windows never change ──

def test_default_and_busy_windows_start_with_last_used_and_open_ones_keep_theirs():
    home()
    record()
    with window() as first:
        assert pair(first) == ("codex", "used", "high", False)
        record("claude", "newer", "low")
        with window() as second:
            assert second.authority.name != first.authority.name
            assert pair(second) == ("claude", "newer", "low", False)
            assert pair(first) == ("codex", "used", "high", False)


# ── 2, 7: nothing used ──

@pytest.mark.parametrize("broken", [None, "{not json", "[]", '{"backend": "codex"}',
                                    '{"backend": "nope", "model": "x"}'])
def test_no_usable_record_takes_the_default_agents_own_complete_pair(broken):
    home()
    if broken is not None:
        (root() / "last_used.json").write_text(broken, encoding="utf-8")
    with window() as session:
        assert pair(session) == ("llamacpp", "own", "medium", False)


@pytest.mark.parametrize("existing", [False, True])
def test_nothing_ever_used_is_blank_never_the_settings_pair(existing):
    if existing:
        home(model=None)
    with window() as first:
        assert first.authority.backend_unchosen and first.authority.model is None
        assert first.authority.backend == "lmstudio"  # placeholder, never contacted
        with window() as second:
            assert second.authority.backend_unchosen and second.authority.model is None


def test_a_saved_default_backend_counts_only_while_nothing_was_used():
    st.save(st.Settings(backend="llamacpp", backend_chosen=True, default_model="m", thinking_level="low"))
    with window() as session:
        assert pair(session) == ("llamacpp", None, "low", False)  # no model: the window lists them
    record()
    with window() as session:
        assert pair(session)[:2] == ("codex", "used")


def test_old_homes_without_the_mark_read_as_chosen():
    home()
    with window(plain=False) as session:
        assert not session.authority.backend_unchosen


def test_choosing_a_backend_drops_the_mark():
    with window() as session:
        session.update_execution(backend="lmstudio", model=None, thinking_level="low")
        assert session.authority.backend_unchosen  # nothing was chosen by this save
        session.update_execution(backend="codex", model=None, thinking_level="low")
        assert not session.authority.backend_unchosen


# ── 5, 6: precedence, and a model never crosses backends ──

@pytest.mark.parametrize("env, pin, explicit, expected", [
    ({}, False, {}, ("codex", "used", "high")),
    ({}, True, {}, ("basalt", "gpt-6.1-sol", "high")),
    ({"LITETUI_BACKEND": "claude", "LITETUI_MODEL": "e", "LITETUI_THINKING": "xhigh"}, True, {},
     ("claude", "e", "xhigh")),
    ({"LITETUI_BACKEND": "claude", "LITETUI_MODEL": "e"}, True,
     dict(backend="lmstudio", model="c", thinking_level="off"), ("lmstudio", "c", "off")),
    ({}, False, dict(model="c"), ("codex", "c", "high")),
    ({}, False, dict(backend="lmstudio"), ("lmstudio", None, "high")),
    ({"LITETUI_BACKEND": "claude"}, True, {}, ("claude", None, "high")),
    ({"LITETUI_MODEL": "e"}, False, {}, ("codex", "e", "high")),
])
def test_precedence(monkeypatch, env, pin, explicit, expected):
    home()
    record()
    if pin:
        saved = st.load()
        saved.pin_default_model = True
        st.save(saved)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with window(**explicit) as session:
        assert pair(session)[:3] == expected
    assert recorded()["model"] == "used", "a launch alone is not use"


def test_a_window_that_is_not_plain_refuses_a_different_flag_as_before():
    home()
    record()
    with pytest.raises(StoreError, match="override disagrees"):
        window(plain=False, backend="codex")
    with window(plain=False) as session:
        assert pair(session)[:2] == ("llamacpp", "own")


# ── 3: what counts as used ──

def app_like(session, **over):
    values = dict(_agent_session=session, _rpc=False, _bench=None, _spawned_marker=False,
                  _owner_memory_dir=None, model_id="own", available_models=[])
    return SimpleNamespace(**{**values, **over})


@pytest.mark.parametrize("over", [dict(_rpc=True), dict(_bench=object()), dict(_spawned_marker=True),
                                  dict(_owner_memory_dir="x"),
                                  dict(model_id="", available_models=["something else"])])
def test_hidden_seats_and_missing_models_are_not_recorded(over):
    from litetui import last_used
    home()
    with window(plain=False) as session:
        last_used.record(app_like(session, **over), sending=True)
        assert recorded() is None
        last_used.record(app_like(session))
        assert recorded() == {"backend": "llamacpp", "model": "own", "thinking_level": "medium"}


def test_a_backend_without_a_model_is_not_recorded():
    from litetui import last_used
    record()
    with window() as session:
        session.update_execution(backend="claude", model=None, thinking_level="low")
        last_used.record(app_like(session))
    assert recorded()["model"] == "used"


# ── the window itself, headless ──

class Fake:
    """LM Studio's doors, answered here; `calls` shows whether anything was asked."""

    def __init__(self, monkeypatch, models=("used", "other"), loaded=()):
        self.calls = []
        # No request of a test here may reach a real LM Studio: the send itself is not faked.
        monkeypatch.setenv("LITETUI_LM_HOST", "http://127.0.0.1:9")
        control_external_effects(real_effects=("model_list", "readiness"))
        rows = [llm_backend.ModelRow(key=k, path=None, source="fake", loaded=k in loaded) for k in models]

        async def listing(backend):
            self.calls.append("list_models")
            return rows

        def ensure(backend):
            self.calls.append("ensure_running")

        async def ensure_async(backend):
            self.calls.append("ensure_running")
            return "ok"

        import inspect
        cls = llm_backend.LMStudioBackend
        monkeypatch.setattr(cls, "list_models", listing)
        monkeypatch.setattr(cls, "ensure_running",
                            ensure_async if inspect.iscoroutinefunction(cls.ensure_running) else ensure)
        monkeypatch.setattr(cls, "loaded_models", lambda b: self.calls.append("loaded") or list(loaded))
        monkeypatch.setattr(model_switch.shutil, "which", lambda name: None)
        monkeypatch.setattr(llm_backend, "llama_available", lambda *a: False)
        # A first window looks for engines: this PC's own are never asked.
        monkeypatch.setattr(engine_detect, "lm_studio", lambda s: None)
        monkeypatch.setattr(engine_detect, "llama_cpp", lambda s: None)
        monkeypatch.setattr(model_switch, "backend_rows",
                            lambda app: [("lmstudio", "LM Studio desktop"), ("codex", "Codex")])
        self.said = []
        original, said = LiteTUI.system_message, self.said

        def say(app, text, *a):
            if not a:  # a retry while the log is not attached yet carries a deadline
                said.append(text)
            original(app, text, *a)

        # `_system` is an alias of the same method; a plugin calls the public name.
        monkeypatch.setattr(LiteTUI, "system_message", say)
        monkeypatch.setattr(LiteTUI, "_system", say)


async def settle(app, pilot):
    for _ in range(200):
        await pilot.pause(0.02)
        if app._connect_settled:
            break
    await pilot.pause(0.05)


def open_app():
    session = window()
    return session, LiteTUI(agent_session=session)


def close(app, session):
    app.store.release()
    session.release()


@pytest.mark.asyncio
async def test_blank_window_shows_the_sentence_contacts_nothing_and_keeps_typed_text(monkeypatch):
    fake = Fake(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await until(pilot, lambda: engine_detect.NOTHING_FOUND in fake.said)
            assert fake.said.count(engine_detect.NOTHING_FOUND) == 1 and BLANK not in fake.said
            assert app.sub_title == "No model chosen"
            await until(pilot, lambda: len(app.screen_stack) > 1)
            await pilot.press("escape")
            await pilot.pause(0.1)
            box = app.query_one("#message-input")
            box.value = "hello there"
            box.focus()
            await pilot.press("enter")
            await pilot.pause()
            assert box.value == "hello there"
            assert fake.said.count(BLANK) == 1
            for command in ("/model", "/load", "/reconnect"):
                app._handle_command(command)
                await pilot.pause(0.05)
            assert fake.calls == []
            assert recorded() is None
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_backend_command_leaves_blank_even_for_the_placeholder_backend(monkeypatch):
    fake = Fake(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            app._handle_command("/backend lmstudio")
            assert app._unchosen_picker_offered, "the command opens the list, the reconnect does not"
            await settle(app, pilot)
            assert not session.authority.backend_unchosen
            assert "list_models" in fake.calls
            assert recorded() is None, "a backend without a model is not use"
            told = [s for s in fake.said if s.startswith("No model chosen for lmstudio")]
            assert len(told) == 1, told
    finally:
        close(app, session)


async def until(pilot, ready):
    for _ in range(300):
        if ready():
            return
        await pilot.pause(0.02)
    raise AssertionError("never happened")


def two_engines(monkeypatch):
    monkeypatch.setattr(engine_detect, "lm_studio",
                        lambda s: engine_detect.Found("lmstudio", "LM Studio  · running, 2 models"))


@pytest.mark.asyncio
async def test_the_engine_found_is_on_top_and_enter_enter_leads_to_its_model(monkeypatch):
    fake = Fake(monkeypatch)
    two_engines(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await until(pilot, lambda: "running, 2 models" in app.export_screenshot().replace("&#160;", " "))
            assert fake.calls == [] and BLANK not in fake.said
            await pilot.press("enter")
            await until(pilot, lambda: "Select a model" in app.export_screenshot().replace("&#160;", " "))
            await pilot.press("enter")
            # Ryan's context question (2026-10-24): the empty box keeps what the server has.
            await until(pilot, lambda: "Context length for used" in app.export_screenshot().replace("&#160;", " "))
            await pilot.press("enter")
            await until(pilot, lambda: app.model_id == "used")
            await pilot.pause(0.3)
            assert len(app.screen_stack) == 1, "one list of models, not a second one under it"
            assert pair(session)[0] == "lmstudio" and not session.authority.backend_unchosen
            assert recorded()["model"] == "used"
            assert st.load().backend_chosen and st.load().backend == "lmstudio"
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_escape_stays_blank_with_the_sentence(monkeypatch):
    fake = Fake(monkeypatch)
    two_engines(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await until(pilot, lambda: "Which engine?" in app.export_screenshot().replace("&#160;", " "))
            await pilot.press("escape")
            await until(pilot, lambda: BLANK in fake.said)
            assert session.authority.backend_unchosen and fake.calls == [] and recorded() is None
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_the_engine_offer_waits_for_the_first_start_questions(monkeypatch):
    Fake(monkeypatch)
    two_engines(monkeypatch)
    monkeypatch.delenv("LITETUI_TEST_USER_NAME_ASKED")
    monkeypatch.setattr(LiteTUI, "_should_ask_user_name", lambda app: True)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await pilot.pause(0.6)
            seen = lambda: app.export_screenshot().replace("&#160;", " ")
            asked = []
            while len(app.screen_stack) > 1 and "Which engine?" not in seen():
                asked.append(type(app.screen).__name__)
                app.screen.dismiss(None)
                await pilot.pause(0.4)
            assert asked == ["UserNameScreen", "LanguageScreen"]
            await until(pilot, lambda: "Which engine?" in seen())
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_the_first_screen_shows_what_was_found_and_one_line_to_the_rest(monkeypatch):
    Fake(monkeypatch)
    two_engines(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            seen = lambda: app.export_screenshot().replace("&#160;", " ")
            await until(pilot, lambda: "More engines and accounts" in seen())
            assert "Codex" not in seen()
            await pilot.press("down", "enter")
            await until(pilot, lambda: "Select the engine for this conversation" in seen())
            assert "Codex" in seen() and session.authority.backend_unchosen
    finally:
        close(app, session)


# ── a window too small for the first message ──

@pytest.mark.parametrize("info, attached, offered", [
    (None, False, 32768),                      # the server says nothing
    ((262144, "llm", False), False, 32768),    # not loaded: its own default would be smaller
    ((8192, "llm", False), False, 8192),       # the model holds no more
    ((4096, "llm", True), False, 32768),       # loaded too small
    ((65536, "llm", True), False, None),       # big enough: Enter keeps it
    (None, True, None),                        # somebody else's server
])
def test_the_context_question_comes_with_a_size_that_works(info, attached, offered):
    app = SimpleNamespace(backend=SimpleNamespace(attached=attached, _model_info_sync=lambda key: info))
    assert context_choice.fitting(app, "lmstudio", "m") == offered
    assert context_choice.fitting(app, "codex", "m") is None


# 1,024: since 5d0b3085 a small loaded window gets a short first request, and that one fits in 4,096.
async def small_window_window(monkeypatch, pilot_body):
    fake = Fake(monkeypatch, loaded=("used",))
    record("lmstudio", "used", "default")

    async def info(backend, key):
        return (1024, "llm", True)

    monkeypatch.setattr(llm_backend.LMStudioBackend, "model_info", info)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await until(pilot, lambda: app.ctx_max == 1024)
            await pilot_body(app, pilot, fake)
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_a_first_message_that_cannot_fit_offers_to_load_bigger_and_does_not_compact(monkeypatch):
    async def body(app, pilot, fake):
        app._submit_text("hello", alt_chord=False)
        seen = lambda: app.export_screenshot().replace("&#160;", " ")
        try:
            await until(pilot, lambda: "Load it again with 32K" in seen())
        except AssertionError:
            raise AssertionError(f"said={fake.said} window={app.ctx_max},{app.ctx_loaded} screen={seen()[-600:]}")
        assert "1,024 tokens" in seen()
        assert not any("compact" in s.lower() for s in fake.said), fake.said

    await small_window_window(monkeypatch, body)


@pytest.mark.asyncio
async def test_loading_bigger_sends_the_waiting_message_on(monkeypatch):
    done = []

    async def body(app, pilot, fake):
        async def load(backend, key, *, ctx=None, **kw):
            done.append(("load", key, ctx))

        async def info(backend, key):
            return (32768, "llm", True)

        monkeypatch.setattr(llm_backend.LMStudioBackend, "load", load)
        monkeypatch.setattr(llm_backend.LMStudioBackend, "model_info", info)
        monkeypatch.setattr(app, "_stream", lambda: done.append(("sent", app.ctx_max)))
        await window_offer._reload(app, 32768, 12000)
        assert done == [("load", "used", 32768), ("sent", 32768)]
        assert app.settings.default_context_length == 32768

    await small_window_window(monkeypatch, body)


@pytest.mark.asyncio
async def test_nothing_found_can_be_looked_for_again(monkeypatch):
    fake = Fake(monkeypatch)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            seen = lambda: app.export_screenshot().replace("&#160;", " ")
            await until(pilot, lambda: "Look again" in seen())
            two_engines(monkeypatch)  # LM Studio was started meanwhile
            await pilot.press("enter")
            await until(pilot, lambda: "running, 2 models" in seen())
            assert fake.said.count(engine_detect.NOTHING_FOUND) == 1 and fake.calls == []
    finally:
        close(app, session)


# ── what is found on a PC ──
def test_llama_server_on_its_own_port_is_found_and_another_program_there_is_not(monkeypatch):
    answers = {"http://localhost:8080/props": {"role": "router"},
               "http://localhost:8080/v1/models": {"data": [{"id": "a"}]}}
    monkeypatch.setattr(engine_detect, "_answer", answers.get)
    monkeypatch.setattr(llm_backend, "llama_available", lambda *a: False)
    monkeypatch.setattr(engine_detect.shutil, "which", lambda name: None)
    hit = engine_detect.llama_cpp(st.Settings())
    assert (hit.label, hit.attach) == ("llama.cpp  · running, 1 model", "http://localhost:8080")
    answers["http://localhost:8080/props"] = {"status": "ok"}  # not llama-server
    assert engine_detect.llama_cpp(st.Settings()) is None
    monkeypatch.setattr(engine_detect.shutil, "which", lambda name: "C:/x/llama-server.exe")
    assert engine_detect.llama_cpp(st.Settings()).executable == "C:/x/llama-server.exe"


def test_lm_studio_is_counted_without_its_embedding_models(monkeypatch):
    monkeypatch.setattr(engine_detect, "_answer",
                        lambda url: {"data": [{"type": "llm"}, {"type": "vlm"}, {"type": "embeddings"}]})
    assert engine_detect.lm_studio(st.Settings()).label == "LM Studio  · running, 2 models"

@pytest.mark.asyncio
async def test_window_with_a_recorded_pair_shows_it_records_a_pick_and_a_send(monkeypatch):
    fake = Fake(monkeypatch, loaded=("used", "other"))
    record("lmstudio", "used")
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            assert "Connected — model: used" in fake.said and BLANK not in fake.said
            assert app.model_id == "used"
            assert model_switch.switch_model(app, "other")
            assert recorded()["model"] == "other"
            record("codex", "elsewhere")
            assert app.model_id == "other", "another window never changes this one"
            monkeypatch.setattr("litetui.hook_host.start_prompt", lambda *a: None)
            app._submit_text("hello", alt_chord=False)
            assert (recorded()["backend"], recorded()["model"]) == ("lmstudio", "other")
    finally:
        close(app, session)


# ── 4 (of the decisions), 8: never a silent swap ──

@pytest.mark.asyncio
async def test_missing_saved_model_is_said_and_never_swapped(monkeypatch):
    fake = Fake(monkeypatch, loaded=("other",))
    record("lmstudio", "gone")
    offered = []
    monkeypatch.setattr(LiteTUI, "_offer_unchosen_model", lambda app, missing=False: offered.append(missing))
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            assert app.model_id == ""
            assert session.authority.model == "gone"
            assert [s for s in fake.said if "gone" in s] == ["gone is not in LM Studio's list. Choose a model with /model."]
            assert offered == [True]
    finally:
        close(app, session)


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", [False, True])
async def test_one_loaded_model_is_not_taken_without_asking(monkeypatch, rpc):
    # Only an engine's served model is the choice (Ryan 2026-10-24; covered in test_connect_banner).
    Fake(monkeypatch, loaded=("other",))
    monkeypatch.setenv("LITETUI_BACKEND", "lmstudio")
    session = window()
    app = LiteTUI(agent_session=session, rpc=rpc)
    app._rpc_emit = lambda *a, **k: None
    monkeypatch.setattr("litetui.rpc.start_rpc_reader", lambda app: None)
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            assert app.model_id == ""
            assert session.authority.model is None
    finally:
        close(app, session)


@pytest.mark.asyncio
async def test_a_model_flag_with_no_backend_is_named_not_dropped(monkeypatch):
    fake = Fake(monkeypatch)
    words = ("No backend chosen yet, so X was not loaded. "
             "Pick a backend with /backend, then a model with /model.")
    session = window(model="X")
    app = LiteTUI(agent_session=session, initial_model="X")
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            assert fake.said.count(words) == 1 and BLANK not in fake.said
            app._submit_text("hello", alt_chord=False)
            app._handle_command("/model")
            await pilot.pause(0.05)
            assert fake.said.count(words) == 3
            assert fake.calls == []
    finally:
        close(app, session)
