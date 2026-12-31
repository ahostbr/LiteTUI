"""A lost window ends the process (2026-12-30)."""
from types import SimpleNamespace

from litetui import console_watch


def _app(asked):
    return SimpleNamespace(exit=lambda: None, call_from_thread=lambda f: asked.append(f.__name__))


def test_nothing_is_watched_without_a_console():
    assert console_watch.start(_app([]), alive=lambda: False) is None


def test_a_console_that_stays_is_left_alone_and_one_failed_call_proves_nothing():
    asked, ended, answers = [], [], iter([True, True, False, True] + [True] * 1000)
    thread = console_watch.start(_app(asked), alive=lambda: next(answers), end=ended.append, every=0.001, grace=0)
    thread.join(0.2)
    assert thread.is_alive() and asked == [] and ended == []


def test_a_lost_console_closes_the_app_and_then_ends_the_process():
    asked, ended, answers = [], [], iter([True])
    thread = console_watch.start(_app(asked), alive=lambda: next(answers, False), end=ended.append, every=0.001, grace=0.2)
    thread.join(5)
    assert asked == ["<lambda>"] and ended == [0]
