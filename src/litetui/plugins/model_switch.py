"""Model selection, backend switching, and per-model configuration.

/model /models /reconnect — moved verbatim from the chain (self -> app).
/backend /load /unload /modelcfg — the dual-backend surface: two engines
(LM Studio desktop, our own llama-server) behind one seam (llm_backend).
The connection machinery (_connect, _fetch_ctx_window, _apply_context_length)
stays app-owned; these are its command surfaces.

ModelConfigScreen lives HERE because this plugin owns it (spec ruling 6:
screens move with their owner). It mirrors LM Studio's per-model panel —
Info / Load / Inference — for BOTH backends: on llama.cpp every field drives
a real llama-server flag (proven present in the installed build by the flag
census); on LM Studio only what the SDK can script is editable and the rest
says so instead of pretending. A control that lies is worse than one that is
visibly disabled — the settings screen's doctrine, inherited whole.
"""
from __future__ import annotations

from litetui.steady_input import HostedInput

import asyncio
import difflib
import json
import re
import shutil
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from textual.binding import Binding
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Label, Select, Static, Switch, TabbedContent, TabPane

from litetui import settings_runtime
from litetui import cline_backend
from litetui import context_choice
from litetui import engine_autostart, engine_detect, engine_words
from litetui import last_used
from litetui import free_tier
from litetui import llm_backend
from litetui import model_transport
from litetui import paths  # noqa: F401 — path anchors come from ONE home (plugin rule)
from litetui import settings as settings_mod
from litetui.picker import pick
from litetui.plugins import PluginManifest
from litetui.literal_display import literal_options
from litetui.side_panel import SwapButton, close_dialog, present_dialog


if TYPE_CHECKING:
    from litetui.app import LiteTUI


# ── /model /models /reconnect (bodies verbatim, rows now source-tagged) ──────

def _row_label(app, m: str) -> str:
    row = app.model_rows.get(m)
    tag = ""
    if row is not None:
        status = "ready" if getattr(getattr(app, "backend", None), "remote", False) else "loaded"
        tag = f"  · {row.source}" + (f"  · {status}" if row.loaded else "")
    return ("▸ " if m == app.model_id else "  ") + m + tag


def _retire_cli_model(app, target: str) -> None:
    retire = getattr(app, "retire_cli_model", None)
    if retire is not None:
        retire(target)
    else:
        # Compatibility for lightweight host/test adapters predating the seam.
        app._cli_initial_model = None
        app._user_model_choice = target


def switch_model(app, target: str) -> bool:
    """Switch through the same effects as ``/model`` and the RPC host.

    A host-side picker is another entrance to LiteTUI's existing control, not a
    parallel assignment: header/context/thinking refresh and the explicit local
    context apply must remain identical whichever surface chose the model.
    """
    if target not in app.available_models:
        return False
    # model_id remembers this conversation's choice; startup defaults are
    # deliberately unchanged, including when reselecting the current model.
    # This control is a newer explicit choice than the process's --model.
    unchanged = target == app.model_id
    # Publish even a same-runtime reselection: staged state may predate authority.
    # A failed owned publication must not retire the previous launch choice.
    app.model_id = target
    _retire_cli_model(app, target)
    last_used.record(app)
    if unchanged:
        return True
    app._model_thinking_levels = None
    from litetui import thinking_probe

    thinking_probe.clear_cache(target)
    app.update_header()
    app.fetch_context_window()
    app.system_message(f"Switched to: {app.model_id}")
    # An explicit switch is an explicit act — the thing the no-load-on-connect
    # rule asks for. Boot still loads nothing.
    app.apply_context_length()
    if app.backend.name == "lmstudio":
        app._probe_thinking()
    if callable(getattr(app.backend, "effort_scale", None)) and hasattr(app, "_discover_effort_scale"):
        app._discover_effort_scale()       # T1398: the new model's own scale
    app._rpc_emit_model_state()
    return True


def _empty_state_hint(app) -> str:
    """What THIS backend wants said when it has no models to offer.

    🔴 THE SITES BELOW USED TO HARDCODE "/reconnect" AND "/model first" (T860).
    On NInfer with no engine every one of those is a remedy the broken state has
    removed: /reconnect reconnects to nothing, /model needs a discovered list
    that cannot exist, /load needs a model the engine defines.

        T858 WAS A HANDLER THAT *NEEDED* THE MISSING THING. THIS IS A HANDLER
        THAT *RECOMMENDS* IT. One root — the message was written for the state
        where the backend works.

    Asked of the backend by `getattr`, not added to a base class: a backend that
    says nothing keeps today's words exactly, which is what stops this being a
    global find-and-replace.
    """
    return backend_hint(app.backend)


# 🔴 T889. The BODY of this helper moved to `litetui.llm_backend.backend_hint`:
# app.py must reach it without importing a plugin module (test_plugin_dogfood
# gates exactly that), and the backend layer is the home it belongs in. This
# alias keeps `model_switch.backend_hint` resolvable — so `_empty_state_hint`
# below stays verbatim and any caller still naming it here is unaffected.
backend_hint = llm_backend.backend_hint


def _ninfer_artifact_rows(app) -> list[tuple[str, str]]:
    from litetui import basalt_engine
    from litetui.ninfer_engine import (
        artifact_model_type, in_default_artifacts_dir, list_ninfer_artifacts, model_defaults_path,
        read_artifact_directory)

    chosen = str(getattr(app.settings, "ninfer_artifact", "") or "").strip()
    rows = []
    # Ryan 2026-11-24: Inkling has one entry in /model, the Basalt pack. While Basalt holds one, NInfer's
    # Inkling artifacts are not offered (no file is touched; ninfer_artifact still starts one that is set).
    basalt_is_inkling = basalt_engine.has_inkling_pack(app.settings)
    for path in list_ninfer_artifacts():
        if basalt_is_inkling and artifact_model_type(read_artifact_directory(path)) == basalt_engine.INKLING_ARCH:
            continue
        mark = "  · current" if chosen and Path(chosen) == path else ""
        size = ""
        try:
            size = f"  · {path.stat().st_size / 1_000_000_000:.1f} GB"
        except OSError:
            pass
        # T0839: artifacts outside the default folder show where they live, and a model with its
        # own defaults file is flagged so "why did it start with those flags" has an answer here.
        where = "" if in_default_artifacts_dir(path) else f"  · {path.parent}"
        defaults = "  · defaults" if model_defaults_path(path).is_file() else ""
        rows.append((str(path), f"{path.stem}{size}{defaults}{where}{mark}"))
    return rows


def _record_engine_pick(app, model: str) -> None:
    """An engine backend's /model pick shows at once (Ryan, 2026-12-04: *"i want the header to change right
    away"*): the header names it with the engine's state (`App._header_model_label`), and an owned seat
    publishes it as its chosen model, so the registry stops naming the old one. Nothing loads: /model still
    only chooses (T1311, "Send auto-starts", not "Pick = serve"); `model_id` stays the model the engine
    SERVES until the next start connects, so the autostart and send checks read what is really there."""
    app._engine_pick = (getattr(app.backend, "name", ""), model)
    _retire_cli_model(app, model)           # the next connect selects it once the engine serves it
    remember = getattr(app, "_remember_for_this_convo", None)
    if remember is not None and getattr(app, "_agent_session", None) is not None:
        remember("model", model)
    last_used.record(app)
    _refresh_header(app)


def pick_engine_model(app, slug: str) -> bool:
    """A host's pick of an engine model (NInfer, Strata, Xolotl, Basalt) that the engine is not
    serving: choose the file the next start serves, exactly as /model's engine picker does, without
    its context question (the saved context for that model applies). Nothing starts here; the next
    send starts the engine (T1311). False when the backend is not an engine or no file has `slug`."""
    import dataclasses

    from litetui.model_catalog import ENGINE_BACKENDS, config_field, resolve_engine_model

    backend = getattr(getattr(app, "backend", None), "name", "")
    if backend not in ENGINE_BACKENDS:
        return False
    path = resolve_engine_model(app.settings, backend, slug)
    if path is None:
        return False
    candidate = dataclasses.replace(app.settings, **{config_field(backend): str(path)})
    if getattr(app, "convo_dir", None) is None:
        app.settings = candidate            # instance-only until a conversation exists
        if callable(getattr(app.backend, "set_settings", None)):
            app.backend.set_settings(candidate)
    else:
        app._on_settings_saved(candidate)
        result = getattr(app, "_settings_save_result", None)
        if result is not None and any(not p.saved for p in result.persistence):
            return False
    _record_engine_pick(app, path.stem.removeprefix("strata-"))
    emit = getattr(app, "_rpc_emit_model_state", None)
    if callable(emit):
        emit()
    return True


def _typed_row(app, rows, typed: str | None, label: str) -> str | None:
    """The row whose model name is `typed` (case-insensitive), or None. A name that matches no row is
    said, and the picker opens instead (the /load rule: a typo shows the choice, it does not fail)."""
    if not typed:
        return None
    for value, _shown in rows:
        if Path(value).stem.removeprefix("strata-").lower() == typed.strip().lower():
            return value
    app.system_message(f"No {label} model named {typed.strip()!r} — pick one:")
    return None


def _pick_ninfer_artifact(app, then=None, typed: str | None = None) -> None:
    """`/model` on NInfer: choose the FILE the next engine will serve.

    `then` runs after the choice is saved (`/load` passes the engine start); `typed` skips the picker
    for a name that matches one artifact.

    ⬜ THE MODEL IS THE ARTIFACT HERE, and that is not a wording difference. One
    artifact per process, chosen before the engine starts, so there is no server
    list to show and no load to perform. the user had three `.ninfer` files on disk,
    `ninfer_artifact()` refuses to guess between them (rightly), and no command
    in the TUI could make the choice — the only door was typing a path into
    /settings. This is that door, on the surface he already reaches for.
    """
    rows = _ninfer_artifact_rows(app)
    if not rows:
        from litetui.ninfer_engine import artifacts_dir
        app.system_message(
            f"No .ninfer artifacts in {artifacts_dir()} — LiteSuite's Model Hub "
            "pulls them, or set ninfer_artifact in /settings."
        )
        return

    def _picked(choice: str | None) -> None:
        if not choice:
            return
        # The artifact is the model here; ask what context to serve it at (Ryan 2026-10-24).
        context_choice.ask(app, "ninfer", Path(choice).stem, lambda tokens: _apply(choice, tokens))

    def _apply(choice: str, tokens: int | None) -> None:
        import dataclasses
        candidate = dataclasses.replace(app.settings, ninfer_artifact=choice)
        if tokens:
            candidate = context_choice.settings_after(candidate, "ninfer", Path(choice).stem, tokens)
        if getattr(app, 'convo_dir', None) is None:
            # No conversation yet: do not let /settings' global fallback turn
            # this instance-only /model choice into a startup preference.
            app.settings = candidate
        else:
            app._on_settings_saved(candidate)
            result = getattr(app, '_settings_save_result', None)
            if result is not None and any(not p.saved for p in result.persistence):
                return
        _record_engine_pick(app, Path(choice).stem)
        at = f" at {tokens:,} tokens of context" if tokens else ""
        app.system_message(
            f"NInfer artifact set to {Path(choice).stem}{at} — "
            + ("loading it now." if then is not None else "/engine start to serve it.")
        )
        if then is not None:
            then()

    match = _typed_row(app, rows, typed, "NInfer")
    if match is not None:
        _picked(match)
        return
    pick(app, "Select a NInfer artifact (" + ("loaded when picked)" if then is not None
                                              else "served on the next /engine start)"),
         rows, _picked,
         current=str(getattr(app.settings, "ninfer_artifact", "") or ""))


def _pick_server_config(app, then=None, typed: str | None = None) -> None:
    """`/model` on Strata or Xolotl: choose the prepared model the next engine will serve.

    `then` runs after the choice is saved (`/load` passes the engine start); `typed` skips the picker
    for a name that matches one model.

    The same door as `_pick_ninfer_artifact`, for the same reason: one model per process,
    chosen before the server starts. Here the choice is a `strata-<model>.json` in the
    install — Strata's setup (and Xolotl's, a Strata fork) writes one per prepared model.
    Which install, and which setting it saves, is the backend's (`_engine`, `_setting_prefix`).
    """
    backend = app.backend
    eng, field, label = backend._engine, f"{backend._setting_prefix}_config", backend.label
    chosen = str(getattr(app.settings, field, "") or "").strip()
    current = eng.chosen_config(app.settings) if chosen else None
    rows = []
    for path in eng.list_configs(app.settings):
        ctx = eng.config_context(eng.read_config(path))
        size = f"  · {ctx:,} context" if ctx else ""
        mark = "  · current" if current == path else ""
        rows.append((str(path), f"{path.stem.removeprefix('strata-')}{size}{mark}"))
    if not rows:
        if backend.name == "basalt":
            _no_basalt_model(app)
            return
        app.system_message(
            f"No prepared {label} models in {eng.install_root(app.settings)} — {backend._install_where}, "
            f"or set {backend._setting_prefix}_root in /settings."
        )
        return

    def _picked(choice: str | None) -> None:
        if not choice:
            return
        model = Path(choice).stem.removeprefix('strata-')
        # The config is the model here; ask what context to serve it at (Ryan 2026-10-24).
        context_choice.ask(app, backend.name, model, lambda tokens: _apply(choice, model, tokens))

    def _apply(choice: str, model: str, tokens: int | None) -> None:
        import dataclasses
        candidate = dataclasses.replace(app.settings, **{field: choice})
        if tokens:
            candidate = context_choice.settings_after(candidate, backend.name, model, tokens)
        if getattr(app, 'convo_dir', None) is None:
            app.settings = candidate        # instance-only, as for the NInfer artifact
            if callable(getattr(app.backend, "set_settings", None)):
                app.backend.set_settings(candidate)     # the scale below reads the backend's settings
        else:
            app._on_settings_saved(candidate)
            result = getattr(app, '_settings_save_result', None)
            if result is not None and any(not p.saved for p in result.persistence):
                return
        _record_engine_pick(app, model)
        at = f" at {tokens:,} tokens of context" if tokens else ""
        note = getattr(eng, "context_note", None)      # an engine that lowers the number to the model's own limit
        lowered = note(candidate) if note else None
        app.system_message(
            f"{label} model set to {model}{'' if lowered else at} — "
            + ("loading it now." if then is not None else "/engine start to serve it.")
            + (f" {lowered}" if lowered else "")
        )
        if callable(getattr(app.backend, "effort_scale", None)) and hasattr(app, "_discover_effort_scale"):
            # T1430: the chosen pack's own template, before any server runs (/think shows its numbers now).
            app._discover_effort_scale(fresh=True)
        if then is not None:
            then()
        elif backend.name == "basalt":
            _offer_basalt(app)             # a model no installed Basalt runs: said now, not at the send

    match = _typed_row(app, rows, typed, label)
    if match is not None:
        _picked(match)
        return
    pick(app, f"Select a {label} model (" + ("loaded when picked)" if then is not None
                                            else "served on the next /engine start)"),
         rows, _picked, current=str(current or chosen))


def _offer_basalt(app, need: str | None = None) -> None:
    """Offer the install or update the chosen Basalt model needs, if it needs one."""
    from litetui import basalt_installs, basalt_offer

    lacking = basalt_installs.need(app.settings)
    if lacking is None and need is None:
        return
    if lacking is not None:
        app.system_message(str(lacking))
    if not basalt_offer.person(app):
        return
    app.run_worker(basalt_offer.offer(app, lacking.need if lacking else need, lacking.root if lacking else None),
                   exclusive=False, name="basalt-install")


def _no_basalt_model(app) -> None:
    from litetui import basalt_installs

    folder = basalt_installs.models_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)      # so there is a folder to drop the file into
    except OSError:
        pass
    app.system_message(f"No Basalt models on this PC yet. Save a .basalt model file into {folder}, then /model. "
                       "Ready-made ones: https://huggingface.co/jesdga")
    _offer_basalt(app)


def _choose_model(app, target: str) -> None:
    """The human door of /model (typed name or number, and the picker): ask which context length to run the
    model at, remember it for this model and make it the backend's main setting, then switch.

    `switch_model` stays the door the RPC hosts use and asks nothing; it applies whatever the settings now say.
    """
    backend = getattr(app.backend, "name", "")

    def _go(tokens: int | None) -> None:
        previous = app.settings
        changed = False
        if tokens:
            candidate = context_choice.settings_after(previous, backend, target, tokens)
            key = context_choice.main_key(backend)
            changed = getattr(previous, key, None) != tokens
            try:
                if getattr(app, "convo_dir", None) is not None:
                    settings_runtime.persist_or_raise(app, candidate, baseline=previous)
            except OSError as exc:
                app.system_message(f"Context length not saved ({exc}); using it for this session only.")
            app.settings = candidate
            set_settings = getattr(app.backend, "set_settings", None)
            if set_settings is not None:
                set_settings(candidate)
        unchanged_model = target == app.model_id
        switch_model(app, target)
        if tokens and (reload or (changed and unchanged_model)):
            # The box said another number loads it again, also when the setting already held that number or
            # the model has more room than asked. Re-picking the active model needs it said explicitly too.
            app.apply_context_length(force=True)

    reload = (context_choice.loaded_window(app, backend, target) is not None
              and not getattr(app.backend, "attached", False))
    context_choice.ask(app, backend, target, _go)


def _refused_blank(app) -> bool:
    """A blank window's backend is a placeholder: nothing may be asked of it."""
    if not last_used.unchosen(app):
        return False
    app.system_message(last_used.blank_words(app))
    return True


def _cmd_model(app, name: str, arg: str) -> None:
    if _refused_blank(app):
        return
    if not arg and getattr(app.backend, "name", "") == "ninfer":
        _pick_ninfer_artifact(app)
        return
    if not arg and getattr(app.backend, "name", "") in ("strata", "xolotl", "basalt"):
        _pick_server_config(app)
        return
    if arg:
        # Switch by number or name
        if arg.isdigit():
            idx = int(arg) - 1
            if 0 <= idx < len(app.available_models):
                _choose_model(app, app.available_models[idx])
            else:
                app.system_message(f"Invalid number. Use 1-{len(app.available_models)}")
        elif arg in app.available_models:
            _choose_model(app, arg)
        else:
            app.system_message(f"Model not found: {arg}")
    elif not app.available_models:
        app.system_message(f"No models discovered — {_empty_state_hint(app)}")
    else:
        # Clickable picker. `/model <n>` and `/model <name>` are handled
        # above and still work, so scripting and muscle memory survive.
        rows = [(m, _row_label(app, m)) for m in app.available_models]
        pick(app, "Select a model", rows, app.on_model_picked, current=app.model_id)


def _cmd_reconnect(app, name: str, arg: str) -> None:
    if _refused_blank(app):
        return
    if getattr(app, '_chat_running', lambda: False)():
        app.system_message('Finish or stop the current turn before reconnecting.')
        return
    settings_runtime.prepare_reconnect(app)
    app.connect()


# ── /backend ─────────────────────────────────────────────────────────────────

def _then_pick_model(app, worker=None) -> None:
    """After /backend, that backend's model picker (Ryan, 2026-12-04, audit page: "after doing /backend and
    selecting the backend it should show the models and let me set the model automatically still allowing
    /model on its own to override"). It is /model's own door, opened once the reconnect has listed the models;
    /model alone is unchanged. Not for a headless child: there is no one to pick."""
    import asyncio

    if getattr(app, "_rpc", False):
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return                              # no UI loop running: nothing can show a picker
    # This opens the list: the reconnect must not open a second one over or under it.
    app._unchosen_picker_offered = True

    async def _go() -> None:
        await await_reconnect(worker)
        _cmd_model(app, "/model", "")

    app.run_worker(_go(), exclusive=False, name="backend-then-model")


def _switch_backend(app, choice: str, *, make_default: bool = False, then_pick: bool = False,
                    llama_checked: bool = False) -> None:
    if getattr(app, "_chat_running", lambda: False)():
        app.system_message("Finish or stop the current turn before switching backends.")
        return
    if (choice == app.backend.name and not getattr(app, '_resume_backend_error', None)
            and not last_used.unchosen(app)):
        if make_default:
            settings_runtime.save_selection_defaults(backend=choice, backend_chosen=True)
        app.system_message(f"Already on {choice}")
        if then_pick:
            _then_pick_model(app)
        return
    if choice == "llamacpp" and not llama_checked and _asks_for_llama_server(app):
        app.run_worker(_choose_llama_server(app, make_default=make_default, then_pick=then_pick),
                       exclusive=True, group="llama-program", name="choose-llama-server")
        return
    # The SEQUENCE moved to `App.apply_backend_change` so /settings could reach
    # it too — saving a changed `backend` used to write settings.json and stop
    # there, leaving the app on the old engine (the user, 2026-09-18). It could not
    # live here and be called from app.py: app.py may not import a plugin
    # module, which `test_app_never_imports_a_plugin_module` enforces.
    # The guards above stay here, where the user typed the command.
    worker = app.apply_backend_change(choice)
    if make_default and app.backend.name == choice:
        settings_runtime.save_selection_defaults(backend=choice, backend_chosen=True)
    if then_pick and app.backend.name == choice:
        _then_pick_model(app, worker)


def _asks_for_llama_server(app) -> bool:
    """A person picked llama.cpp and LiteTUI knows no llama-server program: a dialog can answer that."""
    # Only on a screen somebody is looking at: a dialog needs a running app and a person.
    if getattr(app, "_rpc", False) or not getattr(app, "is_running", True) or getattr(app, "is_headless", True):
        return False
    try:
        return not llm_backend.llama_available(app.settings)
    except llm_backend.BackendError:
        return True  # the chosen program is gone


async def _choose_llama_server(app, *, make_default: bool, then_pick: bool) -> None:
    """Switch straight away when a server is already running; else ask for the program with the system's dialog."""
    import dataclasses

    from litetui import path_field

    def switch() -> None:
        _switch_backend(app, "llamacpp", make_default=make_default, then_pick=then_pick, llama_checked=True)

    if await asyncio.to_thread(engine_detect.llama_cpp, app.settings) is not None:
        switch()
        return
    app.system_message(f"llama.cpp is not on this PC yet. Choose llama-server, from {engine_detect.LLAMA_SITE}.")
    try:
        chosen = await asyncio.to_thread(path_field.choose, "llama_executable", "", "Choose llama-server")
    except path_field.NoDialog:
        app.system_message("This Python has no file dialog: type the path in /settings, Model tab.")
        return
    if not chosen:
        return
    wrong = path_field.problem("llama_executable", chosen)
    if wrong:
        app.system_message(wrong)
        return
    candidate = dataclasses.replace(app.settings, llama_executable=chosen)
    if getattr(app, "convo_dir", None) is None:
        app.settings = candidate
    else:
        app._on_settings_saved(candidate)
    switch()


def _ninfer_mark(app) -> str:
    from litetui import ninfer_engine
    from litetui.ninfer_backend import discover_ninfer_host
    reg = str(getattr(app.settings, "ninfer_host", "") or "").strip() or discover_ninfer_host()
    if reg:
        return f"engine registered at {reg}"
    return ("installed — /engine start" if ninfer_engine.effective_executable(app.settings).is_file()
            else "not installed — LiteSuite's Model Hub installs it")


def _strata_mark(app) -> str:
    from litetui import strata_engine
    from litetui.strata_backend import StrataBackend

    host = strata_engine.default_host(app.settings)
    if StrataBackend._health_state(host, timeout=0.5) is not None:
        return f"server answering at {host}"
    root = strata_engine.strata_root(app.settings)
    if not strata_engine.server_python(root).is_file():
        return "not installed — LiteSuite's Model Hub installs it"
    count = len(strata_engine.list_strata_configs(app.settings))
    if not count:
        return "installed, no model downloaded"
    return f"installed, {count} model{'' if count == 1 else 's'} — /engine start"


def _xolotl_mark(app) -> str:
    from litetui import xolotl_engine
    from litetui.xolotl_backend import XolotlBackend

    host = xolotl_engine.default_host(app.settings)
    if XolotlBackend._health_state(host, timeout=0.5) is not None:
        return f"server answering at {host}"
    root = xolotl_engine.xolotl_root(app.settings)
    if not xolotl_engine.server_python(root).is_file():
        return "not installed — choose its folder in /settings, Xolotl tab"
    count = len(xolotl_engine.list_xolotl_configs(app.settings))
    if not count:
        return "installed, no model configured"
    return f"installed, {count} model{'' if count == 1 else 's'} — /engine start"


def _basalt_mark(app) -> str:
    from litetui import basalt_engine
    from litetui.basalt_backend import BasaltBackend

    host = basalt_engine.default_host(app.settings)
    if BasaltBackend._health_state(host, timeout=0.5) is not None:
        return f"server answering at {host}"
    root = basalt_engine.basalt_root(app.settings)
    if not basalt_engine.engine_exe(root).is_file() or not basalt_engine.server_python(root).is_file():
        return "not installed — /engine install"
    count = len(basalt_engine.list_packs(app.settings))
    if not count:
        return "installed, no model yet — /model says where to put one"
    return f"installed, {count} model{'' if count == 1 else 's'} — /engine start"


def _claude_mark() -> str:
    """Readiness without starting the CLI: SDK importable + subscription login."""
    import importlib.util

    if importlib.util.find_spec("claude_agent_sdk") is None:
        return "needs an add-on: pip install litetui[claude]"
    return model_transport.auth_status("claude")


def _set_lanes(app, raw: str) -> str:
    """`/engine lanes N` — the --max-concurrency of the NEXT start (T892).

    THE USER, 2026-09-18 13:4x (liteask a-f30ad840): *"during the slash engine cmd in
    litetui ... we need to be able to set this"*. Saved to settings, the same field
    the NInfer tab edits; a running engine keeps its lanes until restarted, and the
    reply says which it has. Out of range is refused with the range, not clamped:
    the user typed a number and should learn the legal ones.
    """
    from litetui import ninfer_engine

    lo, hi = ninfer_engine.NINFER_CONCURRENCY_RANGE
    if not raw.isdigit() or not lo <= int(raw) <= hi:
        return (f"/engine lanes N — N is {lo}..{hi}: requests the engine decodes together "
                "(its --max-concurrency). They share the --max-context KV pool.")
    s = app.settings
    s.ninfer_max_concurrency = int(raw)
    settings_runtime.persist_or_raise(app, s)
    running = getattr(app.backend, "engine_concurrency", lambda: None)()
    tail = f"; the running engine has {running}" if running else ""
    return (f"NInfer lanes set to {raw} — applies on the next /engine start (/engine restart applies it now){tail}. "
            "Lanes share the --max-context KV pool: no extra VRAM to speak of, less context each under load."
            + ninfer_engine.lanes_note(s, int(raw)))


VRAM_USAGE = ("/engine vram N — keep N MiB of VRAM free for other programs (the UE editor, an agent); "
              "/engine vram full — give Basalt the whole card back. Needs Settings > Basalt > "
              "'Lend VRAM without a restart' on (then /engine restart once).")


def _lend_vram(app, backend, raw: str) -> None:
    """`/engine vram N|full` — Basalt's POST /v1/vram, off the loop (Ryan 2026-12-12: "cap the vram on
    basalt for when i want to use the agent and the ue5 editor ... obv it will be slower")."""
    import asyncio

    from litetui import basalt_engine

    word = raw.strip().lower().replace(",", "")
    if word in ("full", "all", "off", "reset", "none"):
        reserve = None
    elif word.isdigit() and int(word) >= basalt_engine.VRAM_RESERVE_FLOOR_MIB:
        reserve = int(word)
    else:
        app.system_message(VRAM_USAGE)
        return

    async def _go() -> None:
        app.system_message(await asyncio.to_thread(backend.lend_vram, reserve))

    app.run_worker(_go(), exclusive=False, name="basalt-vram")


def _cmd_engine(app, name: str, arg: str) -> None:
    """/engine start [N]|stop|restart|status|lanes N — the NInfer, Strata or Xolotl process LiteTUI may own."""
    if _refused_blank(app):
        return
    backend = app.backend
    if getattr(backend, "name", "") not in llm_backend.ENGINE_BACKENDS:
        from litetui import gpu_gate
        # T893: NInfer is never named on a box that is not an RTX 5090.
        if gpu_gate.is_rtx_5090():
            app.system_message("/engine drives the NInfer, Strata, Xolotl or Basalt backend — /backend ninfer, "
                               "/backend strata, /backend xolotl or /backend basalt first.")
        else:
            app.system_message("/engine drives the Strata, Xolotl or Basalt backend — /backend strata, "
                               "/backend xolotl or /backend basalt first.")
        return
    is_ninfer = getattr(backend, "name", "") == "ninfer"
    verb, *rest = (arg.strip().lower() or "status").split()
    if verb == "status":
        app.system_message(backend.engine_status())
        return
    if verb == "stop":
        # Off-loop: stop_engine() blocks for seconds (terminate + drain proof). Claim the
        # stop synchronously FIRST (rejects a double stop and an in-flight start), then hand
        # the blocking work to agent_preparation.run_guarded: a VISIBLE Textual worker (on
        # the loop; the thread offload is await_preparation's job) whose done-callback
        # releases the claim exactly once on success, error, or a cancel before the worker's
        # first step. All scheduling/attach/fail-closed handling lives in run_guarded —
        # no duplicate helper, no stranded claim.
        import asyncio

        from litetui import agent_preparation

        if not backend.begin_stop():
            # T1311 (Ryan: "slash engine stop wouldnt even kill it"): a start still waiting
            # for its engine is ENDED — its own thread tree-kills what it spawned and the
            # start's worker reports the proof. Only a stop already running is "busy".
            if getattr(backend, "cancel_start", lambda: False)():
                app.system_message(f"Stopping the {getattr(backend, 'label', 'NInfer')} engine that is still "
                                   "starting — its process is killed now.")
                return
            app.system_message(f"{getattr(backend, 'label', 'NInfer')} engine is busy (a stop is already running) — try again shortly.")
            return

        async def _stop_work(target=backend):
            try:
                app.system_message(await _stop_and_say(app, target))
            except asyncio.CancelledError:
                raise                       # await_preparation already joined the thread
            except Exception as exc:        # noqa: BLE001 - don't crash the loop; type-only
                app.system_message(f"engine stop failed: {type(exc).__name__}")

        agent_preparation.run_guarded(app, _stop_work(), group="ninfer-engine-stop",
                                      cleanup=backend.end_stop, report=_stop_report(app))
        return
    if verb == "restart":
        _restart(app, backend)
        return
    if verb in ("lanes", "concurrency") and is_ninfer:
        app.system_message(_set_lanes(app, rest[0] if rest else ""))
        return
    if verb == "vram" and getattr(backend, "name", "") == "basalt":
        _lend_vram(app, backend, rest[0] if rest else "")
        return
    if verb in ("install", "update") and getattr(backend, "name", "") == "basalt":
        _offer_basalt(app, "update")
        return
    if verb != "start":
        if is_ninfer:
            usage = "/engine start [lanes] | stop | restart | status | lanes N"
        elif getattr(backend, "name", "") == "basalt":
            usage = "/engine start | stop | restart | status | install | update | vram N|full"
        else:
            usage = "/engine start | stop | restart | status"
        app.system_message(usage)
        return
    if rest and is_ninfer:
        # `/engine start 4` — set the lanes, then start with them.
        said = _set_lanes(app, rest[0])
        app.system_message(said)
        if said.startswith("/engine"):
            return
    if getattr(app, "_chat_running", lambda: False)():
        app.system_message("Finish or stop the current turn before starting the engine.")
        return
    # 🔴 T865. This line used to be printed HERE, before the await. Five
    # conditions refuse inside start() — an engine already registered, one still
    # loading, a full card, no exe, no artifact — so on every one of them the
    # user read a promise and then its contradiction:
    #
    #     Starting ninfer-serve — weights take about ten seconds…
    #     ninfer-serve not installed at C:\… — install it from…
    #
    # Both sentences are correct alone and the end state is right, which is why
    # no test saw it; what was wrong is the ORDER A PERSON READS THEM IN, and
    # only Sentinel driving the exe-missing arm found it. The launcher calls this
    # back immediately before the spawn, from its worker thread.
    app.run_worker(start_and_connect(app, backend), exclusive=False, name="ninfer-engine-start")


async def await_reconnect(worker) -> None:
    """Wait for a `connect()` worker to finish (a test double returns None)."""
    wait = getattr(worker, "wait", None)
    if wait is not None:
        try:
            await wait()
        except Exception:  # noqa: BLE001 - a failed/cancelled reconnect said its own words
            pass


async def start_and_connect(app, backend) -> bool:
    """Start the engine, say how the load is going, reconnect, and only then let any message
    typed meanwhile go. True once it started.

    The ONE start that /engine start, /engine restart and a send that auto-starts all use
    (T1311). It is also the waiter: a send typed while it loads queues behind it
    (`engine_autostart.begin`) and is sent or given back when it settles — never a second
    start (Prefix review cda5cb84).
    """
    engine_autostart.begin(app)
    try:
        return await _start_then_reconnect(app, backend)
    finally:
        engine_autostart.settle(app, backend)


async def _start_then_reconnect(app, backend) -> bool:
    def _starting() -> None:
        app.call_from_thread(
            app.system_message,
            getattr(backend, "start_notice", "Starting ninfer-serve — weights take about ten seconds…"))

    def _progress(line: str) -> None:
        # Sentinel's constraint for T1311: show the weight load (Edge0 reads 58 GB).
        # T1339: a status ("Loading weights 20.8 GiB"), not the engine's own log line.
        app.call_from_thread(app.system_message,
                             f"{getattr(backend, 'label', 'engine')}: {engine_words.plain_progress(line)}")

    # The header says "loading" for the whole start, then the connect names what the engine serves.
    app._engine_loading = True
    _refresh_header(app)
    try:
        try:
            try:
                msg = await backend.start_engine(notice=_starting, progress=_progress)
            except llm_backend.BackendError as e:
                from litetui import basalt_installs, basalt_offer

                # Something LiteTUI can install is missing: ask, install, and go on with the start.
                if not (isinstance(e, basalt_installs.EngineNeeded) and basalt_offer.person(app)):
                    raise
                app.system_message(str(e))
                if not await basalt_offer.offer(app, e.need, e.root):
                    return False
                msg = await backend.start_engine(notice=_starting, progress=_progress)
        except llm_backend.BackendError as e:
            engine_autostart.remember_failure(app, e)      # T1338: a repeat of this exact start is declined
            app.system_message(str(e))
            return False
        engine_autostart.forget_failure(app)
        app.system_message(msg)
        await await_reconnect(app.connect())
        app._engine_pick = None             # the engine now serves the chosen settings; model_id names it
        return True
    finally:
        app._engine_loading = False
        _refresh_header(app)


def _refresh_header(app) -> None:
    update = getattr(app, "update_header", None)
    if update is not None:
        update()


async def _stop_and_say(app, target) -> str:
    """The stop half of /engine stop and /engine restart: save the prompt cache while the
    engine is still up (T1306-E), then stop it off-loop. Returns the stop's sentence."""
    from litetui import agent_preparation, prefix_persist

    persist = prefix_persist.for_backend(target)
    if persist is not None and persist.wants_save():
        app.system_message("Saving the conversation cache before the stop…")
        said = await prefix_persist.save_before_stop(app, target)
        if said:
            app.system_message(said)
    return await agent_preparation.await_preparation(target.stop_engine)


def _stop_report(app):
    def _report(e):
        # run_guarded fails closed when it cannot schedule the worker (e set) or when
        # the worker's task cannot be observed/attached (e None); the claim is already
        # released either way, so say why the stop did not proceed.
        if e is None:
            app.system_message("engine stop could not be tracked — released the stop claim; try again.")
        else:
            app.system_message(f"could not start the engine-stop worker: {type(e).__name__}")
    return _report


def _restart(app, backend) -> None:
    """`/engine restart` — stop the engine this LiteTUI started, then start it again on the
    CURRENT settings, so a changed context, lanes or flag is picked up (T1311).

    Ryan, 2026-11-14: *"theres no slash engine restart"*; his pick: "Stop, then start with the
    current model and settings". An engine LiteTUI did not start is refused in words: its
    owner holds its approval and its VRAM. With nothing running it simply starts.
    """
    import asyncio

    from litetui import agent_preparation
    from litetui.engine_lifecycle import NOTHING_RUNNING

    label = getattr(backend, "label", "NInfer")
    if getattr(app, "_chat_running", lambda: False)():
        app.system_message("Finish or stop the current turn before restarting the engine.")
        return
    if not backend.begin_stop():
        app.system_message(f"the {label} engine is starting or stopping — /engine stop ends a start; "
                           "/engine restart once it settles.")
        return

    async def _work(target=backend):
        from litetui import engine_autostart

        engine_autostart.begin(app)           # a send typed during the stop queues too
        try:
            if target._owned is None:
                # Nothing of ours to stop: ask the stop what is there (it stops nothing it
                # does not own) and start only when nothing is.
                said = await agent_preparation.await_preparation(target.stop_engine)
                if getattr(target, "last_stop_freed", False):
                    # An engine an earlier LiteTUI session started, verified and stopped
                    # (or found already gone): it was ours, so the restart goes on.
                    app.system_message(said)
                elif said != NOTHING_RUNNING:
                    app.system_message("/engine restart restarts only an engine this LiteTUI started, "
                                       f"so nothing was stopped or started: {said}")
                    return
                else:
                    app.system_message(f"No {label} engine is running — starting one.")
            else:
                app.system_message(await _stop_and_say(app, target))
                if target._owned is not None:
                    app.system_message("/engine restart did not start a new engine: the old one did not "
                                       "confirm it exited, and two would not fit. /engine stop, then /engine start.")
                    return
            target.end_stop()                # the stop half is done; the start claims its own
            await start_and_connect(app, target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - don't crash the loop; type-only
            app.system_message(f"engine restart failed: {type(exc).__name__}")
        finally:
            engine_autostart.settle(app, target)   # no-op when the start already settled

    agent_preparation.run_guarded(app, _work(), group="ninfer-engine-restart",
                                  cleanup=backend.end_stop, report=_stop_report(app))


def backend_rows(app) -> list[tuple[str, str]]:
    """(name, "Label  · readiness") for every engine /backend offers.

    ONE source for the /backend picker and the sidecar settings view
    (sidecar_settings.public_snapshot), so the two cannot disagree about
    which engines exist or whether one is ready.
    """
    lms_mark = "installed" if shutil.which("lms") else "not detected"
    llama_mark = (
        f"installed ({llm_backend.configured_build(app.settings)})"
        if llm_backend.llama_available(app.settings) else "not installed — pick this to choose llama-server"
    )
    # Rows come from THE backend list (llm_backend.BACKENDS via visible_backends,
    # which also drops NInfer off a 5090 — T893). This picker used to carry its
    # own five-row copy, and "claude" was added to BACKENDS without it, so the
    # Claude Agent backend worked when typed and never appeared here (the user
    # 2026-09-24). Only the status marks live here; a backend without one still
    # gets its row.
    marks = {
        "custom": app.settings.custom_base_url or "set URL in /settings",
        "lmstudio": lms_mark,
        "llamacpp": llama_mark,
        "ninfer": _ninfer_mark(app),
        "strata": _strata_mark(app),
        "xolotl": _xolotl_mark(app),
        "basalt": _basalt_mark(app),
        "codex": model_transport.auth_status("codex"),
        "claude": _claude_mark(),
        "cline": cline_backend.auth_status(),
        "free": free_tier.status_mark(),
    }
    rows = [
        (key, f"{label}  · {marks[key]}" if key in marks else label)
        for key, label in llm_backend.visible_backends()
    ]
    return rows


def _cmd_backend(app, name: str, arg: str) -> None:
    tokens = arg.strip().lower().split()
    make_default = "--default" in tokens
    choices = [token for token in tokens if token != "--default"]
    if len(choices) > 1 or tokens.count("--default") > 1:
        app.system_message("Usage: /backend [--default] [backend]")
        return
    choice = choices[0] if choices else ""
    if choice in llm_backend.BACKEND_NAMES or choice in model_transport.OAUTH_PROVIDERS:
        _switch_backend(app, choice, make_default=make_default, then_pick=True)
        return
    if choice:
        app.system_message(f"Unknown backend {choice!r} — {', '.join(llm_backend.BACKEND_NAMES)}")
        return
    rows = backend_rows(app)

    def _picked(choice: str | None) -> None:
        if choice:
            _switch_backend(app, choice, make_default=make_default, then_pick=True)

    title = "Select the default engine (until a model has been used)" if make_default else "Select the engine for this conversation"
    pick(app, title, rows, _picked, current=app.backend.name)


# ── /load /unload ────────────────────────────────────────────────────────────

def _row_for(app, key: str):
    """The discovered row for `key`, or None. Errors are not this caller's."""
    try:
        for row in llm_backend.scan_models(app.settings):
            if row.key == key:
                return row
    except Exception:
        pass
    return None


def _say_projector(app, key: str) -> None:
    """Name the projector a load resolved — or say why it resolved none.

    🔴 ANNOUNCED, NOT SILENT (the user's ruling, 2026-09-03, relayed by Sentinel).
    A guess that changes a model's MODALITIES must not be invisible: with a
    projector the model can read images, and without one it answers as if the
    image were not there. Both outcomes look identical at the prompt, which is
    exactly why the quiet version of this feature would be worse than none.

    Says nothing when the user set the path themselves — that is not a guess,
    and a line per load about a setting they typed is noise.
    """
    row = _row_for(app, key)
    if row is None or row.path is None:
        return
    cfg = (app.settings.llama_load_settings or {}).get(key, {})
    if llm_backend.is_no_projector(cfg.get("mmproj")):
        # ⬜ THE ONE EXPLICIT SETTING THAT STILL SPEAKS. Everything else the
        # user typed is their own and a line per load would be noise — but
        # "this vision model is loading TEXT-ONLY" is the same modality change
        # the auto-pair announcement exists for, seen from the other side. If
        # the guess must not be silent, neither must the refusal of it.
        app.system_message("vision: none (your choice)")
        return
    if "mmproj" in cfg:
        return                      # explicit: their choice, not our guess
    auto, found = llm_backend.sibling_mmproj(row.path)
    if auto:
        app.system_message(f"vision: paired {Path(auto).name} (found beside the model)")
    elif len(found) > 1:
        # ⚠️ THE COUNT IS THE REASON, so it is IN the line. "No projector" alone
        # sends someone to look for a missing file; this sends them to the one
        # decision that resolves it.
        app.system_message(
            f"vision: {len(found)} projectors beside this model — none paired, "
            f"text only. Set one in /modelcfg → Load → Vision projector: "
            + ", ".join(Path(f).name for f in found)
        )


def _notice(app, text: str):
    """A callback the backend fires from its worker thread once the work is
    certain (T873). `call_from_thread` is required: every backend announces from
    inside `asyncio.to_thread`, and Textual refuses a cross-thread write."""
    return lambda: app.call_from_thread(app.system_message, text)


#: Sentinel for `_start_load(ctx=...)`: the caller chose no context, so fall back
#: to the saved `default_context_length`. Distinct from an explicit ``None`` — the
#: /load picker's toggle OFF means "load at the server's own default".
_USE_DEFAULT = object()


#: An engine saying the card (or the PC) had no room, in the words engines use for it.
_NO_ROOM = re.compile(r"(?i)out of memory|failed to allocate|unable to allocate|cudamalloc|"
                      r"(not enough|insufficient) (video |gpu )?(v?ram|memory)")


def _start_load(app, target: str, ctx=_USE_DEFAULT) -> None:
    """Load `target`. ONE body for the typed name and the picked one.

    ``ctx``: ``_USE_DEFAULT`` uses the saved ``default_context_length``; an int or
    ``None`` (from the /load picker's context row) overrides it for this load.
    """

    async def _go() -> None:
        # 🔴 T873. "Loading {target}…" was printed HERE, before the await, and
        # llamacpp's `_load_sync` opens with `_refuse_if_attached`. On a server
        # LiteTUI adopted or one started with a single -m <gguf>, the user read
        # a promise and then its contradiction — T865's shape, one command over.
        #
        # The picker load must honour the configured context length, exactly as
        # the /model path does (set_active_model -> apply_context_length). Without
        # ctx=, LM Studio loads at the model's own default (8192) and the saved
        # "Load with context length" is silently ignored — the picker was the one
        # load path that skipped the apply the /model path has.
        want = app.settings.default_context_length if ctx is _USE_DEFAULT else ctx
        _msg = (f"Loading {target} at {want:,} tokens…" if want
                else f"Loading {target}…")
        try:
            await app.backend.load(target, ctx=want, notice=_notice(app, _msg))
        except llm_backend.BackendError as e:
            app.system_message(str(e))  # the engine's own words
            if _NO_ROOM.search(str(e)):
                pick(app, f"{target} did not fit in the memory that is free. Close what else uses it, then:",
                     [("again", "Try again"), ("no", "Not now")],
                     lambda choice: _start_load(app, target, ctx) if choice == "again" else None, current="again")
            return
        app.system_message(f"Loaded: {target}")
        _say_projector(app, target)
        # The model we just loaded becomes the active one, and the footer follows
        # it. On LM Studio (one resident model) this load EVICTS whatever was
        # active, so leaving the old model_id in place would point the
        # conversation — and the footer's context window — at a model no longer in
        # VRAM, which then reads its CEILING (262,144) instead of the window we
        # just loaded. Adopt the target and refresh: set_active_model's tail minus
        # the load we already did (no second, ctx-less load).
        from litetui import thinking_probe
        _retire_cli_model(app, target)
        app.model_id = target
        app._model_thinking_levels = None
        thinking_probe.clear_cache(target)
        app.update_header()
        app.fetch_context_window()
        if getattr(app.backend, "name", "") == "lmstudio":
            app._probe_thinking()
        if callable(getattr(app.backend, "effort_scale", None)) and hasattr(app, "_discover_effort_scale"):
            app._discover_effort_scale()   # T1398: the new model's own scale
        app._rpc_emit_model_state()

    app.run_worker(_go(), group="modelctl", exclusive=True)


def _load_rows(app, first: list[str] | None = None) -> list[tuple[str, str]]:
    """The same rows `/model` shows, optionally with some floated to the top.

    `_row_label` already carries the loaded marker, so the picker and `/model`
    cannot disagree about which model is resident — that label is the one place
    it is decided.
    """
    order = list(app.available_models)
    for m in reversed(first or []):
        if m in order:
            order.remove(m)
            order.insert(0, m)
    return [(m, _row_label(app, m)) for m in order]


def _on_load_picked(app, model_id: str | None) -> None:
    # The context row (if the picker showed one) stashed its choice on the app at
    # selection; read and clear it whichever way this resolves.
    ctx = getattr(app, "_load_ctx_override", _USE_DEFAULT)
    app._load_ctx_override = _USE_DEFAULT
    # Esc resolves with None and the callback still fires — see picker.pick.
    if model_id is None:
        return
    _start_load(app, model_id, ctx=ctx)


def _load_ctx_row(app):
    """The /load picker's context-length row: a toggle + a token count, pre-filled
    from the saved default. Built HERE so the generic picker imports no load
    widgets; `_read_load_ctx` reads it back at selection time."""
    saved = app.settings.default_context_length
    yield Horizontal(
        Switch(value=bool(saved), id="load-ctx-on"),
        Label("Load with context length", id="load-ctx-label"),
        HostedInput(value=(str(saved) if saved else ""), placeholder="e.g. 131072",
              id="load-ctx-val"),
        id="load-ctx-row",
    )


def _read_load_ctx(app, body) -> None:
    """Stash the context row's choice on the app for `_on_load_picked`.
    Toggle OFF -> None (load at the server's own default); ON + a number -> that
    many tokens; ON + blank/garbage -> None (nothing to apply)."""
    try:
        on = body.query_one("#load-ctx-on", Switch).value
        raw = body.query_one("#load-ctx-val", Input).value.strip().replace(",", "")
    except Exception:
        app._load_ctx_override = _USE_DEFAULT
        return
    if not on or not raw:
        app._load_ctx_override = None
        return
    try:
        app._load_ctx_override = int(raw)
    except ValueError:
        app._load_ctx_override = None


def _cmd_load(app, name: str, arg: str) -> None:
    if _refused_blank(app):
        return
    if getattr(app.backend, "remote", False):
        app.system_message("Remote models need no loading. Select one with /model.")
        return
    if getattr(app.backend, "name", "") in llm_backend.ENGINE_BACKENDS:
        # An engine serves ONE model per process, fixed before it starts, so there is no server-side load (T860).
        # Ryan, 2026-12-04 (audit page, load_unload = "map"): /load on an engine is the start with the chosen
        # model: pick it (or name it), its context, then the engine starts, or restarts onto it.
        if getattr(app, "_rpc", False):
            # A model load needs a person at the keyboard (the autostart rule); a headless child keeps the old words.
            app.system_message(f"{app.backend.label} serves one model per process — /model picks it, "
                               "/engine start serves it.")
            return
        picker = _pick_ninfer_artifact if app.backend.name == "ninfer" else _pick_server_config
        picker(app, then=lambda: _restart(app, app.backend), typed=arg.strip() or None)
        return

    typed = arg.strip()
    interactive = not getattr(app, "_rpc", False) and bool(app.available_models)

    if not typed:
        # 🔴 THE USER, 2026-09-10 19:4x: "/load should show the model selector so the
        # user can select the modal to load not rely on them to type it
        # perfectly." No-arg used to silently load whatever `/model` had
        # selected, which is the one outcome a user asking for a menu does not
        # want — it acts without showing them the choice they came for.
        if interactive:
            pick(
                app,
                "Load a model",
                _load_rows(app),
                partial(_on_load_picked, app),
                current=app.model_id,
                extra_factory=partial(_load_ctx_row, app),
                on_pick=partial(_read_load_ctx, app),
            )
            return
        target = app.model_id
        if not target:
            app.system_message(
                f"No model selected — {_empty_state_hint(app)}")
            return
        _start_load(app, target)
        return

    # A typed name that is not a known model is a TYPO far more often than it is
    # a model the discovery missed — which is the whole reason this card exists.
    # Opening the picker with the near matches on top answers the question the
    # error line only restated.
    #
    # ⚠️ GATED ON `app.available_models` BEING NON-EMPTY. With no discovered
    # models there is nothing to compare against and nothing to show, and
    # refusing the load would break `/load <name>` for anyone whose backend
    # lists nothing — a strictly worse failure than the typo it guards.
    if interactive and typed not in app.available_models:
        near = difflib.get_close_matches(typed, app.available_models, n=5, cutoff=0.4)
        app.system_message(f"No model named {typed!r} — pick one:")
        pick(
            app,
            "Load a model",
            _load_rows(app, first=near),
            partial(_on_load_picked, app),
            current=app.model_id,
            extra_factory=partial(_load_ctx_row, app),
            on_pick=partial(_read_load_ctx, app),
        )
        return

    _start_load(app, typed)


def _cmd_unload(app, name: str, arg: str) -> None:
    if _refused_blank(app):
        return
    if getattr(app.backend, "remote", False):
        app.system_message("Remote models do not occupy local model memory.")
        return
    if getattr(app.backend, "name", "") in llm_backend.ENGINE_BACKENDS:
        # Ryan, 2026-12-04 (audit page, load_unload = "map"): on an engine, freeing the model IS stopping
        # the process that holds it.
        _cmd_engine(app, "/engine", "stop")
        return
    target = arg.strip() or app.model_id
    if not target:
        app.system_message(f"No model selected — {_empty_state_hint(app)}")
        return

    async def _go() -> None:
        try:
            await app.backend.unload(target)
        except llm_backend.BackendError as e:
            app.system_message(str(e))
            return
        app.system_message(f"Unloaded: {target} — VRAM freed")
        if target == app.model_id:
            app.fetch_context_window()

    app.run_worker(_go(), group="modelctl", exclusive=True)


# ── /modelcfg — the per-model panel ─────────────────────────────────────────

#: Load tab rows: (cfg key, label, kind, extra). Kinds: int, float, text,
#: tri (server default / on / off), select (choices list). The cfg-key
#: vocabulary is llm_backend.FLAG_FOR — ONE table drives the screen, the
#: settings dict, and the ini generator.
_CACHE_TYPES = ["f16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0"]
_LOAD_FIELDS: list[tuple] = [
    ("ctx", "Context Length", "int", "model default"),
    ("ngl", "GPU Offload (layers)", "int", "99 = all layers"),
    ("threads", "CPU Thread Pool Size", "int", "server default"),
    ("batch", "Evaluation Batch Size", "int", "2048"),
    ("ubatch", "Physical Batch Size", "int", "512"),
    ("parallel", "Max Concurrent Predictions", "int", "1"),
    ("flash_attn", "Flash Attention", "select", ["auto", "on", "off"]),
    ("cache_k", "K Cache Quantization", "select", _CACHE_TYPES),
    ("cache_v", "V Cache Quantization", "select", _CACHE_TYPES),
    ("kv_offload", "Offload KV Cache to GPU", "tri", None),
    ("kv_unified", "Unified KV Cache", "tri", None),
    ("mlock", "Keep Model in Memory", "tri", None),
    ("mmap", "Try mmap()", "tri", None),
    ("context_shift", "Context Shift", "tri", None),
    ("cache_ram", "Prompt Cache RAM (MiB)", "int", "router default"),
    ("slot_similarity", "Slot Similarity", "float", "router default"),
    ("cache_idle_slots", "Move Idle Slots to RAM", "tri", None),
    ("n_cpu_moe", "MoE Experts on CPU (first N layers)", "int", "none (MoE models only)"),
    ("cpu_moe", "All MoE Experts on CPU", "tri", None),
    ("mmproj_offload", "Offload Vision Projector to GPU", "tri", None),
    ("seed", "Seed", "int", "random"),
    ("rope_base", "RoPE Frequency Base", "float", "auto"),
    ("rope_scale", "RoPE Frequency Scale", "float", "auto"),
    ("spec_type", "Speculative decoding", "spec-select", None),
    ("draft_model", "External draft model (path)", "text", "external draft only"),
    ("draft_max", "Max draft tokens", "int", "MTP: 3; otherwise server default"),
    ("draft_min", "Min draft tokens", "int", "0"),
    ("draft_p_min", "Draft probability", "float", "MTP: 0; otherwise server default"),
    ("mmproj", "Vision projector (mmproj path, or \"none\")", "text", "off"),
    ("chat_template_file", "Chat template file", "text", "model's own"),
]

#: Inference tab rows (override keys). Blank = inherit the global /settings
#: value; the placeholder SHOWS what is inherited so blank is never a mystery.
_INFER_FIELDS: list[tuple] = [
    ("temperature", "Temperature", "float", None),
    ("top_p", "Top P Sampling", "float", None),
    ("top_k", "Top K Sampling", "int", None),
    ("min_p", "Min P Sampling", "float", None),
    ("repeat_penalty", "Repeat Penalty", "float", None),
    ("presence_penalty", "Presence Penalty", "float", None),
    ("frequency_penalty", "Frequency Penalty", "float", None),
    ("max_tokens", "Limit Response Length (tokens)", "int", None),
    ("stop", "Stop Strings (comma-separated)", "text", None),
    # Per-model thinking level: wins over the global /think for this
    # model, blank = inherit it. A request-time knob that rides
    # extra_body — works on BOTH backends, unlike the Load tab which is
    # llama.cpp's flag world.
    ("reasoning_effort", "Thinking Level (per-model)", "select",
     ["off", "minimal", "low", "medium", "high", "xhigh"]),
]

#: LM Studio panel rows with NO llama-server equivalent — rendered as honest
#: statics, never as knobs that would accept input and change nothing.
_NA_ON_LLAMA = (
    ("Context Checkpoints", "n/a on llama.cpp — an LM Studio caching concept"),
    ("Reasoning Budget Message", "n/a in v1"),
    ("Context Overflow", "LiteTUI autocompacts instead — /settings → Compaction"),
    ("Preserve Thinking", "LiteTUI keeps reasoning out of resent history by design (context economy)"),
)


#: Declared once and installed on both the body and its screen; see
#: `scheduler_ui`'s `_CAL_KEYS` for why. `escape` is on the screen only —
#: `SidePanel` already binds it to cancel the dialog.
_MC_KEYS = [Binding("ctrl+s", "apply", "Apply", show=False)]


#: Upper bound on a typed context length. A TYPO GUARD, NOT A VRAM MODEL — and
#: the distinction is the whole design, so it is stated rather than implied.
#:
#: 🔴 A PER-MODEL MAXIMUM IS NOT AVAILABLE HERE. `ModelRow` carries no such
#: field, and the only real ceiling in the codebase — LM Studio's
#: `max_context_length`, read in `_model_info_sync` — lives behind a backend
#: round-trip that has no business inside a keypress handler. So this rejects
#: values that are ORDERS OF MAGNITUDE wrong (the walk's 819,250,000 is out by a
#: factor of ~780) and does not pretend to know what this model can hold.
#: Claiming "the max is 1048576" would be a number the code cannot stand behind.
#: 2**20 is chosen because no GGUF trains anywhere near it, so the guard cannot
#: reject a real setting — the failure it prevents is a mistyped digit, which is
#: exactly how it happened.
CTX_TYPO_CEILING = 1 << 20
CTX_FLOOR = 512


def validate_load_cfg(cfg: dict) -> None:
    """Raise `ValueError` naming the field and the reason, or return.

    ⚠️ `_collect_group` WAS NEVER GOING TO CATCH THIS. Its only numeric check is
    `int(raw)`, and "819250000" IS a valid int; its message ("is not a valid
    number") is true of the cases it catches and silent about the case that
    matters — a number that parses and is absurd. This runs AFTER it, on the
    assembled cfg, because that is the last point before the value reaches
    `settings_mod.save` and a model reload.
    """
    ctx = cfg.get("ctx")
    if ctx is not None:
        if not isinstance(ctx, int) or isinstance(ctx, bool):
            raise ValueError(f"ctx: {ctx!r} is not a whole number")
        if not (CTX_FLOOR <= ctx <= CTX_TYPO_CEILING):
            raise ValueError(
                f"ctx: {ctx:,} is not a plausible context length "
                f"(expected {CTX_FLOOR:,}–{CTX_TYPO_CEILING:,}). "
                "This is a typo guard, not your model's real maximum — "
                "a value inside the range can still be more than the GPU holds."
            )

    mmproj = cfg.get("mmproj")
    if mmproj is not None and not llm_backend.is_no_projector(mmproj):
        # 🔴 SAY WHICH CHECK FAILED, BOTH OF THEM. The walk's value was
        # "none" typed in FRONT of a path: it is neither the T245 sentinel
        # (an exact, stripped, case-insensitive match) NOR a file that exists.
        # Naming only one sends the reader to check the wrong thing.
        try:
            exists = Path(str(mmproj)).is_file()
        except OSError:
            exists = False
        if not exists:
            raise ValueError(
                f"mmproj: {mmproj!r} is neither \"none\" nor a file that exists"
            )


class ModelConfigBody(Widget):
    """Info / Load / Inference for ONE model — LM Studio's panel, in the TUI.

    Unknown keys already present in the stored dicts are PRESERVED verbatim
    on save (forward compatibility: a newer LiteTUI's setting must survive a
    round-trip through an older screen, silent data loss being the one
    forbidden outcome).

    🔴 `height: 100%` AND `#set-box` KEEPS ITS OWN `height: 88%`. That box is
    SHARED with `SettingsScreen`, which is not converted yet, so moving the
    percentage up here — the shape /help used — would have silently shortened
    the settings panel to 88% of 88%. A body that is exactly the screen is
    TRANSPARENT to every percentage inside it, which is the safer half of the
    rule and the one to reach for when a box has more than one owner.
    """

    DEFAULT_CSS = """
    ModelConfigBody { width: 100%; height: 100%; align: center middle; layout: vertical; }
    """

    BINDINGS = list(_MC_KEYS)

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key = key

    # -- compose -----------------------------------------------------------

    def _load_cfg(self) -> dict:
        return dict(self.app.settings.llama_load_settings.get(self._key, {}))

    def _infer_cfg(self) -> dict:
        return dict(self.app.settings.model_infer_overrides.get(self._key, {}))

    def _sibling_projector(self) -> tuple[str | None, list[str]]:
        """The projector auto-pairing would use for THIS model, and all found.

        Reads `app.model_rows`, which the app already holds — not a fresh scan.
        A directory walk inside `compose()` would put a filesystem crawl on the
        path that draws the panel, and this screen opens from a keypress.
        """
        row = self.app.model_rows.get(self._key)
        return llm_backend.sibling_mmproj(getattr(row, "path", None))

    def compose(self) -> ComposeResult:
        app = cast("LiteTUI", self.app)
        on_llama = app.backend.name == "llamacpp"
        # 🔴 T806 — THE LABEL WAS A TWO-WAY CHOICE IN A FOUR-BACKEND APP, so
        # every backend that was not llama.cpp was captioned "LM Studio". On
        # NInfer the Model screen said LM Studio at the top while refusing every
        # LM Studio verb underneath. Read the backend's own name instead of
        # inferring it from one comparison.
        engine_label = llm_backend.backend_label(app.backend.name)
        flags = llm_backend.configured_flags(app.settings)
        load_cfg = self._load_cfg()
        infer_cfg = self._infer_cfg()
        row = app.model_rows.get(self._key)

        with Vertical(id="set-box"):
            engine = engine_label
            yield Static(f"Model: {self._key}  ·  {engine}", id="set-title", markup=False)
            yield Static(
                "Esc cancels · Ctrl+S applies (a loaded model reloads — "
                "evicts resident weights)",
                id="set-sub",
            )
            with TabbedContent(id="mc-tabs"):
                with TabPane("Info", id="mc-info"):
                    with VerticalScroll(classes="set-scroll"):
                        if row is not None:
                            yield Static(f"Source: {row.source}", classes="set-help", markup=False)
                            if row.path:
                                yield Static(f"Path: {row.path}", classes="set-help", markup=False)
                            for extra_path in row.extra_paths:
                                yield Static(f"Also at: {extra_path}", classes="set-help", markup=False)
                            if row.modalities:
                                mods = ", ".join(row.modalities)
                                # 🔴 DECLARED vs EFFECTIVE. `row.modalities` is
                                # what the model ARCHITECTURE reports; with the
                                # projector explicitly off it cannot act on an
                                # image whatever it declares, and a panel that
                                # says "text, image" beside a setting that
                                # forbids images is a panel that lies.
                                if llm_backend.is_no_projector(
                                        load_cfg.get("mmproj")):
                                    mods += "  ->  text only (projector: none)"
                                yield Static(f"Modalities: {mods}",
                                             classes="set-help", markup=False)
                            yield Static(
                                "Loaded" if row.loaded else "Not loaded (its ctx "
                                "number, if shown, is a ceiling — not a window)",
                                classes="set-help",
                            )
                        else:
                            yield Static("Not in the current model list.", classes="set-help")

                with TabPane("Load", id="mc-load"):
                    with VerticalScroll(classes="set-scroll"):
                        if not on_llama:
                            yield Static(
                                "LM Studio manages load settings in its own Load "
                                "panel — only Context Length is scriptable from "
                                "here (applied through the SDK).",
                                classes="set-help",
                            )
                        auto_mmproj, mmproj_found = self._sibling_projector()
                        for key, label, kind, extra in _LOAD_FIELDS:
                            editable = on_llama or key == "ctx"
                            missing = not llm_backend.load_key_expressible(key, flags)
                            note = (
                                f"n/a in installed build ({llm_backend.configured_build(app.settings)})"
                                if missing else
                                ("" if editable else "LM Studio manages this")
                            )
                            if key == "spec_type":
                                # No scan on a keypress: discovery carries GGUF
                                # eligibility. Apply reads it again before save.
                                modes = llm_backend.configured_spec_types(app.settings) if on_llama else frozenset()
                                extra = []
                                if not flags or ("spec-type" in flags and "none" in modes):
                                    extra.append(("Off", "none"))
                                if "spec-type" in flags and "draft-simple" in modes and "spec-draft-model" in flags:
                                    extra.append(("External draft", "draft-simple"))
                                if "spec-type" in flags and "ngram-mod" in modes:
                                    extra.append(("N-gram lookup (opt-in)", "ngram-mod"))
                                mtp_flags = {"spec-type", "spec-draft-n-max", "spec-draft-n-min", "spec-draft-p-min"}
                                eligible = getattr(row, "nextn_predict_layers", None)
                                if "draft-mtp" in modes and mtp_flags <= flags and type(eligible) is int and eligible > 0:
                                    extra.append(("Embedded MTP", "draft-mtp"))
                                current = load_cfg.get(key)
                                if current and current not in {value for _, value in extra}:
                                    extra.append((f"{current} (unavailable; change or clear)", current))
                                missing = False  # keep recovery to unset/Off available
                                if on_llama:
                                    note = ("Unset keeps legacy draft settings, and turns embedded MTP on by itself "
                                            "for a GGUF with nextn heads when no draft setting is chosen. "
                                            "Off suppresses all draft flags. "
                                            "MTP ignores the external path; needs binary support and GGUF nextn heads.")
                            if (key in ("cache_k", "cache_v", "flash_attn") and on_llama and not missing
                                    and getattr(app.settings, "llama_default_kv_quant", False)
                                    and all(load_cfg.get(k) is None
                                            for k in ("cache_k", "cache_v", "flash_attn"))):
                                note = note or (
                                    "all three unset: LiteTUI uses q8_0 K and V with flash attention on "
                                    "(Settings, Prompt cache). Set any of the three to choose your own."
                                )
                            if (key == "mmproj" and not missing and editable
                                    and llm_backend.is_no_projector(
                                        load_cfg.get("mmproj"))):
                                # The field already SHOWS "none" (it renders the
                                # stored value), so the placeholder never
                                # appears — but the help line must not go on
                                # describing an auto-pair that this model has
                                # been told not to do.
                                note = note or (
                                    "text only by your choice; clear the field "
                                    "to go back to pairing the sibling"
                                )
                            elif key == "mmproj" and not missing and editable:
                                # 🔴 THE PLACEHOLDER IS THE RESOLVED DEFAULT, not
                                # the word "off". "off" was a lie the moment
                                # auto-pairing existed: blank now MEANS the
                                # sibling below, and a field whose empty state
                                # does something has to say what.
                                if auto_mmproj:
                                    extra = f"auto: {Path(auto_mmproj).name}"
                                    note = note or (
                                        "blank uses the projector found beside the "
                                        "model; type a path to override"
                                    )
                                elif len(mmproj_found) > 1:
                                    extra = f"{len(mmproj_found)} beside the model — none auto"
                                    note = note or (
                                        "two or more projectors share this directory, "
                                        "so none is guessed: "
                                        + ", ".join(Path(f).name for f in mmproj_found)
                                    )
                            yield from self._field_rows(
                                "ld", key, label, kind, extra,
                                load_cfg.get(key),
                                disabled=(not editable) or missing,
                                note=note,
                            )
                        for label, why in _NA_ON_LLAMA:
                            yield Static(f"{label}: {why}", classes="set-help", markup=False)

                with TabPane("Inference", id="mc-infer"):
                    with VerticalScroll(classes="set-scroll"):
                        yield Static(
                            "Blank = inherit the global /settings value "
                            "(shown in the placeholder). These apply per "
                            "request, no reload needed.",
                            classes="set-help",
                        )
                        for field in _INFER_FIELDS:
                            key, label, kind = field[0], field[1], field[2]
                            choices = field[3] if len(field) > 3 else None
                            inherited = getattr(app.settings, key, None)
                            blank_label = "server default"
                            note = ""
                            if key == "stop":
                                inherited = ",".join(app.settings.stop) or None
                            if key == "max_tokens":
                                inherited = (
                                    app.settings.max_tokens_tools
                                    if app.tools_enabled else app.settings.max_tokens_chat
                                )
                            if key == "reasoning_effort":
                                # Inherits the GLOBAL thinking level and applies to
                                # chat AND compaction — not a server default.
                                inherited = app.thinking_level
                                blank_label = (
                                    f"inherit global ({app.thinking_level})"
                                    if app.thinking_level is not None else "inherit global (unset)"
                                )
                                note = ("applies to chat + compaction; off sends none "
                                       "(no reasoning trace)")
                                # T1398: for the served model, its template's own levels and numbers.
                                from litetui.effort_scale import app_scale, as_level, describe, is_number
                                scale = app_scale(app) if self._key == app.model_id else None
                                if scale is not None and scale.template_read:
                                    from litetui.settings_screen import grid_choices

                                    saved = infer_cfg.get(key)
                                    # T1430: a fractional scale offers its number grid, as /think does.
                                    choices = grid_choices(scale) or [
                                        (scale.label(n), "off" if n == "none" else n) for n in scale.names]
                                    if saved not in (None, "") and saved not in [v for _, v in choices]:
                                        chip = describe(saved, scale)[0].removeprefix("think:")
                                        choices.append(((f"manual · {chip}" if is_number(as_level(saved))
                                                         else f"{chip} (saved)"), saved))
                                    note = f"levels from {scale.source}; or type a number for this model"
                                saved = infer_cfg.get(key)
                                if is_number(as_level(saved)) and saved not in [
                                        c[1] if isinstance(c, tuple) else c for c in choices]:
                                    # A stored number with no scale to place it (another model, or a
                                    # backend that reads no template) must stay an option: a Select
                                    # that showed blank here saved the override AWAY.
                                    chip = describe(saved, scale)[0].removeprefix("think:")
                                    choices = [*choices, (f"manual · {chip}", saved)]
                                # T1398 (Prefix 1610170e): a manual number here too, by the
                                # Settings helpers (settings_screen.with_manual_row & co).
                                from litetui.settings_screen import thinking_number_box, with_manual_row
                                choices = with_manual_row(choices, saved, scale)
                                after = [thinking_number_box("inf-reasoning_effort-number",
                                                             infer_cfg.get(key), scale)]
                            else:
                                after = None
                            yield from self._field_rows(
                                "inf", key, label, kind,
                                choices if choices is not None else
                                    (f"inherited: {inherited}" if inherited is not None else "server default"),
                                infer_cfg.get(key),
                                note=note, blank_label=blank_label, after=after,
                            )
                        if "jinja" in flags and on_llama:
                            yield from self._field_rows(
                                "inf", "enable_thinking", "Enable Thinking", "tri", None,
                                infer_cfg.get("enable_thinking"),
                                note="via chat_template_kwargs — model must support it",
                            )
                        yield Label("Structured Output (JSON schema)", classes="set-label")
                        # An Input, not a TextArea: the TextArea would not take
                        # focus from tab or click in the live walk (schema entry
                        # was simply impossible), and a schema is one line of
                        # JSON anyway. Revisit if multiline editing is ever real.
                        yield HostedInput(
                            value=infer_cfg.get("json_schema") or "",
                            placeholder="paste or type a JSON schema — empty = off",
                            id="mc-json-schema",
                            classes="set-input",
                        )
                        yield Static(
                            "Empty = off. Invalid JSON is refused at apply.",
                            classes="set-help",
                        )
                        yield Label("Presets", classes="set-label")
                        preset_names = sorted(app.settings.llama_presets)
                        yield Select(
                            literal_options([("(apply a saved preset…)", "")] + [(n, n) for n in preset_names]),
                            value="",
                            id="mc-preset-apply",
                            allow_blank=False,
                        )
                        yield HostedInput(
                            placeholder="save current Load+Inference as preset — type a name, Ctrl+S",
                            id="mc-preset-name",
                        )
            # 🔴 OUTSIDE THE TABS, LIKE THE SWAP CONTROL AND FOR A SHARPER
            # REASON: a refusal about a field on the Load tab has to be readable
            # while you are LOOKING at that tab, and a Static inside one TabPane
            # is gone the moment you change tab. Empty until something fails.
            # (`#set-error` in settings_screen.py:605 carries a comment about
            # being yielded unconditionally so `query_one` always finds it —
            # same reason here.)
            yield Static("", id="mc-error", markup=False)
            # Outside the tabs, on its own line: this dialog has no button row
            # to sit in, and a control inside one TabPane would vanish when the
            # user changed tab — visible on Info, gone on Load.
            yield SwapButton()

    def _field_rows(self, prefix: str, key: str, label: str, kind: str, extra,
                    current, disabled: bool = False, note: str = "",
                    blank_label: str = "server default", after=None):
        """`after` (optional): widgets placed in the same row, under the control (T1398's number box)."""
        wid = f"{prefix}-{key}"
        with Vertical(classes="set-row"):
            yield Label(label, classes="set-label")
            if kind == "tri":
                choices = [(blank_label, ""), ("on", "true"), ("off", "false")]
                value = "" if current is None else ("true" if current else "false")
                yield Select(literal_options(choices), value=value, id=wid,
                             allow_blank=False, disabled=disabled)
            elif kind == "spec-select":
                choices = [("unset (legacy / server default)", ""), *extra]
                yield Select(literal_options(choices), value=current or "", id=wid,
                             allow_blank=False, disabled=disabled)
            elif kind == "select":
                # An entry is a value, or (label, value) where the label carries more (T1398: "high · 0.9").
                choices = [(blank_label, "")] + [c if isinstance(c, tuple) else (c, c) for c in (extra or [])]
                value = current if current in [v for _, v in choices[1:]] else ""
                yield Select(literal_options(choices), value=value, id=wid,
                             allow_blank=False, disabled=disabled)
            else:
                shown = "" if current is None else str(current)
                placeholder = extra if isinstance(extra, str) else ""
                yield HostedInput(value=shown, placeholder=placeholder or "unset",
                            id=wid, disabled=disabled, classes="set-input")
            yield from after or ()
            if note:
                yield Static(note, classes="set-help", markup=False)

    def on_select_changed(self, event: Select.Changed) -> None:
        """T1398: the per-model thinking number box shows while "manual number…" (or a number) is chosen."""
        if event.select.id != "inf-reasoning_effort":
            return
        from litetui.effort_scale import app_scale
        from litetui.settings_screen import wants_number_box

        found = self.query("#inf-reasoning_effort-number")
        if found:
            app = cast("LiteTUI", self.app)
            scale = app_scale(app) if self._key == app.model_id else None
            found.first().display = wants_number_box(event.value, scale)   # T1430: a grid number is a row

    # -- state carry across a live host swap --------------------------------

    def get_state(self) -> dict:
        """Every editable control, by id.

        🔴 DERIVED FROM THE DOM, NOT FROM A LIST OF FIELDS. The ids come from
        `_field_rows` (`ld-*`, `inf-*`) and three fixed ones, and `_LOAD_FIELDS`
        / `_INFER_FIELDS` are ALREADY the source for those — but which of them
        actually render depends on the backend, the installed build's flag
        census, and the model row. A hand-kept second list would silently drop
        whatever the census hid, and "the field you could not see is the field
        that emptied" is exactly the failure a swap must not produce.
        """
        out: dict = {}
        for w in self.query(Input):
            if w.id:
                out[w.id] = w.value
        for w in self.query(Select):
            if w.id:
                out[w.id] = w.value
        return out

    def set_state(self, state: dict) -> None:
        for wid, value in (state or {}).items():
            found = self.query(f"#{wid}")
            if not found:
                continue          # a control this host does not render
            try:
                found.first().value = value
            except Exception:
                continue          # a Select whose options no longer hold it

    # -- collect / apply ---------------------------------------------------

    def _collect_group(self, prefix: str, fields: list[tuple], base: dict) -> dict:
        """Read widgets back into a cfg dict. Keys the screen does not render
        (unknown/newer) survive from `base` untouched."""
        out = dict(base)
        for spec in fields:
            key, _label, kind = spec[0], spec[1], spec[2]
            wid = f"{prefix}-{key}"
            try:
                widget = self.query_one(f"#{wid}")
            except Exception:
                continue   # disabled-by-census fields may be absent; keep base value
            if isinstance(widget, Select):
                # `is None`, not `or`: a manual thinking number 0 is a value (T1398).
                raw = "" if widget.value is None else widget.value
                if raw == "":
                    out.pop(key, None)
                elif kind == "tri":
                    out[key] = raw == "true"
                else:
                    out[key] = raw
                continue
            raw = str(widget.value).strip()
            if not raw:
                out.pop(key, None)
                continue
            try:
                if kind == "int":
                    out[key] = int(raw)
                elif kind == "float":
                    out[key] = float(raw)
                elif key == "stop":
                    out[key] = [s.strip() for s in raw.split(",") if s.strip()]
                else:
                    out[key] = raw
            except ValueError:
                raise ValueError(f"{key}: {raw!r} is not a valid number")
        return out

    def action_apply(self) -> None:
        app = cast("LiteTUI", self.app)
        s = app.settings
        try:
            applied = self.query_one("#mc-preset-apply", Select).value or ""
            preset = s.llama_presets.get(applied, {}) if applied else {}
            mode = preset.get("load", {}).get(
                "spec_type", self.query_one("#ld-spec_type", Select).value)
            if isinstance(mode, str):
                mode = mode.strip()
            # Off must be a recovery path even from malformed stale tuning.
            # Do not parse controls whose values this mode never emits.
            ignored = set()
            if app.backend.name == "llamacpp":
                if mode == "none":
                    ignored = {"draft_model", "draft_max", "draft_min", "draft_p_min"}
                elif mode == "draft-mtp":
                    ignored = {"draft_model"}
            fields = [field for field in _LOAD_FIELDS if field[0] not in ignored]
            load_cfg = self._collect_group("ld", fields, self._load_cfg())
            infer_fields = _INFER_FIELDS + [("enable_thinking", "", "tri")]
            infer_cfg = self._collect_group("inf", infer_fields, self._infer_cfg())
            self._collect_thinking_number(infer_cfg)
            schema_text = str(self.query_one("#mc-json-schema", Input).value).strip()
            if schema_text:
                json.loads(schema_text)   # refuse invalid JSON HERE, by name
                infer_cfg["json_schema"] = schema_text
            else:
                infer_cfg.pop("json_schema", None)
            if applied:
                load_cfg = {**load_cfg, **preset.get("load", {})}
                infer_cfg = {**infer_cfg, **preset.get("inference", {})}
            validate_load_cfg(load_cfg)
            if app.backend.name == "llamacpp":
                row = app.model_rows.get(self._key)
                llm_backend.resolve_speculation(self._key, getattr(row, "path", None), load_cfg, s)
        except (ValueError, llm_backend.BackendError) as e:
            # 🔴 THE PANEL STAYS OPEN AND SAYS WHY, RATHER THAN CLOSING AND
            # WHISPERING INTO THE CHAT. A refused save that dismissed the dialog
            # would cost the user every other field they had edited, and the
            # reason would be one line up in a transcript they are not looking
            # at. `system_message` is kept as well: the chat is where a user
            # scrolls back to ask "what did I do".
            self._say_error(f"Cannot apply {self._key}: {e}")
            app.system_message(f"Not applied {self._key}: {e}")
            return

        # Preset save (the theme-creator idiom: a non-empty name mints one).
        preset_name = self.query_one("#mc-preset-name", Input).value.strip()
        if preset_name:
            s.llama_presets = dict(s.llama_presets)
            s.llama_presets[preset_name] = {"load": dict(load_cfg), "inference": dict(infer_cfg)}
        prior_load = s.llama_load_settings.get(self._key, {})
        s.llama_load_settings = dict(s.llama_load_settings)
        if load_cfg:
            s.llama_load_settings[self._key] = load_cfg
        else:
            s.llama_load_settings.pop(self._key, None)
        s.model_infer_overrides = dict(s.model_infer_overrides)
        if infer_cfg:
            s.model_infer_overrides[self._key] = infer_cfg
        else:
            s.model_infer_overrides.pop(self._key, None)
        settings_runtime.persist_or_raise(app, s)

        key = self._key
        if app.backend.name == "llamacpp" and load_cfg != prior_load:
            async def _apply() -> None:
                # T873, same shape: `_apply_sync` opens with
                # `_refuse_if_attached` and `_regen_ini` refuses an adopted
                # router after it, so the line fires from the backend once both
                # have passed.
                try:
                    await app.backend.apply_load_settings(
                        key, load_cfg,
                        notice=_notice(app, f"Applying load settings to {key} (reload)…"))
                except llm_backend.BackendError as e:
                    app.system_message(str(e))
                    return
                app.system_message(f"{key}: load settings applied")
                # ⬜ REFRESH THE ROWS, OR THE INFO TAB LIES ABOUT WHAT JUST
                # HAPPENED. Seen on the walk: Info read "Not loaded" while the
                # router reported the model loaded, because `app.model_rows` is
                # only rebuilt by `connect()` and nothing here called it —
                # `fetch_context_window()` updates the WINDOW, not the `loaded`
                # marker the Info tab reads. `_cmd_load`'s worker already does
                # this for the same reason (see `_go`).
                app.connect()
                if key == app.model_id:
                    app.fetch_context_window()
            app.run_worker(_apply(), group="modelctl", exclusive=True)
        elif app.backend.name == "lmstudio" and load_cfg.get("ctx") != prior_load.get("ctx"):
            async def _apply_lms() -> None:
                try:
                    await app.backend.apply_load_settings(key, {"ctx": load_cfg.get("ctx")})
                except llm_backend.BackendError as e:
                    app.system_message(str(e))
                    return
                app.system_message(f"{key}: context length applied")
                if key == app.model_id:
                    app.fetch_context_window()
            app.run_worker(_apply_lms(), group="modelctl", exclusive=True)
        elif load_cfg != prior_load:
            # 🔴 T806 — WITHOUT THIS ARM THE SCREEN ACCEPTED THE CHANGE AND DID
            # NOTHING. Two name branches in a four-backend app means every other
            # backend falls off the end: the settings were SAVED to disk above
            # and never sent anywhere, with no message either way.
            #
            #     THE USER, on the Model Hub: *"its saying install ninfer and
            #     download the model still ... but all 3 buttons are unclickable
            #     showing a general prohibition sign"*. This is the same defect
            #     one app along — a control that looks like it worked.
            #
            # ⬜ ASK THE BACKEND AND SHOW WHAT IT SAYS. NInfer refuses by name
            # ("every setting is fixed at startup ... change it in LiteSuite's
            # Model Hub and restart the engine there"), so routing through the
            # callee turns a silent no-op into the reason. A backend that CAN
            # apply them applies them, with no new branch here.
            async def _apply_backend() -> None:
                try:
                    await app.backend.apply_load_settings(key, load_cfg)
                except llm_backend.BackendError as e:
                    app.system_message(str(e))
                    return
                app.system_message(f"{key}: load settings applied")
                if key == app.model_id:
                    app.fetch_context_window()
            app.run_worker(_apply_backend(), group="modelctl", exclusive=True)

        app.system_message(f"Saved model config for {key}")
        close_dialog(self, None)

    def _collect_thinking_number(self, infer_cfg: dict) -> None:
        """T1398: "manual number…" (or a stored number) saves the number in the box, through the same
        rule and the same "an unchanged stored number is kept" as Settings (settings_screen.manual_number)."""
        from litetui.settings_screen import manual_number, wants_number_box

        from litetui.effort_scale import app_scale, backend_label

        app = cast("LiteTUI", self.app)
        scale = app_scale(app) if self._key == app.model_id else None
        chosen = infer_cfg.get("reasoning_effort")
        found = self.query("#inf-reasoning_effort-number")
        if chosen is None or not found or not wants_number_box(chosen, scale):
            return
        infer_cfg["reasoning_effort"] = manual_number(
            "reasoning_effort", found.first().value, self._infer_cfg().get("reasoning_effort"), scale,
            backend_label(app))

    def _say_error(self, text: str) -> None:
        """Put a refusal where the person can see it. Never raises: a panel that
        crashed while reporting a validation error would be worse than the
        unvalidated save this exists to prevent."""
        found = self.query("#mc-error")
        if found:
            found.first().update(text)

    def action_cancel(self) -> None:
        close_dialog(self, None)


class ModelConfigScreen(ModalScreen[None]):
    """The model panel, as a modal. The content lives in `ModelConfigBody`."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False), *_MC_KEYS]

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key = key

    def compose(self) -> ComposeResult:
        yield ModelConfigBody(self._key)

    def action_apply(self) -> None:
        self.query_one(ModelConfigBody).action_apply()

    def action_cancel(self) -> None:
        self.dismiss(None)


def _cmd_modelcfg(app, name: str, arg: str) -> None:
    if getattr(app.backend, "remote", False):
        target = arg.strip() or app.model_id
        levels = app.backend.reasoning_levels(target)
        label = llm_backend.backend_label(app.backend.name)
        if not levels:
            app.system_message(f"Select a {label} model that takes an effort level with /model first.")
            return
        def selected(level):
            if level:
                app.settings.model_infer_overrides.setdefault(target, {})["reasoning_effort"] = level
                settings_runtime.persist_or_raise(app, app.settings)
                if target == app.model_id:
                    app.thinking_level = level
                    app.update_header()
                if app.backend.name == "claude":
                    from litetui.claude_cache import EFFORT_NOTE
                    app.system_message(f"{target}: effort {level}{EFFORT_NOTE}")
        limits = ("reply budgets are in /settings" if app.backend.name == "anthropic"
                  else "response limits are provider-managed")
        pick(app, f"{label} reasoning effort ({limits})",
             [(level, level) for level in levels], selected, current=app.thinking_level)
        return
    target = arg.strip() or app.model_id
    if not target:
        app.system_message(f"No model selected — {_empty_state_hint(app)}")
        return
    present_dialog(app, partial(ModelConfigBody, target),
                   partial(ModelConfigScreen, target))


# ── First-boot engine picker ─────────────────────────────────────────────────

_MORE = "more"


def _first_rows(app) -> tuple[list[engine_detect.Found], list[tuple[str, str]]]:
    """What is on this PC (LM Studio and llama.cpp first), then one line to everything /backend offers."""
    found = [hit for hit in (engine_detect.lm_studio(app.settings), engine_detect.llama_cpp(app.settings)) if hit]
    for name, label in backend_rows(app):
        if name in llm_backend.ENGINE_BACKENDS:
            mark = label.partition("· ")[2]
            if mark.startswith("server answering") or (mark.startswith("installed,") and "no model" not in mark):
                found.append(engine_detect.Found(name, label))
    return found, [(hit.backend, hit.label) for hit in found] + [(_MORE, "More engines and accounts")]


def _offer_first_engine(app) -> None:
    """A blank window asks by itself: Enter takes the engine on top, then /model's list opens."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        app.system_message(last_used.blank_words(app))
        return                              # no UI loop running: nothing can show a picker
    if getattr(app, "_rpc", False):
        app.system_message(last_used.blank_words(app))
        return                              # a headless child: there is no one to ask

    async def _go() -> None:
        found, rows = await asyncio.to_thread(_first_rows, app)
        # A first start also asks for a name and a language: those are answered first, not buried.
        while len(app.screen_stack) > 1:
            await asyncio.sleep(0.1)
        if not last_used.unchosen(app):
            return                          # /backend was typed while we looked
        if not found:
            app.system_message(engine_detect.NOTHING_FOUND)

            def _again(choice: str | None) -> None:
                if choice == "again":
                    _offer_first_engine(app)
                elif choice == _MORE:
                    _cmd_backend(app, "/backend", "")

            pick(app, "No model server found. Start LM Studio, then look again.",
                 [("again", "Look again"), (_MORE, "More engines and accounts")], _again, current="again")
            return

        def _picked(choice: str | None) -> None:
            if choice is None:
                app.system_message(last_used.blank_words(app))
                return
            if choice == _MORE:
                _cmd_backend(app, "/backend", "")
                return
            hit = next((h for h in found if h.backend == choice), None)
            where = {}
            if hit and hit.attach:
                where["llama_attach_hosts"] = [hit.attach, *app.settings.llama_attach_hosts]
            if hit and hit.executable:
                where["llama_executable"] = hit.executable
            if where:
                for key, value in where.items():
                    setattr(app.settings, key, value)
                settings_runtime.save_selection_defaults(**where)
            _switch_backend(app, choice, make_default=True, then_pick=True)

        pick(app, "Which engine? Enter takes the one on top.", rows, _picked, current=rows[0][0])

    app.run_worker(_go(), exclusive=False, name="first-engine")


def _activate(app) -> None:
    """A blank window offers the engines on this PC (Ryan 2026-12-30: nothing used, nothing guessed).

    Otherwise, with no backend saved: one engine is taken, both are asked about. Esc → not marked
    chosen, so the question returns next boot. That path reads only an exe and a CLI on PATH."""
    s = app.settings
    if last_used.unchosen(app):
        if getattr(app, "_unplaced_model", None):  # --model with no backend: say it was not loaded
            app.system_message(last_used.blank_words(app))
        _offer_first_engine(app)
        return
    if s.backend in model_transport.OAUTH_PROVIDERS or s.backend == "anthropic":
        return
    if s.backend_chosen:
        return
    if settings_mod.source_of("backend"):
        return   # the environment already chose; a question would be a lie
    lms_present = bool(shutil.which("lms"))
    llama_present = llm_backend.llama_available(s) if getattr(s, "llama_executable", "") else llm_backend.llama_available()
    if not lms_present and not llama_present:
        return   # nothing to choose between; ask when one appears
    if lms_present != llama_present:
        s.backend = "llamacpp" if llama_present else "lmstudio"
        s.backend_chosen = True
        settings_runtime.persist_or_raise(app, s)
        if s.backend != app.backend.name:
            app.backend = llm_backend.make_backend(s)
            app.connect()
        return

    rows = [
        ("lmstudio", "LM Studio desktop — the lms.exe you already run"),
        ("llamacpp", f"llama.cpp — our own engine ({llm_backend.configured_build(app.settings)})"),
    ]

    def _picked(choice: str | None) -> None:
        if choice is None:
            return   # ask again next boot
        s.backend = choice
        s.backend_chosen = True
        settings_runtime.persist_or_raise(app, s)
        if choice != app.backend.name:
            app.backend = llm_backend.make_backend(s)
            app.model_id = ""
        app.update_header()
        app.connect()

    pick(app, "Which engine should serve this seat?", rows, _picked, current=s.backend)


# ── Registration ─────────────────────────────────────────────────────────────

def _register(ctx) -> None:
    ctx.command(
        ("/model", "/models"), _cmd_model,
        palette="Switch model",
        help="Pick a different model to answer with.",
        group="backend",
        order=10,
    )
    ctx.command(
        ("/reconnect",), _cmd_reconnect,
        palette="Reconnect",
        help="Lost the model server? Try again.",
        group="backend",
        order=60,
    )
    from litetui import gpu_gate

    # T893: NInfer is not named on a box that is not an RTX 5090 — but Strata has no such
    # gate, so the command is always there and only its words change.
    if gpu_gate.is_rtx_5090():
        ctx.command(
            ("/engine",), _cmd_engine,
            palette="Local engine (NInfer, Strata, Xolotl, Basalt)",
            help="Start (NInfer: optionally with N lanes), stop, restart (stop then start, after a crash too) or check "
                 "the NInfer, Strata, Xolotl or Basalt engine LiteTUI may own; lanes N sets NInfer's --max-concurrency; "
                 "install gets or updates Basalt.",
            group="backend",
            order=55,
        )
    else:
        ctx.command(
            ("/engine",), _cmd_engine,
            palette="Local engine (Strata, Xolotl, Basalt)",
            help="Start, stop, restart (stop then start, after a crash too) or check the Strata, Xolotl or Basalt "
                 "engine LiteTUI may own; install gets or updates Basalt.",
            group="backend",
            order=55,
        )
    ctx.command(
        ("/backend",), _cmd_backend,
        palette="Switch backend",
        help="Choose this conversation's backend. --default also saves it: a new window opens on it until a model has been used.",
        group="backend",
        order=50,
    )
    ctx.command(
        ("/load",), _cmd_load,
        palette="Load model",
        help="Put a model into memory so it is ready to answer.",
        group="backend",
        order=30,
    )
    ctx.command(
        ("/unload",), _cmd_unload,
        palette="Unload model",
        help="Free the graphics memory a model is holding.",
        group="backend",
        order=40,
    )
    ctx.command(
        ("/modelcfg",), _cmd_modelcfg,
        palette="Model config",
        help="Tune how a model loads and how it answers.",
        group="backend",
        order=20,
    )


PLUGIN = PluginManifest(id="model-switch", register=_register, activate=_activate)
