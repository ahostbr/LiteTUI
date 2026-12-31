"""A model loaded with too little room for one message: offer to load it bigger, then go on (2026-12-30).

Nothing can be compacted in a conversation that has only just begun, so without this a first "hello" on a
small window got no answer at all.
"""
from __future__ import annotations

from litetui import context_choice
from litetui.picker import pick

#: Backends whose model LiteTUI can load itself.
LOADABLE = ("lmstudio", "llamacpp")


def can_load(app) -> bool:
    backend = app.backend
    return getattr(backend, "name", "") in LOADABLE and not getattr(backend, "attached", False)


def first_message(app) -> bool:
    """A conversation nobody has answered yet, on a local server: the guard has nothing to compact."""
    return (getattr(app.backend, "name", "") in LOADABLE and getattr(app, "_guard_last_exit", None) is None
            and not any(m.get("role") == "assistant" for m in app.conversation))


def where_to_change_it(backend_name: str) -> str:
    size = context_choice.FITS
    if backend_name == "lmstudio":
        return (f"In LM Studio: My Models, the gear beside the model, Context Length {size}, load it again, "
                "then /reconnect.")
    return f"Start your model server with a context length of {size} (llama-server: -c {size}), then /reconnect."


def offer(app, needed: int | None) -> None:
    """Say what is wrong in one sentence and, where LiteTUI can load, ask once: load it bigger."""
    name = getattr(app.backend, "name", "")
    have = f"{app.ctx_max:,} tokens" if app.ctx_max else "too few tokens"
    need = f"about {needed:,}" if needed else "more"
    words = f"{app.model_id} has room for {have}; this message needs {need}."
    then = f"{where_to_change_it(name)} Your message goes along with the next one."
    if not can_load(app):
        app._system(f"{words} {then}")
        return
    size = context_choice.FITS

    def _picked(choice: str | None) -> None:
        if choice == "reload":
            app.run_worker(_reload(app, size, needed), exclusive=False, name="load-bigger")
        else:
            app._system(f"{words} {then}")

    pick(app, words, [("reload", f"Load it again with {size // 1024}K"), ("no", "Not now")], _picked,
         current="reload")


async def _reload(app, size: int, needed: int | None) -> None:
    backend, model = app.backend, app.model_id
    app.settings = context_choice.settings_after(app.settings, backend.name, model, size)
    set_settings = getattr(backend, "set_settings", None)
    if set_settings is not None:
        set_settings(app.settings)
    if await app.apply_context_length(force=True).wait() is False:
        return  # it has said why; one sentence is enough
    try:
        info = await backend.model_info(model)
    except Exception:  # noqa: BLE001 - the sentence below covers a server that stopped answering
        info = None
    window, loaded = (info[0], info[2]) if info else (None, False)
    if app.backend is not backend or app.model_id != model:
        return  # something else was chosen while it loaded
    if not loaded or not window or (needed and window <= needed):
        app._system(where_to_change_it(backend.name))
        return
    app.ctx_max, app.ctx_loaded = window, True
    app._stream()  # the message is already in the conversation: it goes on by itself
