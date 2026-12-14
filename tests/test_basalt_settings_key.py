"""A Basalt start failure remembered under the settings that produced it. The
repeated-start guard in engine_autostart must see a Basalt load setting, not
only ninfer's argv fields (T1338 was measured on ninfer; Basalt inherits the guard)."""
from __future__ import annotations

from litetui import basalt_engine
from litetui.basalt_backend import BasaltBackend
from litetui.engine_autostart import remember_failure, declined_words
from litetui.llm_backend import BackendError
from litetui.settings import Settings


class App:
    def __init__(self):
        self.backend = BasaltBackend(Settings(backend="basalt", basalt_max_context=150000))
        self.settings = self.backend._settings
        self.model_id = ""
        self.input_box = None
        self._rpc = False
        self._spawned_marker = False

    def system_message(self, text):
        pass


def test_changing_a_basalt_load_setting_unblocks_a_repeated_start():
    app = App()
    failure = BackendError("Not enough VRAM: the Basalt start with context 150000 failed.")
    failure.reason = "vram"
    remember_failure(app, failure)
    assert declined_words(app, "typed") is not None, "the failure was remembered"

    app.settings.basalt_max_context = 32768
    assert declined_words(app, "typed") is None, (
        "changing basalt_max_context must unblock a send under the same settings; "
        "the guard only keyed ninfer fields")
