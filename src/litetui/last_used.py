"""The backend + model + thinking level last used in an interactive window on this data root.

What a new plain window starts with (Ryan 2026-12-30). State, not a preference, so it is its own file and
stays out of settings.json's merge. The last writer wins; an unreadable file counts as nothing used.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from litetui import settings as st
from litetui.llm_backend import BACKEND_NAMES
from litetui.shared_state import coordinated_write

NAME = 'last_used.json'
#: Held by a blank window, whose home needs some backend; marked unchosen and never contacted.
PLACEHOLDER = 'lmstudio'
BLANK_WORDS = 'No model chosen yet. Pick a backend with /backend, then a model with /model.'


def blank_words(app) -> str:
    model = getattr(app, '_unplaced_model', None)
    if not model:
        return BLANK_WORDS
    return (f'No backend chosen yet, so {model} was not loaded. '
            'Pick a backend with /backend, then a model with /model.')


def unchosen(app) -> bool:
    """A blank window: no backend was ever chosen, so none is contacted, started or recorded."""
    session = getattr(app, '_agent_session', None)
    return session is not None and getattr(session.authority, 'backend_unchosen', False)


def read(root: Path) -> dict | None:
    try:
        data = json.loads((Path(root) / NAME).read_text(encoding='utf-8'))
        pair = {key: data[key] for key in ('backend', 'model', 'thinking_level')}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    usable = all(isinstance(v, str) and v.strip() for v in pair.values())
    return pair if usable and pair['backend'] in BACKEND_NAMES else None


def write(root: Path, backend: str, model: str, thinking_level: str) -> None:
    path = Path(root) / NAME
    try:
        with coordinated_write(path):
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.last-used-', suffix='.json')
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump({'backend': backend, 'model': model, 'thinking_level': thinking_level}, fh)
            os.replace(tmp, path)
    except OSError:
        pass  # a convenience record must never stop a send or a pick


def record(app, *, sending: bool = False) -> None:
    """A model was picked or a message sent in this window. Hidden and spawned seats do not count."""
    session = getattr(app, '_agent_session', None)
    if (session is None or getattr(app, '_rpc', False) or getattr(app, '_bench', None) is not None
            or getattr(app, '_spawned_marker', False) or getattr(app, '_owner_memory_dir', None) is not None):
        return
    used = getattr(session, 'authority', None)
    if used is None:
        return
    # A send with models listed and none selected is refused (the saved one is missing): not use.
    refused = sending and not app.model_id and app.available_models
    if used.backend_unchosen or used.model is None or refused:
        return
    write(session.store.data_root, used.backend, used.model, used.thinking_level)


def launch_pair(root: Path, settings, home, *, backend=None, model=None, thinking_level=None) -> dict:
    """What a new plain window starts with: command line, environment, pinned, last used, else blank.

    `home` is the default agent's saved authority; it counts only while nothing was ever recorded,
    and so does the backend saved with `/backend --default` (no model: the window lists them).
    """
    def env(name):
        return getattr(settings, name) if st.source_of(name) else None

    sources = [(backend, model, thinking_level), (env('backend'), env('default_model'), env('thinking_level'))]
    disk = getattr(settings, '_saved_values', None) or {
        'backend': settings.backend, 'default_model': settings.default_model,
        'backend_chosen': settings.backend_chosen}
    if settings.pin_default_model and disk.get('default_model'):
        sources.append((disk.get('backend'), disk['default_model'], None))
    used = read(root)
    if used is not None:
        sources.append((used['backend'], used['model'], used['thinking_level']))
    elif home is not None and home.model and not home.backend_unchosen:
        sources.append((home.backend, home.model, home.thinking_level))
    elif disk.get('backend_chosen'):
        sources.append((disk.get('backend'), None, None))
    chosen = next((b for b, _, _ in sources if b), None)
    return {
        'backend': chosen or PLACEHOLDER,
        # A model never carries over to another backend; a flag or variable naming only a model has none.
        'model': next((m for b, m, _ in sources if m and b in (None, chosen)), None) if chosen else None,
        'thinking_level': next((t for _, _, t in sources if t),
                               home.thinking_level if home is not None else settings.thinking_level),
        'backend_unchosen': chosen is None,
    }