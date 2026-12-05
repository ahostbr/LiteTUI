"""One-time question, on a brand-new install: which language the model should think and answer in.

Ryan, 2026-12-04: "add a prefered language setting, that asks the model to output in said language if it can to
its system prompt for all thinking and output responses. on first load of a brand new litetui instance thats
never run on that machine it must ask the lang. leave all GUI english". The dialog is English like the rest of
the GUI; only the model's own writing follows the choice (`settings.preferred_language`, /settings to change).
"""
from __future__ import annotations

from litetui.steady_input import HostedInput

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

DEFAULT_LANGUAGE = "English"


def language_line(language: str) -> str:
    """The system-prompt line for a chosen language; empty when none is set."""
    lang = " ".join(str(language or "").split())
    if not lang:
        return ""
    return (f"Write all of your reasoning (your thinking) and all of your answers in {lang}, if you can. "
            f"Do not switch to another language unless the user asks you to.")


class LanguageScreen(ModalScreen[str | None]):
    """Ask once. Save with the field as typed; an empty field keeps English. Esc keeps English too."""

    CSS = """
    LanguageScreen { align: center middle; }
    #language-box { width: 64; height: auto; padding: 1 2; border: round $accent; background: $surface; }
    #language-actions { height: auto; margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="language-box"):
            yield Label("Which language should the model think and answer in?")
            yield Static("The model is asked to write its reasoning and its answers in this language when it "
                         "can. LiteTUI itself stays in English. Change it later in /settings.")
            yield HostedInput(value=DEFAULT_LANGUAGE, placeholder="e.g. English, Español, Deutsch, 日本語",
                              id="language-input")
            yield Button("Save", variant="primary", id="language-save", classes="language-actions")

    def on_mount(self) -> None:
        box = self.query_one("#language-input", Input)
        box.focus()
        box.cursor_position = len(box.value)

    @on(Button.Pressed, "#language-save")
    def save_language(self) -> None:
        value = " ".join(self.query_one("#language-input", Input).value.split())
        if value.startswith("/"):
            self.query_one("#language-input", Input).value = ""
            return
        self.dismiss(value or DEFAULT_LANGUAGE)

    @on(Input.Submitted, "#language-input")
    def submit_language(self) -> None:
        self.save_language()

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(DEFAULT_LANGUAGE)
