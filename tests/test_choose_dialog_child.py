"""choose() with a real child process running the real dialog script; only tkinter is a stand-in, so no
window opens (FirstTouch, 1 January: every result crashed, because each other test replaced choose())."""
import os

import pytest

from litetui import path_field

_TKINTER = '''
import os

class Tk:
    def withdraw(self): pass
    def attributes(self, *a): pass

class filedialog:
    @staticmethod
    def askopenfilename(**kw):
        return os.environ.get("PICKED", "")
    askdirectory = askopenfilename
'''


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    package = tmp_path / "stand_in" / "tkinter"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(_TKINTER, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    return monkeypatch


def test_the_chosen_file_comes_back_even_with_letters_outside_ascii(dialog, tmp_path):
    picked = str(tmp_path / "Dörte 模型" / "llama-server.exe")
    dialog.setenv("PICKED", picked)
    assert path_field.choose("llama_executable", "", "Choose file") == os.path.normpath(picked)


def test_a_closed_dialog_chooses_nothing_and_a_list_field_adds(dialog, tmp_path):
    dialog.setenv("PICKED", "")
    assert path_field.choose("llama_models_dirs", str(tmp_path), "Choose folder") is None
    dialog.setenv("PICKED", str(tmp_path / "more"))
    assert path_field.choose("llama_models_dirs", str(tmp_path), "Choose folder") == f"{tmp_path},{tmp_path / 'more'}"


def test_a_python_without_a_dialog_says_so(dialog, tmp_path):
    (tmp_path / "stand_in" / "tkinter" / "__init__.py").write_text("raise ImportError", encoding="utf-8")
    with pytest.raises(path_field.NoDialog):
        path_field.choose("llama_executable", "", "Choose file")
