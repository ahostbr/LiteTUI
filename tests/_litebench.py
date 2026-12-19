"""Helpers for the litebench-mode tests: a fake OpenAI-compatible server, a fake MCP server, a config.

The real CLI runs in a subprocess against them. No engine, no model, no network beyond loopback.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL = "fake-model"
PROMPT = "You are being evaluated. Use only the tools provided."

#: A stdio MCP server with three tools. Every call is appended to argv[1], so a test can count them.
MCP_SERVER = r'''
import json, sys
TOOLS = [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
         for n in ("alpha", "beta", "secret")]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        with open(sys.argv[1], "a", encoding="utf-8") as log:
            log.write(msg["params"]["name"] + "\n")
        result = {"content": [{"type": "text", "text": "ran " + msg["params"]["name"]}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


class FakeOpenAI:
    """Streams one reply per request. `replies` is a list of functions (body) -> list of steps;
    the last one repeats. A step is a number (seconds to wait) or a chunk to send; the chunk
    "BREAK" closes the connection in the middle of the answer. A reply that starts with "LATE" opens
    only after its first wait, as some engines do; one that is "REFUSE" is an HTTP 500."""

    def __init__(self, replies=None):
        self.replies = replies or [lambda body: [text("ok"), done("stop"), usage(5, 1)]]
        self.chats: list[dict] = []
        self.paths: list[str] = []
        self.sent_ms: list[float | None] = []  # first to last token of each reply, as really sent
        self.open_now = self.open_most = 0
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                fake.paths.append(self.path)
                if self.path.rstrip("/").endswith("/models"):
                    return self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
                return self._json(404, {"error": "not here"})

            def do_POST(self):
                fake.paths.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not self.path.endswith("/chat/completions"):
                    return self._json(404, {"error": "not here"})
                with fake._lock:
                    fake.chats.append(body)
                    reply = fake.replies[min(len(fake.chats), len(fake.replies)) - 1]
                    fake.open_now += 1
                    fake.open_most = max(fake.open_most, fake.open_now)
                try:
                    self._stream(reply(body))
                finally:
                    with fake._lock:
                        fake.open_now -= 1

            def _stream(self, steps):
                if steps == ["REFUSE"]:
                    return self._json(500, {"error": {"message": "out of memory"}})
                if steps[0] == "LATE":
                    time.sleep(steps[1])
                    steps = steps[2:]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                due = time.perf_counter()
                sent = []
                for step in steps:
                    if isinstance(step, (int, float)):
                        due += step  # against the clock, so late wake-ups do not add up
                        time.sleep(max(0, due - time.perf_counter()))
                    elif step == "BREAK":
                        self.close_connection = True
                        self.connection.close()
                        return
                    else:
                        self._chunk("data: " + json.dumps(step) + "\n\n")
                        if step["choices"] and not step["choices"][0]["finish_reason"]:
                            sent.append(time.perf_counter())
                fake.sent_ms.append((sent[-1] - sent[0]) * 1000 if sent else None)
                self._chunk("data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")

            def _chunk(self, text):
                data = text.encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def _json(self, status, data):
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *args: None  # the client hanging up is not news
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _delta(delta, finish=None, **more):
    return {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **more}


def text(content):
    return _delta({"role": "assistant", "content": content})


def thought(content):
    return _delta({"role": "assistant", "reasoning_content": content})


def call(name, arguments="{}"):
    return _delta({"role": "assistant", "tool_calls": [
        {"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": arguments}}]})


def done(reason, **more):
    return _delta({}, reason, **more)


def usage(prompt, completion):
    return {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": MODEL, "choices": [],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}}


def config(folder: Path, **changes) -> Path:
    """A valid bench config with the fake MCP server, after `changes`. None takes a key out."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_mcp.py"
    script.write_text(MCP_SERVER, encoding="utf-8")
    data = {
        "schema": "litebench.bench-config/1",
        "run_id": "run-1",
        "system_prompt": PROMPT,
        "mcp": {"bench": {"command": sys.executable, "args": [str(script), str(folder / "calls.txt")]}},
        "tools_allow": ["mcp__bench__alpha", "mcp__bench__beta"],
        "settings": {"temperature": 0.25, "seed": 1234, "thinking_level": "off"},
        "budgets": {"max_turns": 5, "max_output_tokens": 777},
        "snapshot_out": str(folder / "snapshot.json"),
        **changes,
    }
    path = folder / "bench.json"
    path.write_text(json.dumps({k: v for k, v in data.items() if v is not None}), encoding="utf-8")
    return path


def argv(config_path: Path, url: str, *more: str) -> list[str]:
    return ["--mode", "litebench", "--bench-config", str(config_path), "--backend", "custom",
            "--base-url", url, "--server-mode", "connect", "--model", MODEL, *more]


def _env(home: Path) -> dict:
    from _isolated_home import isolated_environment
    env = {**os.environ, **isolated_environment(home), "PYTHONPATH": str(ROOT / "src")}
    env.pop("LITETUI_DATA_ROOT", None)  # the mode has to set its own
    return env


_FLAGS = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def run_cli(*args: str, home: Path, code: str | None = None, env: dict | None = None):
    """The CLI to its end, or `code` in a fresh interpreter with the same environment."""
    start = ["-c", code] if code else ["-m", "litetui.cli"]
    return subprocess.run([sys.executable, *start, *args], capture_output=True, text=True, cwd=ROOT,
                          env={**_env(home), **(env or {})}, timeout=90, **_FLAGS)


class Rpc:
    """`litetui --rpc ...` with its events in a queue."""

    def __init__(self, args: list[str], *, home: Path, cwd: Path, env: dict | None = None,
                 start: tuple[str, ...] = ("-m", "litetui.cli")):
        self.errors = open(cwd / "stderr.txt", "w+", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(
            [sys.executable, *start, "--rpc", *args], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.errors, text=True, encoding="utf-8", bufsize=1,
            cwd=cwd, env={**_env(home), **(env or {})}, **_FLAGS)
        self.events: list[dict] = []
        self._queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self._queue.put(line)
        self._queue.put(None)

    def send(self, **command):
        self.proc.stdin.write(json.dumps(command) + "\n")
        self.proc.stdin.flush()

    def until(self, *types: str, timeout: float = 60, **match) -> dict:
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                line = self._queue.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                break
            event = json.loads(line)
            self.events.append(event)
            if event["type"] in types and all(event.get(k) == v for k, v in match.items()):
                return event
        self.errors.seek(0)
        raise AssertionError(f"no {types} {match}; events: {[e['type'] for e in self.events]}\n"
                             f"{self.events[-3:]}\nstderr: {self.errors.read()[-3000:]}")

    def close(self) -> int:
        try:
            self.send(type="shutdown", id="bye")
            return self.proc.wait(timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            return self.proc.wait()
        finally:
            self.errors.close()
