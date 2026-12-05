"""The palette knows the app's features, and the header stops lying.

Two claims, both about derivation:
  - every palette row that routes through _handle_command names a command the
    DISPATCHER actually handles (the drift gate — a renamed command breaks a
    test, not a palette row), and
  - the header's tool count is COMPUTED from _all_tools(), the list the model
    is offered, never a literal ("tools:4" was a literal, and it stayed 4
    while seven more tools arrived).
"""

from __future__ import annotations

import asyncio
import sys
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from _owned_seat import owned_app
from litetui import app as m
from textual.widgets import Select
from textual.widgets._header import HeaderIcon
from litetui.plugins.scheduler_ui import CalendarScreen, DayScreen, JobScreen
from litetui.plugins import scheduler_plugin
from litetui.picker import PickerScreen
from litetui.widgets import ContextFooter
from textual.command import CommandPalette
from litetui import paths
from litetui import scheduler as sched_mod

APP_SRC = (Path(__file__).resolve().parent.parent / "src" / "litetui" / "app.py").read_text(
    encoding="utf-8", errors="ignore"
)


@pytest.fixture(autouse=True)
def _never_write_the_live_jobs_file(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)


def make_app():
    a = owned_app()
    a.available_models = ["a-model"]
    a.model_id = "a-model"
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    a.jobs[:] = []
    return a


def _run(coro):
    return asyncio.run(coro)


def _table(app):
    """The provider's table with its trailing group label removed."""
    provider = m.LiteTUICommands(app.screen)
    return [
        (title.split(" · ")[0], help_text, run)
        for title, help_text, run in provider._commands()
    ]


# --------------------------------------------------------------------------
# registration and coverage
# --------------------------------------------------------------------------

def test_the_provider_is_registered_on_the_app():
    assert m.LiteTUICommands in m.LiteTUI.COMMANDS, (
        "a Provider class nobody registers is not in any palette"
    )
    # The stock Theme row is replaced by our registry row, not duplicated.
    assert m.LiteTUI.COMMANDS == {m.LiteTUICommands}


def test_the_palette_covers_the_features_it_was_missing():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            titles = {t for t, _h, _r in _table(a)}
            missing = {
                "Scheduler", "Settings",
                "Switch model", "New conversation", "Conversations",
                "Compact conversation", "Skills", "Mark the screen",
                "Tools", "Help",
            } - titles
            assert not missing, f"palette rows absent: {sorted(missing)}"
    _run(body())


def test_the_palette_is_a_complete_derivation_of_the_registry():
    """The successor to the old drift gate, HONESTLY scoped.

    Derivation made row-token drift structurally impossible: a derived row
    takes its token FROM the registry, so token-in-registry is a tautology
    (proven by mutation — renaming /calendar passed the old form). What CAN
    still fail is the derivation itself: an entry with palette metadata that
    never becomes a row, a row duplicated per alias, or an escape-hatch row
    lost. So the gate counts BOTH SIDES from independent walks."""
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            rows = _table(a)
            titles = [t for t, _h, _r in rows]
            assert len(titles) == len(set(titles)), f"duplicated rows: {titles}"
            palette_entries = {id(e): e.palette for e in a.plugins.commands.values()
                               if e.palette is not None}
            for want in palette_entries.values():
                assert want in titles, f"registered palette {want!r} never became a row"
            hatch = [r.title for r in a.plugins.palette_rows]
            for want in hatch:
                assert want in titles, f"escape-hatch row {want!r} lost in derivation"
            assert len(rows) == len(palette_entries) + len(hatch), (
                f"{len(rows)} rows != {len(palette_entries)} palette commands "
                f"+ {len(hatch)} escape hatches"
            )
    _run(body())


def test_the_scheduler_row_opens_one_picker_whose_list_reaches_cron(tmp_path, monkeypatch):
    """Ryan, 2026-12-04 (audit page, scheduler = "one"): the scheduler's four doors (/cron, /job, /calendar
    and the "Scheduled jobs" row) are one row, "Scheduler", opening /cron's picker. Its first row, the list,
    is run for real through the keyboard."""
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            msgs = []
            a._system = lambda t: msgs.append(t)
            row = [r for t, _h, r in _table(a) if t == "Scheduler"]
            assert row, "Scheduler row missing"
            row[0]()
            await pilot.pause()
            assert isinstance(a.screen, PickerScreen), type(a.screen).__name__
            await pilot.press("enter")
            await pilot.pause()
            assert msgs and "job" in msgs[-1].lower(), (
                f"the picker's list did not reach cron: {msgs}"
            )
    _run(body())


# --------------------------------------------------------------------------
# search and execution
# --------------------------------------------------------------------------

def test_search_finds_the_calendar_and_scores_it():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            provider = m.LiteTUICommands(a.screen)
            hits = [h async for h in provider.search("sched")]
            assert hits, "searching 'sched' found nothing"
            texts = [str(h.match_display) for h in hits]
            assert any("Scheduler" in t for t in texts)
    _run(body())


def test_pinned_and_alphabetical_order_with_and_without_search():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            provider = m.LiteTUICommands(a.screen)
            titles = [t for t, _h, _r in _table(a)]
            assert titles[:2] == ["Settings", "Theme"]
            assert titles[2:] == sorted(titles[2:], key=str.casefold)

            hits = [h async for h in provider.search("the")]
            matched = [h.text.split(" · ")[0] for h in hits]
            assert matched[0] == "Theme"
            assert "Settings" not in matched  # unrelated pinned rows stay filtered
            assert matched[1:] == sorted(matched[1:], key=str.casefold)
            settings_hits = [h async for h in provider.search("set")]
            assert settings_hits[0].text.split(" · ")[0] == "Settings"
            assert [h.score for h in hits] == sorted(
                (h.score for h in hits), reverse=True
            ), "Textual's score sort must retain our ordering"

            unrelated = [h async for h in provider.search("calendar")]
            assert "Settings" not in [h.text.split(" · ")[0] for h in unrelated]
            assert "Theme" not in [h.text.split(" · ")[0] for h in unrelated]

            family = [h async for h in provider.search("backend")]
            assert family and all("Backend" in h.text for h in family)
            assert any(h.text.startswith("Switch backend · ") for h in family)
            # The suffix is dim in discovery and search, while matched group
            # characters keep their fuzzy highlight above that base style.
            display = family[0].match_display
            group_start = display.plain.index(" · ") + 3
            assert display.get_style_at_offset(group_start).dim
            assert display.get_style_at_offset(group_start).reverse
            discovered = [h async for h in provider.discover()]
            assert discovered[0].display.get_style_at_offset(
                discovered[0].text.index(" · ") + 3
            ).dim
    _run(body())


def test_theme_row_delegates_to_textual_theme_picker():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            run = next(run for title, _help, run in _table(a) if title == "Theme")
            run()
            await pilot.pause()
            assert isinstance(a.screen, CommandPalette)
            assert "ThemeProvider" in [type(p).__name__ for p in a.screen._providers]
    _run(body())


def test_search_for_nonsense_finds_nothing():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            provider = m.LiteTUICommands(a.screen)
            hits = [h async for h in provider.search("zzzqqqxxx")]
            assert hits == []
    _run(body())


def test_running_the_calendar_row_opens_the_calendar():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            run = next(r for t, _h, r in _table(a) if t == "Scheduler")
            run()
            await pilot.pause()
            assert isinstance(a.screen, PickerScreen)
            a.pop_screen()
            scheduler_plugin._cron_action(a, "calendar")
            await pilot.pause()
            assert isinstance(a.screen, CalendarScreen)
    _run(body())


def test_running_new_scheduled_job_opens_the_builder_on_daily(tmp_path):
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            scheduler_plugin._cron_action(a, "new")     # the Scheduler picker's "New job…"
            await pilot.pause()
            ed = a.screen
            assert isinstance(ed, JobScreen)
            assert ed.query_one("#job-preset", Select).value == "daily", (
                "palette creation has no day context — it should open daily"
            )

            # and the whole loop: fill, save, persisted
            ed.query_one("#job-prompt", m.Input).value = "morning check"
            await pilot.click("#job-save")
            await pilot.pause()
            assert [j.prompt for j in a.jobs] == ["morning check"]
            assert [j.prompt for j in sched_mod.load(tmp_path)] == ["morning check"]
    _run(body())


def test_running_the_tools_row_opens_the_list_and_does_NOT_toggle():
    """This row used to toggle. the user asked for it to show the list instead:
    "remove the func of /tools switching on and off and make it show this
    list please." (T076)

    📌 THE OLD PROPERTY WAS NOT DROPPED, IT MOVED. That the toggle verb still
    flips the flag, rebuilds the prompt and persists is asserted in
    tests/test_toggle_tools_persists.py, where the verb now lives. Ctrl+T
    still calls it — only the palette row and /tools changed.
    """
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            before = a.tools_enabled
            run = next(r for t, _h, r in _table(a) if t == "Tools")
            run()
            for _ in range(20):
                await pilot.pause()
                if a.screen.query("ToolListBody"):
                    break
            assert a.screen.query("ToolListBody"), "the row did not open the tool list"
            assert a.tools_enabled is before, "the row still toggled — it must only show"
    _run(body())


def test_the_real_palette_reaches_our_rows():
    """Click the header icon, type, enter — the stock palette UI on OUR rows.

    Ctrl+P remains plan mode; Textual's header icon is the mouse route.
    """
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            await pilot.click(HeaderIcon)
            await pilot.pause()
            for ch in "scheduler":
                await pilot.press(ch)
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            await pilot.pause()
            assert isinstance(a.screen, PickerScreen), (
                f"the palette flow ended on {type(a.screen).__name__}"
            )
    _run(body())


# --------------------------------------------------------------------------
# the header
# --------------------------------------------------------------------------

def test_the_tool_count_is_derived_not_hardcoded():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            a.tools_enabled = True
            a._update_header()
            expected = len(a._all_tools())
            assert f"tools:{expected}" in a.sub_title, (
                f"header says {a.sub_title!r}, _all_tools() says {expected}"
            )
            assert expected > 4, (
                "this machine offers more than the four the old literal named; "
                "if this ever equals 4 the derivation test is vacuous here"
            )
    _run(body())


def test_the_hardcoded_four_is_gone_from_the_source():
    """Gate the INSTRUCTION, never the STRING: the comment explaining this
    fix quotes "tools:4" in order to retract it, so a bare grep matches the
    retraction and cries wolf. The assignment is the defect; gate that."""
    assert 'mode = "tools:4"' not in APP_SRC, "the hardcoded count is back"


def test_tools_off_says_so():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            a.tools_enabled = False
            a._update_header()
            assert "no tools" in a.sub_title
    _run(body())


def test_the_working_directory_is_in_the_header():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            a._update_header()
            cwd = str(Path.cwd())
            home = str(Path.home())
            shown = "~" + cwd[len(home):] if cwd.startswith(home) else cwd
            assert shown in a.sub_title, (
                f"header {a.sub_title!r} does not carry the cwd {shown!r}"
            )
    _run(body())


def test_seat_registration_grows_the_count_by_the_harness_tool():
    """The one late-arriving tool. The count before and after registration
    must differ by exactly one, and the header must repaint to match."""
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)):
            a.tools_enabled = True
            a.seat.registered = False
            before = len(a._all_tools())
            a.seat.registered = True
            after = len(a._all_tools())
            assert after == before + 1

            a._update_header()
            assert f"tools:{after}" in a.sub_title
    _run(body())


# --------------------------------------------------------------------------
# the key itself
# --------------------------------------------------------------------------

def test_the_palette_is_reachable_at_all():
    """The palette has a door. This is the arm the last regression needed.

    ⚠️ IT ASKS THE SCREEN, NOT THE BINDING TABLE. A binding assertion would
    now be wrong by ruling: ctrl+p SHOULD be plan mode, and the shadow is
    intentional. What must stay true is that a user can still get to the
    palette, so this drives the real door and looks at what came up.

    🔴 `a.screen.query(CommandPalette)` RETURNS 0 HERE AND WOULD READ AS A
    FALSE NEGATIVE. Textual PUSHES the palette as a screen, so it is
    `a.screen` itself, not a descendant of it — measured, screen_stack reads
    ['Screen', 'CommandPalette']. The click only SCHEDULES the push, so the
    state is awaited rather than read on the next line.
    """
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            await pilot.click(HeaderIcon)
            for _ in range(20):
                await pilot.pause()
                if isinstance(a.screen, CommandPalette):
                    break
            assert isinstance(a.screen, CommandPalette), (
                "clicking the header icon did not open the palette; the screen "
                f"stack is {[type(s).__name__ for s in a.screen_stack]}"
            )
    _run(body())


def test_footer_has_no_commands_button_and_header_opens_palette():
    async def body():
        a = make_app()
        async with a.run_test(size=(190, 48)) as pilot:
            footer = a.screen.query_one(ContextFooter)
            assert "commands" not in " ".join(str(w.content) for w in footer.query("Static"))
            await pilot.click(HeaderIcon)
            for _ in range(20):
                await pilot.pause()
                if isinstance(a.screen, CommandPalette):
                    break
            assert isinstance(a.screen, CommandPalette)
    _run(body())
