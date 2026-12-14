"""Engine autostart must not call a Basalt server that is still loading "nothing
serving", and settle must not send held messages while the model is still loading."""
from __future__ import annotations

from litetui.basalt_backend import BasaltBackend
from litetui.engine_autostart import nothing_serving, settle, should_hold
from litetui.settings import Settings

MODEL = "Qwen3.8-FN-GSQ-IQ3_S"


class App:
    def __init__(self):
        self.backend = BasaltBackend(Settings(backend="basalt", basalt_host="http://127.0.0.1:8091"))
        self.settings = self.backend._settings
        self.model_id = MODEL
        self._rpc = False
        self._spawned_marker = False
        self._engine_autostart = False
        self._engine_autostart_held = []
        self._pending_input = []

    def _flush_pending_input(self):
        pass

    def system_message(self, text):
        pass


def test_a_still_loading_server_is_not_nothing_serving(monkeypatch):
    app = App()
    monkeypatch.setattr(BasaltBackend, "_health_state", staticmethod(lambda host, timeout=2.0: "loading"))
    assert not nothing_serving(app), "a still-loading server is serving, not nothing"
    assert not should_hold(app, "typed"), "a typed send must not start a second engine"


def test_settle_does_not_treat_still_loading_as_served(monkeypatch):
    app = App()
    app._engine_autostart = True
    held = {"text": "hello"}
    app._engine_autostart_held = [held]
    app._pending_input = [held]
    monkeypatch.setattr(BasaltBackend, "_health_state", staticmethod(lambda host, timeout=2.0: "loading"))
    assert settle(app, app.backend) is False, "held messages must not be sent while loading"
