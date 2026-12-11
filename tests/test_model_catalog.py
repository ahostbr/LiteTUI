"""The offline engine catalogue: `litetui --list-models`, `--model` on an engine, and the RPC list/pick."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui import model_catalog
from litetui.launch_options import LaunchOptions


@pytest.fixture
def packs(tmp_path, monkeypatch):
    files = [tmp_path / "Qwen4-35B-A3B-NVFP4.basalt", tmp_path / "Other-IQ3.basalt"]
    for f in files:
        f.write_bytes(b"")
    monkeypatch.setattr(model_catalog, "_engine_paths",
                        lambda settings, backend: files if backend == "basalt" else [])
    return files


def test_engine_models_lists_every_file_and_marks_the_saved_pick(packs):
    settings = SimpleNamespace(basalt_config=str(packs[1]))
    rows = model_catalog.engine_models(settings, "basalt")
    assert [(r["slug"], r["current"]) for r in rows] == [("Qwen4-35B-A3B-NVFP4", False), ("Other-IQ3", True)]


def test_resolve_is_case_insensitive_and_strips_the_strata_prefix(tmp_path, monkeypatch):
    cfg = tmp_path / "strata-Qwen4-27B.json"
    monkeypatch.setattr(model_catalog, "_engine_paths", lambda settings, backend: [cfg])
    assert model_catalog.resolve_engine_model(SimpleNamespace(), "strata", "qwen4-27b") == cfg
    assert model_catalog.resolve_engine_model(SimpleNamespace(), "strata", "nope") is None
    assert model_catalog.resolve_engine_model(SimpleNamespace(), "lmstudio", "qwen4-27b") is None


def test_main_prints_json_per_backend_and_reports_a_failing_one(packs, monkeypatch, capsys):
    monkeypatch.setattr("litetui.settings.load", lambda: SimpleNamespace(basalt_config=""))
    model_catalog.main(["basalt", "lmstudio"])
    out = json.loads(capsys.readouterr().out)
    assert [r["slug"] for r in out["basalt"]] == ["Qwen4-35B-A3B-NVFP4", "Other-IQ3"]
    assert "error" in out["lmstudio"]


def test_model_on_an_engine_selects_its_file_without_start_server(packs):
    values = LaunchOptions().overrides(SimpleNamespace(), "basalt", "other-iq3")
    assert values["basalt_config"] == str(packs[1])
    # A name with no file leaves the saved choice alone (no key written, no refusal).
    assert "basalt_config" not in LaunchOptions().overrides(SimpleNamespace(), "basalt", "missing")


def test_rpc_model_state_adds_the_engine_files_it_is_not_serving(packs):
    from litetui.app import LiteTUI

    app = SimpleNamespace(backend=SimpleNamespace(name="basalt", models={}), model_rows={},
                          available_models=[], model_id="", settings=SimpleNamespace(basalt_config=str(packs[0])),
                          _engine_pick=None)
    state = LiteTUI._rpc_model_state(app)
    assert [(m["slug"], m["current"], m["loaded"]) for m in state["models"]] == [
        ("Qwen4-35B-A3B-NVFP4", True, False), ("Other-IQ3", False, False)]
    app._engine_pick = ("basalt", "Other-IQ3")
    assert [m["current"] for m in LiteTUI._rpc_model_state(app)["models"]] == [False, True]


def test_pick_engine_model_sets_the_file_before_any_conversation(packs, monkeypatch):
    import dataclasses

    from litetui.plugins import model_switch

    seen = {}
    app = SimpleNamespace(
        backend=SimpleNamespace(name="basalt", set_settings=lambda s: seen.setdefault("backend", s)),
        settings=dataclasses.make_dataclass("S", [("basalt_config", str)])(""), convo_dir=None,
        _rpc_emit_model_state=lambda: seen.setdefault("emitted", True))
    picked = []
    monkeypatch.setattr(model_switch, "_record_engine_pick", lambda a, m: picked.append(m))
    assert model_switch.pick_engine_model(app, "other-iq3") is True
    assert app.settings.basalt_config == str(packs[1])
    assert picked == ["Other-IQ3"] and seen["emitted"]
    assert model_switch.pick_engine_model(app, "missing") is False
