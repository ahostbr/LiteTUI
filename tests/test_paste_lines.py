"""A paste of several lines keeps all of them, on the path a terminal takes (bracketed paste)."""
import pytest
from textual import events
from textual.app import App, ComposeResult

from litetui.widgets import PromptInput, one_line


class Box(App):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def compose(self) -> ComposeResult:
        yield PromptInput()

    def on_input_submitted(self, event) -> None:
        self.sent.append(event.value)


async def paste(text: str, before: str = "") -> tuple[str, list[str]]:
    app = Box()
    async with app.run_test() as pilot:
        box = app.query_one(PromptInput)
        box.focus()
        box.insert_text_at_cursor(before)
        app.post_message(events.Paste(text))
        await pilot.pause()
        await pilot.pause()
        return box.value, app.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["\r", "\n", "\r\n"])
async def test_every_line_arrives_once_and_nothing_is_sent(end):
    value, sent = await paste(end.join(["first line", "", "second line", "third line"]), before="look: ")
    assert value == "look: first line second line third line"
    assert sent == []


@pytest.mark.asyncio
async def test_one_line_is_pasted_as_it_is():
    assert (await paste("  two  spaces  "))[0] == "  two  spaces  "


@pytest.mark.asyncio
async def test_only_line_breaks_paste_nothing():
    assert (await paste("\r\n\r\n", before="kept"))[0] == "kept"


def test_one_line():
    assert one_line("a\r\nb") == "a b"
    assert one_line("") == ""
