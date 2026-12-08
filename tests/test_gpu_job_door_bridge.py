"""T1461: the gpu_job approval door must survive the worker-thread bridge.

Live run 1 (2026-12-08, real engine, real owned seat): the always-ask door
fired for real and DIED with ``NoActiveWorker``. The mechanism: the first
bridge (``_ask_on_loop``) hopped the whole ``_authorize_action`` onto the app
loop with ``run_coroutine_threadsafe`` -- a BARE task with no worker and no
app context. ``show_dialog``'s modal push (``push_screen_wait``) requires an
ACTIVE Textual worker (textual 8.1.0 app.py), and the pushed screen's compose
task needs ``active_app`` in the pushing task's context (the
ask_user_question precedent wraps its push in ``app._context()`` for that).
The bash confirm path never hit it because ``_execute_tool`` awaits the door
INSIDE the ``_stream`` worker; the mocked gpu_job suite never hit it because
FakeApp mocks ``_authorize_action`` away.

The fix (sender ruling 2026-12-08, "run the ask inside a Textual worker"):
``_ask_in_worker`` hops the door into a real worker via the thread-safe
``run_worker``; the worker sets both contexts, so the door behaves exactly as
it does for bash. This test drives the REAL bridge from a REAL worker thread
through the REAL ``_authorize_action`` and the REAL ``ToolApprovalScreen``.
Nothing about the door is mocked -- that is the point: the suite that mocked
it missed exactly this failure.
"""
import threading

import pytest
from _owned_seat import owned_app
from textual.css.query import NoMatches

from litetui import paths
from litetui.plugins import gpu_job_plugin
from litetui.tool_approval import ToolApprovalScreen


@pytest.mark.asyncio
async def test_the_door_answers_from_a_worker_thread_through_the_real_bridge(
        tmp_path, monkeypatch):
    monkeypatch.setenv("LITETUI_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(paths, "CONVO_DIR", tmp_path / ".convos")
    app = owned_app()
    app._connect = lambda: None
    # Owner's own seat, unspawned: confirm_route -> "own" -> the modal door.
    app._spawned_seat, app._owner_seat = False, True

    preview = {
        "command": "nvidia-smi --query-gpu=memory.used,memory.total "
                   "--format=csv,noheader",
        "timeout_s": 60.0,
        "log_path": str(tmp_path / "gate_pr.log"),
        "note": "test bridge",
    }
    box: dict = {}

    def worker():
        # The thread must survive whatever the door does -- a raised door here
        # IS the bug this test was written for (run 1: NoActiveWorker escaped
        # the bridge and killed the job thread).
        try:
            box["refusal"] = gpu_job_plugin._ask_in_worker(app, preview)
        except BaseException as e:  # noqa: BLE001 - the point is to SEE it
            box["error"] = f"{type(e).__name__}: {e}"

    async with app.run_test(size=(120, 40)) as pilot:
        t = threading.Thread(target=worker, daemon=True)
        t.start()

        # The door opens on the app loop; wait for the screen, THEN for the
        # body to compose (run 1's driver queried the buttons one tick after
        # the push and hit "No nodes match" -- a race, not the product).
        screen = None
        for _ in range(200):
            if isinstance(app.screen, ToolApprovalScreen):
                screen = app.screen
                break
            await pilot.pause(0.05)
        assert screen is not None, "the always-ask door never opened"

        allow = None
        for _ in range(200):
            try:
                allow = screen.query_one("#tool-approval-allow")
                break
            except NoMatches:
                await pilot.pause(0.05)
        assert allow is not None, (
            f"the Allow button never composed; worker state: {box!r}")

        await pilot.click("#tool-approval-allow")

        t.join(timeout=15)
        assert not t.is_alive(), "the worker thread never came back"
        assert "error" not in box, f"the door raised on the bridge: {box['error']}"
        # None = approved: _authorize_action returns None, the bridge maps it
        # to None, and the job would proceed.
        assert box.get("refusal") is None, (
            f"approval did not resolve: {box.get('refusal')!r}")