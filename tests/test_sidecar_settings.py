"""Read-only parent snapshot excludes sensitive values and carries provenance."""
from litetui.settings_scope import SETTING_SPECS
from litetui.settings_service import SettingsService
from litetui.sidecar_settings import SECRET_FIELDS, is_sensitive, public_snapshot


def test_snapshot_scope_effective_and_revisions(tmp_path, monkeypatch):
    service = SettingsService(tmp_path)
    monkeypatch.setenv("LM_TOOL_ITERS", "77")
    result = public_snapshot(service.snapshot("abc"))
    assert result["revisions"] == {"global": "absent", "conversation": "absent"}
    assert result["fields"]["sidecar_enabled"]["scope"] == "device"
    assert result["fields"]["sidecar_enabled"]["saved"] is False
    assert result["fields"]["tool_iterations"]["scope"] == "conversation"
    assert set(result["fields"]) == set(SETTING_SPECS) - {
        k for k in SETTING_SPECS if is_sensitive(k) and k not in SECRET_FIELDS}


def test_keyboard_hints_are_public_with_the_parent_default_and_footer_metadata(tmp_path):
    from litetui.settings import Settings

    service = SettingsService(tmp_path)
    before = service.snapshot("abc").revisions
    result = public_snapshot(service.snapshot("abc"))
    field = result["fields"]["footer_show_key_hints"]
    assert field["saved"] is field["effective"] is Settings().footer_show_key_hints is False
    assert field["scope"] == SETTING_SPECS["footer_show_key_hints"].scope.value
    assert "secret" not in field
    assert any("footer_show_key_hints" in section["fields"]
               for section in result["ui"]["sections"] if "footer" in section["id"])
    assert "footer_show_key_hints" in result["ui"]["fields"]
    assert service.snapshot("abc").revisions == before


def test_keyboard_hint_exception_never_overrides_explicit_sensitivity(monkeypatch):
    from dataclasses import replace

    name = "footer_show_key_hints"
    assert not is_sensitive(name)
    monkeypatch.setitem(SETTING_SPECS, name, replace(SETTING_SPECS[name], sensitive=True))
    assert is_sensitive(name)
    assert is_sensitive("footer_show_key_hints_api_key")


def test_every_public_field_uses_the_same_ui_model_for_label_and_search(tmp_path):
    from litetui.settings_ui_model import SETTINGS_SECTIONS, SETTINGS_TABS

    result = public_snapshot(SettingsService(tmp_path).snapshot("abc"))
    ui = result["ui"]
    assert set(ui["fields"]) == set(result["fields"])
    assert [tab["id"] for tab in ui["tabs"]] == [tab.tab_id for tab in SETTINGS_TABS]
    for section in SETTINGS_SECTIONS:
        got = next(item for item in ui["sections"] if item["id"] == section.section_id)
        assert got["keywords"] == list(section.keywords)
        for field in section.fields:
            if field.name not in result["fields"]:
                continue
            metadata = ui["fields"][field.name]
            assert metadata == {"key": field.name, "label": field.label,
                                "description": field.description, "keywords": list(field.keywords),
                                **({"path": field.path} if field.path else {})}
    descriptions = [field["description"] for field in ui["fields"].values()]
    assert len(descriptions) == len(set(descriptions))
    assert all(description and "choose how" not in description.lower() for description in descriptions)
    assert ui["fields"]["default_context_length"]["description"] == (
        "Tokens loaded for the context window; a larger window can cost VRAM and speed.")
    assert ui["fields"]["tool_deny"]["description"] == (
        "Tool:authority refusals checked before any allow rule or profile.")
    assert ui["fields"]["autocompact_at_percent"]["description"] == (
        "Percent of context used before compaction starts; leave room to write its summary.")
    assert ui["fields"]["show_stop_time"]["label"] == "Show when a reply finished"
    assert "completion" in next(section["keywords"] for section in ui["sections"]
                                if section["id"] == "interface-transcript")
    from litetui import themes
    from litetui.settings_screen import _theme_choices
    assert [theme["id"] for theme in ui["themes"]] == [name for _, name in _theme_choices({})]
    oscura = next(theme for theme in ui["themes"] if theme["id"] == "oscura-midnight")
    assert oscura["accent"] == themes.ALL_THEMES["oscura-midnight"].primary
    # Browser pickers only accept concrete #RRGGBB, even when a Textual
    # built-in stores None/ANSI names and lets the color system resolve them.
    for theme in ui["themes"]:
        assert all(isinstance(theme["tokens"][key], str)
                   and len(theme["tokens"][key]) == 7
                   and theme["tokens"][key].startswith("#")
                   for key in themes.THEME_TOKENS)
    assert set(ui["theme_tokens"]) == set(themes.THEME_FORM_TOKENS)


def test_key_token_secret_password_auth_names_are_excluded_even_without_flags(tmp_path):
    service = SettingsService(tmp_path)
    assert all(is_sensitive(name) for name in ("my_KEY", "auth_method", "secret", "access_token", "password"))
    result = public_snapshot(service.snapshot("abc"))
    assert "custom_api_key_env" not in result["fields"]
    assert not any(is_sensitive(name) for name in result["fields"] if name not in SECRET_FIELDS)


def test_a_saved_free_tier_key_is_sent_as_set_never_as_its_value(tmp_path):
    """the user 2026-09-24 (liteask a-29b8bd60): "a key field per source in
    /settings + sidecar". The sidecar learns whether each key is set, and
    nothing else: not the value, not a prefix, not its length."""
    import json

    from litetui import settings as settings_mod

    key = "gsk_fake_do_not_leak_0123456789"
    s = settings_mod.load(tmp_path)
    s.groq_api_key = key
    settings_mod.save(s, tmp_path)
    result = public_snapshot(SettingsService(tmp_path).snapshot("abc"))
    assert result["fields"]["groq_api_key"] == {"scope": "device", "apply_timing": "immediate",
                                                 "secret": True, "set": True, "source": "saved"}
    assert result["fields"]["gemini_api_key"]["set"] is False
    assert set(result["fields"]) >= SECRET_FIELDS
    wire = json.dumps(result)
    assert key not in wire and "gsk_" not in wire


# -- the sidecar mirrors the TUI's per-backend meaning (the user 2026-09-24:
#    "the sidecar is a gui representation of the settings menu") ------------

def _claude():
    from litetui.claude_backend import ClaudeBackend
    from litetui.settings import Settings

    backend = ClaudeBackend(Settings(backend="claude"))
    backend.models = {"default": {"value": "default", "resolvedModel": "claude-opus-5-5[1m]",
                                  "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]}}
    return backend


def test_claude_fields_carry_the_same_control_the_tui_settings_screen_uses(tmp_path):
    from litetui.codex_settings import control

    backend = _claude()
    result = public_snapshot(SettingsService(tmp_path).snapshot("abc"), backend=backend,
                             backends=[("claude", "Claude Agent  · OAuth signed in")],
                             models=["default", "opus[1m]"], model_id="default")
    fields = result["fields"]
    for key in fields:                      # same function, so the same answer, field by field
        want = control(backend, key)
        got = fields[key]["control"]
        assert (got is None) == (want is None), key
        if want is not None:
            assert got == {"owner": want.owner, "help": want.help, "editable": want.editable}, key
    assert fields["temperature"]["control"]["owner"] == "unsupported"
    assert fields["temperature"]["control"]["editable"] is False
    assert fields["thinking_level"]["control"]["owner"] == "native"
    assert fields["autocompact_enabled"]["control"]["owner"] == "host"
    assert "claude_executable" in fields
    assert result["backend"] == "claude"
    assert result["choices"]["backend"] == [{"value": "claude", "label": "Claude Agent  · OAuth signed in"}]
    assert result["choices"]["default_model"] == ["default", "opus[1m]"]
    values = [c["value"] for c in result["choices"]["thinking_level"]]
    assert values[:5] == ["low", "medium", "high", "xhigh", "max"]


def test_without_a_backend_the_snapshot_is_unchanged(tmp_path):
    result = public_snapshot(SettingsService(tmp_path).snapshot("abc"))
    assert "choices" not in result and "control" not in result["fields"]["temperature"]


def test_thinking_choices_translate_wire_none_to_off_for_the_saved_value():
    """PassLink: Cline reports 'none' first, and 'none' is not a ThinkingLevel."""
    from types import SimpleNamespace

    from litetui.settings_screen import thinking_choices

    cline = SimpleNamespace(name="cline", reasoning_levels=lambda m: ["none", "low", "high", "max"])
    rows = thinking_choices(cline, "glm-5.3-flash", "medium")
    assert [v for _, v in rows] == ["off", "low", "high", "max", "medium"]
    assert "not supported" in rows[-1][0]


def test_an_effort_saved_through_settings_reaches_claude_and_its_cache_gate():
    """A sidecar save runs settings_runtime.apply_saved_result (the write contract);
    that must set the level the Claude turn reads, so the SAME send-time cache
    warning fires as for /think and /modelcfg."""
    from types import SimpleNamespace

    from litetui import claude_cache, settings_runtime
    from litetui.app import LiteTUI
    from litetui.claude_turn import effort_for
    from litetui.settings import Settings

    backend = _claude()
    app = SimpleNamespace(settings=Settings(backend="claude"), _thinking_level="high", _backend=backend,
                          backend=backend, model_id="default")
    result = SimpleNamespace(persistence=[SimpleNamespace(saved=True, fields=["thinking_level"])])
    settings_runtime.apply_saved_result(app, Settings(backend="claude", thinking_level="max"), result)
    app.thinking_level = LiteTUI.thinking_level.fget(app)
    assert effort_for(app) == "max"
    clock = claude_cache.CacheClock(model="default", effort="high")
    clock.used_at, clock.read = 10**12, 100
    kind, text = claude_cache.cold_reason(clock, live=True, resuming=False, model="default",
                                          effort=effort_for(app), now=10**12 + 60)
    assert kind == "effort" and "high to max" in text


def test_a_launch_override_is_effective_and_marked_as_set_at_launch(tmp_path, monkeypatch):
    """A `--backend codex` instance shows codex, as the TUI's /settings does,
    not the saved engine. Environment overrides keep their own label."""
    from types import SimpleNamespace

    from litetui.plugins.sidecar_plugin import launch_overrides
    from litetui.settings import Settings

    app = SimpleNamespace(settings=Settings(backend="codex"), _invocation_saved_values={"backend": "lmstudio"})
    monkeypatch.setenv("LM_TOOL_ITERS", "77")
    result = public_snapshot(SettingsService(tmp_path).snapshot("abc"), launch=launch_overrides(app))
    backend = result["fields"]["backend"]
    assert (backend["effective"], backend["source"], backend["override_by"]) == ("codex", "override", "launch")
    assert backend["saved"] != "codex"
    iters = result["fields"]["tool_iterations"]
    assert (iters["effective"], iters["source"], iters["override_by"]) == (77, "override", "environment")
    assert "override_by" not in result["fields"]["sidecar_enabled"]
