"""The file called "full output" holds the whole output, masked, up to a ceiling that is named when it is hit.

Measured 2026-12-26 over 160 stored conversations: of 194 capped results, all 91 from the shells had been cut to
their last 50 KB and all 32 from MCP to their first 50,000 characters BEFORE they were saved as "Full output".
"""
import asyncio
import sys
from types import SimpleNamespace

import pytest

from litetui import mcp_client, sanitize, tasks, tool_context
from litetui.app import LiteTUI
from litetui.plugins import core_tools

LINES = "".join(f"line {i:06d} of the build log\n" for i in range(6000))  # 180,000 characters
SECRET = "sk-live-9f8e7d6c5b4a"


def _saved(folder):
    files = list((folder / "tool-raw").glob("tool-*.txt"))
    assert len(files) == 1
    return files[0].read_text(encoding="utf-8")


def test_a_long_shell_output_is_saved_from_its_first_line(tmp_path):
    raw = core_tools._bash_completed_result("FIRST ERROR\n" + LINES, "", 1)
    shown = tool_context.cap_tool_result(raw, tmp_path, tmp_path, "powershell")
    assert "FIRST ERROR" in shown and "[command exited with code 1]" in shown
    assert "Full output: " in shown
    assert _saved(tmp_path) == raw and raw.startswith("FIRST ERROR\n" + LINES)


def test_a_real_command_keeps_its_first_line(tmp_path):
    script = tmp_path / "many.py"
    script.write_text("print('FIRST LINE')\nfor i in range(6000): print('line', i, 'x' * 20)\n", encoding="utf-8")
    raw = core_tools._run_shell([sys.executable, str(script)], shell=False, timeout=60, cwd=str(tmp_path))
    assert raw.startswith("FIRST LINE") and "line 5999" in raw


@pytest.mark.parametrize("result", [
    {"content": [{"type": "text", "text": LINES + "THE END"}]},
    {"no_blocks": LINES + "THE END"},
])
def test_a_long_mcp_result_keeps_its_end(tmp_path, result):
    raw = mcp_client._flatten_content(result)
    shown = tool_context.cap_tool_result(raw, tmp_path, tmp_path, "mcp__x__y")
    assert "THE END" in shown and "THE END" in _saved(tmp_path)


def test_the_saved_file_is_masked_like_the_shown_text(tmp_path):
    raw = LINES + f"OPENAI_API_KEY={SECRET}\n" + LINES + "\x1b[31mred\x1b[0m\n"
    shown = tool_context.cap_tool_result(raw, tmp_path, tmp_path, "bash")
    saved = _saved(tmp_path)
    assert SECRET not in saved + shown and "\x1b" not in saved + shown
    assert "OPENAI_API_KEY=[redacted]" in saved


def test_the_ceiling_is_named_and_the_file_is_not_called_full(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "SAVED_CAP", 100_000)
    raw = "START\n" + LINES + "END"
    shown = tool_context.cap_tool_result(raw, tmp_path, tmp_path, "bash")
    saved = _saved(tmp_path)
    assert len(saved) < 101_000 and saved.startswith("START") and saved.endswith("END")
    assert tasks._CUT_MARK in saved
    assert "Full output" not in shown and "Output with its middle cut" in shown and "all of it" not in shown


def test_the_ceiling_never_splits_a_key_from_its_name(monkeypatch):
    monkeypatch.setattr(tasks, "SAVED_CAP", 40_000)
    row = f"A_LONG_NAME_FOR_A_SECRET={SECRET * 4}\n"
    for shift in range(0, len(row), 7):
        raw = "x" * shift + "\n" + row * 2000
        assert SECRET[:8] not in sanitize.clean(tasks.bound_output(raw))


def test_clean_in_pieces_equals_clean_in_one_go(monkeypatch):
    text = (f"a\x1b[31mb\nMY_TOKEN={SECRET}\n" + '{"api_key": "' + SECRET + '"}\nplain prompt_tokens: 12\n') * 200
    whole = sanitize.redact_secrets(sanitize.strip_escapes(text))
    monkeypatch.setattr(sanitize, "_CLEAN_PIECE", 97)
    assert sanitize.clean(text) == whole and SECRET not in whole and "prompt_tokens: 12" in whole
    assert sanitize.clean("") == "" and sanitize.clean("no newline at all " * 50) == "no newline at all " * 50


def test_a_background_result_is_masked_in_its_log_and_in_the_mail(tmp_path, monkeypatch):
    from litetui import paths

    monkeypatch.setattr(paths, "data_root", lambda: tmp_path)
    mail = []
    app = SimpleNamespace(_save_background=lambda: None, _deliver_inbox=mail.append)
    task = tasks.new_task("powershell", {"command": "env"}, "c1")

    async def result():
        return f"SERVICE_TOKEN={SECRET}\ndone"

    asyncio.run(LiteTUI._run_background(app, task, result()))
    log = tasks.log_path(task, tmp_path).read_text(encoding="utf-8")
    assert "SERVICE_TOKEN=[redacted]" in log and "SERVICE_TOKEN=[redacted]" in mail[0]["body"]
    assert SECRET not in log + mail[0]["body"]


def test_a_compaction_slice_keeps_the_end_of_a_tool_result():
    text = LiteTUI._serialize_slice([{"role": "tool", "content": "HEAD " + "x" * 9000 + " 3 failed, 40 passed"}])
    assert "HEAD" in text and text.endswith("3 failed, 40 passed") and "tool result truncated" in text
    assert len(text) < 2100
    assert LiteTUI._serialize_slice([{"role": "tool", "content": "y" * 2000}]) == "[Tool result]: " + "y" * 2000


def test_a_small_result_is_cleaned_and_not_saved(tmp_path):
    out = asyncio.run(tool_context.admit_tool_result(f"MY_SECRET={SECRET}\x1b[0m", tmp_path, tmp_path, "bash"))
    assert out == "MY_SECRET=[redacted]" and not (tmp_path / "tool-raw").exists()
