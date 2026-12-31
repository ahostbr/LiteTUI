"""Recording never fetches a model: it loads what is on this PC or names the button."""
import sys

import pytest

from litetui import optional_python
from litetui import stt_backend as s


def _model(hub, revision, files=("config.json", "model.bin", "tokenizer.json")):
    folder = hub / "models--Systran--faster-whisper-base.en" / "snapshots" / revision
    folder.mkdir(parents=True)
    for name in files:
        (folder / name).write_bytes(b"x")
    return folder


def test_missing_model_is_said_and_no_child_is_started(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(s, "_check_not_silent", lambda p: None)
    monkeypatch.setattr(s, "_run_worker", lambda *a: pytest.fail("a child was started"))
    _model(tmp_path, "half", files=("config.json", "model.bin"))  # without a tokenizer one would be fetched
    with pytest.raises(RuntimeError, match="Download voice-in model"):
        s.transcribe("audio.wav")


def test_a_model_that_is_already_there_is_used_whatever_its_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(s, "_check_not_silent", lambda p: None)
    monkeypatch.setattr(s, "_interpreter", lambda: sys.executable)
    loaded = []
    monkeypatch.setattr(s, "_run_worker", lambda exe, wav, model: loaded.append(model) or "words")
    older = _model(tmp_path, "older")
    assert s.transcribe("audio.wav") == "words"
    assert loaded == [str(older)]
    pinned = _model(tmp_path, s.MODELS["base.en"][0])
    assert s.model_path("base.en") == str(pinned)


def test_child_loads_offline_and_the_button_takes_the_pinned_revision():
    assert "local_files_only=True" in s._STT_CHILD
    for size, (revision, _bytes) in s.MODELS.items():
        assert f"faster-whisper-{size}', revision='{revision}'" in s.download_code(size)


def test_install_goes_into_a_python_that_runs(monkeypatch):
    monkeypatch.setattr(optional_python, "candidates", lambda: ["placeholder", sys.executable])
    monkeypatch.setattr(optional_python, "supports", lambda exe, modules: exe == sys.executable)
    assert optional_python.install_target() == sys.executable


@pytest.mark.asyncio
async def test_settings_says_what_the_button_fetches(tmp_path, monkeypatch):
    from textual.app import App
    from textual.widgets import Select, Static

    from litetui import voice_install
    from litetui.settings import Settings
    from litetui.settings_screen import SettingsScreen

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(optional_python, "resolve", lambda *modules: None)

    class Host(App):
        def on_mount(self):
            self.push_screen(SettingsScreen(Settings()))

    async with Host().run_test(size=(130, 46)) as pilot:
        screen = pilot.app.screen

        async def said():
            await pilot.pause()
            await screen.workers.wait_for_complete()
            await pilot.pause()
            return str(screen.query_one("#voice-dl-what", Static).render())

        text = await said()
        assert "faster-whisper-base.en (148 MB)" in text and str(tmp_path) in text
        assert "92 MB, 274 MB on disk" in text and str(voice_install.folder()) in text
        screen.query_one("#f-stt_model", Select).value = "small.en"
        assert "faster-whisper-small.en (486 MB)" in await said()
