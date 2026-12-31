"""Every path setting has the system's own "Choose ..." button, and a wrong choice answers at once.

No dialog is opened here: `path_field.choose` is replaced.
"""
import pytest

from test_last_used import Fake, close, open_app, record, settle, until
from litetui import path_field, settings_export
from litetui.settings_screen import SettingsScreen
from litetui.settings_ui_model import PATH_FIELDS


def test_every_path_setting_is_marked_for_the_other_screens():
    from litetui.settings_ui_model import SETTINGS_TABS

    rows = {row["key"]: row for tab in settings_export.schema([t.tab_id for t in SETTINGS_TABS])["tabs"]
            for section in tab["sections"] for row in section["fields"]}
    marked = {name: rows[name]["path"] for name in PATH_FIELDS if name in rows}
    assert len(marked) >= 12 and marked == {name: PATH_FIELDS[name] for name in marked}
    assert not any("path" in row for name, row in rows.items() if name not in PATH_FIELDS)

def test_a_wrong_choice_is_said_in_one_sentence(tmp_path):
    other = tmp_path / "notepad.exe"
    other.write_text("x")
    server = tmp_path / "llama-server.exe"
    server.write_text("x")
    assert path_field.problem("llama_executable", str(server)) == ""
    assert "not llama-server" in path_field.problem("llama_executable", str(other))
    assert "no file" in path_field.problem("llama_executable", str(tmp_path / "gone.exe"))
    assert "not a .basalt file" in path_field.problem("basalt_config", str(other))
    assert "no folder" in path_field.problem("llama_models_dirs", f"{tmp_path},{tmp_path / 'gone'}")
    assert path_field.problem("llama_models_dirs", "") == ""
    assert path_field.clean(f'"{server}"') == str(server)  # as a drop on the terminal pastes it
    assert path_field.start_folder("llama_executable", str(tmp_path / "gone" / "x.exe")) == str(tmp_path)


@pytest.mark.asyncio
async def test_each_field_has_its_button_and_a_choice_lands_in_the_box(monkeypatch, tmp_path):
    Fake(monkeypatch)
    record("lmstudio", "used")
    asked = []

    def choose(name, value, title):
        asked.append((name, title))
        return str(tmp_path / "gone")

    monkeypatch.setattr(path_field, "choose", choose)
    session, app = open_app()
    try:
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            app.push_screen(SettingsScreen(app.settings))
            await pilot.pause(1)
            screen = app.screen
            shown = [name for name in PATH_FIELDS if screen.query(f"#f-{name}")]
            assert len(shown) >= 12  # NInfer's two only on a 5090
            assert all(screen.query(f"#choose-{name}") and screen.query(f"#open-{name}") for name in shown)
            screen.query_one("#choose-llama_models_dirs").press()
            await until(pilot, lambda: screen.query_one("#f-llama_models_dirs").value == str(tmp_path / "gone"))
            assert asked == [("llama_models_dirs", "Choose folder")]
            await until(pilot, lambda: "no folder" in str(screen.query_one("#wrong-llama_models_dirs").render()))
    finally:
        close(app, session)
