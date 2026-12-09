import pytest
from test_convo_settings import _App, _dir

from litetui import convo_settings as cs
from litetui.settings import Settings
from litetui.thinking_capabilities import set_thinking

LEVELS = ["low", "medium", "high", "xhigh", "max", "ultra"]


@pytest.fixture
def owned_session(tmp_path):
    # Conversation writes need an owned agent (e52007fe); this one IS the codex seat.
    from litetui.agent_launch_context import ordinary
    session = ordinary(tmp_path, Settings(backend="codex", default_model="gpt-6-astra",
                                          thinking_level="xhigh"))
    try:
        yield session
    finally:
        session.release()


@pytest.mark.parametrize("level", LEVELS)
def test_selected_codex_mode_survives_actual_conversation_file_reload(tmp_path, level, owned_session):
    directory = _dir(tmp_path, owned_session=owned_session)
    app = _App(
        Settings(default_model="gpt-6-astra", thinking_level="xhigh"),
        directory,
        "codex",
        owned_session=owned_session,
    )
    app.backend.reasoning_levels = lambda _: LEVELS
    app._adopt_convo_settings(born=True)
    app.model_id = "gpt-6-astra"
    set_thinking(app, level)
    saved = cs.load(directory)
    assert saved.thinking_level == saved.reasoning_effort == level
    restored = _App(
        Settings(default_model="gpt-6-astra", thinking_level="xhigh"),
        directory,
        "codex",
        owned_session=owned_session,
    )
    restored._adopt_convo_settings(born=False)
    assert restored.thinking_level == level
    assert (
        restored.settings.model_infer_overrides["gpt-6-astra"]["reasoning_effort"]
        == level
    )


# Ryan 2026-12-08 ("Agent wins, say so"): under owned storage the AGENT's thinking
# level rules a resume; a conversation that recorded another level is told so in
# one line. These two arms used to assert the conversation's own level won.
@pytest.mark.parametrize("level", ["medium", "default"])
def test_a_resume_runs_the_agents_level_and_says_when_the_conversation_differs(
    tmp_path,
    level,
    owned_session,
):
    first = _dir(tmp_path, "first", owned_session=owned_session)
    older = _dir(tmp_path, "older", owned_session=owned_session)
    cs.save(
        first,
        cs.ConvoSettings(
            model="gpt-6-astra",
            backend="codex",
            thinking_level="xhigh",
            reasoning_effort="xhigh",
        ),
        agent_session=owned_session,
    )
    cs.save(
        older,
        cs.ConvoSettings(model="gpt-6-astra", backend="codex", thinking_level=level),
        agent_session=owned_session,
    )
    app = _App(Settings(default_model="gpt-6-astra"), first, "codex", owned_session=owned_session)
    app._adopt_convo_settings(born=False)
    app.convo_dir = older
    app.said.clear()
    app._adopt_convo_settings(born=False)
    assert app.thinking_level == "xhigh"
    assert app.settings.model_infer_overrides["gpt-6-astra"].get("reasoning_effort") == "xhigh"
    notices = [line for line in app.said if "saved on" in line]
    if level == "default":
        assert notices == [], "a conversation that recorded no level has nothing to differ from"
    else:
        assert len(notices) == 1 and "medium" in notices[0] and "xhigh" in notices[0], app.said


def test_a_resume_keeps_header_and_request_override_consistent_on_the_agents_level(
    tmp_path,
    owned_session,
):
    directory = _dir(tmp_path, owned_session=owned_session)
    cs.save(
        directory,
        cs.ConvoSettings(
            model="gpt-6-astra",
            backend="codex",
            thinking_level="xhigh",
            reasoning_effort="medium",
        ),
        agent_session=owned_session,
    )
    before = cs.path_for(directory).read_bytes()
    restored = _App(Settings(default_model="gpt-6-astra"), directory, "codex", owned_session=owned_session)
    restored._adopt_convo_settings(born=False)
    # The header and the request override agree, on the agent's level.
    assert restored.thinking_level == "xhigh"
    assert restored.settings.model_infer_overrides["gpt-6-astra"]["reasoning_effort"] == "xhigh"
    assert cs.path_for(directory).read_bytes() == before
