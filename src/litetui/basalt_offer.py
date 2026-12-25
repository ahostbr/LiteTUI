"""Asking the person before LiteTUI installs or updates Basalt, and showing how far it has got.

Never silent: what and how big is said first, and only a yes at the keyboard downloads anything.
"""
from __future__ import annotations

import asyncio

from . import basalt_installer
from .picker import pick

_HOW = "Run /engine install in a LiteTUI window to get it."


def person(app) -> bool:
    """Is there someone to ask? Not a headless host or a spawned seat."""
    return not getattr(app, "_rpc", False) and not getattr(app, "_spawned_marker", False)


async def _ask(app, todo) -> bool:
    answer: asyncio.Future = asyncio.get_running_loop().create_future()

    def _picked(choice) -> None:
        if not answer.done():
            answer.set_result(choice == "yes")

    what = f"Basalt {todo.tag}" if todo.asset else "the cuBLAS library"
    pick(app, f"Install {what}? ({todo.size / 1e6:,.0f} MB download)",
         [("yes", "Yes, download and install it"), ("no", "No, not now")], _picked)
    return await answer


async def offer(app, need: str, root=None) -> bool:
    """Offer what `need` calls for and do it. True once it is installed."""
    if not person(app):
        app.system_message(_HOW)
        return False
    if getattr(app, "_basalt_installing", False):
        app.system_message("A Basalt install is already under way.")
        return False
    app._basalt_installing = True
    try:
        app.system_message("Looking for the newest Basalt…")
        todo = await asyncio.to_thread(basalt_installer.plan, need, root)
        app.system_message(todo.describe())
        if not await _ask(app, todo):
            app.system_message("Nothing was downloaded. /engine install gets it whenever you like.")
            return False

        def _say(line: str) -> None:
            app.call_from_thread(app.system_message, line)

        folder = await asyncio.to_thread(basalt_installer.install, todo, _say)
        app.system_message(f"Basalt is installed ({folder.name}).")
        return True
    except basalt_installer.InstallError as exc:
        app.system_message(str(exc))
        return False
    finally:
        app._basalt_installing = False
