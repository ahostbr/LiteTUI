"""A `/command` sent as an rpc `prompt` must end the host's turn.

Ryan 2026-12-12, LiteChat on Basalt: "loaded engine but just thinking wont reply".
`/engine start` went in as a prompt, ran as a command, and no `turn_end` came, so
LiteSuite's LiteTuiAdapter waited forever.
"""
import asyncio

from litetui import rpc


class _Worker:
    group = "chat"

    def __init__(self) -> None:
        self.is_finished = False

    async def wait(self) -> None:
        self.is_finished = True


class _App:
    def __init__(self, command) -> None:
        self.command = command
        self.events: list[dict] = []
        self.shown: list[str] = []
        self.workers: list[_Worker] = []
        self.pending = None

    def system_message(self, text, *args, **kwargs) -> None:
        self.shown.append(str(text))

    _system = system_message

    def _rpc_emit(self, data: dict) -> None:
        if data.get("type") == "turn_start":
            self._rpc_turn_starts = getattr(self, "_rpc_turn_starts", 0) + 1
        self.events.append(data)

    def _submit_text(self, text, alt_chord, *, source) -> None:
        self.command(self)

    def run_worker(self, coro, **kwargs) -> None:
        self.pending = coro


def test_a_plain_command_returns_its_lines_and_ends_the_turn():
    app = _App(lambda a: a._system("Basalt: starting the engine"))
    rpc._submit_slash_prompt(app, "/engine start")
    assert [e["type"] for e in app.events] == ["text_delta", "turn_end"]
    assert app.events[0]["text"] == "Basalt: starting the engine"
    assert app.events[1]["stopReason"] == "stop"
    assert app.shown == ["Basalt: starting the engine"]  # the TUI still shows it
    assert "system_message" not in vars(app) and "_system" not in vars(app)


def test_a_command_that_starts_a_model_turn_leaves_turn_end_to_that_turn():
    app = _App(lambda a: a._rpc_emit({"type": "turn_start"}))
    rpc._submit_slash_prompt(app, "/skill review")
    assert [e["type"] for e in app.events] == ["turn_start"]


def test_a_command_that_starts_a_chat_worker_ends_the_turn_when_it_finishes():
    def start_compaction(a):
        a.workers.append(_Worker())
    app = _App(start_compaction)
    rpc._submit_slash_prompt(app, "/compact")
    assert app.events == []
    asyncio.run(app.pending)
    assert [e["type"] for e in app.events] == ["turn_end"]
