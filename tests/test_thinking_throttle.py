"""A long think must not repaint the trace once per token.

Ryan 2026-12-11: a 24.7K-token think at 279K ctx on Basalt 0.7.2 (~650 tok/s)
froze the TUI before any output while the GPU sat idle. `ThinkingBlock.append`
rebuilt the whole Rich Text (`reasoning_text`, a regex over the full buffer)
and asked for a scroll on EVERY delta, so N deltas cost O(N^2) and the event
loop drained the backlog long after the engine had finished. The answer path
never had this: `StreamSink` coalesces to one render per interval.

Plan: C:/Projects/LiteSuite/Docs/Plans/litetui-speed-frontier-20261212/sub-ws1-litetui-throttle.md
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from textual.app import App, ComposeResult

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from litetui.widgets import ThinkingBlock


class _Host(App):
    def compose(self) -> ComposeResult:
        yield ThinkingBlock()


@pytest.mark.asyncio
async def test_a_25k_delta_think_repaints_at_most_a_few_dozen_times() -> None:
    app = _Host()
    async with app.run_test(size=(100, 30)) as pilot:
        block = app.query_one(ThinkingBlock)
        paints = 0
        real = type(block.text).content.fset

        def spy(widget, value):
            nonlocal paints
            if widget is block.text:
                paints += 1
            real(widget, value)

        # Count every write of the trace's content, whatever path makes it.
        type(block.text).content = property(type(block.text).content.fget, spy)
        try:
            for _ in range(25_000):
                block.append("x ")
            await pilot.pause(0.5)
        finally:
            type(block.text).content = property(type(block.text).content.fget, real)

        assert paints <= 30, (
            f"{paints} repaints for one tick of 25,000 deltas: the trace is being "
            "rebuilt per token (the 2026-12-11 freeze), not coalesced"
        )
        assert block.source == "x " * 25_000, "a throttle may skip PAINTS, never text"
        assert block.text.content.plain.startswith("x x x"), "the coalesced paint never landed"
        assert block.text.content.plain.rstrip(" \u258c").endswith("x"), "the last delta was not painted"


@pytest.mark.asyncio
async def test_finalize_paints_now_and_drops_the_caret() -> None:
    app = _Host()
    async with app.run_test(size=(100, 30)) as pilot:
        block = app.query_one(ThinkingBlock)
        block.append("thinking about it")
        block.finalize()
        assert block.text.content.plain == "thinking about it", (
            "finalize must paint immediately without the streaming caret"
        )
        await pilot.pause(0.2)
        assert block.text.content.plain == "thinking about it", (
            "a pending throttled paint fired after finalize and put the caret back"
        )
