"""`--mode litebench`: LiteTUI as a benchmark contestant.

A benchmark needs to know exactly what the model was given. In this mode the model receives one
system message and one set of tools, both named by the caller's config file, and LiteTUI adds
nothing: no skills, no memory, no fleet identity, no turn it starts by itself. The data folder is new
for each run, so the user's own settings and conversations are not read or written. What the user has
set for daily work and should count here too, the host learns from `info` and sends back.

The mode attaches to a server that is already running. It never starts one and never loads a model.

This module must not import `litetui.paths` at module level: `paths.CONVO_DIR` is fixed at import,
and `prescan` has to set LITETUI_DATA_ROOT before that.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CONFIG_SCHEMA = "litebench.bench-config/1"
SNAPSHOT_SCHEMA = "litebench.litetui-snapshot/1"

_KEYS = {
    "schema", "run_id", "system_prompt", "mcp", "tools_allow", "settings", "budgets",
    "snapshot_out", "events_out", "data_root",
}
_REQUIRED = ("schema", "run_id", "system_prompt", "mcp", "tools_allow", "settings", "snapshot_out")

#: Settings that make LiteTUI act, speak or write by itself. Written into the run's settings.json,
#: and refused in the config: a caller that could switch one back on would not be measuring the model.
#: `test_every_setting_that_is_on_by_default_is_classified` fails when a new one appears.
FORCED: dict[str, Any] = {
    "auto_continue_after_thinking": False,
    "wake_after_compact": False,
    "clear_screen_after_compact": False,
    "retry_repeating_reply": False,
    "codex_native_engine": False,
    "sidecar_enabled": False,
    "skills_enabled": False,
    "slot_persist_llama": False,
    "slot_persist_strata": False,
    "tool_auto_background_s": 0,
    "tool_context_mode": "off",
    "tools_disabled": [],
    "tools_enabled": True,
    "tts_enabled": False,
    "user_name_asked": True,
}

#: Off unless the caller asks for it, as `info` tells it to when the user works with it.
UNASKED: dict[str, Any] = {"autocompact_enabled": False}

#: Plugins that start turns or background work by themselves, or (tool_search) hold tools back until
#: the model asks for them. The rest only add tools and commands, and `tools_allow` covers those.
#: `test_every_plugin_that_starts_something_is_classified` fails when a new one appears.
PLUGINS_OFF = frozenset({
    "harness", "scheduler", "spawn_agent", "goal-loop", "skills", "tool_search", "glassbox",
})

#: Budget name -> the setting that enforces it. The others are the caller's to enforce.
_BUDGET_SETTINGS = {"max_turns": "tool_iterations", "max_output_tokens": "max_tokens_tools"}
_BUDGETS = {*_BUDGET_SETTINGS, "max_wall_s"}

#: How hard the user lets a model think, and what happens when the context is full.
_WORKING_SETTINGS = (
    "thinking_level", "lmstudio_graded_thinking_models", "ninfer_thinking_budget",
    "strata_reasoning_budget_tokens", "strata_thinking_floor",
    "autocompact_enabled", "autocompact_at_percent", "compact_max_tokens", "compact_max_tool_iters",
    "compact_keep_recent", "compact_keep_recent_tokens", "compact_chunk_tokens", "compact_thinking_level",
    "compact_keep_first_order",
)

_SAMPLING = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty", "presence_penalty", "frequency_penalty",
             "seed", "stop")

#: Flags that start a server, load a model, or bring in an identity or a prompt of their own.
_REFUSED_FLAGS = {
    "load_model": "--load-model", "server_command": "--server-command",
    "server_executable": "--server-executable", "model_path": "--model-path",
    "context_length": "--context-length", "agent": "--agent", "create_agent": "--create-agent",
    "owner": "--owner", "memory": "--memory", "convo": "--convo", "system_prompt": "--system-prompt",
    "system_prompt_file": "--system-prompt-file", "role_prompt_file": "--role-prompt-file",
    "cognitive_file": "--cognitive-file", "prompts_dir": "--prompts-dir",
}


@dataclass(frozen=True)
class BenchLaunch:
    run_id: str
    system_prompt: str
    tools_allow: frozenset[str]
    mcp: dict[str, Any]
    settings: dict[str, Any]
    budgets: dict[str, int]
    snapshot_out: Path
    events_out: Path | None
    data_root: Path


def info() -> dict[str, Any]:
    """What `--litebench-info` prints: how a host learns that this LiteTUI has the mode.

    `limits` are the user's own settings. The mode itself does not read them, so the host sends them
    back, the first two as budgets and the rest as settings: a benchmark then thinks, compacts and
    stops as LiteTUI does in the user's daily work. One that is not set is left out.
    """
    from litetui.settings import load
    from litetui.version import __version__
    settings = load()
    return {"ok": True, "schema": CONFIG_SCHEMA, "version": __version__,
            "limits": {name: value for name in (*_BUDGET_SETTINGS.values(), *_WORKING_SETTINGS)
                       if (value := getattr(settings, name)) is not None}}


def prescan(argv: list[str]) -> BenchLaunch | None:
    """Read the bench config, if this launch has one, and point LiteTUI at its own data folder.

    Runs before the first import of `litetui.paths`. Raises ValueError with the reason to refuse.
    Nothing is written yet: `prepare` does that, once the other flags have been checked.
    """
    import argparse

    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--mode")
    parser.add_argument("--bench-config")
    seen, _ = parser.parse_known_args(argv)
    if seen.mode != "litebench":
        if seen.bench_config is not None:
            raise ValueError("--bench-config needs --mode litebench")
        return None
    if not seen.bench_config:
        raise ValueError("--mode litebench needs --bench-config <file>")
    path = Path(seen.bench_config)
    raw = _load(path)
    # Before `_check`: it imports litetui.settings, and that imports litetui.paths.
    os.environ["LITETUI_DATA_ROOT"] = str(_data_root(path, raw))
    launch = _check(path, raw)
    os.environ["LITETUI_NO_HARNESS"] = "1"
    os.environ["LITETUI_HOOKS"] = "off"
    os.environ["LITETUI_DISABLE_UPDATE_CHECK"] = "1"
    from litetui.settings import ENV_OVERRIDES
    for name in (*ENV_OVERRIDES.values(), "LITETUI_CODEX_ENGINE"):
        os.environ.pop(name, None)  # the user's own overrides would change the run unseen
    return launch


def _absolute(raw: dict, key: str) -> Path | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f"bench config: {key} must be an absolute path")
    return Path(value)


def _data_root(path: Path, raw: dict) -> Path:
    return _absolute(raw, "data_root") or path.parent / "litetui-data"


def read_config(path: Path) -> BenchLaunch:
    """The config, checked. ValueError says what is wrong with it."""
    return _check(path, _load(path))


def _load(path: Path) -> dict[str, Any]:
    if not path.is_absolute():
        raise ValueError("--bench-config must be an absolute path")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"cannot read the bench config: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"the bench config is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("the bench config must be a JSON object")
    if raw.get("schema") != CONFIG_SCHEMA:
        raise ValueError(f"bench config: schema is {raw.get('schema')!r}; this LiteTUI reads {CONFIG_SCHEMA!r}")
    return raw


def _check(path: Path, raw: dict[str, Any]) -> BenchLaunch:
    if missing := [key for key in _REQUIRED if key not in raw]:
        raise ValueError(f"bench config: missing {', '.join(missing)}")
    if unknown := sorted(raw.keys() - _KEYS):
        raise ValueError(f"bench config: unknown {', '.join(unknown)}")
    for key in ("run_id", "system_prompt"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ValueError(f"bench config: {key} must be text")
    if not isinstance(raw["mcp"], dict) or not all(isinstance(v, dict) for v in raw["mcp"].values()):
        raise ValueError("bench config: mcp must be an object of servers by name, {} for none")
    tools = raw["tools_allow"]
    if not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools):
        raise ValueError("bench config: tools_allow must be a list of tool names")
    settings = _settings(raw["settings"])
    budgets = _budgets(raw.get("budgets") or {})
    for budget, name in _BUDGET_SETTINGS.items():
        if budget in budgets:
            settings[name] = budgets[budget]
    data_root = _data_root(path, raw)
    if data_root.exists() and (not data_root.is_dir() or any(data_root.iterdir())):
        raise ValueError(f"bench config: the data folder is not empty: {data_root}")
    snapshot_out = _absolute(raw, "snapshot_out")
    if snapshot_out is None:
        raise ValueError("bench config: snapshot_out must be an absolute path")
    return BenchLaunch(
        run_id=raw["run_id"], system_prompt=raw["system_prompt"], tools_allow=frozenset(tools),
        mcp=raw["mcp"], settings=settings, budgets=budgets, snapshot_out=snapshot_out,
        events_out=_absolute(raw, "events_out"), data_root=data_root)


def _settings(raw: Any) -> dict[str, Any]:
    from dataclasses import fields

    from litetui.settings import Settings
    if not isinstance(raw, dict):
        raise ValueError("bench config: settings must be an object, {} for none")
    if unknown := sorted(raw.keys() - {f.name for f in fields(Settings)}):
        raise ValueError(f"bench config: this LiteTUI has no setting {', '.join(unknown)}")
    if fixed := sorted(raw.keys() & {*FORCED, "mcp_enabled", "plugins_disabled"}):
        raise ValueError(f"bench config: {', '.join(fixed)} is fixed in litebench mode")
    if secret := sorted(name for name in raw if name.endswith(("_api_key", "_token"))):
        raise ValueError(f"bench config: {', '.join(secret)}: a config file must not hold a key")
    return dict(raw)


def _budgets(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ValueError("bench config: budgets must be an object")
    if unknown := sorted(raw.keys() - _BUDGETS):
        raise ValueError(f"bench config: unknown budget {', '.join(unknown)}")
    for name, value in raw.items():
        if type(value) is not int or value <= 0:
            raise ValueError(f"bench config: budget {name} must be a whole number above 0")
    return dict(raw)


def check_args(args: Any) -> None:
    """Refuse every flag that would start something, load something or add to the prompt."""
    if args.server_mode == "start":
        raise ValueError("litebench mode never starts a server; --start-server cannot be used")
    if used := [flag for name, flag in _REFUSED_FLAGS.items() if getattr(args, name, None)]:
        raise ValueError(f"{', '.join(used)} cannot be used in litebench mode")
    if args.server_mode != "connect":
        raise ValueError("litebench mode needs --server-mode connect: it only attaches to a running server")
    if not args.backend or not args.model:
        raise ValueError("litebench mode needs --backend and --model")
    if args.backend == "claude":
        raise ValueError("litebench mode cannot limit the tools of the claude backend")


def prepare(launch: BenchLaunch) -> None:
    """Write the run's own settings.json and mcp.json."""
    launch.data_root.mkdir(parents=True, exist_ok=True)
    settings = {**UNASKED, **launch.settings, **FORCED, "mcp_enabled": bool(launch.mcp),
                "plugins_disabled": sorted(PLUGINS_OFF)}
    _write(launch.data_root / "settings.json", settings)
    _write(launch.data_root / "mcp.json", {"mcpServers": launch.mcp})


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def missing_tools(launch: BenchLaunch, offered: list[dict]) -> list[str]:
    """Allowed tools that nothing provides. A run without them would measure something else."""
    return sorted(launch.tools_allow - {spec["function"]["name"] for spec in offered})


def request_messages(launch: BenchLaunch, conversation: list[dict]) -> list[dict]:
    """The messages as sent: the bench's system message, then the conversation without any other."""
    from litetui.turn_engine import with_valid_tool_arguments
    rest = [m for m in conversation if m.get("role") != "system"]
    return with_valid_tool_arguments([{"role": "system", "content": launch.system_prompt}, *rest])


#: The answer to a tool call while compacting. It must not run: it would count as the model's work.
NO_TOOL_NOW = "[not run] no tools while compacting; reply with the summary"


def compact_prompt(prompt: str) -> str:
    """LiteTUI's compaction prompt without its first step, saving to a memory that a bench run has not.
    The whole prompt when it is worded differently and that step cannot be told apart."""
    opening = prompt.partition("\n\n")[0]
    _, has_step, rest = prompt.partition("STEP 2 \N{EM DASH} ")
    summary, has_end, _ = rest.partition("\n\nDO NOT CONTINUE")
    if not has_step or not has_end:
        return prompt
    return (f"{opening}\n\nDo not call a tool and do not go on with the task: you are compacting now.\n\n"
            f"{summary[:1].upper()}{summary[1:]}")


# ── What the run really had ─────────────────────────────────────────────────────────────────────


def build_snapshot(app: Any) -> dict[str, Any]:
    """What this contestant runs with, read from the running app and not from the config."""
    from litetui.version import __version__
    launch: BenchLaunch = app._bench
    offered = app._all_tools()
    sent = app._effective_request_overrides()
    return {
        "schema": SNAPSHOT_SCHEMA,
        "run_id": launch.run_id,
        "litetui_version": __version__,
        "backend": app.backend.name,
        "base_url": app.backend.base_url(),
        "model": app.model_id,
        "thinking_level": app.thinking_level,
        "sampling": {name: sent[name] for name in _SAMPLING if sent.get(name) is not None},
        "sampling_not_sent": [n for n in _SAMPLING if launch.settings.get(n) is not None and sent.get(n) is None],
        "max_output_tokens": app.settings.max_tokens_tools,
        "max_turns": app.settings.tool_iterations,
        "autocompact_at_percent": app.settings.autocompact_at_percent if app.settings.autocompact_enabled else None,
        "budgets": launch.budgets,
        "budgets_enforced_here": sorted(launch.budgets.keys() & _BUDGET_SETTINGS.keys()),
        "tools_offered": [spec["function"]["name"] for spec in offered],
        "tools_missing": missing_tools(launch, offered),
        "mcp_servers": sorted(app.mcp.servers),
        "prompt_sha256": hashlib.sha256(launch.system_prompt.encode()).hexdigest(),
        "prompt_chars": len(launch.system_prompt),
        "plugins_off": sorted(PLUGINS_OFF),
        "settings_fixed": FORCED,
        "launch_error": app._cli_launch_error,
    }


def announce(app: Any) -> None:
    """Write the snapshot, whole or not at all, and tell the host. Once per launch."""
    if app._bench_announced:
        return
    app._bench_announced = True
    snapshot = build_snapshot(app)
    path = app._bench.snapshot_out
    part = path.with_name(path.name + ".part")
    _write(part, snapshot)
    os.replace(part, path)
    app._rpc_emit({"type": "litebench.ready", "snapshot": snapshot})


# ── One measured request ────────────────────────────────────────────────────────────────────────


async def bench_request(app: Any, command: dict[str, Any]) -> None:
    """Send one streamed request and report when its tokens came.

    The messages go out as they are: no history, no prompt of ours, no tools. The clock runs here,
    next to the socket, so the pipe to the host is not part of the measurement. Rates are left to
    the host, which works them out the same way for every route.

    Never raises: a failure is a sample with `error`. Sent once: a quiet retry would be timed as
    one slow request.
    """
    from litetui import model_transport

    started_at = time.time()
    start = time.perf_counter()
    first = first_content = last = None
    content: list[str] = []
    reasoning: list[str] = []
    usage = timings = finish = error = None
    deltas = 0
    optional = {k: command[k] for k in ("max_tokens", "seed") if command.get(k) is not None}
    try:
        checked = model_transport.for_app(app)
        if type(checked) is not model_transport.OpenAITransport:
            raise ValueError(f"the {app.backend.name} backend cannot be measured this way")
        client = app.client.with_options(max_retries=0)
        _ = client.chat.completions  # the library imports this on first use: 0.3 s that are not the engine's
        transport = model_transport.OpenAITransport(client, backend=app.backend)
        start = time.perf_counter()
        stream = await transport.create(
            model=app.model_id, messages=command["messages"], temperature=command["temperature"], stream=True,
            stream_options={"include_usage": True}, **optional)
        async for chunk in stream:
            now = time.perf_counter()
            if chunk.usage is not None:
                usage = chunk.usage.model_dump(exclude_none=True)
            timings = (chunk.model_extra or {}).get("timings") or timings
            if not chunk.choices:
                continue
            finish = chunk.choices[0].finish_reason or finish
            delta = chunk.choices[0].delta
            extra = delta.model_extra or {}
            text = delta.content or ""
            thought = extra.get("reasoning_content") or extra.get("reasoning") or ""
            if not text and not thought:
                continue
            first = first if first is not None else now
            last = now
            if text:
                first_content = first_content if first_content is not None else now
                content.append(text)
            if thought:
                reasoning.append(thought)
            deltas += 1
    except Exception as exc:  # noqa: BLE001 - every failure is a sample that says so
        error = f"{type(exc).__name__}: {exc}"
    end = time.perf_counter()

    def ms(at: float | None, since: float | None = start) -> float | None:
        return None if at is None or since is None else (at - since) * 1000

    app._rpc_emit({
        "type": "bench.sample", "id": command.get("id"), "t_start_ms": started_at * 1000,
        "ttft_ms": ms(first), "first_content_ms": ms(first_content), "decode_ms": ms(last, first),
        "total_ms": ms(end), "usage": usage, "timings": timings, "deltas": deltas,
        "finish_reason": finish, "content": "".join(content), "reasoning": "".join(reasoning), "error": error,
    })


def request_refusal(app: Any, command: dict[str, Any]) -> str | None:
    """Why this `bench.request` cannot be sent; None when it can."""
    if getattr(app, "_bench", None) is None:
        return "bench.request needs --mode litebench"
    if app._cli_launch_error or not app._bench_announced:
        return app._cli_launch_error or "not ready yet; wait for litebench.ready"
    if not isinstance(command.get("messages"), list) or not command["messages"]:
        return "messages must be a list"
    if not isinstance(command.get("temperature"), (int, float)):
        return "temperature must be a number"
    return None
