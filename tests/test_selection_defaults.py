"""T0325: command selections belong to one seat, not startup defaults.

All settings/service paths are temporary via conftest. Backend construction is
real, but connect/context effects are disabled: no model or server is launched.
"""
import json
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest

from _owned_seat import owned_app
from litetui import convo_settings, paths, settings_export, settings_runtime
from litetui import settings as st
from litetui.plugins import model_switch
from litetui.settings_service import SettingsService


@pytest.fixture(autouse=True)
def _keep_the_context_length(monkeypatch):
    # /model asks which context length to run at (context_choice.ask, 2026-12-04)
    # through a picker these headless arms cannot show; answer "keep the current one".
    from litetui import context_choice
    monkeypatch.setattr(context_choice, "ask", lambda app, backend, target, go: go(None))


def saved():
    return json.loads(st.settings_path().read_text(encoding="utf-8"))


def cid(name):
    """Owned conversation folders are named by UUID; keep the readable labels stable."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"selection-defaults.{name}"))


def instance(name, service=None):
    name = cid(name)
    a = owned_app()
    service = service or SettingsService(paths.data_root(), agent_session=a._agent_session)
    snapshot = service.create_conversation(name)
    a.convo_dir = service._paths(name)["conversation"].parent
    a.convo_id = name
    a.settings = snapshot.effective
    a._settings_service = service
    a._convo_settings = convo_settings.load(a.convo_dir)
    a.connect = lambda: None
    a.update_header = lambda: None
    a.fetch_context_window = lambda: None
    a.apply_context_length = lambda: None
    a._probe_thinking = lambda: None
    a._discover_effort_scale = lambda: None  # T1398 worker; no loop in these arms
    a._rpc_emit_model_state = lambda: None
    a.system_message = lambda *args: None
    a._model_id = "alpha"
    a.available_models = ["alpha", "beta"]
    return a


def test_commands_change_only_the_current_seat_and_resume(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    st.save(st.Settings(backend="lmstudio", default_model="alpha", temperature=.4))
    a, b = instance("a"), instance("b")
    global_before = st.settings_path().read_bytes()
    b_before = convo_settings.path_for(b.convo_dir).read_bytes()

    model_switch._cmd_backend(a, "/backend", "llamacpp")
    assert st.settings_path().read_bytes() == global_before
    assert a.backend.name == "llamacpp"
    a.available_models = ["alpha", "beta"]
    model_switch._cmd_model(a, "/model", "2")
    assert a.model_id == "beta"
    assert st.settings_path().read_bytes() == global_before
    assert convo_settings.path_for(b.convo_dir).read_bytes() == b_before
    assert (b.backend.name, b.model_id) == ("lmstudio", "alpha")
    assert (a.settings.backend, a.settings.pin_default_model) == ("llamacpp", False)
    assert not saved()["backend_chosen"]

    # Actual resume adoption, without connecting/loading anything: the commands
    # published a's selection to its agent, so a fresh process reopening that
    # agent (not a conversation file) is what restores it.
    a.store.release()
    a._agent_session.release()
    resumed = instance("a")
    resumed.available_models = []  # A fresh resume has no backend catalog yet.
    resumed._adopt_convo_settings(born=False)
    assert (resumed.backend.name, resumed.model_id) == ("llamacpp", "beta")
    assert st.settings_path().read_bytes() == global_before
    # The agent owns its selection, so its next conversation inherits it; a new
    # seat (another agent) inherits only the untouched global defaults.
    same_agent = resumed._settings_service.create_conversation(cid("same-agent")).effective
    assert (same_agent.backend, same_agent.default_model) == ("llamacpp", "beta")
    new = instance("new")._settings_service.snapshot(cid("new")).effective
    assert (new.backend, new.default_model, new.pin_default_model) == ("lmstudio", "alpha", False)
    fresh = st.load()
    assert (fresh.backend, fresh.default_model, fresh.pin_default_model) == ("lmstudio", "alpha", False)

    # Reselecting an existing value is still local, not a global opt-in.
    model_switch._cmd_backend(b, "/backend", "lmstudio")
    model_switch._cmd_model(b, "/model", "alpha")
    assert st.settings_path().read_bytes() == global_before
    assert convo_settings.path_for(b.convo_dir).read_bytes() == b_before
    settings_runtime.persist_or_raise(b, replace(b.settings, theme_name="ash"))
    assert (saved()["backend"], saved()["default_model"], saved()["pin_default_model"]) == ("lmstudio", "alpha", False)
    assert saved()["theme_name"] == "ash"
    assert saved()["temperature"] == .4


@pytest.mark.parametrize("arg", ["--default llamacpp", "llamacpp --default"])
def test_backend_default_requires_explicit_opt_in(monkeypatch, arg):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    st.save(st.Settings(backend="lmstudio", default_model="alpha", temperature=.4))
    a, b = instance("a"), instance("b")
    b_before = convo_settings.path_for(b.convo_dir).read_bytes()
    model_switch._cmd_backend(a, "/backend", arg)
    assert a.backend.name == "llamacpp"
    assert saved()["backend"] == "llamacpp"
    assert saved()["backend_chosen"] is True
    assert saved()["default_model"] is None  # alpha names nothing on llama.cpp
    assert saved()["temperature"] == .4
    assert convo_settings.path_for(b.convo_dir).read_bytes() == b_before
    assert b.backend.name == "lmstudio"
    assert a._settings_service.create_conversation(cid("new")).effective.backend == "llamacpp"


def test_default_backend_picker_and_same_backend_opt_in(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    st.save(st.Settings(backend="lmstudio", default_model="alpha"))
    a = instance("a")
    monkeypatch.setattr(model_switch, "backend_rows", lambda app: [("llamacpp", "test")])
    monkeypatch.setattr(model_switch, "pick", lambda app, title, rows, callback, **kw: callback("llamacpp"))
    model_switch._cmd_backend(a, "/backend", "--default")
    assert saved()["backend"] == "llamacpp"
    # Explicitly choosing the already-active engine also updates defaults.
    st.save(replace(st.load(), backend="lmstudio"))
    model_switch._cmd_backend(a, "/backend", "--default llamacpp")
    assert saved()["backend"] == "llamacpp"


def test_explicit_defaults_do_not_copy_environment_or_other_conversation_settings(monkeypatch):
    st.save(st.Settings(backend="codex", default_model="old", temperature=.4))
    monkeypatch.setenv("LITETUI_BACKEND", "ninfer")
    settings_runtime.save_selection_defaults(backend="ninfer", default_model="new")
    assert (saved()["backend"], saved()["default_model"]) == ("ninfer", "new")
    assert saved()["temperature"] == .4


@pytest.mark.parametrize("changes, expected", [
    ({"backend": "basalt"}, None),
    ({"backend": "basalt", "default_model": "local"}, "local"),
    ({"backend": "basalt", "default_model": "gpt"}, "gpt"),
    ({"backend": "codex"}, "gpt"),
    ({"theme_name": "ash"}, "gpt"),
])
def test_global_save_clears_model_only_on_unnamed_backend_change(monkeypatch, changes, expected):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.delenv("LITETUI_MODEL", raising=False)
    st.save(st.Settings(backend="codex", default_model="gpt"))
    settings_runtime.save_selection_defaults(**{k: v for k, v in changes.items() if k != "theme_name"})
    if "theme_name" in changes:
        s = st.load()
        s.theme_name = changes["theme_name"]
        st.save(s)
    assert saved()["default_model"] == expected
    assert st.load().default_model == expected


def test_loaded_settings_save_clears_model_on_backend_change(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.delenv("LITETUI_MODEL", raising=False)
    st.save(st.Settings(backend="codex", default_model="gpt"))
    s = st.load()
    s.backend = "basalt"
    st.save(s)
    assert (saved()["backend"], saved()["default_model"]) == ("basalt", None)


def test_save_of_backend_already_on_disk_keeps_the_model_saved_with_it(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.delenv("LITETUI_MODEL", raising=False)
    st.save(st.Settings(backend="codex", default_model="gpt"))
    stale = st.load()
    settings_runtime.save_selection_defaults(backend="basalt", default_model="local")
    stale.backend = "basalt"
    st.save(stale)
    assert saved()["default_model"] == "local"


def test_settings_export_keeps_a_named_model_that_did_not_change(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.delenv("LITETUI_MODEL", raising=False)
    st.save(st.Settings(backend="codex", default_model="same"))
    settings_export.set_settings({"backend": "basalt", "default_model": "same"})
    assert saved()["default_model"] == "same"
    settings_export.set_settings({"backend": "lmstudio"})
    assert saved()["default_model"] is None


@pytest.mark.parametrize("passes_old", [False, True])
@pytest.mark.parametrize("named, expected", [({}, None), ({"default_model": "local"}, "local")])
def test_replaced_candidate_without_conversation_keeps_the_rule(monkeypatch, passes_old, named, expected):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.delenv("LITETUI_MODEL", raising=False)
    st.save(st.Settings(backend="codex", default_model="gpt"))
    a = SimpleNamespace(convo_dir=None, settings=st.load())

    def persist(**changes):
        old, candidate = a.settings, replace(a.settings, **changes)
        if passes_old:  # _on_settings_saved adopts the candidate before persisting it
            a.settings = candidate
        settings_runtime.persist_or_raise(a, candidate, baseline=old if passes_old else None)
        a.settings = candidate

    persist(backend="basalt", **named)
    assert (saved()["backend"], saved()["default_model"]) == ("basalt", expected)
    # The next copy still knows what the file said: another seat's edit survives it.
    settings_runtime.save_selection_defaults(default_model="other")
    persist(theme_name="ash")
    assert (saved()["default_model"], saved()["theme_name"]) == ("other", "ash")


@pytest.mark.parametrize("pin", [False, True])
def test_model_command_and_picker_leave_global_defaults_unchanged(monkeypatch, pin):
    st.save(st.Settings(backend="lmstudio", default_model="alpha", pin_default_model=pin))
    a = instance("a")
    service = a._settings_service
    before = st.settings_path().read_bytes()
    model_switch._cmd_model(a, "/model", "beta")
    assert a.model_id == "beta"
    assert convo_settings.load(a.convo_dir).model == "beta"
    assert st.settings_path().read_bytes() == before
    monkeypatch.setattr(model_switch, "pick", lambda app, title, rows, callback, **kw: callback("alpha"))
    model_switch._cmd_model(a, "/model", "")
    assert a.model_id == "alpha"
    assert st.settings_path().read_bytes() == before
    new = service.create_conversation(cid("new")).effective
    assert (new.default_model, new.pin_default_model) == ("alpha", pin)


def test_invalid_model_and_busy_or_unknown_backend_do_not_change_defaults():
    st.save(st.Settings(backend="lmstudio", default_model="alpha"))
    a = instance("a")
    before = st.settings_path().read_bytes()
    assert not model_switch.switch_model(a, "missing")
    model_switch._cmd_backend(a, "/backend", "--default unknown")
    a._chat_running = lambda: True
    model_switch._cmd_backend(a, "/backend", "--default llamacpp")
    assert st.settings_path().read_bytes() == before


def test_ninfer_model_picker_persists_the_artifact_device_wide(monkeypatch):
    # The settings that start an engine are DEVICE scope since 5f5ef63f (2026-10-24):
    # the artifact a NInfer engine serves is one per machine, not per conversation.
    st.save(st.Settings())
    a = instance("a")
    choice = str(paths.data_root() / "chosen.ninfer")
    monkeypatch.setattr(model_switch, "_ninfer_artifact_rows", lambda app: [(choice, "chosen")])
    a._on_settings_saved = lambda candidate: settings_runtime.persist_or_raise(a, candidate)
    monkeypatch.setattr(model_switch, "pick", lambda app, title, rows, callback, **kw: callback(choice))
    model_switch._pick_ninfer_artifact(a)
    assert saved()["ninfer_artifact"] == choice  # persisted through the device scope


def test_ninfer_pick_without_conversation_ignores_previous_save_failure(monkeypatch):
    from litetui.settings_apply import PersistenceDestinationResult, SettingsSaveResult

    st.save(st.Settings())
    a = instance("a")
    a.convo_dir = None
    a._convo_settings = None
    a._settings_save_result = SettingsSaveResult((PersistenceDestinationResult(
        "previous-save", "conversation", False, error="previous failure"),))
    messages = []
    a.system_message = messages.append
    before = st.settings_path().read_bytes()
    choice = str(paths.data_root() / "chosen.ninfer")
    monkeypatch.setattr(model_switch, "_ninfer_artifact_rows", lambda app: [(choice, "chosen")])
    monkeypatch.setattr(model_switch, "pick", lambda app, title, rows, callback, **kw: callback(choice))
    model_switch._pick_ninfer_artifact(a)
    assert a.settings.ninfer_artifact == choice
    assert messages == ["NInfer artifact set to chosen — /engine start to serve it."]
    assert st.settings_path().read_bytes() == before


def test_commands_before_conversation_exists_do_not_fall_back_to_globals(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    st.save(st.Settings(backend="lmstudio", default_model="alpha"))
    a = owned_app()
    a.convo_dir = None
    a._convo_settings = None
    a.connect = lambda: None
    a.update_header = lambda: None
    a.system_message = lambda *args: None
    before = st.settings_path().read_bytes()
    model_switch._cmd_backend(a, "/backend", "llamacpp")
    assert a.backend.name == "llamacpp"
    assert a.convo_dir is None
    assert st.settings_path().read_bytes() == before


def test_backend_command_does_not_publish_stale_device_preferences(monkeypatch):
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    st.save(st.Settings(backend="lmstudio", default_model="alpha"))
    a = instance("a")
    # Another seat changes an explicitly global /settings preference.
    settings_runtime.persist_or_raise(instance("b"), replace(a.settings, theme_name="ash"))
    before = st.settings_path().read_bytes()
    model_switch._cmd_backend(a, "/backend", "llamacpp")
    assert st.settings_path().read_bytes() == before
    assert saved()["theme_name"] == "ash"
