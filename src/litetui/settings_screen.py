"""The `/settings` screen — every knob, grouped, scrollable, editable.

DESIGN NOTES

* SCROLLABLE BY CONSTRUCTION. The body is a `VerticalScroll` and every group
  lives inside it. A settings panel that outgrows the terminal and cannot be
  scrolled hides its own contents, and the knobs that get hidden are the ones
  added last — which are the ones nobody has tried yet.

* ENV-LOCKED FIELDS ARE DISABLED, NOT SILENTLY OVERWRITTEN. Precedence is
  env > file > default, so a field the environment is currently supplying
  cannot be changed here — the env would win it straight back. Rendering an
  editable control for it would be a control that lies, so those render
  disabled with the variable name shown.

* NOTHING IS APPLIED UNTIL SAVE. Edits accumulate in a working copy. Cancel
  discards. This matters because several knobs (context length, model) trigger
  work on apply, and a half-typed number must never reach the server.

* INVALID INPUT IS REFUSED AT SAVE, NAMED BY FIELD. A settings screen that
  accepts "abc" for a token budget and quietly keeps the old value teaches you
  that the control does not work.
"""

from __future__ import annotations

from litetui.steady_input import HostedInput

import asyncio
import json

from copy import deepcopy
from dataclasses import fields, replace
from functools import partial
from typing import Any

from litetui.friendly_errors import present

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Input,
    Label,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
    TextArea,
)

# THE MODULE, not the names. `from ... import PROFILES` binds at import
# time, which would make the "derivation" a snapshot: a profile added
# later would not appear, and the test proving it appears could only pass
# by patching THIS module -- i.e. by touching the screen, which is the
# exact thing the derivation exists to stop being necessary.
from litetui import free_tier, gpu_gate, llm_backend, stt_backend, tool_policy, voice_backend, voice_install
from litetui import basalt_engine
from litetui import ninfer_engine
from litetui import strata_options
from litetui import settings as settings_mod
from litetui.colorpicker import ColorPickerBody, ColorPickerScreen
from litetui.hooks_screen import HooksEditor
from litetui.settings import Settings
from litetui.settings_apply import SettingsSaveResult
from litetui.settings_draft import SettingsDraft
from litetui.settings_ui_adapter import (
    RuntimeApply,
    SavePatch,
    SettingsConflictError,
    SettingsUiAdapter,
    SnapshotProvider,
    persistence_error,
)
from litetui import path_field
from litetui.settings_ui_model import (
    PATH_FIELDS,
    SETTINGS_SECTIONS,
    SettingSearchHit,
    SettingsSectionSpec,
    search_settings,
)
from litetui.literal_display import literal_options
from litetui.side_panel import SwapButton, close_dialog, present_dialog

THINKING_CHOICES = [
    ("off — no reasoning (may be ignored, see docs)", "off"),
    ("minimal", "minimal"),
    ("low", "low"),
    ("medium", "medium"),
    ("high", "high"),
    ("xhigh — most expensive", "xhigh"),
]


#: Settings fields /settings deliberately gives no control of their own; the
#: sidecar settings view shows them read-only for the same reasons.
NOT_A_SETTINGS_CONTROL = frozenset({
    "mcp_disabled_servers", "custom_themes", "plugins_disabled",
    # Per-model dicts, edited through /modelcfg — a flat text box
    # for a nested dict would be a control that corrupts on save.
    "llama_load_settings", "model_infer_overrides", "llama_presets", "model_context_overrides",
    # Set by first-boot prompts, not by visible controls.
    "backend_chosen", "user_name_asked",
})


#: The Thinking level Select row that reveals the manual number box (T1398).
MANUAL_THINKING = "manual"


def grid_choices(scale) -> list:
    """T1430: `effort_scale.number_grid` as Select rows, "0 · off" first ("0.7 · medium", 0.7); [] for a
    scale with no grid (those keep their named levels). Shared by Settings and /modelcfg, as /think's."""
    from litetui.effort_scale import NONE, number_grid

    grid = number_grid(scale)
    if not grid:
        return []
    return ([("0 · off", "off")] if NONE in scale.names else []) + [(label, number) for number, label in grid]


def thinking_choices(backend, model_id, current, scale=None):
    """(label, value) rows the Thinking level select offers on `backend`.

    T1398: with the served model's `scale` (effort_scale.EffortScale, read from its own template), the
    rows are exactly the levels that template accepts, each labelled with the number it sends
    ("high · 0.9"); a saved manual number is a row "manual · 0.1", and a saved name this model does
    not take says where it lands ("high -> xhigh (saved; ...)").

    Module-level so the sidecar settings view offers exactly these rows too
    (sidecar_settings.public_snapshot); it was SettingsScreen._thinking_choices.
    Backends that report their own levels list those; "cline" is here for
    PassLink's Cline backend, so the Cline card does not edit this line again.
    """
    if getattr(backend, "name", "") in ("codex", "claude", "anthropic", "cline", "free"):
        from litetui.thinking_capabilities import _as_choices

        # Wire spellings -> saved ones ("none" -> "off", the one translation):
        # "none" is not a ThinkingLevel and would fail validation on save
        # (PassLink: Cline reports it first). Codex (live cache: high, low,
        # max, medium, ultra, xhigh) and Claude report none today.
        choices = [(level.title() if level != "xhigh" else "Extra high", level)
                   for level in _as_choices(backend.reasoning_levels(model_id))]
        if current not in [value for _, value in choices]:
            choices.append((f"{current} (saved; not supported by this model)", current))
        return choices
    if scale is not None and scale.template_read:
        from litetui.effort_scale import describe, is_number, on_grid

        grid = grid_choices(scale)
        choices = grid or [(scale.label(name), "off" if name == "none" else name) for name in scale.names]
        values = [value for _, value in choices]
        if is_number(current):
            if not on_grid(current, scale):
                chip = describe(current, scale)[0].removeprefix("think:")
                choices.append((f"manual · {chip}", current))
        elif grid and current in scale.names:
            choices.append((f"{scale.label(current)} (saved preset)", current))   # T1430: "max" stays selectable
        elif current and current not in values:
            chip = describe(current, scale)[0].removeprefix("think:")
            choices.append((f"{chip} (saved; this model's template has no {current!r})", current))
        return choices
    # A saved level this list does not carry (a NInfer/llama seat running at "max", as DS-pelican-4 did on 2026-11-08) must still
    # be an option: Textual's Select raises InvalidSelectValueError for a value outside its options, and /settings died on mount.
    from litetui.effort_scale import describe, is_number

    if is_number(current):
        # T1398: a stored number on a backend with no scale; the chip says it is not sent here.
        return [*THINKING_CHOICES, (f"manual · {describe(current, None)[0].removeprefix('think:')}", current)]
    if current and current not in [value for _, value in THINKING_CHOICES]:
        return [*THINKING_CHOICES, (f"{current} (saved; not in this list)", current)]
    return THINKING_CHOICES

# ── T1398: the manual reasoning number, ONE implementation for every place a level is chosen ──────
#
# Ryan: "allow both manual number and presets". A level Select keeps the presets (each with its
# number) and gains a "manual number…" row; choosing it, or a stored number's "manual · 0.1" row,
# shows a box for the number. A NEW number is checked with effort_scale.number_refusal, the rule
# /think <n> uses; an unchanged stored number is kept as it is, so a number saved for another model
# never blocks a save (a refusal is a ValueError naming the field, like every other field's).
# Used by Settings (Thinking level, Compact thinking level) and /modelcfg (the per-model override).


def with_manual_row(choices, stored, scale=None):
    """`choices` plus the "manual number…" row, unless the stored value is already a manual number
    (its own "manual · 0.1" row shows the box). A number on the T1430 grid is a plain row: it gets one."""
    from litetui.effort_scale import as_level, is_number, on_grid

    choices = list(choices)
    if not is_number(as_level(stored)) or on_grid(stored, scale):
        choices.append(("manual number…", MANUAL_THINKING))
    return choices


def wants_number_box(value, scale=None) -> bool:
    """Does this Select value mean "the number in the box"? (the manual row, or a stored number that
    is not a row of `scale`'s grid: a grid number is saved as chosen, like a preset)"""
    from litetui.effort_scale import as_level, is_number, on_grid

    return value == MANUAL_THINKING or (is_number(as_level(value)) and not on_grid(value, scale))


def thinking_number_box(box_id: str, stored, scale, disabled: bool = False):
    """The box a manual number is typed in: holds the stored number, shown only while it is one."""
    from litetui.effort_scale import as_level, is_number, number_hint

    stored = as_level(stored)
    box = HostedInput(value=format(stored, "g") if is_number(stored) else "",
                      placeholder=f"a number — {number_hint(scale)}",
                      id=box_id, classes="set-input", disabled=disabled)
    box.display = wants_number_box(stored, scale)
    return box


def manual_number(field: str, text: str, stored, scale, backend_label: str):
    """The number typed for `field`: refused by the /think rule unless it is the stored one, unchanged."""
    from litetui.effort_scale import as_level, is_number, number_refusal, parse_number

    text = (text or "").strip()
    number = parse_number(text)
    if number is None:
        raise ValueError(f"{field}: {text or '(blank)'} is not a reasoning number; type one like 0.1, "
                         "or pick a level")
    stored = as_level(stored)
    if is_number(stored) and float(stored) == float(number):
        return stored
    why = number_refusal(number, scale, backend_label)
    if why:
        raise ValueError(f"{field}: {format(number, 'g')} not set: {why}")
    return number


def _theme_choices(custom: dict | None = None):
    """Built-ins (lights stripped) + the LiteSuite ports + the shades + any
    custom themes, computed at call time — a module-level constant missed
    every theme created after import."""
    from textual.theme import BUILTIN_THEMES

    from litetui import themes as themes_mod
    names = [n for n in BUILTIN_THEMES if n not in themes_mod.LIGHT_BUILTINS] + [
        n for n in themes_mod.ALL_THEMES if n not in BUILTIN_THEMES
    ] + [n for n in (custom or {}) if n not in themes_mod.ALL_THEMES]
    return [(n, n) for n in names]

TOOL_CONTEXT_CHOICES = [
    ("off — raw output enters context (baseline)", "off"),
    ("llm-tool-mask — pointer placeholder, no model call", "llm-tool-mask"),
    ("llm-tool-summ — side-call summary toward the task", "llm-tool-summ"),
]

def tool_profile_choices() -> list[tuple[str, str]]:
    """The profile dropdown, DERIVED from `tool_policy.PROFILES`.

    🔴 THIS USED TO BE A HAND-WRITTEN LIST, and that let the UI's set of
    profiles drift from the engine's in a direction nothing caught: a profile
    added to `PROFILES` but not here EXISTS, is rejected by the validator at
    the bottom of this file, and cannot be selected by anyone. Nothing went
    red. The reverse drift was loud, so only the silent half ever bit.

    A FUNCTION, not a module constant, because a constant is computed once at
    import and a test cannot then add a profile and watch it appear — which is
    the property that makes the drift impossible rather than merely fixed.
    """
    return [
        (
            f"{name} — {tool_policy.PROFILES[name].summary}"
            if tool_policy.PROFILES[name].summary
            else name,
            name,
        )
        # The same source shift+tab cycles, so the two cannot offer different
        # sets (`scheduled` was removed outright on 2026-09-24).
        for name in tool_policy.selectable_profile_names()
    ]

ERROR_MESSAGE_CHOICES = [
    ("Plain Talk — short explanations and next steps", "plain"),
    ("Full Detail — original diagnostic messages", "detail"),
]

DIALOG_STYLE_CHOICES = [
    ("modal — dialog covers the chat (current)", "modal"),
    ("sidebar — dialog splits off the side, chat stays readable", "sidebar"),
]

# Two axes, two controls, deliberately NOT folded into one four-state select.
# "modal on the left" is not a state, so a combined control would have to either
# offer it or explain why it is missing.
DIALOG_SIDE_CHOICES = [
    ("right (default)", "right"),
    ("left", "left"),
]


class _Row(Horizontal):
    """One label + control + help line."""


class SettingsSectionHeader(Button):
    """A mounted, non-destructive disclosure header for one settings group.

    The controls remain mounted when folded. That preserves `_collect`'s
    whole-form safety check and lets search reveal a field without rebuilding
    or mutating the draft.
    """

    def __init__(self, spec: SettingsSectionSpec):
        self.spec = spec
        self._members: list[Widget] = []
        self._open = spec.default_expanded
        super().__init__(
            self._label(),
            id=f"set-section-{spec.section_id}",
            classes="settings-section-toggle",
        )

    def _label(self) -> str:
        arrow = "▾" if self._open else "▸"
        count = f"{len(self.spec.fields)} controls" if self.spec.fields else "advanced editor"
        scopes = ", ".join(dict.fromkeys(field.scope for field in self.spec.fields))
        scope = f" · {scopes}" if scopes else ""
        return f"{arrow} {self.spec.title}  ·  {count}{scope}"

    def on_mount(self) -> None:
        self.call_after_refresh(self._capture_members)

    def _capture_members(self) -> None:
        parent = self.parent
        if parent is None:
            return
        siblings = list(parent.children)
        try:
            start = siblings.index(self) + 1
        except ValueError:
            return
        members: list[Widget] = []
        for sibling in siblings[start:]:
            if isinstance(sibling, SettingsSectionHeader):
                break
            members.append(sibling)
        self._members = members
        self._set_open(self._open)

    def _set_open(self, value: bool) -> None:
        self._open = value
        self.label = self._label()
        for member in self._members:
            member.display = value

    def toggle(self) -> None:
        self._set_open(not self._open)

    def apply_search(self, query: str, matching_fields: tuple[str, ...], section_match: bool) -> None:
        if not query:
            self.display = True
            for member in self._members:
                member.display = True
            self._set_open(self.spec.default_expanded)
            return
        self.display = section_match
        if not section_match:
            for member in self._members:
                member.display = False
            return
        self._set_open(True)
        if not matching_fields:
            return
        wanted = set(matching_fields)
        for member in self._members:
            ids = {
                node.id[2:]
                for node in member.query("*")
                if node.id and node.id.startswith("f-")
            }
            member.display = not ids or bool(ids & wanted)

    def first_matching_widget(self, field_names: tuple[str, ...]) -> Widget | None:
        wanted = set(field_names)
        for member in self._members:
            for node in member.query("*"):
                if node.id and node.id.startswith("f-") and node.id[2:] in wanted:
                    return node
        return None


def _num_or_none(raw: str, cast) -> Any:
    raw = raw.strip()
    if raw == "":
        return None
    return cast(raw)


def _validate_tts_timeout(value: int) -> None:
    """Reject a disabled TTS timeout before it reaches the voice runtime."""

    if value < 1:
        raise ValueError("tts_timeout: must be at least 1 second")


def _tts_timeout_from_input(raw: str) -> int:
    """Parse the live Voice control used by the Test voice action."""

    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError("tts_timeout: enter a whole number of seconds") from exc
    _validate_tts_timeout(value)
    return value


#: Declared once and installed on both the body and its screen; see
#: `scheduler_ui._CAL_KEYS`. `escape` is on the screen only — `SidePanel`
#: already binds it to cancel the dialog.
_SET_KEYS = [Binding("ctrl+s", "save", "Save", show=False)]


class SettingsExitConfirm(ModalScreen[str]):
    """Resolve a dirty close or an explicit Restore-defaults request."""

    DEFAULT_CSS = """
    SettingsExitConfirm { align: center middle; }
    #settings-exit-box { width: 76; height: auto; padding: 2; background: $panel; border: tall $primary; }
    #settings-exit-buttons { height: auto; align: center middle; }
    #settings-exit-buttons Button { margin: 1; }
    """

    BINDINGS = [Binding("escape", "keep_editing", "Keep editing", show=False)]

    def __init__(self, *, restore: bool = False):
        super().__init__()
        self.restore = restore

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-exit-box"):
            if self.restore:
                yield Static("Restore all settings to defaults?", id="settings-exit-title")
                yield Static(
                    "This replaces the current draft and applies only after you confirm.",
                    id="settings-exit-sub",
                )
                with Horizontal(id="settings-exit-buttons"):
                    yield Button("Restore defaults", variant="warning", id="settings-restore")
                    yield Button("Keep editing", id="settings-keep")
            else:
                yield Static("Unsaved settings changes", id="settings-exit-title")
                yield Static(
                    "Save the draft, discard it, or return to the settings panel.",
                    id="settings-exit-sub",
                )
                with Horizontal(id="settings-exit-buttons"):
                    yield Button("Save", variant="primary", id="settings-save")
                    yield Button("Discard", variant="error", id="settings-discard")
                    yield Button("Keep editing", id="settings-keep")

    def action_keep_editing(self) -> None:
        self.dismiss("keep")

    @on(Button.Pressed, "#settings-save")
    def _save(self) -> None:
        self.dismiss("save")

    @on(Button.Pressed, "#settings-discard")
    def _discard(self) -> None:
        self.dismiss("discard")

    @on(Button.Pressed, "#settings-restore")
    def _restore(self) -> None:
        self.dismiss("restore")

    @on(Button.Pressed, "#settings-keep")
    def _keep(self) -> None:
        self.dismiss("keep")


def loop_model_choices(
    models,
    loaded,
    remote: bool,
    sentinel_label: str,
    current: str | None,
):
    """Options for an Agent-loop model picker: (label, value) pairs.

    🔴 IT IS A FUNCTION SO THE LIST CAN BE ASSERTED (T640). Built inline in
    `compose` the contract would be pinned by nothing, and the one property that
    matters here — the options are EXACTLY what the backend reports, never a
    hand-kept list — is the kind that rots silently when a backend gains a model
    kind nobody updated a literal for.

    ⚠️ AND THE PERSISTED VALUE IS ALWAYS AN OPTION, EVEN WHEN THE SERVER HAS
    NEVER HEARD OF IT. The Model tab learned this the hard way: Textual REFUSES
    a `Select` value that is not among its options and the WHOLE PANEL fails to
    open — and since models are discovered asynchronously, "not in the list yet"
    is the normal state for the first moment of every launch. A settings screen
    that cannot open is a worse bug than a stale option.

    Resident first, because on a local backend that is the only set a side call
    may use without loading something; the rest are shown and MARKED rather than
    hidden, so a model you have downloaded but not loaded looks different from
    one you do not have at all.
    """
    loaded_set = {m for m in (loaded or ()) if m}
    everything = [m for m in (models or ()) if m]
    out = [(sentinel_label, "")]
    if remote:
        # A remote backend loads nothing, so residency is not a property it has
        # and marking everything "not loaded" would be a lie about the engine.
        out += [(m, m) for m in everything]
    else:
        out += [(f"{m}  (loaded)", m) for m in everything if m in loaded_set]
        out += [
            (f"{m}  (downloaded, not loaded)", m)
            for m in everything
            if m not in loaded_set
        ]
    have = {v for _, v in out}
    if current and current not in have:
        out.append((f"{current}  (not currently served)", current))
    return out



def _blocking_pending_runtime(result) -> bool:
    """A pending runtime outcome that should keep the dialog open.

    A saved change that simply takes effect later ("Saved; restart required": an engine's context
    length, a host) is finished business: the app says so in the chat when the dialog closes. Keeping
    the dialog open for it left no way to leave cleanly (Ryan 2026-10-24). An environment override of
    a saved value, or any other pending outcome, still blocks.
    """
    return any(
        item.status == "pending"
        and not (item.action in ("restart", "reconnect", "reload") and (item.reason or "").startswith("Saved;"))
        for item in result.runtime
    )


class SettingsBody(Widget):
    """Every knob, grouped and scrollable — host-agnostic.

    Exits through `close_dialog`, so the ANSWER is unchanged in both hosts: the
    new `Settings` on save, `None` on cancel, and a fresh `Settings()` from
    Restore defaults. `app._on_settings_saved` is the only consumer and it does
    not learn that a second host exists.

    `height: 100%` and `#set-box` keeps its own `height: 88%`: that box is
    SHARED with the model panel, so a body that is exactly the screen leaves the
    percentage meaning what it always meant. See ModelConfigBody.
    """

    DEFAULT_CSS = """
    SettingsBody { width: 100%; height: 100%; align: center middle; layout: vertical; }
    SettingsSectionHeader {
        width: 100%;
        height: auto;
        min-height: 3;
        margin: 1 0 0 0;
        padding: 0 1;
        background: $panel;
        color: $primary-lighten-2;
        border: tall $primary-darken-2;
        content-align: left middle;
    }
    SettingsSectionHeader:hover { background: $panel-lighten-1; }
    #set-search-row { height: auto; align: left middle; padding-bottom: 1; }
    #set-search { width: 1fr; }
    #set-search-clear { margin-left: 1; }
    #set-search-status { width: 1fr; color: $text-muted; padding-left: 1; }
    """

    BINDINGS = list(_SET_KEYS)

    def __init__(self, current: Settings, models: list[str] | None = None,
                 mcp_servers: list[str] | None = None,
                 loaded: list[str] | None = None, remote: bool = False,
                 *, snapshot_provider: SnapshotProvider | None = None,
                 save_patch: SavePatch | None = None,
                 runtime_apply: RuntimeApply | None = None):
        super().__init__()
        self._start = current
        self._draft = SettingsDraft(current)
        self._settings_adapter = SettingsUiAdapter(
            current,
            snapshot_provider=snapshot_provider,
            save_patch=save_patch,
            runtime_apply=runtime_apply,
        )
        self._last_save_result: SettingsSaveResult | None = None
        self._initial_state: dict = {}
        self._models = models or []
        self._mcp_servers = mcp_servers or []
        # T640: which of `models` are resident, and whether residency is even a
        # property this backend has. Defaulted so every existing construction
        # (a dozen suites) keeps working and simply shows nothing as loaded.
        self._loaded = loaded or []
        self._remote = remote

    def on_mount(self) -> None:
        # The form is the working copy. Capture its mounted values so an Esc
        # after a partial/invalid edit still asks before discarding it.
        self.call_after_refresh(self._capture_initial_state)

    def _capture_initial_state(self) -> None:
        # Scheduled by on_mount for after the first refresh. A dialog dismissed
        # before that refresh has already pruned its form (Textual removes children
        # first), so there is nothing to capture: leave the empty baseline, which
        # reads as not dirty.
        from textual.css.query import NoMatches
        try:
            state = self.get_state()
        except NoMatches:
            return
        self._initial_state = self._canonical_state(state)

    @staticmethod
    def _canonical_state(state: dict) -> dict:
        """Remove view-only state and normalize hook JSON field values."""
        out = deepcopy(state)
        out.pop("set-search", None)        # what was searched for is not a setting
        hooks_state = out.get("_hooks_editor")
        if isinstance(hooks_state, dict):
            hooks_state.pop("messages", None)
            hooks_state.pop("scroll_y", None)
            values = hooks_state.get("values")
            if isinstance(values, dict):
                for key, value in list(values.items()):
                    if not isinstance(value, (str, bool, int, float, type(None))):
                        values[key] = repr(value)
        return out

    def _has_unsaved_changes(self) -> bool:
        return bool(self._initial_state) and self._canonical_state(self.get_state()) != self._initial_state

    def request_cancel(self) -> None:
        if not self._has_unsaved_changes():
            close_dialog(self, None)
            return
        self.app.push_screen(SettingsExitConfirm(), self._on_cancel_answer)

    def _on_cancel_answer(self, answer: str | None) -> None:
        if answer == "save":
            self.action_save()
        elif answer == "discard":
            close_dialog(self, None)

    def _section_header(self, section_id: str) -> SettingsSectionHeader:
        spec = next(
            section for section in SETTINGS_SECTIONS
            if section.section_id == section_id
        )
        return SettingsSectionHeader(spec)

    def _apply_search(self, query: str) -> tuple[SettingSearchHit, ...]:
        hits = search_settings(query)
        by_section = {hit.section_id: hit for hit in hits}
        for header in self.query(SettingsSectionHeader):
            hit = by_section.get(header.spec.section_id)
            header.apply_search(
                query,
                hit.field_names if hit else (),
                hit is not None,
            )

        status = self.query_one("#set-search-status", Static)
        if not query.strip():
            status.update("Search labels, help, scopes, and section names")
            return hits
        if not hits:
            status.update("No settings match")
            return hits

        mounted_hits = tuple(
            hit for hit in hits
            if self.query(f"#set-section-{hit.section_id}")
        )
        if not mounted_hits:
            status.update("No visible settings match on this machine")
            return hits

        first = mounted_hits[0]
        self.query_one(TabbedContent).active = f"tab-{first.tab_id}"
        field_count = sum(len(hit.field_names) for hit in mounted_hits)
        status.update(
            f"{len(mounted_hits)} section{'s' if len(mounted_hits) != 1 else ''} · "
            f"{field_count} direct field match{'es' if field_count != 1 else ''}"
        )

        def show_hit() -> None:
            # Scroll only: taking the focus here ate every letter after the first. Enter goes there.
            self.query_one(f"#set-section-{first.section_id}", SettingsSectionHeader).scroll_visible()

        self.call_after_refresh(show_hit)
        return hits

    @on(Input.Changed, "#set-search")
    def _search_changed(self, event: Input.Changed) -> None:
        self._apply_search(event.value)

    @on(Input.Submitted, "#set-search")
    def _search_enter(self, event: Input.Submitted) -> None:
        event.stop()
        for hit in search_settings(event.value):
            found = self.query(f"#set-section-{hit.section_id}")
            if found and hit.field_names:
                widget = found.first().first_matching_widget(hit.field_names)
                if widget is not None:
                    widget.focus()
                    widget.scroll_visible()
                    return

    @on(Button.Pressed, "#set-search-clear")
    def _search_clear(self) -> None:
        field = self.query_one("#set-search", Input)
        field.value = ""
        field.focus()

    @on(Button.Pressed, ".settings-section-toggle")
    def _section_toggle(self, event: Button.Pressed) -> None:
        if isinstance(event.button, SettingsSectionHeader):
            event.button.toggle()
            event.stop()

    # ── Builders ─────────────────────────────────────────────────────────────

    def _backend_control(self, name):
        from litetui.codex_settings import control

        return control(getattr(self.app, "backend", None), name)

    def _text_row(self, name: str, label: str, help_text: str, placeholder: str = "",
                  password: bool = False):
        locked = settings_mod.source_of(name)
        capability = self._backend_control(name)
        if capability:
            help_text = capability.help
        value = getattr(self._start, name)
        shown = "" if value is None else (
            json.dumps(value) if isinstance(value, dict) else
            ",".join(value) if isinstance(value, list) else str(value)
        )
        kind = PATH_FIELDS.get(name)
        off = locked is not None or bool(capability and not capability.editable)
        if kind and not shown and (here := path_field.found(name)):
            placeholder = f"found: {here}"
        with Vertical(classes="set-row"):
            yield Label(label, classes="set-label")
            box = HostedInput(
                value=shown,
                placeholder=placeholder or "unset — server default",
                id=f"f-{name}",
                disabled=off,
                classes="set-input",
                password=password,
            )
            if kind:
                with Horizontal(classes="set-path"):
                    yield box
                    yield Button(f"Choose {kind}", id=f"choose-{name}", classes="path-choose", disabled=off)
                    yield Button("Open folder", id=f"open-{name}", classes="path-open")
                yield Static(path_field.problem(name, shown), id=f"wrong-{name}", classes="set-help set-wrong",
                             markup=False)
            else:
                yield box
            note = help_text
            if locked:
                note = f"LOCKED by ${locked} — unset it to edit here.  {help_text}"
            yield Static(note, classes="set-help")

    @on(Button.Pressed, ".path-choose")
    def _choose_path(self, event) -> None:
        event.stop()
        name = event.button.id.removeprefix("choose-")
        box = self.query_one(f"#f-{name}", Input)

        async def _go() -> None:
            try:
                chosen = await asyncio.to_thread(path_field.choose, name, box.value, f"Choose {PATH_FIELDS[name]}")
            except (path_field.NoDialog, OSError):
                self.query_one(f"#wrong-{name}", Static).update(path_field.NO_DIALOG)
                return
            if chosen:
                box.value = chosen

        self.run_worker(_go(), exclusive=True, group="choose-path")

    @on(Button.Pressed, ".path-open")
    def _open_path(self, event) -> None:
        event.stop()
        name = event.button.id.removeprefix("open-")
        path_field.open_folder(name, self.query_one(f"#f-{name}", Input).value)

    @on(Input.Changed)
    def _check_path(self, event) -> None:
        name = (event.input.id or "").removeprefix("f-")
        if name in PATH_FIELDS:
            if path_field.clean(event.value) != event.value.strip():
                event.input.value = path_field.clean(event.value)
                return
            self.query_one(f"#wrong-{name}", Static).update(path_field.problem(name, event.value))

    def _key_row(self, name: str):
        """A free-tier source key: masked, and blank falls back to its env var."""
        source = next(s for s in free_tier.SOURCES if s.key_env and s.key_env.lower() == name)
        yield from self._text_row(
            name, f"{source.label} key",
            f"Free tier ({source.limits}). Masked; blank falls back to ${source.key_env}. "
            "Saved to this machine's settings.json, encrypted (AES-256) to your Windows "
            "account via DPAPI. Use a free-tier account: one with "
            "billing on can be charged.",
            placeholder=f"unset — uses ${source.key_env} if set", password=True,
        )

    def _switch_row(self, name: str, label: str, help_text: str):
        capability = self._backend_control(name)
        if capability:
            help_text = capability.help
        with Vertical(classes="set-row"):
            with Horizontal(classes="set-switchline"):
                yield Switch(value=bool(getattr(self._start, name)), id=f"f-{name}",
                             disabled=bool(capability and not capability.editable))
                yield Label(label, classes="set-label-inline")
            yield Static(help_text, classes="set-help")

    def _thinking_choices(self, name="thinking_level"):
        # getattr: the method used to read model_id only on codex/claude, and
        # test hosts (and any plugin App) without one must still compose.
        from litetui.effort_scale import app_scale

        return thinking_choices(getattr(self.app, "backend", None), getattr(self.app, "model_id", None),
                                getattr(self._start, name), app_scale(self.app))

    def _select_row(self, name: str, label: str, choices, help_text: str, extra=None):
        """`extra(disabled)` (optional) yields more controls inside the same row, under the Select."""
        locked = settings_mod.source_of(name)
        capability = self._backend_control(name)
        if capability:
            help_text = capability.help
        disabled = locked is not None or bool(capability and not capability.editable)
        with Vertical(classes="set-row"):
            yield Label(label, classes="set-label")
            yield Select(
                literal_options(choices),
                value=getattr(self._start, name),
                id=f"f-{name}",
                allow_blank=False,
                disabled=disabled,
            )
            if extra is not None:
                yield from extra(disabled)
            note = f"LOCKED by ${locked}.  {help_text}" if locked else help_text
            yield Static(note, classes="set-help")

    # ── T1398: the manual reasoning number (Prefix 5c1db80f 1b) ─────────────────────────────────
    # The module-level helpers above (with_manual_row, thinking_number_box, wants_number_box,
    # manual_number) are shared with /modelcfg's per-model override (plugins/model_switch.py).

    def _thinking_choices_with_manual(self, name: str):
        from litetui.effort_scale import app_scale

        return with_manual_row(self._thinking_choices(name), getattr(self._start, name), app_scale(self.app))

    def _thinking_number_box(self, name: str):
        from litetui.effort_scale import app_scale

        def build(disabled: bool):
            yield thinking_number_box(f"f-{name}-number", getattr(self._start, name), app_scale(self.app),
                                      disabled)
        return build

    @on(Select.Changed)
    def _thinking_select_changed(self, event: Select.Changed) -> None:
        name = (event.select.id or "").removeprefix("f-")
        if name not in settings_mod.THINKING_FIELDS:
            return
        found = self.query(f"#f-{name}-number")
        if found:
            from litetui.effort_scale import app_scale

            found.first().display = wants_number_box(event.value, app_scale(self.app))

    def _thinking_value(self, name: str, chosen):
        """The value a Thinking level Select saves: a preset (or grid number) as chosen, or the number in its box."""
        from litetui.effort_scale import app_scale, backend_label

        if not wants_number_box(chosen, app_scale(self.app)):
            return chosen
        return manual_number(name, self.query_one(f"#f-{name}-number", Input).value,
                             getattr(self._start, name), app_scale(self.app), backend_label(self.app))

    def _optional_choice_row(self, name: str, label: str, values, blank_label: str, help_text: str):
        """A Select for an optional string: its first row is "" and means UNSET (`_collect` saves None)."""
        locked = settings_mod.source_of(name)
        with Vertical(classes="set-row"):
            yield Label(label, classes="set-label")
            yield Select(
                literal_options([(blank_label, ""), *[(v, v) for v in values]]),
                value=getattr(self._start, name) or "",
                id=f"f-{name}",
                allow_blank=False,
                disabled=locked is not None,
            )
            yield Static(f"LOCKED by ${locked}.  {help_text}" if locked else help_text, classes="set-help")

    def _strata_option_rows(self):
        """Strata's run options (strata_options.py), one collapsible section each."""
        for section in strata_options.SECTIONS:
            yield self._section_header(section.section_id)
            for opt in strata_options.options_for(section.section_id):
                yield from self._strata_option_row(opt)
            if section.section_id == "strata-extra":
                yield from self._text_row(
                    strata_options.EXTRA_FIELD, strata_options.EXTRA_LABEL, strata_options.EXTRA_HELP,
                    placeholder="--flag value --other-flag",
                )

    def _strata_option_row(self, opt):
        label = f"{opt.label} ({opt.target[1]})"
        if opt.kind in ("choice", "switch"):
            locked = settings_mod.source_of(opt.field)
            with Vertical(classes="set-row"):
                yield Label(label, classes="set-label")
                yield Select(
                    literal_options(strata_options.choice_labels(opt)),
                    value=getattr(self._start, opt.field) or "",
                    id=f"f-{opt.field}",
                    allow_blank=False,
                    disabled=locked is not None,
                )
                yield Static(opt.full_help(), classes="set-help")
        else:
            yield from self._text_row(
                opt.field, label, opt.full_help(),
                placeholder=opt.placeholder or "blank: as the model's config",
            )

    def _model_pick_row(self, name: str, label: str, sentinel: str, help_text: str):
        """One picker, two fields (T640) — the subagent's and the fold's."""
        locked = settings_mod.source_of(name)
        capability = self._backend_control(name)
        if capability:
            help_text = capability.help
        current = getattr(self._start, name)
        choices = loop_model_choices(
            self._models, self._loaded, self._remote, sentinel, current
        )
        with Vertical(classes="set-row"):
            yield Label(label, classes="set-label")
            yield Select(
                literal_options(choices),
                value=current or "",
                id=f"f-{name}",
                allow_blank=False,
                disabled=locked is not None or bool(capability and not capability.editable),
            )
            note = f"LOCKED by ${locked}.  {help_text}" if locked else help_text
            yield Static(note, classes="set-help")

    def compose(self) -> ComposeResult:
        with Vertical(id="set-box"):
            yield Static("Settings", id="set-title")
            yield Static(
                "Esc cancels · Ctrl+S saves · ←/→ or click to change tab",
                id="set-sub",
            )
            with Horizontal(id="set-search-row"):
                yield HostedInput(
                    placeholder="Find a setting, help text, or section…",
                    id="set-search",
                )
                yield Static("", id="set-search-status")
                yield Button("Clear", id="set-search-clear")
            # One tab per section. Each pane scrolls on its own, so no section
            # can push another off the bottom.
            with TabbedContent(id="set-tabs"):
                with TabPane("Model", id="tab-model"):
                    with VerticalScroll(classes="set-scroll"):

                        yield self._section_header("model-connection")
                        # The configured default MUST appear as an option even
                        # when the server is not serving it, or Textual refuses
                        # the value and the WHOLE PANEL fails to open. Models are
                        # discovered asynchronously, so "not in the list" is the
                        # normal state for the first moment of every launch —
                        # this crashed intermittently and read as haunted.
                        model_choices = [("(none chosen)", "")] + [
                            (m, m) for m in self._models
                        ]
                        _cur = self._start.default_model
                        if _cur and _cur not in self._models:
                            model_choices.append((f"{_cur}  (not currently served)", _cur))
                        locked = settings_mod.source_of("default_model")
                        pin = self._backend_control("pin_default_model")
                        # One setting, one line: the switch and the model it pins.
                        with Vertical(classes="set-row"):
                            yield Label("New windows always start with this model", classes="set-label")
                            with Horizontal(classes="set-switchline"):
                                yield Switch(value=bool(self._start.pin_default_model), id="f-pin_default_model",
                                             disabled=bool(pin and not pin.editable))
                                yield Select(
                                    literal_options(model_choices),
                                    value=self._start.default_model or "",
                                    id="f-default_model",
                                    allow_blank=False,
                                    disabled=locked is not None,
                                )
                            yield Static(
                                (f"LOCKED by ${locked}.  " if locked else "")
                                + (pin.help if pin else "Off: a new window starts with what was used last."),
                                classes="set-help",
                            )
                        yield from self._text_row(
                            "default_context_length",
                            "Load with context length",
                            "Tokens. Blank leaves the server's own configured length alone. "
                            "A larger window costs VRAM and can drop tok/s sharply.",
                            placeholder="e.g. 131072",
                        )
                        yield from self._text_row(
                            "lm_host", "LM Studio host",
                            "Scheme + host + port, no trailing path.",
                            placeholder="http://localhost:1234",
                        )
                        yield from self._text_row(
                            "lmstudio_graded_thinking_models",
                            "Graded thinking works on (LM Studio)",
                            "Comma-separated model ids. On LM Studio a graded level is "
                            "silently DROPPED by a model with no reasoning-level mapping, "
                            "so levels collapse to on/off except for the ids listed here. "
                            "Matched exactly — use the id LM Studio serves the model under.",
                            placeholder="qwen/qwen3.8-27b",
                        )

                        # ── Backend (engine selection) ───────────────────────
                        yield self._section_header("model-engine")
                        yield from self._select_row(
                            "backend", "Engine",
                            [(label, name) for name, label in llm_backend.visible_backends()],
                            "Which engine serves the chat. /backend switches "
                            "live; this is the boot default.",
                        )
                        yield from self._switch_row(
                            "codex_native_engine", "Codex: official app-server owns the loop",
                            "Off (default): LiteTUI's own tools, compaction and conversations "
                            "drive Codex over the Responses API with prompt caching. On: the "
                            "official Codex engine owns tools, history and compaction. "
                            "Applies on /reconnect.",
                        )
                        yield from self._text_row(
                            "claude_executable", "Claude executable override",
                            "Blank uses the pinned SDK's bundled CLI. An override must match "
                            "the tested CLI version; applies on /reconnect. Authentication "
                            "remains with the official Claude CLI.",
                            placeholder="unset — bundled Claude CLI",
                        )
                        yield self._section_header("model-anthropic")
                        yield from self._text_row(
                            "anthropic_api_key", "Anthropic API key (paid)",
                            "Native Messages API; separate from Claude OAuth. Saved in this machine's "
                            "settings.json, encrypted (AES-256) to your Windows account via DPAPI. "
                            "Blank uses $ANTHROPIC_API_KEY. "
                            "API usage is billed to your Anthropic account.",
                            placeholder="unset — uses $ANTHROPIC_API_KEY", password=True,
                        )
                        yield from self._text_row(
                            "anthropic_workspace_id", "Anthropic workspace ID",
                            "Required for keys not scoped to one workspace; otherwise optional. "
                            "Blank uses $ANTHROPIC_WORKSPACE_ID. /reconnect refreshes the model list.",
                            placeholder="wrkspc_… (optional)",
                        )
                        yield self._section_header("model-router")
                        yield from self._text_row(
                            "custom_base_url", "Custom server URL",
                            "OpenAI-compatible endpoint. No fallback or automatic model loading.",
                            placeholder="http://127.0.0.1:1235/v1",
                        )
                        yield from self._text_row(
                            "custom_api_key_env", "Custom API key environment variable",
                            "Optional environment variable NAME containing the credential; never paste a key here.",
                        )
                        yield from self._text_row(
                            "custom_context_length", "Custom context budget",
                            "Declared client budget in tokens; 0 means unknown. Does not resize the server's context.",
                        )
                        yield from self._text_row(
                            "llama_executable", "llama-server executable",
                            "Blank uses the existing LiteSuite-managed installation; choose another installed executable to override.",
                            placeholder="C:/llama.cpp/llama-server.exe",
                        )
                        yield from self._text_row(
                            "llama_host", "llama.cpp host (ours)",
                            "Where LiteTUI's own router llama-server listens.",
                            placeholder="http://localhost:7470",
                        )
                        yield from self._text_row(
                            "llama_attach_hosts", "Attach to (before spawning)",
                            "Comma-separated. A healthy server here is USED, "
                            "never spawned over — LiteSuite's is :8088.",
                            placeholder="http://localhost:8088",
                        )
                        yield self._section_header("model-free-keys")
                        yield from self._key_row("groq_api_key")
                        yield from self._key_row("cerebras_api_key")
                        yield from self._key_row("nvidia_api_key")
                        yield from self._key_row("mistral_api_key")
                        yield from self._key_row("github_models_token")
                        yield from self._key_row("openrouter_api_key")
                        yield from self._key_row("gemini_api_key")
                        yield from self._key_row("ollama_api_key")
                        yield from self._key_row("zai_api_key")
                        yield from self._key_row("cloudflare_api_key")
                        yield from self._key_row("longcat_api_key")
                        yield from self._key_row("sealion_api_key")
                        yield self._section_header("model-discovery")
                        yield from self._switch_row(
                            "llama_scan_litesuite", "Scan LiteSuite models",
                            "~/.litesuite/llm/models — the Model Hub's downloads.",
                        )
                        yield from self._switch_row(
                            "llama_scan_lmstudio", "Scan LM Studio models",
                            "~/.lmstudio/models — served by OUR engine too.",
                        )
                        yield from self._switch_row(
                            "llama_scan_hf_cache", "Scan HuggingFace cache",
                            "$HF_HOME/hub — GGUFs pulled by other tools.",
                        )
                        yield from self._text_row(
                            "llama_models_dirs", "Extra model folders",
                            "Comma-separated absolute paths, scanned recursively.",
                            placeholder="D:/models, E:/gguf",
                        )
                        yield self._section_header("model-loading")
                        yield from self._text_row(
                            "llama_models_max", "Max resident models",
                            "Models loaded at once on our router. Two large "
                            "models already fill a big GPU — raise deliberately.",
                            placeholder="2",
                        )
                        yield from self._text_row(
                            "lms_load_timeout_s", "LM Studio load timeout (s)",
                            "SDK control-plane ceiling; a 20 GB load outlives "
                            "the SDK's 60s default.",
                            placeholder="600",
                        )
                        yield self._section_header("model-prompt-cache")
                        yield from self._text_row(
                            "llama_cache_ram_mib", "Prompt cache RAM, MiB (--cache-ram)",
                            "System RAM our router keeps for saved conversations. A 127k "
                            "conversation is about 12.7 GiB, more than upstream's 8192. "
                            "Applies on the router's next start.",
                            placeholder="32768",
                        )
                        yield from self._text_row(
                            "llama_slot_prompt_similarity", "Slot similarity (--slot-prompt-similarity)",
                            "Share of a request that must match a slot to reuse it. A short side "
                            "call scores about 0.2 against the conversation, so 0.5 keeps it out of "
                            "the conversation's slot. Applies on the router's next start.",
                            placeholder="0.5",
                        )
                        yield from self._switch_row(
                            "llama_cache_idle_slots", "Move idle slots to RAM (--cache-idle-slots)",
                            "Off keeps an idle conversation in GPU memory while another request runs. "
                            "On moves it to the RAM cache on every new request and copies it back. "
                            "Applies on the router's next start.",
                        )
                        yield from self._switch_row(
                            "llama_default_kv_quant", "Default KV cache: q8_0 with flash attention",
                            "NInfer stores its KV cache as fp8 and Strata as int8; llama.cpp defaults to f16. "
                            "On gives every model that has no K cache, V cache or Flash Attention setting of its "
                            "own q8_0 K and V with flash attention on, about half the KV memory for a small "
                            "quality cost. A model with any of those set keeps its own. "
                            "Applies on the router's next start.",
                        )
                        yield self._section_header("model-slot-persist")
                        yield from self._switch_row(
                            "slot_persist_strata", "Strata: keep the prompt cache across restarts",
                            "On by default. When LiteTUI stops the Strata engine it started (quit or /engine stop), the "
                            "conversation's cache is saved to disk and put back before that conversation's next request "
                            "after the next start. The engine refuses a save from another model or configuration. "
                            "Applies on the next /engine start.",
                        )
                        yield from self._switch_row(
                            "slot_persist_llama", "llama.cpp: keep the prompt cache across restarts",
                            "Off by default. llama.cpp b9360 refuses slot saves when a vision projector is loaded, and on "
                            "Qwen3.5/3.8 a restored slot has no checkpoints, so the next turn re-reads anyway. Useful only for "
                            "plain text models. Applies when LiteTUI next starts its router.",
                        )
                        yield from self._text_row(
                            "slot_persist_dir", "Save folder",
                            "Blank uses .slot-saves in LiteTUI's data folder. Only LiteTUI's own save files (lt-*) are ever "
                            "deleted, and partial ones only in a folder LiteTUI created. A save is GBs (a 74k-token conversation is about 9.5 GiB).",
                            placeholder="blank, or D:/litetui-cache",
                        )
                        yield from self._text_row(
                            "slot_persist_cap_gib", "Size cap per engine (GiB)",
                            "The oldest saves are deleted first once this is reached.",
                            placeholder="32",
                        )
                        yield from self._text_row(
                            "slot_persist_replay_s", "Re-read limit at a stop (s)",
                            "At a stop the engine usually holds the last card summary, so the conversation is re-sent once "
                            "to save it. Past this many seconds nothing is saved. Quit again or Ctrl+C to skip the save.",
                            placeholder="10",
                        )

                        # ── Generation ───────────────────────────────────────────────
                # T893 — THE USER: "ninfer settings should have their own new tab ... next to
                # [the model tab]", and NOTHING NInfer on a box that is not an RTX 5090.
                # `_collect` skips the ninfer_* fields when the tab is absent.
                if gpu_gate.is_rtx_5090():
                    with TabPane("NInfer", id="tab-ninfer"):
                        with VerticalScroll(classes="set-scroll"):
                            yield self._section_header("ninfer-attach")
                            yield from self._text_row(
                                "ninfer_host", "NInfer host",
                                "Blank discovers the engine LiteSuite started (its config "
                                "registers the port). Set it only for a ninfer-serve you "
                                "started by hand. LiteTUI attaches; it never starts one.",
                                placeholder="http://127.0.0.1:49260",
                            )
                            yield from self._text_row(
                                "ninfer_executable", "NInfer: ninfer-serve executable",
                                "Blank uses LiteSuite's install. /engine start runs this.",
                                placeholder="C:/Users/you/.litesuite/llm/ninfer/ninfer-serve.exe",
                            )
                            yield from self._text_row(
                                "ninfer_artifact", "NInfer: model artifact (.ninfer)",
                                "Blank uses the one file LiteSuite pulled. /engine start serves this.",
                                placeholder="C:/Users/you/.litesuite/llm/ninfer-models/qwen3_8_27b_nvfp4.ninfer",
                            )
                            yield self._section_header("ninfer-envelope")
                            yield from self._select_row(
                                "ninfer_speed_preset", "NInfer: speed preset (DeepSeek model defaults)",
                                [(p.label, p.key) for p in ninfer_engine.SPEED_PRESETS.values()],
                                "Sets the expert tier (--expert-host-mib) and --prefill-chunk in the model's default settings. Measured on an RTX 5090, "
                                "first token on a cold prompt. Fastest: 32K = 17-21 s, 83K = 60-71 s, RAM ~80%, decode 45-49 tok/s. "
                                "Fast: 32K = 20-21 s, 83K = 51 s, RAM ~63%. Standard: 32K = 24 s, 83K = 54 s, RAM ~63%. Runs vary by about 25%. "
                                "Fastest needs 70 GiB of free RAM at launch and drops to Fast when it is not free. Applies on the next /engine start.",
                            )
                            yield from self._switch_row(
                                "ninfer_auto_long_anchors", "NInfer: anchor message boundaries (--auto-long-anchors), experimental",
                                "Off by default. The engine keeps checkpoints at message boundaries of every request, so a compacted or edited "
                                "conversation resumes from the nearest one instead of re-reading from the start. Each anchor costs one saved model state "
                                "(VRAM or RAM). Measured first turn after a compaction without it: 20K tokens, 0% cache, 14 s. Applies on the next /engine start.",
                            )
                            yield from self._switch_row(
                                "ninfer_derive_session_keys", "NInfer: derive session keys (--derive-session-keys), experimental",
                                "Off by default. Gives each conversation a session key (Chat Completions carries none) so the engine keeps its "
                                "checkpoints as a live session. A compaction rewrites the first message and starts a new key. Applies on the next /engine start.",
                            )
                            yield from self._switch_row(
                                "ninfer_fast_prefill_kernel", "NInfer: fast prefill kernel (--fast-prefill-kernel)",
                                "On by default. On an engine build from 2026-11-21 or newer, a 27B with the default fp8 cache reads long prompts "
                                "about 7% faster (measured: a cold 32,623-token prompt averaged 9.2 s without it and 8.5 s with it; perplexity "
                                "5.8330 -> 5.8338). An older engine accepts the switch and behaves as before. Decode speed is not improved, and where "
                                "it takes effect the wording of answers can change. Turn it off for the engine's standard kernel. Used only when the "
                                "engine supports it, and not for a model with its own defaults file. "
                                "Applies on the next /engine start.",
                            )
                            yield from self._text_row(
                                "ninfer_max_context", "NInfer: context length (--max-context)",
                                "Tokens the engine is started with. 32768 is the ruling; larger costs VRAM (fp8 KV).",
                                placeholder="32768",
                            )
                            yield from self._text_row(
                                "ninfer_max_concurrency", "NInfer: concurrent requests (--max-concurrency)",
                                "1..8 requests decoded in one batch — LM Studio's 'Parallel'. They share "
                                "the context-length KV pool: no extra VRAM, less context each under load. "
                                "Applies on the next /engine start; /engine status shows the running value.",
                                placeholder="1",
                            )
                            yield from self._select_row(
                                "ninfer_kv_dtype", "NInfer: KV cache type (--kv-dtype)",
                                [(v, v) for v in ("fp8", "bf16", "int8", "nvfp4", "k8v4")],
                                "fp8 is the default the memory check was measured at. bf16 roughly doubles "
                                "KV memory; nvfp4/k8v4 shrink it. Applies on the next /engine start.",
                            )
                            yield from self._text_row(
                                "ninfer_kv_capacity", "NInfer: shared KV capacity (--kv-capacity)",
                                "Blank follows the context length. 'auto' fills the remaining GPU memory; "
                                "or a token count. Applies on the next /engine start.",
                                placeholder="blank, auto, or tokens",
                            )
                            yield from self._text_row(
                                "ninfer_host_kv_mib", "NInfer: host KV memory, MiB (--host-kv-mib)",
                                "Pinned system RAM for KV moved off the GPU. Blank uses the engine's 8192.",
                                placeholder="8192",
                            )
                            yield self._section_header("ninfer-thinking")
                            yield from self._text_row(
                                "ninfer_thinking_budget", "NInfer: thinking budget (tokens)",
                                "Close the model's thinking at this many tokens and let it answer (0 or blank: off). "
                                "Sent with each request, so it applies at once; no engine restart.",
                                placeholder="blank = off",
                            )
                with TabPane("Strata", id="tab-strata"):
                    with VerticalScroll(classes="set-scroll"):
                        yield self._section_header("strata-engine")
                        yield from self._text_row(
                            "strata_host", "Strata host",
                            "Blank uses the chosen model's own port on this PC (8080). Set it "
                            "only for a Strata server you started yourself somewhere else.",
                            placeholder="http://127.0.0.1:8080",
                        )
                        yield from self._text_row(
                            "strata_root", "Strata: install folder",
                            "Blank uses LiteSuite's install. The folder Strata's setup prepared "
                            "(it holds .venv, serve/ and one strata-<model>.json per model). "
                            "Engine and docs: https://github.com/Niko1221/Strata",
                            placeholder="C:/Users/you/.litesuite/llm/strata",
                        )
                        yield from self._text_row(
                            "strata_config", "Strata: model (strata-<model>.json)",
                            "Blank uses the one model the install holds; /model picks between "
                            "several. /engine start serves this.",
                            placeholder="C:/Users/you/.litesuite/llm/strata/strata-iq3_xxs.json",
                        )
                        yield from self._text_row(
                            "strata_max_context", "Strata: context length (--max-context)",
                            "Blank keeps what the model was set up with. Up to 262144. A longer "
                            "context takes VRAM from the expert cache, not system RAM. Applies on "
                            "the next /engine start.",
                            placeholder="blank, or tokens such as 131072",
                        )
                        yield from self._strata_option_rows()
                with TabPane("Xolotl", id="tab-xolotl"):
                    with VerticalScroll(classes="set-scroll"):
                        yield self._section_header("xolotl-engine")
                        yield from self._text_row(
                            "xolotl_host", "Xolotl host",
                            "Blank uses the chosen model's own port on this PC (8150). Set it "
                            "only for a Xolotl server you started yourself somewhere else.",
                            placeholder="http://127.0.0.1:8150",
                        )
                        yield from self._text_row(
                            "xolotl_root", "Xolotl: checkout folder",
                            "Blank uses the one LiteSuite's Model Hub names. The Xolotl checkout "
                            "with the built engine, its serve venv (.venv-serve) and one "
                            "strata-<model>.json per model. Engine and docs: "
                            "https://github.com/Indras-Mirror/Xolotl",
                            placeholder="C:/Users/you/.litesuite/llm/xolotl",
                        )
                        yield from self._text_row(
                            "xolotl_config", "Xolotl: model (strata-<model>.json)",
                            "Blank uses the one model the checkout holds; /model picks between "
                            "several. /engine start serves this.",
                            placeholder="C:/Users/you/.litesuite/llm/xolotl/strata-ds41-1017-v3.json",
                        )
                        yield from self._text_row(
                            "xolotl_max_context", "Xolotl: context length (--ctx)",
                            "Blank keeps the config's --ctx. A longer context takes VRAM from the "
                            "expert cache; the RAM it pins is the config's --arena-gib. Applies on "
                            "the next /engine start.",
                            placeholder="blank, or tokens such as 262144",
                        )
                with TabPane("Basalt", id="tab-basalt"):
                    with VerticalScroll(classes="set-scroll"):
                        yield self._section_header("basalt-engine")
                        yield from self._text_row(
                            "basalt_host", "Basalt host",
                            "Blank uses port 8091 on this PC. Set it only for a Basalt server "
                            "you started yourself somewhere else.",
                            placeholder="http://127.0.0.1:8091",
                        )
                        yield from self._text_row(
                            "basalt_config", "Basalt: model (a .basalt pack)",
                            "/model picks it; blank uses the one model there is. /engine start "
                            "serves this.",
                            placeholder="blank, or /model",
                        )
                        yield from self._text_row(
                            "basalt_packs_dir", "Basalt: another models folder",
                            "Blank is none. A folder of .basalt models kept elsewhere, such as on "
                            "another drive; /model lists them with the others.",
                            placeholder="G:/Models/litesuite/basalt",
                        )
                        yield from self._text_row(
                            "basalt_max_context", "Basalt: context length (max-context)",
                            "Blank is 131,072. A model with a smaller limit uses its own limit. A longer context takes VRAM from "
                            "the expert cache, not system RAM. Applies on the next /engine start.",
                            placeholder="blank, or tokens such as 150000",
                        )
                        yield self._section_header("basalt-load")
                        yield from self._optional_choice_row(
                            "basalt_speed", "Basalt: speed (normal, mild, turbo)",
                            basalt_engine.SPEED_CHOICES, basalt_engine.speed_blank_label(self._start),
                            "For a model that offers speeds in its .launch.json, such as Hy4.1-flash; "
                            "others ignore it. Normal is the most exact. Mild and turbo are faster and "
                            "change a little of what the model writes. /engine restart applies it to a "
                            "running engine.",
                        )
                        yield from self._optional_choice_row(
                            "basalt_kv", "Basalt: KV cache format (kv)",
                            basalt_engine.KV_CHOICES, "As LiteTUI decides",
                            "How the context is stored on the card. Blank is int8 above 8,192 tokens "
                            "of context (fp16 takes twice the VRAM); q4_0 and k8v4 are smaller still.",
                        )
                        yield from self._text_row(
                            "basalt_vram_reserve_mib", "Basalt: VRAM kept free, MiB (vram-reserve-mib)",
                            "VRAM left for other programs; the expert cache gets the rest. Blank is "
                            "Basalt's 700; it refuses less than 256. Measured here at 2,000: 26.4 GiB "
                            "of weights on the card.",
                            placeholder="blank = 700",
                        )
                        yield from self._switch_row(
                            "basalt_vram_elastic", "Basalt: lend VRAM without a restart (vram-elastic)",
                            "On: /engine vram N keeps N MiB free for the UE editor or an agent while "
                            "Basalt runs (slower replies), /engine vram full takes the card back. It "
                            "turns the shared KV pool off, so one conversation at a time unless "
                            "'conversations at once' says more. Applies on the next /engine start.",
                        )
                        yield from self._text_row(
                            "basalt_expert_cache", "Basalt: expert cache size (expert-cache)",
                            "Experts kept in VRAM: auto fills the card down to the VRAM reserve, a "
                            "number fixes the count. Smaller cache = less VRAM, slower replies (the "
                            "rest are read from RAM). Leave auto unless you have measured.",
                            placeholder="auto, or a slot count",
                        )
                        yield from self._text_row(
                            "basalt_max_running", "Basalt: conversations at once (max-running)",
                            "How many requests Basalt runs and keeps on the card at once, 1 to 64. "
                            "Blank is the model's most (64 for Qwen4 and Ektome). Fewer = less VRAM "
                            "(each kept conversation holds its own cache on the card), no parallel "
                            "requests past the number. Applies on the next /engine start.",
                            placeholder="blank = the model's most",
                        )
                        yield from self._text_row(
                            "basalt_conversation_cache_mib", "Basalt: parked conversations, MiB (conversation-cache-mib)",
                            "RAM for conversations set aside while another request runs, so a side "
                            "request does not cost the main one its cache. Blank is 8,192; 0 turns it off.",
                            placeholder="blank = 8192",
                        )
                        yield from self._text_row(
                            "basalt_spec", "Basalt: draft window, tokens (spec)",
                            "The most tokens drafted and checked together. Blank is Basalt's 8; "
                            "0 or 1 turns drafting off (slower replies). Output is the same either way.",
                            placeholder="blank = 8",
                        )
                        yield from self._optional_choice_row(
                            "basalt_vision", "Basalt: image input (vision)",
                            basalt_engine.VISION_CHOICES, basalt_engine.vision_blank_label(self._start),
                            "Automatic turns image input on (dynamic) when the chosen pack carries "
                            "its image projector; off always wins. dynamic runs the image encoder "
                            "inside the engine and costs no VRAM at rest; cpu is slow (about a "
                            "minute an image). Applies on the next /engine start.",
                        )
                        yield from self._text_row(
                            "basalt_extra_settings", "Basalt: extra settings (JSON)",
                            "Any other Basalt setting, as a JSON object added to the model's entry "
                            "of its config. WARNING: route-tail-skip, route-prior and relaxed-drafting "
                            "are faster and change what the model writes; a start with one on says so.",
                            placeholder='{"prefill": "auto:16384"}',
                        )
                        yield self._section_header("basalt-advanced")
                        yield from self._text_row(
                            "basalt_root", "Basalt: your own build (folder)",
                            "Leave empty: LiteTUI finds it, and /engine install gets or updates it. "
                            "Only for a Basalt you built yourself and keep somewhere else.",
                            placeholder="empty = automatic",
                        )
                with TabPane("Voice", id="tab-voice"):
                    with VerticalScroll(classes="set-scroll"):
                        yield self._section_header("voice-speak")
                        yield Label("Speak — replies read aloud (TTS out)",
                                    classes="set-label")
                        yield Static("Replies are never spoken automatically. Stop controls LiteTUI playback only; stop queued LiteSuite speech in LiteSuite.")
                        yield from self._switch_row(
                            "tts_enabled", "Show the Speak button on responses",
                            "Off hides the ♫ Speak button and stops LiteTUI-owned playback, not LiteSuite's queue.",
                        )
                        yield from self._switch_row(
                            "tts_litesuite_first", "Prefer LiteSuite speech",
                            "Use LiteSuite's selected voice when reachable; otherwise use the fallback below. "
                            "Off uses only the fallback. Health/dispatch socket timeouts are 0.25s/0.75s, "
                            "not a total deadline; the synchronous check can pause the interface.",
                        )
                        yield from self._select_row(
                            "tts_engine", "Fallback TTS engine",
                            [("pyttsx3 — Windows voices, offline, no download", "pyttsx3"),
                             ("edge — Microsoft cloud neural voices (needs install)", "edge")],
                            "pyttsx3 speaks through the built-in Windows voices with "
                            "no download and no network. edge sounds better but calls "
                            "Microsoft and needs the Install button below.")
                        yield from self._select_row(
                            "tts_voice", "pyttsx3 voice",
                            [("System default", "")]
                            + [(v, v) for v in voice_backend.list_sapi_voices()],
                            "The Windows voice pyttsx3 speaks with. Add more in "
                            "Windows Settings > Time & language > Speech.")
                        # OpenBolt owns the Settings field; keep this UI
                        # checkpoint importable before that field lands.
                        if hasattr(self._start, "tts_timeout"):
                            yield from self._text_row(
                                "tts_timeout", "TTS timeout (seconds)",
                                "Maximum lifetime of a local speech child; does not control LiteSuite's queue.",
                                placeholder="300")
                        yield from self._text_row(
                            "tts_edge_voice", "edge voice",
                            "The edge-tts voice id used when the engine is 'edge'.",
                            placeholder="en-GB-SoniaNeural")
                        with Vertical(classes="set-row"):
                            with Horizontal(classes="set-switchline"):
                                yield Button("Test fallback voice", id="voice-test")
                                yield Button(f"Install edge voice ({voice_install.SIZES_MB['voice-edge'][0]} MB)",
                                             id="voice-install-edge")
                                yield Button("Remove voice packages", id="voice-remove")
                        # ── Dictate (STT in) ──
                        yield Label("Dictate — voice to text (STT in)",
                                    classes="set-label")
                        yield self._section_header("voice-dictate")
                        yield from self._select_row(
                            "stt_model", "Voice-in model (faster-whisper)",
                            [("base.en — ~140 MB, good", "base.en"),
                             ("tiny.en — ~75 MB, snappy", "tiny.en"),
                             ("small.en — ~465 MB, best", "small.en")],
                            "Local speech-to-text for the mic button and the record "
                            "hotkey. Fetched only by the button below. Transcript appends to "
                            "the input box.")
                        yield from self._select_row(
                            "stt_mic", "Microphone",
                            [("First available", "")]
                            + [(m, m) for m in stt_backend.list_mics()],
                            "The Direct Show input the recorder captures from.")
                        with Vertical(classes="set-row"):
                            yield Label("Record hotkey", classes="set-label")
                            with Horizontal(classes="set-switchline"):
                                yield HostedInput(value=self._start.stt_hotkey,
                                            id="f-stt_hotkey", classes="set-input",
                                            placeholder="ctrl+space")
                                yield Button("Capture key", id="voice-capture")
                            yield Static(
                                "The key that starts/stops recording from anywhere. "
                                "Type it (e.g. ctrl+space) or click Capture and press "
                                "it. Applies on save.", classes="set-help")
                        with Vertical(classes="set-row"):
                            yield Button("Download voice-in model", id="voice-dl-stt")
                            yield Static("", id="voice-dl-what", classes="set-help", markup=False)
                            self.call_after_refresh(self._show_stt_download, self._start.stt_model)
                            yield Static("", id="voice-status", classes="set-help", markup=False)
                with TabPane("Generation", id="tab-generation"):
                    with VerticalScroll(classes="set-scroll"):

                        yield self._section_header("generation-reasoning")
                        yield from self._select_row(
                            "thinking_level", "Thinking level", self._thinking_choices_with_manual("thinking_level"),
                            "A level THIS SERVER accepts is not always one the LOADED model "
                            "accepts — a virtual model drops an unsupported value with a 200 "
                            "and reasons at its own default instead.",
                            extra=self._thinking_number_box("thinking_level"),
                        )
                        yield self._section_header("generation-budget")
                        yield from self._text_row(
                            "max_tokens_tools", "Max tokens (tools on)",
                            "Response budget for an agent turn. Reasoning is spent from this "
                            "budget, so a low value can consume the whole allowance thinking "
                            "and emit nothing.",
                        )
                        yield from self._text_row(
                            "max_tokens_chat", "Max tokens (tools off)",
                            "Response budget for a plain chat turn.",
                        )
                        yield self._section_header("generation-sampling")
                        yield from self._text_row(
                            "temperature", "Temperature", "Blank = server default.", "0.0 – 2.0"
                        )
                        yield from self._text_row("top_p", "Top-p", "Nucleus sampling. Blank = default.")
                        yield from self._text_row("top_k", "Top-k", "Blank = default.")
                        yield from self._text_row("min_p", "Min-p", "Blank = default.")
                        yield from self._text_row(
                            "repeat_penalty", "Repeat penalty", "Blank = default."
                        )
                        yield from self._text_row(
                            "presence_penalty", "Presence penalty", "Blank = default."
                        )
                        yield from self._text_row(
                            "frequency_penalty", "Frequency penalty", "Blank = default."
                        )
                        yield self._section_header("generation-repro")
                        yield from self._text_row(
                            "seed", "Seed",
                            "Fixed seed for reproducible output. Blank = random each turn.",
                        )
                        yield from self._text_row(
                            "stop", "Stop strings",
                            "Comma-separated. Blank = none.",
                        )

                        # ── Agent loop ───────────────────────────────────────────────
                with TabPane("Agent loop", id="tab-agent"):
                    with VerticalScroll(classes="set-scroll"):

                        # T640 — THE TWO SIDE CALLS THE LOOP MAKES, TOGETHER.
                        # Both send work to a model that is not the one you are
                        # talking to, and until now one was free text on another
                        # tab and the other did not exist. the user 2026-09-11 15:1x
                        # runs MiniCPM5-2B resident beside the big model; these
                        # are the two knobs that point work at it.
                        yield self._section_header("agent-subagent-routing")
                        from litetui.llm_backend import visible_backends
                        route = self._start.subagent_route or {}
                        with Vertical(classes="set-row"):
                            yield Label("Global subagent backend", classes="set-label")
                            yield Select(
                                [("Follow parent", "")] + [(label, key) for key, label in visible_backends()],
                                value=route.get("backend", ""), id="f-subagent_route", allow_blank=False,
                            )
                            yield Label("Global subagent model", classes="set-label")
                            yield HostedInput(value=route.get("model", ""), id="subagent-route-model",
                                        placeholder="Exact model id for the selected backend")
                            yield Static("Shared by all instances. Follow parent resets the global route; "
                                         "a conversation override still wins.", classes="set-help")
                        yield from self._text_row(
                            "small_task_route", "Small-task worker route (JSON)",
                            "Blank/null = off. Exact backend, model, cognitive and thinking_level required; "
                            "visible named workers only, no inheritance or fallback.",
                        )
                        yield from self._switch_row(
                            "allow_local_subagents", "Allow local subagents · expert only",
                            "Use only if you know what you're doing: local subagents can run you out of GPU memory. "
                            "Children never load models; the selected model must already be resident and nothing may be loading. "
                            "Local LM Studio remains unsupported until its usage/lease protocol lands.",
                        )
                        yield from self._text_row(
                            "subagent_route_override", "Conversation subagent override",
                            'Blank = no new route override; {} = follow parent; or {"backend":"codex","model":"model-id"}. '
                            "To inherit global, also clear the legacy subagent model below, or use /subagent-set inherit.",
                        )
                        yield self._section_header("agent-routing")
                        yield from self._model_pick_row(
                            "subagent_model", "Subagent model",
                            "auto — the model you are talking to",
                            "Where the subagent tool's children go. A small model "
                            "loaded beside the big one answers in its own slot, in "
                            "parallel. Only a LOADED local model can be used — nothing "
                            "is loaded to satisfy this.",
                        )
                        yield from self._model_pick_row(
                            "tool_summary_model", "Tool-summary model",
                            "main model — the one you are talking to",
                            "Where the llm-tool-summ fold sends its throwaway side "
                            "call. On Codex the main model means every fold is a Codex "
                            "call; point it at a small local model instead. A pick that "
                            "is not loaded falls back to the main model and says so.",
                        )
                        yield self._section_header("agent-execution")
                        yield from self._switch_row(
                            "tools_enabled", "Tools enabled",
                            "Off = plain chat, no bash/read/write/web_fetch.",
                        )
                        yield from self._text_row(
                            "tool_iterations", "Tool iterations per turn",
                            "The cap behind '[stopped — reached N tool iterations in one "
                            "turn]'. Raise it for long agent runs.",
                        )
                        yield from self._text_row(
                            "tool_auto_background_s", "Auto-background after (seconds)",
                            "A foreground bash/powershell call still running after this "
                            "moves to a background task and the turn carries on; its "
                            "result arrives later as an inbox message. 0 = never.",
                            placeholder="30",
                        )
                        yield from self._switch_row(
                            "parallel_tool_calls", "Background the shells of a round",
                            "ON: the model is asked to batch independent read-only calls, "
                            "and a round's leading read-only calls run at the same time. "
                            "Results still land in call order. Writes, edits and shells "
                            "always run one at a time. OFF: one call after another.",
                        )
                        yield from self._switch_row(
                            "auto_continue_after_thinking", "Continue after a thinking-only stop",
                            "ON: when the model stops after thinking with no answer and no tool "
                            "call, a short continue is sent (at most twice in a row, said in the "
                            "transcript). OFF: that round ends the turn.",
                        )
                        yield from self._switch_row(
                            "retry_repeating_reply", "Retry a reply that repeats itself",
                            "ON: when a local model gets stuck writing the same text over and "
                            "over, the reply is stopped and dropped and the model is asked once "
                            "more (said in the transcript). OFF: it runs to the output limit.",
                        )
                        yield from self._switch_row(
                            "enter_interrupts", "Enter interrupts mid-turn",
                            "OFF: Enter queues a mid-turn message; ctrl+shift+enter "
                            "interrupts. ON: the two swap — Enter interrupts, the chord "
                            "queues. Queued messages send when the turn ends; interrupt "
                            "keeps the partial reply and sends yours next.",
                        )
                        yield self._section_header("agent-authority")
                        yield from self._select_row(
                            "tool_policy_profile", "Tool authority",
                            tool_profile_choices(),
                            # RENAMED from "Conversation tool authority": it governs
                            # EVERY turn now -- typed, inbox-woken, cron and loop alike
                            # (the user: "cron and loops run at same set profile level").
                            # A control naming a narrower scope than it governs is the
                            # same defect as T084, pointing the other way.
                            "Host-enforced, on every turn: what you type, mail from other "
                            "agents, and cron or loop jobs. Shift+Tab cycles it live and "
                            "the footer always shows the level in force. Interactive asks "
                            "before writes, process execution, desktop control or other "
                            "sensitive effects; scheduled is read-only. A turn nobody is "
                            "watching never opens a prompt -- interactive falls back to "
                            "read-only there rather than waiting for an answer.",
                        )
                        yield from self._text_row(
                            "tool_always_allow", "Never ask again for",
                            "Written by the approval modal's 'Always allow'. Each entry is "
                            "tool:authority, so a rule covers that tool at that authority "
                            "and nothing wider — a bigger request still asks. Clear the "
                            "box to start being asked again.",
                            placeholder="none — every sensitive call asks",
                        )
                        yield from self._text_row(
                            "tool_deny", "Always refuse",
                            "Same tool:authority form. Checked before the profile and "
                            "before any allow rule, so a refusal written here cannot be "
                            "overridden by allowing the same thing.",
                            placeholder="none",
                        )
                        with Vertical(classes="set-row"):
                            yield Label("Trusted interpreter paths", classes="set-label")
                            yield TextArea(
                                "\n".join(self._start.tool_trusted_interpreters),
                                id="f-tool_trusted_interpreters",
                                classes="set-input",
                            )
                            yield Static(
                                "One exact absolute path per line, for this conversation only. "
                                "Empty means no additional trust. Skips foreign-program "
                                "confirmation for these identities only, not danger or deny "
                                "rules. Linked paths and invalid entries grant no trust.",
                                classes="set-help",
                            )
                        yield from self._text_row(
                            "relay_approval_timeout_s", "Spawner approval wait (seconds)",
                            "A LiteTUI launched by an agent asks THAT agent, by inbox, "
                            "before a sensitive action. With no answer in this many "
                            "seconds the turn stops and the refusal is logged.",
                            placeholder="600",
                        )
                        yield from self._text_row(
                            "permission_judge", "Count approvals a plain-read check would cover",
                            "Blank = off. Write count to log, for each approval this LiteTUI "
                            "routes, whether the plain-read check would have covered it. Every "
                            "approval is still asked; nothing is authorized and no model is "
                            "called. Shared by every LiteTUI on this machine.",
                            placeholder="unset: off",
                        )
                        yield self._section_header("agent-tools")
                        yield from self._text_row(
                            "tools_disabled", "Tools switched off",
                            "The boxes you untick in /tools, by tool name. A tool listed "
                            "here has its schema withheld from the model AND is refused "
                            "if called anyway — the second matters because a name it used "
                            "earlier in the same conversation still reaches the host.",
                            placeholder="none — every registered tool is offered",
                        )
                        yield self._section_header("agent-egress")
                        yield from self._switch_row(
                            "egress_block_enabled", "Block China from tools",
                            "ON (default): a tool call, shell command or web fetch that reaches "
                            "China (every APNIC block delegated to CN), a Chinese cloud's ranges "
                            "or a listed domain is refused in words and logged to "
                            "logs/egress.jsonl. Shell commands also run through a loopback "
                            "filtering proxy. Model backends are not affected. `/egress status` "
                            "shows the data and its date.",
                        )
                        yield from self._text_row(
                            "egress_extra_blocked", "Also block",
                            "Comma separated hosts, domains, IP addresses or CIDRs to refuse "
                            "on top of the built-in lists.",
                            placeholder="none",
                        )
                        yield from self._text_row(
                            "egress_allow", "Exceptions to the block",
                            "Comma separated: a host, .domain or CIDR, optionally 'host # why' "
                            "(no commas in the why). An exception beats every block rule.",
                            placeholder="none",
                        )
                        yield self._section_header("agent-context")
                        yield from self._select_row(
                            "tool_context_mode", "Tool output context", TOOL_CONTEXT_CHOICES,
                            "What a tool result contributes to the conversation. Both "
                            "processing modes park the raw in a sidecar file the model "
                            "can read back — nothing is destroyed. Mask is free; summ "
                            "costs one side call. Measure on your own workload.",
                        )
                        yield from self._text_row(
                            "tool_context_threshold_chars", "Tool context threshold (chars)",
                            "Results smaller than this enter verbatim whatever the mode — "
                            "a summary can be longer than what it replaces.",
                        )
                        # The child residency/keep-warm control will be added to the
                        # Agent loop once its cross-backend runtime contract lands.

                        # ── Compaction ───────────────────────────────────────────────
                with TabPane("Compaction", id="tab-compaction"):
                    with VerticalScroll(classes="set-scroll"):

                        yield self._section_header("compact-trigger")
                        yield from self._switch_row(
                            "autocompact_enabled", "Auto-compact",
                            "Compact by itself once the context window passes the threshold below.",
                        )
                        yield from self._text_row(
                            "autocompact_at_percent", "Auto-compact at (% of window)",
                            "Needs headroom: compaction is itself a request, and one that "
                            "fires at 99% has no room left to write the summary that would "
                            "have saved the session.",
                        )
                        yield from self._switch_row(
                            "wake_after_compact", "Wake model after compacting",
                            "Loop mode: after every successful compaction, send one "
                            "user-style ping so an in-flight task resumes instead of "
                            "the model sitting on the summary. If nothing is pending "
                            "it says standing by and stops.",
                        )
                        yield self._section_header("compact-transcript")
                        yield from self._switch_row(
                            "clear_screen_after_compact", "Clear screen after compacting",
                            "After compacting, the log still shows messages that were just "
                            "REPLACED — the screen and the real context disagree. Clearing "
                            "makes what you can scroll back to match what the model can see.",
                        )
                        yield from self._text_row(
                            "compact_keep_recent", "Keep recent messages",
                            "How many trailing messages survive verbatim after the "
                            "summary; a floor under the token-sized tail.",
                        )
                        yield from self._text_row(
                            "compact_keep_recent_tokens", "Keep recent tokens",
                            "T1460 (opt-in): the verbatim tail sized in TOKENS (Pi "
                            "keepRecentTokens; 20000 is Pi's value), cut only at "
                            "user/assistant boundaries and never inside a tool result. "
                            "0 (the default) keeps the message-count floor.",
                        )
                        yield self._section_header("compact-summary")
                        yield from self._switch_row(
                            "compact_keep_first_order", "Keep the first order word for word",
                            "ON: your first message stays above every summary exactly as you wrote "
                            "it, with its date and a line that newer orders beat it. OFF: only the "
                            "model's retelling is left after a compaction.",
                        )
                        yield from self._text_row(
                            "compact_max_tokens", "Compact max tokens",
                            "Budget for the summary itself. This was hardcoded at 2048 and is "
                            "why compaction returned no summary: reasoning consumed the whole "
                            "allowance before any summary was written.",
                        )
                        yield from self._select_row(
                            "compact_thinking_level", "Compact thinking level",
                            self._thinking_choices_with_manual("compact_thinking_level"),
                            "'off' is cheapest but is the value most likely to be silently "
                            "dropped by a virtual model, which then reasons at ITS default.",
                            extra=self._thinking_number_box("compact_thinking_level"),
                        )
                        yield from self._text_row(
                            "compact_max_tool_iters", "Compact tool rounds",
                            "How many tool round-trips compaction may take while persisting.",
                        )
                        yield from self._text_row(
                            "compact_chunk_tokens", "Chunk tokens per slice",
                            "T1460: when the history to summarise is estimated over this many "
                            "tokens, compaction splits it into slices, summarises each with one "
                            "short request, then merges — a near-full window is never "
                            "summarised in one pass. 0 disables chunking; the effective size "
                            "is clamped to half the context window.",
                        )
                        yield from self._text_row(
                            "owner_domain_cap", "Owner DOMAIN.md cap",
                            "Owner mode only: characters of DOMAIN.md injected at conversation start.",
                        )
                        yield self._section_header("compact-prefix-cache")
                        yield from self._text_row(
                            "prefix_cache_backends", "Prefix-cache backends",
                            "Comma-separated backend names. On these a compaction re-sends the "
                            "last chat request unchanged plus one message, and keeps message 0, "
                            "so the engine reuses what it holds instead of re-reading the whole "
                            "prompt. They use the chat's thinking level, not the compact one.",
                            placeholder="ninfer, llamacpp, strata, xolotl, basalt, lmstudio",
                        )

                        # ── Capabilities ─────────────────────────────────────────────
                with TabPane("Capabilities", id="tab-capabilities"):
                    with VerticalScroll(classes="set-scroll"):

                        yield self._section_header("cap-identity")
                        yield from self._text_row(
                            "user_name", "Your name",
                            "Included in the assistant's system prompt. Blank = no name clause.",
                            placeholder="optional",
                        )
                        yield from self._text_row(
                            "preferred_language", "Model language",
                            "The model is asked to write its thinking and its answers in this language "
                            "when it can. LiteTUI itself stays in English. Blank = no language line.",
                            placeholder="e.g. English",
                        )
                        yield from self._text_row(
                            "seat_name", "Fleet seat name",
                            "The name this seat asks the LiteHarness registry for, "
                            "and what the footer and `discover` show. Blank = LiteTUI.",
                            placeholder="LiteTUI",
                        )
                        yield self._section_header("cap-skills")
                        yield from self._switch_row(
                            "skills_enabled", "Skills",
                            "Load skills/<name>/SKILL.md. The index goes in the system "
                            "prompt; bodies load on demand.",
                        )
                        yield from self._text_row(
                            "skill_roots", "Extra skill libraries",
                            "Comma-separated directories of skills, scanned after this "
                            "repo's own. ~ expands; * takes the newest match. Only index "
                            "lines are injected — bodies load on demand.",
                            placeholder="~/.claude/skills, ~/.claude/plugins/.../*/skills",
                        )
                        yield self._section_header("cap-mcp")
                        yield from self._switch_row(
                            "mcp_enabled", "MCP servers",
                            "Start the servers declared in mcp.json / .mcp.json.",
                        )
                        if self._mcp_servers:
                            disabled = set(self._start.mcp_disabled_servers)
                            for name in self._mcp_servers:
                                with Vertical(classes="set-row set-indent"):
                                    with Horizontal(classes="set-switchline"):
                                        yield Switch(
                                            value=name not in disabled, id=f"mcp-{name}"
                                        )
                                        yield Label(name, classes="set-label-inline")
                        else:
                            yield Static(
                                "  No MCP servers discovered (looked for mcp.json and .mcp.json).", classes="set-help"
                            )

                        # ── Interface ────────────────────────────────────────────────
                with TabPane("Hooks", id="tab-hooks"):
                    yield self._section_header("hooks-scope")
                    yield Static(
                        "Scope, inventory, and hook actions are exposed by the lifecycle editor below.",
                        classes="set-help",
                    )
                    yield HooksEditor()
                    yield self._section_header("hooks-policy")
                    yield Static(
                        "Policy: enabled, mode, and events/sources/tools stay together in the editor.",
                        classes="set-help",
                    )
                    yield self._section_header("hooks-command")
                    yield Static(
                        "Command contract: ID, executable, arguments, and working directory.",
                        classes="set-help",
                    )
                    yield self._section_header("hooks-runtime")
                    yield Static(
                        "Runtime envelope: environment, timeout, and execution order.",
                        classes="set-help",
                    )
                    yield self._section_header("hooks-test")
                    yield Static(
                        "Test and recovery: repair, save/reload, sample events, and rejected prompts.",
                        classes="set-help",
                    )
                with TabPane("Themes", id="tab-themes"):
                    with VerticalScroll(classes="set-scroll"):
                        yield self._section_header("theme-active")
                        yield from self._select_row(
                            "theme_name", "Theme", _theme_choices(self._start.custom_themes),
                            "Dark built-ins, the LiteSuite ports (matrix, lite-suite, "
                            "amber-ledger...), the ten-gray SHADES, and your customs. "
                            "the header's command-palette icon still has a quick-select; either way the pick "
                            "survives a restart.",
                        )
                        yield self._section_header("theme-custom")
                        yield Static("CREATE / EDIT A CUSTOM THEME", classes="set-subhead")
                        yield Static(
                            "Fields are prefilled from the CURRENT theme, so start by "
                            "picking the nearest neighbour, then nudge. Name + Ctrl+S "
                            "creates it, selects it, and persists it. An existing "
                            "custom name is OVERWRITTEN - the creator is the editor. "
                            "Leave the name empty to save settings without creating.",
                            classes="set-help",
                        )
                        yield self._section_header("theme-tokens")
                        yield from self._custom_theme_rows()

                with TabPane("Interface", id="tab-interface"):
                    with VerticalScroll(classes="set-scroll"):

                        yield self._section_header("interface-transcript")
                        yield from self._switch_row(
                            "show_thinking", "Show thinking blocks",
                            "Render the model's reasoning trace in the transcript.",
                        )
                        yield from self._switch_row(
                            "show_stop_line", "Show turn stop line",
                            "Add elapsed time and final generation speed below the "
                            "last assistant bubble.",
                        )
                        yield from self._switch_row(
                            "show_stop_time", "Show local completion time",
                            "Append the local 12-hour wall-clock time to the turn stop line.",
                        )
                        yield from self._switch_row(
                            "autoscroll", "Follow output",
                            "Keep the log pinned to the newest message while streaming.",
                        )
                        yield from self._select_row(
                            "error_message_style", "Error messages", ERROR_MESSAGE_CHOICES,
                            "Plain Talk explains known issues; Full Detail shows original diagnostics. "
                            "Simplified system lines are also saved in the runtime error log.",
                        )
                        yield self._section_header("interface-dialogs")
                        yield from self._select_row(
                            "dialog_style", "Dialog style", DIALOG_STYLE_CHOICES,
                            "Sidebar dialogs CARVE space out of the layout instead of "
                            "covering the chat, so you can still read the message that "
                            "provoked a tool call while you decide. They still BLOCK — "
                            "obscuring and blocking are separate things and only the "
                            "first changes. /test-sidebar honours this; the "
                            "existing dialogs do not yet.",
                        )
                        yield from self._select_row(
                            "dialog_side", "Sidebar side", DIALOG_SIDE_CHOICES,
                            "Which edge a sidebar dialog docks to. Only has an "
                            "effect while Dialog style is 'sidebar'. Separate "
                            "control on purpose: 'modal on the left' is not a "
                            "state, so one combined four-way control would have "
                            "to offer it or explain its absence.",
                        )
                        yield from self._switch_row(
                            "image_viewer_enabled",
                            "Auto-render pasted images",
                            "Paste an image (Ctrl+O) and it opens in the in-sidebar "
                            "viewer as real pixels. OFF still attaches the image to "
                            "the model — this only toggles the automatic preview.",
                        )
                        yield from self._switch_row(
                            "sidecar_enabled", "Prefer optional native sidecar",
                            "When on, /settings opens the native sidecar window; if "
                            "it cannot launch, Textual opens instead and the reason "
                            "is shown.",
                        )
                        yield self._section_header("interface-footer")
                        yield Static("FOOTER", classes="set-subhead")
                        yield from self._switch_row(
                            "footer_show_seat", "Agent name",
                            "Also hides the red 'unregistered' warning — that field "
                            "reports a registration that did not happen.",
                        )
                        yield from self._switch_row(
                            "footer_show_thinking", "Thinking level", "e.g. think:medium",
                        )
                        # T579: these two shipped in T570 (0d099bc) as Settings
                        # fields with no control, and _collect REFUSES to save a
                        # partial object -- so EVERY save from this screen failed,
                        # not just these fields. The refusal was right; the screen
                        # was incomplete.
                        yield from self._switch_row(
                            "footer_show_bg", "Background processes",
                            "e.g. bg:2 -- absent when nothing is running.",
                        )
                        yield from self._switch_row(
                            "footer_show_subagents", "Subagents",
                            "e.g. agents:3 -- absent when none are running.",
                        )
                        yield from self._switch_row(
                            "footer_show_convo", "Conversation id",
                            "First 8 characters of the uuid.",
                        )
                        yield from self._switch_row(
                            "footer_show_context", "Context used / max",
                            "The raw token counts, e.g. ctx 23,133 / 120,064.",
                        )
                        yield from self._switch_row(
                            "footer_show_context_pct", "Context percent",
                            "How full the window is. Worth keeping on its own when the "
                            "raw counts are hidden — usually the only part read.",
                        )
                        yield from self._switch_row(
                            "footer_show_tps", "Tokens per second",
                            "Generation speed of the last turn.",
                        )
                        yield from self._switch_row(
                            "footer_show_cache", "Prompt cache",
                            "Whether the prompt cache is warm and its hit rate. On Claude, also "
                            "the time left before it expires. Shown on the Claude and Codex backends.",
                        )
                        yield from self._switch_row(
                            "footer_task_manager", "Live task manager",
                            "Real CPU, RAM, GPU/VRAM, disk and network meters in the footer. "
                            "The footer switch also controls sampling.",
                        )
                        yield from self._switch_row(
                            "footer_show_key_hints", "Keyboard shortcut hints",
                            "The ^G view / ^B select / ^E open hints and the key-binding row in the footer.",
                        )
                        yield from self._text_row(
                            "footer_order", "Footer order (left to right)",
                            "Comma-separated ids. Use authority, plan, seat, think, "
                            "bg, agents, convo, ctx, pct, cache, and tps. Telemetry always "
                            "follows meters:on on the second row; its saved order id is kept "
                            "for compatibility. The switches "
                            "above control visibility; authority and plan stay "
                            "available because they are interactive status controls. "
                            "Unknown or repeated ids are ignored and missing ids "
                            "are appended in the default order.",
                            placeholder="authority, plan, seat, think, bg, agents, "
                            "convo, ctx, pct, cache, tps",
                        )

            # One error line + one button row, OUTSIDE TabbedContent so both
            # stay visible whichever tab is active. A duplicate copy used to
            # live inside the last TabPane too — two widgets sharing
            # "#set-error" meant action_save()'s query_one() always found the
            # DOM-first one (buried in the Interface tab), so a save error
            # raised while on any OTHER tab wrote to a Static nobody could see.
            yield Static("", id="set-error", markup=False)
            with Horizontal(id="set-buttons"):
                yield Button("Save", variant="primary", id="set-save")
                yield Button("Cancel", id="set-cancel")
                yield Button("Restore defaults", id="set-defaults")
                if self._settings_adapter.enabled:
                    yield Button("Retry failed", id="set-retry", disabled=True)
                # `.inline` — three buttons already share this row, and
                # SwapButton's own `width: 100%` would take all of it.
                yield SwapButton(classes="inline")

    # ── Actions ──────────────────────────────────────────────────────────────

    def _custom_theme_rows(self):
        """Name + all editable theme tokens, prefilled from the ACTIVE theme."""
        from litetui import themes as themes_mod
        try:
            resolved = self.app.current_theme.to_color_system().generate()
        except Exception:
            resolved = {}
        with Vertical(classes="set-row"):
            yield Label("New theme name", classes="set-label")
            yield HostedInput(value="", id="ct-name", placeholder="my-theme")
        try:
            extras = dict(self.app.current_theme.variables or {})
        except Exception:
            extras = {}
        token_labels = {
            "footer-foreground": "Context footer text",
            "footer-background": "Context footer background",
        }
        for tok in themes_mod.THEME_FORM_TOKENS:
            with Vertical(classes="set-row"):
                yield Label(token_labels.get(tok, tok), classes="set-label")
                # The FIELD is the trigger: clicking it opens the picker
                # (see on_click). The first version put a "pick" Button beside
                # a 100%-width Input in a Horizontal — the button laid out
                # zero-wide past the right edge and shipped invisible, which
                # is this repo's dead-control class with a new costume.
                # The extras are theme VARIABLES, not Textual Theme fields, so
                # they are absent from the generated colour system -- prefill
                # them from the theme's own variables instead of leaving the
                # row blank, which would read as "unset" for a live colour.
                yield HostedInput(value=str(resolved.get(tok) or extras.get(tok, "")),
                            id=f"ct-{tok}",
                            placeholder="#RRGGBB", classes="ct-hex")

    def on_click(self, event) -> None:
        """A click on any creator hex field opens the picker for that token.

        The field stays an Input so the value is still selectable/typable,
        but the CLICK is the picker's door — the user: "it should activate when
        i click any of those hex's". The picker's own hex box remains the
        typing escape hatch.
        """
        w = getattr(event, "widget", None)
        wid = getattr(w, "id", None) or ""
        if not isinstance(w, Input) or not wid.startswith("ct-") or wid == "ct-name":
            return
        event.stop()
        tok = wid[3:]
        box = w
        from litetui import themes as themes_mod
        try:
            resolved = self.app.current_theme.to_color_system().generate()
            merged = {**(self.app.current_theme.variables or {}), **resolved}
            presets = [(t, merged[t]) for t in themes_mod.THEME_FORM_TOKENS
                       if isinstance(merged.get(t), str)]
        except Exception:
            presets = []

        def _picked(hexv: str | None) -> None:
            if hexv:
                box.value = hexv

        # Both factories from ONE set of arguments -- `picker.pick`'s reason.
        initial = box.value.strip() or "#808080"
        present_dialog(
            self.app,
            partial(ColorPickerBody, initial, presets, tok),
            partial(ColorPickerScreen, initial, presets, tok),
            _picked,
        )

    def _collect(self) -> Settings:
        """Read every control into a new Settings, raising ValueError by name."""
        out = replace(self._start)
        typemap = {f.name: str(f.type) for f in fields(Settings)}
        missing: list[str] = []

        for f in fields(Settings):
            name = f.name
            if name in NOT_A_SETTINGS_CONTROL:
                continue  # not one control; custom_themes is read from ct-*
            if settings_mod.source_of(name):
                continue  # env owns it; the control is disabled
            if name.startswith("ninfer_") and not gpu_gate.is_rtx_5090():
                continue  # T893: no NInfer tab on this box; the values ride through `replace()`
            try:
                widget = self.query_one(f"#f-{name}")
            except Exception:
                # NEVER `continue` here. A field whose widget is missing is a
                # field that cannot be saved, and skipping it silently is how a
                # save reports success while dropping half your settings — the
                # exact failure the dead-control audit found. If TabbedContent
                # ever mounts panes lazily, this is the line that catches it.
                missing.append(name)
                continue

            t = typemap[name]
            if name == "small_task_route":
                try:
                    raw = str(widget.value).strip()
                    route = json.loads(raw) if raw else None
                    if route is not None:
                        from litetui.small_task_dispatch import Route
                        Route.parse(route)
                except ValueError as exc:
                    raise ValueError(f"small_task_route: {exc}") from exc
                out.small_task_route = route
                continue
            if name == "subagent_route":
                backend = widget.value
                model = self.query_one("#subagent-route-model", Input).value.strip()
                route = {"backend": backend, "model": model} if backend else None
                from litetui.subagent_routing import validate_route
                validate_route(route)
                out.subagent_route = route
                continue
            if name == "subagent_route_override":
                try:
                    raw = str(widget.value).strip()
                    route = json.loads(raw) if raw else None
                    from litetui.subagent_routing import validate_route
                    validate_route(route, override=True)
                except ValueError as exc:
                    raise ValueError(f"subagent_route_override: {exc}") from exc
                out.subagent_route_override = route
                continue
            if name in settings_mod.THINKING_FIELDS and isinstance(widget, Select):
                setattr(out, name, self._thinking_value(name, widget.value))
                continue
            if isinstance(widget, Switch):
                setattr(out, name, bool(widget.value))
                continue
            if isinstance(widget, Select):
                val = widget.value
                # T640: was `if name == "default_model"`. Every optional-string
                # Select means UNSET by its blank option, not "the empty string"
                # — `default_model` was simply the only one until the two
                # Agent-loop pickers arrived. A per-field name check is wrong
                # the day somebody adds the fourth, and wrong SILENTLY: `""`
                # survives a truthiness read and fails an `is None` one.
                if "None" in t and "str" in t:
                    setattr(out, name, val or None)
                else:
                    setattr(out, name, val)
                continue

            if name == "tool_trusted_interpreters" and isinstance(widget, TextArea):
                # One path per line; spaces, backslashes and commas are data.
                # Preserve malformed nonempty lines so the classifier fails closed.
                setattr(out, name, widget.text.splitlines() if widget.text else [])
                continue
            raw = str(widget.value)
            try:
                if "list[str]" in t:
                    # stop, llama_attach_hosts, llama_models_dirs — comma-
                    # separated in one Input, the _text_row join reversed.
                    setattr(out, name, [s.strip() for s in raw.split(",") if s.strip()])
                elif "None" in t and "int" in t:
                    setattr(out, name, _num_or_none(raw, int))
                elif "None" in t and "float" in t:
                    setattr(out, name, _num_or_none(raw, float))
                elif "int" in t:
                    setattr(out, name, int(raw.strip()))
                elif "float" in t:
                    setattr(out, name, float(raw.strip()))
                elif "None" in t and "str" in t:
                    # An optional string: blank means UNSET, not the empty
                    # string. subagent_model is read as `settings.subagent_model
                    # or app.model_id`, so "" happens to work — but a later
                    # optional field read with `is None` would not, and the
                    # difference must not depend on the reader.
                    setattr(out, name, raw.strip() or None)
                else:
                    setattr(out, name, raw.strip())
            except ValueError:
                raise ValueError(f"{name}: {raw!r} is not a valid number")

        # Per-server MCP toggles
        disabled: list[str] = []
        for srv in self._mcp_servers:
            try:
                sw = self.query_one(f"#mcp-{srv}", Switch)
            except Exception:
                continue
            if not sw.value:
                disabled.append(srv)
        out.mcp_disabled_servers = disabled

        if missing:
            raise ValueError(
                "no control found for: "
                + ", ".join(missing)
                + " — refusing to save a partial settings object"
            )

        # Keep the persisted order complete even when a user hand-edits the
        # comma-separated field. Visibility is controlled by the switches, not
        # by accidentally leaving an id out of this layout preference.
        out.footer_order = settings_mod.normalize_footer_order(out.footer_order)

        # Range checks that would otherwise fail confusingly at request time.
        if not (1 <= out.autocompact_at_percent <= 99):
            raise ValueError("autocompact_at_percent: must be between 1 and 99")
        if out.tool_iterations < 1:
            raise ValueError("tool_iterations: must be at least 1")
        if out.custom_context_length < 0:
            raise ValueError('custom_context_length: must be zero (unknown) or positive')
        if out.custom_base_url:
            from litetui.custom_backend import api_base
            api_base(out.custom_base_url)
        if out.tool_policy_profile not in tool_policy.PROFILE_NAMES:
            raise ValueError(
                f"tool_policy_profile: must be one of {', '.join(tool_policy.PROFILE_NAMES)}"
            )
        if out.permission_judge not in (None, "count"):
            # A misspelt word would read as off, and a count of zero would then be a lie.
            raise ValueError("permission_judge: leave blank (off) or write count")
        if out.compact_max_tokens < 256:
            raise ValueError("compact_max_tokens: below 256 no summary can fit")
        if out.compact_keep_recent_tokens < 0:
            raise ValueError("compact_keep_recent_tokens: must not be negative (0 falls back to the message count)")
        if out.compact_chunk_tokens < 0:
            raise ValueError("compact_chunk_tokens: must not be negative (0 disables chunking)")
        if out.tool_context_threshold_chars < 0:
            raise ValueError("tool_context_threshold_chars: must be >= 0")
        if out.llama_models_max < 0:
            raise ValueError("llama_models_max: 0 means unlimited; below that is nothing")
        if out.llama_cache_ram_mib < 0:
            raise ValueError("llama_cache_ram_mib: 0 turns the cache off; -1 caps it at the context size, so not here")
        if not 0 < out.llama_slot_prompt_similarity <= 1:
            raise ValueError("llama_slot_prompt_similarity: above 0 and at most 1 (0 turns slot matching off)")
        if out.lms_load_timeout_s < 30:
            raise ValueError("lms_load_timeout_s: under 30s no large model can load")
        if hasattr(out, "tts_timeout"):
            _validate_tts_timeout(out.tts_timeout)
        strata_options.validate(out)
        basalt_engine.validate(out)

        # The theme creator: a non-empty name mints (or overwrites) a custom
        # theme from the ct-* fields and SELECTS it, so Ctrl+S gives instant
        # feedback instead of a saved-but-invisible theme.
        from litetui import themes as themes_mod
        ct_name = self.query_one("#ct-name", Input).value.strip()
        if ct_name:
            # THE SAME LIST THE FORM RENDERS. _custom_theme_rows loops
            # THEME_FORM_TOKENS; this looped THEME_TOKENS, so the three extra
            # rows were drawn, accepted typing and opened the colour picker --
            # and were never read back. The theme saved without them and the
            # colours silently stayed default: a control that does nothing,
            # which is this repo's most-repeated defect.
            tokens = {
                tok: self.query_one(f"#ct-{tok}", Input).value.strip()
                for tok in themes_mod.THEME_FORM_TOKENS
            }
            themes_mod.theme_from_tokens(ct_name, tokens)  # raises, naming the field
            out.custom_themes = dict(out.custom_themes)
            out.custom_themes[ct_name] = tokens
            out.theme_name = ct_name
        return out

    # ── state carry across a live host swap ─────────────────────────────────

    def get_state(self) -> dict:
        """Every editable control, by id, walked from the DOM.

        🔴 THIS PANEL IS THIRTY-ODD CONTROLS AND A THEME CREATOR. A swap that
        rebuilt it from `self._start` would silently discard every edit made
        before the swap — and the rebuilt panel looks completely normal, just
        populated with the values you were changing away from.

        Derived from the DOM rather than from `fields(Settings)` because the
        panel also carries controls that are NOT settings fields: the theme
        creator's `ct-*` token inputs and `ct-name`, which `_collect` reads
        separately. A list keyed on the dataclass would drop exactly those.
        """
        out: dict = {}
        for w in list(self.query(Input)) + list(self.query(Select)) + list(self.query(Switch)):
            if w.id and not w.id.startswith("hook-"):
                out[w.id] = w.value
        for w in self.query(TextArea):
            if w.id == "f-tool_trusted_interpreters":
                out[w.id] = w.text
        out["_hooks_editor"] = self.query_one(HooksEditor).get_state()
        return out

    def set_state(self, state: dict) -> None:
        for wid, value in (state or {}).items():
            if wid == "_hooks_editor":
                self.query_one(HooksEditor).set_state(value)
                continue
            found = self.query(f"#{wid}")
            if not found:
                continue          # a control this host does not render
            try:
                widget = found.first()
                if isinstance(widget, TextArea):
                    widget.load_text(value)
                else:
                    widget.value = value
            except Exception:
                continue          # a Select whose options no longer hold it

    def _dialog_default_target(self) -> tuple[Settings, tuple[str, ...]]:
        """Factory-reset only fields represented by this dialog.

        Environment-owned controls remain effective-only.  They are disabled
        in the form and must not be turned into writes merely because the
        factory value happens to match the effective value.
        """

        factory = Settings()
        target = replace(self._start)
        names: list[str] = []
        for field in fields(Settings):
            name = field.name
            if not self.query(f"#f-{name}") or settings_mod.source_of(name):
                continue
            names.append(name)
            setattr(target, name, deepcopy(getattr(factory, name)))
        return target, tuple(names)

    def _set_dialog_values(self, target: Settings, names: tuple[str, ...]) -> None:
        """Reflect a confirmed factory reset in mounted controls."""

        for name in names:
            found = self.query(f"#f-{name}")
            if not found:
                continue
            widget = found.first()
            value = deepcopy(getattr(target, name))
            if name == "subagent_route":
                self.query_one("#subagent-route-model", Input).value = (value or {}).get("model", "")
                value = (value or {}).get("backend", "")
            elif name in ("subagent_route_override", "small_task_route"):
                value = json.dumps(value) if value is not None else ""
            # An optional-string Select's UNSET state is its blank "" option, not
            # a raw None. The mount already knows this (_model_pick_row and the
            # default_model Select both build `value=current or ""`) and so does
            # _collect (`val or None`). Reflecting a factory None straight in was
            # the one place that skipped the `or ""`, and `allow_blank=False`
            # rejects it with InvalidSelectValueError — an Exception, NOT a
            # ValueError, so the except below never caught it and a confirmed
            # Restore crashed before it could persist anything.
            if value is None and isinstance(widget, Select):
                value = ""
            try:
                if isinstance(widget, TextArea):
                    widget.load_text("\n".join(value))
                else:
                    widget.value = value
            except (AttributeError, TypeError, ValueError):
                # A host-specific choice list may not expose a factory value;
                # persistence still receives the explicit target patch.
                continue

    def _show_error(self, raw: str, *, surface: str = "settings") -> None:
        mode = getattr(getattr(self.app, "settings", None), "error_message_style", "plain")
        self.query_one("#set-error", Static).update(present(raw, mode, surface=surface))

    def _show_save_result(self, result) -> None:
        messages: list[str] = []
        saved = [item.destination for item in result.persistence if item.saved]
        failed = persistence_error(result)
        if saved:
            messages.append(f"Saved: {', '.join(saved)}")
        if failed:
            messages.append(present(f"Save failed — {failed}", self.app.settings.error_message_style, surface="settings"))
        if result.has_pending_runtime:
            later = {"restart": "the next engine start", "reconnect": "the next reconnect", "reload": "the next reload"}
            pending = [item for item in result.runtime if item.status == "pending"]
            where = sorted({later.get(item.action, "a restart") for item in pending})
            messages.append(f"Runtime changes are pending: {', '.join(item.field for item in pending)} "
                            f"apply on {' / '.join(where)}")
        if result.has_runtime_failures:
            runtime_errors = "; ".join(
                item.reason or f"{item.field}: runtime apply failed"
                for item in result.runtime
                if item.status == "failed"
            )
            messages.append(present(f"Runtime apply failed — {runtime_errors}", self.app.settings.error_message_style, surface="settings"))
        self.query_one("#set-error", Static).update(" · ".join(messages))
        retry = self.query("#set-retry")
        if retry:
            retry.first().disabled = not bool(self._settings_adapter.pending_changes)

    def _submit(self, new: Settings, *, force_fields: tuple[str, ...] = ()) -> None:
        self._draft.replace_working(new)
        try:
            result = self._settings_adapter.save(new, force_fields=force_fields)
        except Exception as exc:  # noqa: BLE001 - name the UI boundary failure
            self._show_error(f"Cannot save — {type(exc).__name__}: {exc}")
            return
        if result is None:
            # Legacy host contract: the app owns persistence and receives the
            # proposed Settings value through close_dialog.
            close_dialog(self, new)
            return
        self._last_save_result = result
        if (
            not result.persistence
            and not result.runtime
        ) or (
            result.fully_saved
            and not _blocking_pending_runtime(result)
            and not result.has_runtime_failures
            and not self._settings_adapter.pending_changes
        ):
            close_dialog(self, new)
            return
        self._show_save_result(result)
        self._mark_saved_if_persisted(result)

    def _mark_saved_if_persisted(self, result) -> None:
        """A save that stays open only to report what applies later has still saved what is on screen.

        Without this the as-opened snapshot stayed stale, so Esc/Cancel called a saved change "unsaved",
        and the Save in that prompt returned the same pending result: the dialog could not be left cleanly.
        """
        if (result.fully_saved and not result.has_runtime_failures
                and not self._settings_adapter.pending_changes):
            self._capture_initial_state()

    def action_save(self) -> None:
        try:
            new = self._collect()
        except ValueError as e:
            self._show_error(f"Cannot save — {e}", surface="validation")
            field_name = str(e).split(":", 1)[0].strip()
            if field_name:
                try:
                    self.query_one(f"#f-{field_name}").focus()
                except Exception:
                    pass
            return
        self._submit(new)

    def action_retry(self) -> None:
        try:
            result = self._settings_adapter.retry()
        except SettingsConflictError as exc:
            self._show_error(f"Cannot retry — reload required for {', '.join(exc.destinations)}")
            return
        except Exception as exc:  # noqa: BLE001 - name the UI boundary failure
            self._show_error(f"Cannot retry — {type(exc).__name__}: {exc}")
            return
        self._last_save_result = result
        if result.fully_saved and not _blocking_pending_runtime(result) and not result.has_runtime_failures:
            close_dialog(self, self._draft.snapshot())
            return
        self._show_save_result(result)
        self._mark_saved_if_persisted(result)

    def action_cancel(self) -> None:
        self.request_cancel()

    @on(Button.Pressed, "#set-save")
    def _save(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#set-cancel")
    def _cancel(self) -> None:
        self.action_cancel()

    @on(Button.Pressed, "#set-defaults")
    def _defaults(self) -> None:
        self.app.push_screen(
            SettingsExitConfirm(restore=True), self._on_restore_answer
        )

    def _on_restore_answer(self, answer: str | None) -> None:
        if answer == "restore":
            target, names = self._dialog_default_target()
            if not self._settings_adapter.enabled:
                # Preserve the historical host contract when no service is
                # bound: Restore returns a factory Settings object directly.
                close_dialog(self, Settings())
                return
            self._set_dialog_values(target, names)
            self._submit(target, force_fields=names)

    @on(Button.Pressed, "#set-retry")
    def _retry(self) -> None:
        self.action_retry()

    # ── Voice tab ─────────────────────────────────────────────────────────────
    #: True only between the Capture button and the next keypress, so on_key
    #: leaves every other key to the Inputs untouched.
    _capturing_hotkey = False

    @on(Button.Pressed, "#voice-test")
    def _voice_test(self) -> None:
        engine = self.query_one("#f-tts_engine", Select).value
        if engine == "edge":
            voice = self.query_one("#f-tts_edge_voice", Input).value
        else:
            voice = self.query_one("#f-tts_voice", Select).value
        timeout = getattr(self._start, "tts_timeout", 300)
        timeout_input = self.query("#f-tts_timeout")
        if timeout_input:
            try:
                timeout = _tts_timeout_from_input(
                    self.query_one("#f-tts_timeout", Input).value
                )
            except ValueError as exc:
                self.query_one("#voice-status", Static).update(str(exc))
                return
        ok = voice_backend.speak("This is the LiteTUI voice test.",
                                 engine=engine, voice=voice or None, timeout=timeout,
                                 litesuite_first=False)
        self.query_one("#voice-status", Static).update(
            "Sent a test line — you should hear it now." if ok
            else "That engine is not installed — use Install, or pick pyttsx3.")

    @on(Button.Pressed, "#voice-capture")
    def _voice_capture(self) -> None:
        self._capturing_hotkey = True
        self.query_one("#voice-status", Static).update("Press the key combination…")

    def on_key(self, event) -> None:
        if not self._capturing_hotkey:
            return  # not capturing — every key reaches the Inputs as normal
        if event.key in ("ctrl", "shift", "alt", "meta", "super", "hyper"):
            return  # a bare modifier is not a hotkey; wait for the real key
        self.query_one("#f-stt_hotkey", Input).value = event.key
        self._capturing_hotkey = False
        self.query_one("#voice-status", Static).update(
            f"Record hotkey set to {event.key}. Save to apply.")
        event.stop()
        event.prevent_default()

    @on(Button.Pressed, "#voice-install-edge")
    def _voice_install_edge(self) -> None:
        self.query_one("#voice-status", Static).update(
            "Installing edge-tts…")
        self.run_worker(self._do_install_edge, thread=True)

    @on(Button.Pressed, "#voice-remove")
    def _voice_remove(self) -> None:
        self.query_one("#voice-status", Static).update("Removing the voice packages…")

        def go() -> None:
            said = voice_install.remove()
            self.app.call_from_thread(self.query_one("#voice-status", Static).update, said)

        self.run_worker(go, thread=True)

    def _do_install_edge(self) -> None:
        from litetui.voice_install import install_edge

        msg = install_edge()
        self.app.call_from_thread(
            self.query_one("#voice-status", Static).update, msg)

    def _stt_download_text(self, size: str) -> str:
        """What a press would fetch, how big, and where to."""
        from litetui import stt_backend

        if size not in stt_backend.MODELS:
            return f"{size}: not offered for download here."
        fetch, takes = voice_install.SIZES_MB['voice-stt']
        package = ("" if voice_install.resolve("faster_whisper") else
                   f" It first fetches the faster-whisper packages ({fetch} MB, {takes} MB on disk) "
                   f"into LiteTUI's own folder {voice_install.folder()}.")
        if stt_backend.model_path(size):
            return f"The model {size} is already on this PC.{package}"
        return (f"Fetches the model Systran/faster-whisper-{size} ({stt_backend.MODELS[size][1] / 1e6:.0f} MB) from "
                f"huggingface.co into {stt_backend.hub_dir()}.{package}")

    def _show_stt_download(self, size: str) -> None:
        # Looking for the package starts a Python: off the screen's thread.
        def look() -> None:
            text = self._stt_download_text(size)
            self.app.call_from_thread(self.query_one("#voice-dl-what", Static).update, text)

        self.run_worker(look, thread=True, group="stt-what", exclusive=True)

    @on(Select.Changed, "#f-stt_model")
    def _voice_stt_choice(self, event: Select.Changed) -> None:
        self._show_stt_download(str(event.value))

    @on(Button.Pressed, "#voice-dl-stt")
    def _voice_dl_stt(self) -> None:
        size = self.query_one("#f-stt_model", Select).value
        self.query_one("#voice-status", Static).update(f"Downloading {size}…")
        self.run_worker(lambda: self._do_dl_stt(size), thread=True)

    def _do_dl_stt(self, size: str) -> None:
        """Install faster-whisper into LiteTUI's voice folder unless a Python here has it already,
        then warm the model cache UNDER THAT SAME INTERPRETER."""
        from litetui import optional_python

        try:
            optional_python.invalidate()
            exe = voice_install.resolve("faster_whisper")
            if exe is None:
                voice_install.install("voice-stt", timeout=600)
                exe = voice_install.resolve("faster_whisper")
            if exe is None:
                raise RuntimeError("faster-whisper was installed but cannot be imported")
            # The download (first WhisperModel load) runs in the resolved
            # interpreter's child: same resolver as detection and live
            # transcription, and the HF cache is per-user, so the first real
            # dictation reuses it.
            from litetui import stt_backend, ttyguard

            r = ttyguard.run([exe, "-E", "-B", "-c", stt_backend.download_code(size)], timeout=1800)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "").strip()[-200:])
            msg = f"{size} ready — the mic button and record hotkey now work."
        except Exception as e:  # noqa: BLE001 - report every failure to the panel
            msg = (f"download failed: {type(e).__name__}: "
                   f"{str(e).strip()[-160:]}")
        self.app.call_from_thread(
            self.query_one("#voice-status", Static).update, msg)


class SettingsScreen(ModalScreen[Settings | None]):
    """The settings panel, as a modal. Returns the new Settings, or None.

    NOT replaced by `_ModalHost`: `app.py`'s centering rule names this class
    (`ConfirmStop, PickerScreen, HelpScreen, SettingsScreen, ...`) and several
    tests push it directly and assert on it. Bindings stay here as well as on
    the body — a ModalScreen is what has focus on the modal path — and their
    actions delegate down, so there is one implementation of each.
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False), *_SET_KEYS]

    def __init__(self, current: Settings, models: list[str] | None = None,
                 mcp_servers: list[str] | None = None,
                 loaded: list[str] | None = None, remote: bool = False,
                 *, snapshot_provider: SnapshotProvider | None = None,
                 save_patch: SavePatch | None = None,
                 runtime_apply: RuntimeApply | None = None):
        super().__init__()
        self._start = current
        self._models = models or []
        self._mcp_servers = mcp_servers or []
        self._loaded = loaded or []
        self._remote = remote
        self._snapshot_provider = snapshot_provider
        self._save_patch = save_patch
        self._runtime_apply = runtime_apply

    def compose(self) -> ComposeResult:
        yield SettingsBody(self._start, self._models, self._mcp_servers,
                           self._loaded, self._remote,
                           snapshot_provider=self._snapshot_provider,
                           save_patch=self._save_patch,
                           runtime_apply=self._runtime_apply)

    def action_save(self) -> None:
        self.query_one(SettingsBody).action_save()

    def action_cancel(self) -> None:
        self.query_one(SettingsBody).request_cancel()
