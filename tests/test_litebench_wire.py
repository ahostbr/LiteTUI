"""Litebench mode, proven by what a server receives: the real CLI, a fake engine, a fake MCP server."""
from __future__ import annotations

import json
import subprocess

import pytest

from _litebench import MODEL, PROMPT, ROOT, FakeOpenAI, Rpc, argv, call, config, done, text, usage


def checkout() -> str:
    return subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=ROOT, capture_output=True,
                          text=True, check=True).stdout


@pytest.fixture
def session(tmp_path):
    opened = []

    def start(fake, *more, **changes):
        path = config(tmp_path / "run", **changes)
        rpc = Rpc(argv(path, fake.url, *more), home=tmp_path / "home", cwd=tmp_path)
        opened.extend([rpc, fake])
        return rpc
    yield start
    for item in opened:
        item.close()


#: Plain LiteTUI, except that it does not join the fleet: a test must not register a seat.
NO_SEAT = '''
from litetui import app, cli
async def registered(self): return True
app.LiteTUI._register_owned_startup = registered
cli.main()
'''


def names(body):
    return sorted(t["function"]["name"] for t in body.get("tools", []))


def test_the_model_gets_the_bench_prompt_and_tools_and_nothing_else(session, tmp_path):
    (tmp_path / "AGENT_INDEX.md").write_text("PROJECT INDEX", encoding="utf-8")  # normally injected
    before = checkout()
    fake = FakeOpenAI([lambda body: [call("mcp__bench__alpha"), done("tool_calls"), usage(9, 2)],
                       lambda body: [call("mcp__bench__secret"), done("tool_calls"), usage(9, 2)],
                       lambda body: [text("finished"), done("stop"), usage(9, 2)]])
    rpc = session(fake)
    assert rpc.until("ready")["launch_error"] is None
    rpc.send(type="prompt", id="p", message="Do the task.")
    rpc.until("turn_end")

    first = fake.chats[0]
    assert first["messages"] == [{"role": "system", "content": PROMPT},
                                 {"role": "user", "content": "Do the task."}]
    assert names(first) == ["mcp__bench__alpha", "mcp__bench__beta"]
    assert (first["model"], first["temperature"], first["seed"], first["max_tokens"]) == (MODEL, 0.25, 1234, 777)

    # An allowed tool runs. One that the server has but the bench did not allow does not.
    assert (tmp_path / "run" / "calls.txt").read_text(encoding="utf-8").split() == ["alpha"]
    results = [m["content"] for m in fake.chats[2]["messages"] if m["role"] == "tool"]
    assert "ran alpha" in results[0] and "unknown tool" in results[1]
    assert [m["content"] for m in fake.chats[2]["messages"] if m["role"] == "system"] == [PROMPT]
    assert len(fake.chats) == 3

    assert checkout() == before  # the run left nothing in LiteTUI's own folder


def test_without_the_mode_the_same_probe_sees_litetuis_own_prompt_and_tools(tmp_path):
    """The control: if this saw the bench prompt too, the test above would prove nothing."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "settings.json").write_text(json.dumps(
        {"user_name_asked": True, "skills_enabled": False, "plugins_disabled": ["harness", "scheduler"]}),
        encoding="utf-8")
    fake = FakeOpenAI()
    rpc = Rpc(["--backend", "custom", "--base-url", fake.url, "--server-mode", "connect", "--model", MODEL],
              home=tmp_path / "home", cwd=tmp_path,
              env={"LITETUI_DATA_ROOT": str(data), "LITETUI_NO_HARNESS": "1"}, start=("-c", NO_SEAT))
    try:
        rpc.until("ready")
        rpc.send(type="prompt", id="p", message="Do the task.")
        rpc.until("turn_end")
        body = fake.chats[0]
        assert "recap" in body["messages"][0]["content"]
        assert len(names(body)) > 5
    finally:
        rpc.close()
        fake.close()
