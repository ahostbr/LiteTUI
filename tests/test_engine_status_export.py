"""`litetui --engine-status`: what Model Hub shows beside each engine's Load / Unload (read-only)."""
from litetui import engine_status_export as ex


class _Up:
    def __init__(self, settings):
        self.name = settings.backend

    def host(self):
        return "http://127.0.0.1:8091"

    @staticmethod
    def _health_state(host):
        return "loaded"

    def loaded_models(self):
        return ["Qwen4-35B"]

    def chosen_model(self):
        return "Qwen4-35B"


class _Broken:
    def __init__(self, settings):
        from litetui.llm_backend import BackendError
        raise BackendError("no NInfer engine is registered")


def test_a_serving_engine_reports_its_host_state_and_model(monkeypatch, tmp_path):
    monkeypatch.setenv("LITETUI_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("litetui.llm_backend.make_backend", lambda s: _Up(s))
    row = ex.status(["basalt"])["basalt"]
    assert row == {"state": "loaded", "host": "http://127.0.0.1:8091", "loaded": ["Qwen4-35B"], "next": "Qwen4-35B"}


def test_one_engine_failing_is_that_engines_row_not_the_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("LITETUI_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("litetui.llm_backend.make_backend",
                        lambda s: _Broken(s) if s.backend == "ninfer" else _Up(s))
    out = ex.status(["basalt", "ninfer"])
    assert out["basalt"]["state"] == "loaded"
    assert out["ninfer"]["state"] is None and "registered" in out["ninfer"]["error"]
