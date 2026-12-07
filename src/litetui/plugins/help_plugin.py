"""/help — the command reference, and the screen that shows it.

HelpScreen moved here with its command: one owner for the help surface.
The app's CSS still styles #help-box and friends — Textual styles by
selector at runtime, so the class's home does not matter to the skin.
"""
from functools import partial

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static

from litetui.settings import THINKING_LEVELS
from litetui.plugins import PluginManifest
from litetui.side_panel import SwapButton, close_dialog, present_dialog


class HelpBody(Widget):
    """The help content, host-agnostic. Exits through `close_dialog`.

    THE PERCENTAGE MOVES UP A LEVEL; THE BOX DOES NOT KEEP IT. `#help-box` was
    a DIRECT child of `HelpScreen` at `height: 80%`, so its base was the screen.
    Inserting this body between them re-bases that 80% on whatever this widget
    is -- and at `height: auto` the base would be derived from the very box it
    constrains, which is the fixed-point-less shape PickerBody's comment
    measured (content settled at 10 rows for children needing 14).

    So the 80% lives HERE, taken off the screen exactly as before, and the box
    caps at 100% OF THIS. Same rendered height on the modal path; in a sidebar
    `SidePanel`'s `> *` rule overrides this to the panel's full height, which is
    what a strip wants.
    """

    DEFAULT_CSS = """
    HelpBody { width: auto; height: 80%; align: center middle; layout: vertical; }
    """

    BINDINGS = [
        # `q` closes. NOT `escape`: `SidePanel` already binds escape to cancel
        # the dialog, and a second binding for the same key one level down is a
        # coin toss over which fires. On the modal path the screen below carries
        # both, exactly as it always did.
        Binding("q", "close", "Close", show=False),
    ]

    def __init__(self, body: str):
        super().__init__()
        self._body = body

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box"):
            yield Static("Commands & keys", id="help-title")
            with VerticalScroll(id="help-scroll"):
                yield Static(self._body, id="help-body", markup=False)
            with Horizontal(id="help-buttons"):
                yield Button("Close", variant="primary", id="help-close")
                # `.inline` because it shares a row with Close -- SwapButton's
                # own `width: 100%` would take the whole row otherwise.
                yield SwapButton(classes="inline")

    # -- state carry across a live host swap --------------------------------
    def get_state(self) -> dict:
        """Carry the SCROLL POSITION across a swap.

        Help is one long scroll, and the reason to dock it is usually to read it
        beside the chat. Rebuilding at the top would send the reader back to
        line one at the exact moment they asked for a better view of line 200.
        """
        return {"scroll_y": self.query_one("#help-scroll", VerticalScroll).scroll_y}

    def set_state(self, state: dict) -> None:
        y = state.get("scroll_y")
        if y:
            self.query_one("#help-scroll", VerticalScroll).scroll_to(y=y, animate=False)

    def action_close(self) -> None:
        close_dialog(self, None)

    @on(Button.Pressed, "#help-close")
    def _close(self, event: Button.Pressed) -> None:
        event.stop()
        close_dialog(self, None)


class HelpScreen(ModalScreen[None]):
    """Scrollable, dismissable help. Same content as /help, readable.

    NOT replaced by `_ModalHost`: `app.py`'s centering rule names this class
    (`ConfirmStop, PickerScreen, HelpScreen, SettingsScreen, ...`), so routing
    the modal path through the generic host would change what the modal IS.
    Bindings stay here as well as on the body -- a ModalScreen is what has focus
    when the dialog opens as a modal.
    """

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
    ]

    def __init__(self, body: str):
        super().__init__()
        self._body = body

    def compose(self) -> ComposeResult:
        yield HelpBody(self._body)

    def action_close(self) -> None:
        self.dismiss(None)


_KEYS = (
    "Esc     stop the current turn (asks first; Esc again = force)\n"
    "Ctrl+T  toggle agent tools (bash, read, write, web_fetch)\n"
    "drag    select text  |  Ctrl+Shift+C  copy the selection\n"
    "Shift+drag  select with the TERMINAL instead (system clipboard) —\n"
    "        the app captures the mouse, so a plain drag never reaches it\n"
)


def _live_keys(app) -> str:
    """The keys bound right now (what the old /keys panel listed), read from Textual, so the list cannot go
    stale. Empty when the app cannot say (a test double)."""
    try:
        active = app.active_bindings
    except Exception:  # noqa: BLE001 - a help screen never fails on its own extras
        return ""
    show = getattr(app, "get_key_display", None)
    rows = {}
    for key, ab in active.items():
        b = ab.binding
        if not b.description:
            continue
        shown = show(b) if callable(show) else (b.key_display or key)
        rows.setdefault(b.description, shown)
    if not rows:
        return ""
    return "Bound right now:\n" + "".join(f"  {k:<14}{d}\n" for d, k in sorted(rows.items(), key=lambda r: r[1].lower()))


def _cmd_help(app, name: str, arg: str) -> None:
    # Scrollable dialog with a Close button. Both factories are built from ONE
    # string here rather than passed twice -- `picker.pick`'s reason: two
    # factories built at two places are two chances for the sidebar and the
    # modal to show different help.
    #
    # /keys opens this same dialog at the keys (Ryan, 2026-12-04, audit page,
    # help_keys = "merge"); it used to toggle Textual's separate key panel.
    keys = _KEYS + _live_keys(app)
    keys_first = name == "/keys" or arg.strip().lower() == "keys"
    text = (
        "/settings        open the settings panel (every knob, scrollable)\n"
        "/skills [name]   list discovered skills, or show one as the model sees it\n"
        "/new             start a new conversation (new file on disk)\n"
        "/agent-new NAME  make an agent (its own folder) and switch to it\n"
        "/clear /cls      clear the DISPLAY only — conversation untouched\n"
        "/system <text>   set the system prompt\n"
        "/model [n]       show or switch model\n"
        "/think [level]   thinking level: "
        + ", ".join(THINKING_LEVELS)
        + ", unset\n"
        "/mark            drag a marker onto the screen; send ships the "
        "screenshot + coords here\n"
        "/cron            scheduled prompts: add/list/rm/on/off/run "
        "(fires while the app is open)\n"
        "/goal <objective> evidence-driven continuation; status/pause/resume/clear\n"
        "/loop            the loop panel; /loop <15m> <p> adds one\n"
        "/calendar /cal   the month; click a day to view, add or edit its jobs\n"
        "/compact [hint]  summarise older messages, keep the last "
        + (f"~{app.settings.compact_keep_recent_tokens} tokens"
           if getattr(app.settings, "compact_keep_recent_tokens", 0)
           else f"{app.settings.compact_keep_recent} messages")
        + "\n"
        "/convos          list saved conversations\n"
        "/resume <n|id>   load a saved conversation (id = uuid prefix)\n"
        "/reconnect       reconnect   |   /quit  exit\n"
        "/keys            this help, opened at the keys\n"
        + ("" if keys_first else keys) +
        "store: .agents/<Name>/ holds memory.md, soul.md, handoff.md and memories/\n"
        "       conversations/<uuid>/ holds convo.jsonl and conversation settings\n"
        "       .convos/<uuid>/ is a read-only legacy archive\n"
        "       the agent is told its owned home path in the system prompt\n"
        "footer: live context usage — ctx used / window"
    )
    owner_dir = getattr(app, '_owner_memory_dir', None)
    if owner_dir is not None:
        # Owner mode: the files the agent is told about are the owner folder's.
        text = text.replace(
            "store: .agents/<Name>/ holds memory.md, soul.md, handoff.md and memories/\n",
            f"store: {owner_dir} holds SOUL.md, NOW.md, DOMAIN.md (owner mode)\n")
    if keys_first:
        text = "Keys\n" + keys + "\nCommands\n" + text
    present_dialog(app, partial(HelpBody, text), partial(HelpScreen, text))


def _register(ctx) -> None:
    ctx.command(
        ("/help", "/?"), _cmd_help,
        palette="Help",
        help="Commands and keyboard shortcuts.",
        group="app",
        order=20,
    )
    ctx.command(
        ("/keys",), _cmd_help,
        palette="Keys",
        help="Which keys do what right now (the help, opened at the keys).",
        group="app",
        order=30,
    )


PLUGIN = PluginManifest(id="help", register=_register)
