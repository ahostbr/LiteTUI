"""A first start compiles thousands of files: the person is told at once, not shown a black window."""
import io
import sys

import pytest

from litetui import cli

LINE = "LiteTUI is starting. The first time takes a little longer."


class Terminal(io.StringIO):
    def isatty(self):
        return True


def said(monkeypatch, argv, out):
    monkeypatch.setattr(sys, "argv", ["litetui", *argv])
    monkeypatch.setattr(sys, "stdout", out)
    cli._say_starting()
    return out.getvalue()


@pytest.mark.parametrize("argv", [[], ["--backend", "lmstudio"], ["--agent", "Me"]])
def test_a_person_in_a_terminal_is_told(argv, monkeypatch):
    assert said(monkeypatch, argv, Terminal()) == LINE + "\n"


@pytest.mark.parametrize("argv", [["--rpc"], ["--help"], ["--list-models"], ["--engine-status"], ["prompt", "list"]])
def test_a_command_that_answers_is_not_touched(argv, monkeypatch):
    assert said(monkeypatch, argv, Terminal()) == ""


def test_a_program_reading_the_output_gets_nothing(monkeypatch):
    assert said(monkeypatch, [], io.StringIO()) == ""


def test_it_is_said_before_the_app_is_imported():
    import inspect

    body = inspect.getsource(cli.main)
    assert body.index("_say_starting()") < body.index("bring_over_at_start") < body.index("from litetui.app import")
