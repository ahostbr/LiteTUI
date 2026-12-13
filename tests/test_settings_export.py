"""`litetui --settings-schema` / `--set-settings`: what LiteSuite's Model Hub renders and saves."""
import json

import pytest

from litetui import settings_export as ex


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("LITETUI_DATA_ROOT", str(tmp_path))
    return tmp_path


def _field(schema, tab, key):
    for t in schema["tabs"]:
        if t["id"] == tab:
            for sec in t["sections"]:
                for f in sec["fields"]:
                    if f["key"] == key:
                        return f
    raise AssertionError(f"{tab}/{key} not exported")


def test_every_engine_tab_is_exported_with_its_settings(data_root):
    schema = ex.schema()
    assert [t["id"] for t in schema["tabs"]] == list(ex.ENGINE_TABS)
    kv = _field(schema, "basalt", "basalt_kv")
    assert kv["kind"] == "choice" and "int8" in [c[1] for c in kv["choices"]]
    assert _field(schema, "basalt", "basalt_vram_elastic")["kind"] == "bool"
    assert _field(schema, "strata", "strata_max_context")["label"]
    assert _field(schema, "model", "backend")["kind"] == "choice"


def test_a_saved_setting_reads_back_and_a_bad_one_is_refused_whole(data_root):
    out = ex.set_settings({"basalt_max_running": 2, "basalt_kv": "fp16"})
    assert out["saved"] == {"basalt_max_running": 2, "basalt_kv": "fp16"}
    assert out["applies"]["basalt_kv"] == "restart"
    assert _field(ex.schema(), "basalt", "basalt_max_running")["value"] == 2
    with pytest.raises(ValueError, match="not one of"):
        ex.set_settings({"basalt_max_running": 3, "basalt_kv": "bogus"})
    assert json.loads((data_root / "settings.json").read_text())["basalt_max_running"] == 2


def test_blank_clears_an_optional_setting(data_root):
    ex.set_settings({"basalt_spec": 4})
    ex.set_settings({"basalt_spec": ""})
    assert _field(ex.schema(), "basalt", "basalt_spec")["value"] is None


def test_secrets_are_never_exported(data_root):
    schema = ex.schema(["model"])
    for t in schema["tabs"]:
        for sec in t["sections"]:
            for f in sec["fields"]:
                if f.get("sensitive"):
                    assert f["value"] is None and f["saved"] is None
