"""The selected tab of /settings must be readable (FirstTouch, 1 January: drawn in the background colour)."""
import asyncio

import pytest
from _owned_seat import owned_app


@pytest.mark.parametrize("old_console", [False, True])
def test_the_selected_settings_tab_name_can_be_read_with_and_without_the_focus(old_console):
    async def walk():
        app = owned_app()
        app.ansi_color = old_console
        app._connect = lambda: None  # never touch the network in a test
        app._fetch_ctx_window = lambda: None
        async with app.run_test(size=(150, 48)) as pilot:
            app._handle_command("/settings")
            await pilot.pause()
            tabs = app.screen.query_one("#set-tabs Tabs")
            seen = {}
            for name, widget in (("away", app.screen.query_one("#set-search")), ("on the tabs", tabs)):
                widget.focus()
                await pilot.pause()
                tab = tabs.query_one("Tab.-active")
                seen[name] = (tab.styles.color, tab.styles.background, tab.rich_style)
            return seen

    for where, (text, behind, drawn) in asyncio.run(walk()).items():
        assert text.a > 0.5, f"focus {where}: the name is drawn see-through ({text} on {behind})"
        assert drawn.color != drawn.bgcolor, f"focus {where}: {drawn}"
