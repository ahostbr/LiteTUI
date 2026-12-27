"""`--mode litebench` at the command line: what it refuses, and where its data goes."""
from __future__ import annotations

import json
from dataclasses import fields
from importlib import import_module

import pytest

from _litebench import argv, config, run_cli
from litetui import litebench_mode
from litetui.plugins import PLUGIN_LOAD_ORDER
from litetui.settings import Settings
from litetui.version import __version__

URL = "http://127.0.0.1:9/v1"


def test_a_host_can_ask_whether_this_litetui_has_the_mode(tmp_path):
    r = run_cli("--litebench-info", home=tmp_path)
    assert r.returncode == 0, r.stderr
    said = json.loads(r.stdout)
    limits = said.pop("limits")
    assert said == {"ok": True, "schema": "litebench.bench-config/1", "version": __version__}
    assert limits == {name: getattr(Settings(), name) for name in limits}
    assert {"tool_iterations", "max_tokens_tools", "thinking_level", "autocompact_enabled"} <= limits.keys()


def test_a_host_learns_the_limits_the_user_works_with(tmp_path):
    his = {"tool_iterations": 300, "max_tokens_tools": 20000, "thinking_level": "high",
           "ninfer_thinking_budget": 16384, "autocompact_enabled": True, "autocompact_at_percent": 70}
    (tmp_path / "settings.json").write_text(json.dumps({**his, "user_name": "Not for the host"}), encoding="utf-8")
    r = run_cli("--litebench-info", home=tmp_path, env={"LITETUI_DATA_ROOT": str(tmp_path)})
    limits = json.loads(r.stdout)["limits"]
    assert his.items() <= limits.items() and "Not for the host" not in r.stdout, r.stderr
    # What it says can go back as it is.
    budgets = {"max_turns": limits.pop("tool_iterations"), "max_output_tokens": limits.pop("max_tokens_tools")}
    litebench_mode.read_config(config(tmp_path / "run", settings=limits, budgets=budgets))


@pytest.mark.parametrize("more, reason", [
    (["--start-server"], "never starts a server"),
    (["--load-model"], "--load-model cannot be used"),
    (["--context-length", "4096"], "--context-length cannot be used"),
    (["--agent", "Someone"], "--agent cannot be used"),
    (["--owner", "Someone", "--memory", "C:/x"], "--owner, --memory cannot be used"),
    (["--system-prompt", "Be nice"], "--system-prompt cannot be used"),
    (["--prompts-dir", "x"], "--prompts-dir cannot be used"),
])
def test_flags_that_load_or_add_something_are_refused(tmp_path, more, reason):
    args = argv(config(tmp_path / "run"), URL)
    if more == ["--start-server"]:  # argparse itself refuses it beside --server-mode
        args = [a for a in args if a not in ("--server-mode", "connect")]
    r = run_cli(*args, *more, home=tmp_path / "home")
    assert r.returncode == 2 and reason in r.stderr, r.stderr
    assert not (tmp_path / "run" / "litetui-data").exists()  # refused before anything is written


@pytest.mark.parametrize("args, reason", [
    (["--mode", "litebench"], "needs --bench-config"),
    (["--bench-config", "x.json"], "needs --mode litebench"),
    (["--mode", "litebench", "--bench-config", "x.json"], "must be an absolute path"),
])
def test_the_mode_and_its_config_come_together(tmp_path, args, reason):
    r = run_cli(*args, home=tmp_path)
    assert r.returncode == 2 and reason in r.stderr, r.stderr


@pytest.mark.parametrize("changes, more, reason", [
    ({"schema": "litebench.bench-config/9"}, [], "this LiteTUI reads"),
    ({}, ["--load-model"], "--load-model cannot be used"),
])
def test_the_program_that_opened_the_terminal_is_told_why(tmp_path, changes, more, reason):
    """The pane of a contestant closes with it; the file (T1475) is how the host learns the reason."""
    told = tmp_path / "why.txt"
    r = run_cli(*argv(config(tmp_path / "run", **changes), URL), *more, home=tmp_path / "home",
                env={"LITETUI_LAUNCH_REFUSAL_FILE": str(told)})
    assert r.returncode == 2 and reason in r.stderr, r.stderr
    assert reason in told.read_text(encoding="utf-8")


def test_a_shortened_flag_cannot_start_the_mode_without_its_isolation(tmp_path):
    args = argv(config(tmp_path / "run"), URL)
    # prescan reads only the full names. argparse takes unique short forms, and --mod is not one.
    args[args.index("--mode")] = "--mod"
    args[args.index("--bench-config")] = "--bench-c"
    r = run_cli(*args, home=tmp_path / "home")
    assert r.returncode == 2 and "ambiguous option: --mod" in r.stderr, r.stderr


def test_it_only_attaches_to_a_named_model_on_a_named_backend(tmp_path):
    path = config(tmp_path / "run")
    auto = ["--mode", "litebench", "--bench-config", str(path), "--backend", "custom", "--model", "m"]
    assert "--server-mode connect" in run_cli(*auto, home=tmp_path / "home").stderr
    connect = ["--mode", "litebench", "--bench-config", str(path), "--backend", "custom", "--server-mode", "connect"]
    assert "--backend and --model" in run_cli(*connect, home=tmp_path / "home").stderr


@pytest.mark.parametrize("changes, reason", [
    ({"schema": "litebench.bench-config/9"}, "this LiteTUI reads 'litebench.bench-config/1'"),
    ({"tools_allow": None}, "missing tools_allow"),
    ({"tool_allow": []}, "unknown tool_allow"),
    ({"system_prompt": " "}, "system_prompt must be text"),
    ({"settings": {"temprature": 0}}, "no setting temprature"),
    ({"settings": {"wake_after_compact": True}}, "wake_after_compact is fixed"),
    ({"settings": {"groq_api_key": "x"}}, "must not hold a key"),
    ({"budgets": {"max_turns": 0}}, "whole number above 0"),
    ({"budgets": {"max_tea": 1}}, "unknown budget max_tea"),
    ({"snapshot_out": "here.json"}, "snapshot_out must be an absolute path"),
    ({"mcp": {"bench": "run me"}}, "mcp must be an object of servers"),
])
def test_a_config_that_is_not_understood_is_refused_by_name(tmp_path, changes, reason):
    with pytest.raises(ValueError, match=reason):
        litebench_mode.read_config(config(tmp_path / "run", **changes))


def test_a_data_folder_that_holds_something_is_refused(tmp_path):
    path = config(tmp_path / "run")
    litebench_mode.read_config(path)
    (tmp_path / "run" / "litetui-data").mkdir()
    litebench_mode.read_config(path)  # empty is fine
    (tmp_path / "run" / "litetui-data" / "settings.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        litebench_mode.read_config(path)


#: The real command line, stopped right after it has written the run's folder.
PROBE = """
import json
from litetui import cli, litebench_mode
prepare = litebench_mode.prepare
def stop(bench):
    prepare(bench)
    from litetui import paths
    from litetui.settings import load
    s = load()
    print(json.dumps({"data": str(paths.data_root()), "convos": str(paths.CONVO_DIR), "llama": str(paths.LLAMA_DIR),
                      "turns": s.tool_iterations, "tokens": s.max_tokens_tools, "temperature": s.temperature,
                      "compact": s.autocompact_enabled, "off": s.plugins_disabled, "mcp": s.mcp_enabled}))
    raise SystemExit(0)
litebench_mode.prepare = stop
cli.main()
"""


def test_the_run_has_its_own_data_folder_and_settings(tmp_path):
    path = config(tmp_path / "run")
    # The user's own overrides must not reach the run.
    r = run_cli(*argv(path, URL), home=tmp_path / "home", code=PROBE,
                env={"LM_TOOL_ITERS": "99", "LITETUI_MAX_TOKENS": "88"})
    assert r.returncode == 0, r.stderr
    seen = json.loads(r.stdout)
    folder = str(tmp_path / "run" / "litetui-data")
    assert seen["data"] == folder
    assert seen["convos"].startswith(folder) and seen["llama"].startswith(folder)
    assert (seen["turns"], seen["tokens"], seen["temperature"]) == (5, 777, 0.25)
    assert seen["compact"] is False and seen["mcp"] is True
    assert "harness" in seen["off"]


# ── Nothing new may start acting by itself without being looked at ─────────────────────────────

#: On by default and harmless in a bench run: drawing, finding files, speed of a server, a safety net.
HARMLESS = {
    "autoscroll", "compact_keep_first_order", "egress_block_enabled", "image_viewer_enabled", "show_stop_line", "show_thinking",
    "llama_default_kv_quant", "llama_scan_hf_cache", "llama_scan_litesuite", "llama_scan_lmstudio",
    "ninfer_fast_prefill_kernel", "tts_litesuite_first",  # nothing speaks with tts_enabled off
}


def test_every_setting_that_is_on_by_default_is_classified():
    on = {f.name for f in fields(Settings) if getattr(Settings(), f.name) is True}
    on = {name for name in on if not name.startswith("footer_show_")}
    assert "autocompact_enabled" in on  # the search finds what it is for
    unknown = on - HARMLESS - litebench_mode.FORCED.keys() - litebench_mode.UNASKED.keys() - {"mcp_enabled"}
    assert not unknown, f"decide in litebench_mode.FORCED or HARMLESS what a bench run does with {unknown}"


def test_every_plugin_that_starts_something_is_classified():
    plugins = [import_module(name).PLUGIN for name in PLUGIN_LOAD_ORDER]
    assert litebench_mode.PLUGINS_OFF <= {p.id for p in plugins}
    starts = {p.id for p in plugins if p.activate is not None}
    assert "scheduler" in starts
    # These only read settings and draw.
    assert starts - litebench_mode.PLUGINS_OFF == {"model-switch", "reload-plugins", "themes"}


def test_every_forced_setting_exists():
    assert litebench_mode.FORCED.keys() <= {f.name for f in fields(Settings)}
