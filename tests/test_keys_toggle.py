"""`/keys` opens the help at the keys.

Ryan, 2026-12-04 (slash-command audit page, help_keys = "merge", option "/keys opens /help at the keys
section"). /keys used to toggle Textual's separate HelpPanel (and the earlier bug here was that a second
/keys could not close it, because Textual's show verb is idempotent). Now it is /help's own dialog with
the keys first, including the keys bound right now, read from Textual's active bindings.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from textual.widgets import HelpPanel, Static

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from _owned_seat import owned_app

from litetui.plugins.help_plugin import _cmd_help


def make_app():
    a = owned_app()
    a.available_models = ["a-model"]
    a.model_id = "a-model"
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    return a


def _help_text(a) -> str:
    bodies = a.screen.query("#help-body")
    return str(bodies.first(Static).render()) if bodies else ""


@pytest.mark.asyncio
async def test_keys_opens_the_help_with_the_keys_first() -> None:
    a = make_app()
    async with a.run_test(size=(120, 40)) as pilot:
        _cmd_help(a, "/keys", "")
        await pilot.pause()
        text = _help_text(a)
        assert text.startswith("Keys\n"), text[:80]
        assert "Esc     stop the current turn" in text
        assert "Bound right now:" in text and "Clear screen" in text, "the live bindings are listed"
        assert text.index("Commands\n") > text.index("Esc     stop"), "the commands follow the keys"
        assert not a.screen.query(HelpPanel), "the separate Textual key panel is gone"


@pytest.mark.asyncio
async def test_help_still_opens_on_the_commands() -> None:
    a = make_app()
    async with a.run_test(size=(120, 40)) as pilot:
        _cmd_help(a, "/help", "")
        await pilot.pause()
        text = _help_text(a)
        assert text.startswith("/settings"), text[:80]
        assert "/keys            this help, opened at the keys" in text
        assert "Esc     stop the current turn" in text, "the keys are still in /help"
