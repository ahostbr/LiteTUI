"""Make the repo root importable from tests/.

The tests moved out of the repo root into tests/, and `import app` resolved only
by accident: `python -m pytest` from the root puts the CWD on sys.path. Run
pytest from anywhere else, or as a bare `pytest`, and every module here fails to
import.

This makes it explicit rather than dependent on how you happened to invoke it.
"""

from __future__ import annotations

import ipaddress
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"          # the modules moved; data stays at ROOT


# 🔴 NO `collect_ignore` HERE, AND THAT IS A MEASURED DECISION (T699).
# `test_footer.py` and `test_settings_live.py` used to abort the whole run —
# module-level `sys.exit` / `asyncio.run(main())` raised SystemExit during
# collection, which pytest reports as INTERNALERROR and which kills every other
# file in the invocation. Ignoring them was tried first and does NOT fix it:
# `collect_ignore` covers a directory walk, not a path named on the command
# line, and a disk-derived list is passed file by file. A
# `pytest_ignore_collect` hook did not stop it either.
#     The defect was the module-level side effect, so that is what moved: both
# files now keep their checks, put the tally and the exit behind `__main__`,
# and expose one arm each. They still run as scripts, and they finally run in
# the suite — 48 assertions that had never executed under pytest.
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 🔴 THE SUITE MUST NOT TOUCH THE LIVE FLEET REGISTRY.
#
# Constructing LiteTUI registers a harness seat, and registration passes
# --takeover, which evicts the running instance's row to
# ~/.liteharness/.ghost_evicted_*. Running the tests therefore stole the
# name "LiteTUI" from the user's live app and left the roster naming a test
# process that had already exited.
#
# Disable live transport before test imports, including an inherited empty value.
# Transport tests may override this only after installing their own substitutes.
os.environ["LITETUI_NO_HARNESS"] = "1"
# Inside a LiteSuite pane LiteTUI hides its footer; the tests measure it. Same result from any terminal.
os.environ.pop("LITESUITE_LEAF_ID", None)

# ?? C1: THE INHERITED NO_PROXY MUST NOT BE ABLE TO KILL THE SUITE. httpx 0.28
# turns EVERY NO_PROXY entry into an `all://*<entry>` URL pattern, and a
# BRACKETED IPv6 literal does not parse there (`Invalid port: ':1]'`) — every
# httpx.Client(trust_env=True) in the process dies at construction, which is
# the ~94% of tests that build the app. The seat's inherited value carried
# both `::1` and `[::1]`: the bare form is the valid currency (httpx
# re-brackets it itself), the bracketed twin is not. So: strip brackets from
# entries whose content is a valid IPv6 literal, and touch NOTHING else — a
# healthy environment is never rewritten, and a genuinely malformed entry is
# left for httpx to complain about loudly. WHO emits the bracketed form lives
# in the launcher/LiteSuite, not here; the review deliberately left that open.
def _sanitize_no_proxy(value: str) -> str:
    """Bracketed IPv6 NO_PROXY entries lose their brackets; everything else
    passes through byte-identical (and the return IS the input when nothing
    needed fixing)."""
    out = []
    changed = False
    for entry in value.split(","):
        stripped = entry.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                ipaddress.IPv6Address(stripped[1:-1])
            except ValueError:
                out.append(entry)  # not a valid v6 literal: not ours to fix
                continue
            changed = True
            out.append(stripped[1:-1])
        else:
            out.append(entry)
    return ",".join(out) if changed else value


def _apply_proxy_env_hygiene() -> None:
    """Sanitize both spellings of NO_PROXY in place; only rewrites what it
    actually fixed."""
    for name in ("no_proxy", "NO_PROXY"):
        current = os.environ.get(name)
        if not current:
            continue
        sanitized = _sanitize_no_proxy(current)
        if sanitized != current:
            os.environ[name] = sanitized


_apply_proxy_env_hygiene()


def _checkout_root_listing(root):
    """Include new entries and changed root files, without traversing caches."""
    return {
        item.name: (item.stat().st_size, item.stat().st_mtime_ns) if item.is_file() else None
        for item in root.iterdir()
    }


def _assert_checkout_root_unchanged(root, before):
    after = _checkout_root_listing(root)
    changed = sorted(name for name in before.keys() | after.keys()
                     if name not in before or name not in after or before[name] != after[name])
    assert not changed, f"test wrote checkout root {root}: {changed}"


@pytest.fixture(autouse=True)
def _guard_checkout_root_writes():
    before = _checkout_root_listing(ROOT)
    yield
    _assert_checkout_root_unchanged(ROOT, before)


@pytest.fixture(autouse=True)
def _never_write_the_live_data_root(tmp_path, monkeypatch):
    # Redirect the anchor, not selected writers: authoritative scheduler reads,
    # session/scheduler leases and the data-version lock must share one store.
    # Set the real configuration seam so tests of explicit overrides and the
    # legacy unset behavior can still exercise paths.data_root itself.
    # No eager mkdir: a test that writes nothing must leave tmp_path empty.
    monkeypatch.setenv("LITETUI_DATA_ROOT", str(tmp_path))
    # Mounted NowCard reads the board under Path.home(), independently of the
    # app data root and NO_HARNESS. Use the product's environment resolution so
    # a test's own HOME/USERPROFILE change or Path.home patch still takes effect.
    # A profile container keeps ordinary scratch siblings from being mistaken
    # for sibling user profiles by the deny floor's real home-parent rule.
    home = str(tmp_path / "Users" / "test-profile")
    from _isolated_home import isolated_environment, redirect_cached_home

    for name, value in isolated_environment(home).items():
        monkeypatch.setenv(name, value)
    from litetui import listen_tool, paths, seat_guard

    # Collection can import these modules before the per-test home exists.
    # Share the same cached-default boundary with standalone script guards.
    redirect_cached_home(home, monkeypatch.setattr)
    monkeypatch.setattr(paths, "CONVO_DIR", tmp_path / ".convos")
    monkeypatch.setattr(paths, "LLAMA_DIR", tmp_path / ".llama")
    monkeypatch.setattr(listen_tool, "WORKDIR", tmp_path / "temp-working-dir")
    monkeypatch.setattr(listen_tool, "SERVER_LOG", tmp_path / "temp-working-dir" / "llama_server.log")
    monkeypatch.setattr(seat_guard, "BREADCRUMB", tmp_path / "suspended_seat.json")
    # T1043: every turn meets the fleet floor, read from ~/.litesuite/fleet-policy.json
    # (which EXISTS on the dev box). An absent path here = the built-in default,
    # so the suite never depends on the developer's own policy file.
    monkeypatch.setenv("LITESUITE_FLEET_POLICY", str(tmp_path / "fleet-policy.json"))
    # T1043: the suite runs INSIDE an agent's shell (CLAUDECODE, a LiteSuite pane's
    # LITESUITE_PTY_TERM), which would void or live-verify the owner mark; and every
    # LiteTUI() exports LITETUI_AGENT_SHELL into os.environ. Clear them per test
    # (monkeypatch's undo also removes what an app set), so no test reads the
    # developer's session or reaches the live bridge.
    for name in ("LITETUI_OWNER", "LITETUI_AGENT_SHELL", "CLAUDECODE", "LITESUITE_PTY_TERM",
                 "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_SANDBOX"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _never_read_live_hooks(tmp_path, monkeypatch):
    from litetui import lifecycle_hooks

    monkeypatch.setattr(lifecycle_hooks, "config_paths", lambda workspace: (
        tmp_path / "global-hooks.json", tmp_path / "project-hooks.json"))

# The suite must not meet the first-boot ENGINE PICKER either: this box has
# both engines installed, so a fresh Settings() would push a modal over every
# pilot test. An env-pinned backend is product logic for "nothing to ask"
# (model_switch._activate checks source_of), and lmstudio is the historical
# default every existing test was written against. Tests OF the picker
# monkeypatch.delenv this.
os.environ.setdefault("LITETUI_BACKEND", "lmstudio")
os.environ.setdefault("LITETUI_TEST_USER_NAME_ASKED", "1")

# 🔴 THE SUITE MUST NOT WRITE THE LIVE settings.json EITHER.
#
# Measured 2026-08-20, with a backup and a restore: ONE test run reset the user's
# tool_iterations from 100 back to 48.
#
#   tests/test_no_implicit_model_load.py:124,144   a._on_settings_saved(Settings(...))
#   app.py:3452                                    settings_mod.save(new)   <- no root=
#   settings.settings_path()                       <repo>/settings.json     <- HIS file
#
# The tests build a fresh Settings(...) naming two fields; every OTHER field
# sits at its dataclass default, and settings.py:90 is `tool_iterations = 48`.
# That whole object lands on the live file.
#
# ⚠️ IT LOOKS INTERMITTENT, WHICH IS WHY IT SURVIVED. The running app holds the
# real values in memory and writes them back on its next save, healing the file
# — so the damage is only visible when the app RESTARTS between a test run and
# that next save. Exactly the sequence the user hit: set 100, test run wrote 48,
# restart loaded 48.
#
# 🔴 THE CALL IS INVISIBLE AT THE TEST SITE. Those tests never mention save();
# they call an app method that reaches it three frames down. Grepping the tests
# for `save(` finds nothing, which is why this is a choke-point guard and not a
# fix applied to two call sites — the next test to call an app method that
# persists would reintroduce it, and nobody would see it in review.
#
# Third instance of this class in this repo, all found the same day: the suite
# evicting the live fleet row (a1e8686), the suite polluting .convos (55001fa),
# and this. One missing rule, not three bugs: A TEST MUST NEVER WRITE A PATH THE
# RUNNING APP OWNS.
@pytest.fixture(autouse=True)
def _no_vram_gate_leaks_between_apps(monkeypatch):
    """Clear the module-level VRAM gate default between tests.

    `App.__init__` installs `_vram_gate_allows` via `llm_backend.set_vram_gate`,
    and the suite builds many Apps in one process. Without this, a backend built
    by a LATER test would be stamped with a DEAD app's bound method — which is
    the module-level-state hazard app.py's own plugin docstring warns about,
    arriving through a different door.
    """
    from litetui import llm_backend

    monkeypatch.setattr(llm_backend, "_DEFAULT_VRAM_GATE", None)
    monkeypatch.setattr(llm_backend, "_DEFAULT_LOAD_HOOK", None)


@pytest.fixture(autouse=True)
def _never_read_the_live_agent_registry(tmp_path, monkeypatch):
    """Point `harness.AGENTS_DIR` at an EMPTY per-test directory.

    🔴 WITHOUT THIS, T690 MADE THE SUITE DEPEND ON THE USER'S OPEN WINDOWS. The
    second-instance VRAM gate asks `harness.other_live_litetui()` before every
    model load, and that reads `~/.liteharness/agents/*.json` — the LIVE roster.
    With a LiteTUI window open, two context-length tests went red because the
    gate correctly refused to load a second model; with every window closed the
    same tests passed. Measured on both states, 2026-09-12.
        A SUITE WHOSE RESULT DEPENDS ON WHICH APPS ARE RUNNING IS NOT A SUITE.
    It is the same failure as writing the live settings.json, one fixture below,
    reached by reading instead of writing.

    ⬜ ABSENT, NOT EMPTY — AND `test_a_test_that_touches_nothing_leaves_tmp_path_
    empty` IS WHY. A first cut created the directory, reasoning that an empty one
    keeps the glob running; that fixture runs for EVERY test, so it left a
    stray `agents/` in every tmp_path and the live-state guard went red. It was
    right to: an autouse fixture that plants a directory makes "this test wrote
    nothing" unprovable for the whole suite. `other_live_litetui` answers None
    for a missing directory too, so the gate is inert either way, and the glob
    is exercised properly by `test_second_instance_guard.py`, which builds real
    rows in a directory it owns.
    """
    from litetui import harness as harness_mod

    monkeypatch.setattr(harness_mod, "AGENTS_DIR", tmp_path / "agents")


@pytest.fixture(autouse=True)
def _never_write_the_live_settings(tmp_path, monkeypatch):
    """Redirect the DEFAULT settings path to a per-test temp dir.

    An explicit `root=` is honoured untouched, so tests that already pass
    tmp_path (test_settings.py does, correctly) behave exactly as before. Only
    the root=None case — the live file — is redirected.
    """
    from litetui import settings as settings_mod

    real_settings_path = settings_mod.settings_path

    def redirected(root=None):
        if root is not None:
            return real_settings_path(root)
        return tmp_path / settings_mod.SETTINGS_FILENAME

    monkeypatch.setattr(settings_mod, "settings_path", redirected)


# 🔴 FOURTH INSTANCE OF THE CLASS NAMED DIRECTLY ABOVE: A TEST MUST NEVER
# WRITE A PATH THE RUNNING APP OWNS. This one is the background task store.
#
# Found the way the skills/index.json carve-out was found -- an untracked file
# appeared in a worktree minutes after the code that wrote it shipped. T581's
# arms call `app._save_background()`, which reaches
# `tasks.save(..., paths.ROOT)` three frames down, so a run of the suite
# OVERWRITES the background-tasks.json of anyone running LiteTUI from that
# tree. `tasks.load` then marks those rows LOST at the next boot: a developer's
# real in-flight tasks reported as killed by the app, by a test run.
#
# ⚠️ THE CARD SAID "RESOLVES RELATIVE TO CWD". IT DOES NOT, AND THE
# DISTINCTION DECIDES THE FIX. `paths.ROOT` is derived from `__file__`, so the
# store lands in the REPO ROOT from any working directory -- re-anchoring it or
# chdir-ing a test changes nothing. What was missing is this guard. An arm in
# test_live_state_guard.py pins that, so the next reader does not go hunting a
# cwd bug that has never existed.
#
# `finish` is guarded alongside `save` because it is the OTHER writer: it puts
# the raw output in `<root>/output/tasks/<id>.log`. `load` follows them so a
# test that saves and then loads sees its own rows instead of a stale live file.
# An explicit root is honoured untouched -- test_background_tasks.py and
# test_task_screens.py already pass tmp_path, correctly, and must not change.
@pytest.fixture(autouse=True)
def _never_write_the_live_task_store(tmp_path, monkeypatch):
    """Redirect the LIVE task-store root to a per-test temp dir."""
    from litetui import paths as paths_mod
    from litetui import tasks as tasks_mod

    live = Path(paths_mod.ROOT)
    store = tmp_path / "task-store"

    # Created ON REDIRECT, never eagerly: this fixture is autouse, so an
    # unconditional mkdir puts a `task-store` dir in EVERY test's tmp_path,
    # including tests that never touch the store and assert on tmp_path's
    # contents. That is what broke test_router_record.py's
    # test_the_write_is_atomic_and_leaves_no_tmp -- it asserts the write
    # leaves exactly ["router.json"] behind and got ["router.json",
    # "task-store"]. The mkdir cannot simply be dropped: `tasks.save` calls
    # `tempfile.mkstemp(dir=<root>)` and creates no directory itself.
    def _swap(root):
        if Path(root) != live:
            return root
        store.mkdir(exist_ok=True)
        return store

    real_save, real_load = tasks_mod.save, tasks_mod.load
    real_finish = tasks_mod.finish

    def save(tasks, root, **kwargs):
        session = kwargs.get("agent_session")
        if Path(root) == live and session is not None:
            tasks = list(tasks)
            conversations = {task.convo_id for task in tasks}
            assert len(conversations) == 1, "redirect needs one owned conversation"
            destination = session.conversation_directory(conversations.pop())
            assert destination.resolve().is_relative_to(tmp_path.resolve()), (
                "owned task redirect escaped the per-test directory"
            )
            return real_save(tasks, destination, **kwargs)
        return real_save(tasks, _swap(root), **kwargs)

    monkeypatch.setattr(tasks_mod, "save", save)
    monkeypatch.setattr(tasks_mod, "load", lambda root: real_load(_swap(root)))
    monkeypatch.setattr(
        tasks_mod,
        "finish",
        lambda task, result, ok, root: real_finish(task, result, ok, _swap(root)),
    )


# 🔴 FIFTH INSTANCE, AND THE GUARD FOR THE FOURTH WAS WATCHING THE OTHER FILE.
# `jobs.json` sits in the same root as `background-tasks.json` and had the same
# exposure, and nothing was watching it — which is how T689's defect 3 (five
# `scheduler.save` call sites passing `paths.ROOT` while every `load` read
# `data_root()`) dumped whole job lists into the shared checkout unnoticed.
#
# ⚠️ THE TWO STORES ARE NOT SYMMETRICAL AND THIS FIXTURE IS DELIBERATELY
# SMALLER. `scheduler.save` calls `path.parent.mkdir(parents=True,
# exist_ok=True)` itself, so unlike `_swap` above this needs no mkdir at all —
# and therefore seeds nothing into any test's tmp_path, which is the condition
# `test_a_test_that_touches_nothing_leaves_tmp_path_empty` enforces.
@pytest.fixture(autouse=True)
def _never_write_the_live_job_store(tmp_path, monkeypatch):
    """Redirect the LIVE job-store root to a per-test temp dir."""
    from litetui import paths as paths_mod
    from litetui import scheduler as sched_mod

    live = Path(paths_mod.ROOT)
    store = tmp_path / "job-store"

    def _swap(root):
        return store if Path(root) == live else root

    real_save, real_load = sched_mod.save, sched_mod.load
    monkeypatch.setattr(
        sched_mod, "save", lambda jobs, root: real_save(jobs, _swap(root))
    )
    monkeypatch.setattr(sched_mod, "load", lambda root: real_load(_swap(root)))


# 🔴 `row_store` KEEPS A PER-FILE BASELINE IN MODULE STATE, so without this a
# test's answer depends on which tests ran before it — the same class the
# `_DEFAULT_VRAM_GATE` reset below exists for (T690: a dead App's bound method
# answering for a live one).
#
# ⚠️ IT IS NOT COSMETIC HERE. The baseline decides whether a row counts as
# CHANGED. A leftover entry from an earlier test that wrote the same tmp path
# would make a real change look like a no-op, and the arm would go green
# holding a file it never actually updated.
@pytest.fixture(autouse=True)
def _no_row_store_baseline_leaks_between_tests():
    from litetui import row_store

    row_store.forget()
    yield
    row_store.forget()


# 🔴 THE SUITE MUST NOT DIAL OUT. THIS WAS 4.0 SECONDS PER CONSTRUCTED APP.
#
# Measured 2026-09-03, tests/_probe_floor.py, 12 reps per arm:
#
#   noop (pytest overhead only)               ~0.0 ms
#   LiteTUI() constructed, never started    4316.7 ms
#   full `async with app.run_test()`        4364.2 ms
#
# So `run_test()` — the compositor boot and teardown everyone assumed was the
# cost — is 47.5 ms, ONE PERCENT. The 4.3 s is the constructor, and cProfile puts
# 4.038 s of it in one place:
#
#   app.py __init__ -> mcp_client.load -> connect -> start -> _post -> urlopen
#
# `.mcp.json` at the repo root declares `litesuite-tools` at
# http://localhost:7423/mcp. LiteSuite is usually DOWN while the suite runs, so
# every constructed app POSTs there and waits to be refused. Timed directly three
# times: 4.033 s / 4.051 s / 4.105 s, "[WinError 10061] the target machine
# actively refused it" — the Windows dual-stack localhost path (::1 then
# 127.0.0.1, with retries), not a timeout anyone chose.
#
# ⚠️ AND SLOWNESS IS THE SECOND PROBLEM. With 7423 down the manager connects
# nothing and `tool_specs()` carries no MCP tools; with LiteSuite UP the same
# constructor reaches a real server and the tool set is DIFFERENT — and
# test_tools_registered.py and test_tool_schemas.py assert on that set. The
# suite's answer would depend on whether another app happens to be running.
# That is the same family as the three incidents above, one axis over: a test
# must not depend on a service being up, and must not touch the network at all.
#
# 📌 CONFIGS ARE STILL READ. The replacement calls `reload_configs()` and stops
# short of `connect()`, so the manager still knows what is DECLARED — `describe()`
# and the /mcp dialog still have rows to show. A blanket no-op would have been
# easier and would have quietly changed what those surfaces see.
#
# Tests that are ABOUT mcp opt out with `pytestmark = pytest.mark.real_mcp_load`
# and drive `load()` against their own tmp configs.
@pytest.fixture(autouse=True)
def _never_dial_out_from_a_constructor(request, monkeypatch):
    if "real_mcp_load" in request.keywords:
        return
    from litetui import mcp_client

    def _no_servers(self) -> dict:
        # 🔴 THE TEST WORLD DECLARES NO MCP SERVERS, and that is a CORRECTION to
        # the reasoning in 561e1d8. That commit kept `reload_configs()` so the
        # /mcp dialog would still have rows — but every test that reads
        # `mcp.configs` or `describe()` is one of the four MARKED files, and each
        # builds its own configs under tmp_path. Nothing unmarked needs the
        # repo's real .mcp.json, and depending on it means the suite's inputs
        # change the day somebody adds a server to that file.
        #
        # It also removes a mount-time side effect that reached two unrelated
        # tests: with configs present, T239's boot worker runs in every mounted
        # app, the stub below reports the server as unreachable, and the app
        # posts a system line into the chat — correct behaviour, in a world that
        # should have had nothing to report. test_skill_autocomplete and
        # test_slash_autocomplete_commands both failed on that line; measured by
        # running them at 561e1d8 (17 passed, three times) and against T239 with
        # the announce disabled (17 passed, twice).
        self.configs = {}
        return self.configs

    def _refuse(self, name: str) -> str:
        return "not connected: the test suite does not dial out"

    monkeypatch.setattr(mcp_client.MCPManager, "load", lambda self: None)
    monkeypatch.setattr(mcp_client.MCPManager, "reload_configs", _no_servers)
    # 🔴 BOTH DOORS, AND THE SECOND ONE WAS ADDED AFTER IT BIT.
    #
    # Stubbing `load` alone was correct for exactly one commit. T239 then moved
    # the boot connect OFF the constructor into an `on_mount` worker that calls
    # `connect()` DIRECTLY — so every mounted app started dialling again, at ~4s
    # per test, and the guard test stayed green because it only ever measured
    # CONSTRUCTION. The suite went from 5:32 back past 10 minutes and the first
    # symptom was a tool timeout, not a failure.
    #
    # A chokepoint that names one CALLER is a chokepoint for that caller. This
    # one names the thing that actually touches the network, so any future path
    # to it — boot, /mcp connect, a reconnect on resume — is covered by having
    # been written, not by being remembered.
    monkeypatch.setattr(mcp_client.MCPManager, "connect", _refuse)


@pytest.fixture(autouse=True)
def _never_probe_a_real_engine_port(monkeypatch):
    """T1316: `strata_engine.refuse_reason` now asks who holds the engine's port (HTTP GETs plus a
    psutil listener scan). On a dev box that port is real: whisper-server sits on :8080, so a test
    that only meant "nothing is running" got "port 8080 is held by whisper-server.exe". The test
    world has a free port. `probe` stays real (backend tests answer it from their own loopback
    fake server); what is stubbed is the "who holds the port" verdict, `foreign_clause`. A test
    about that verdict puts the real one back (`strata_engine.foreign_clause` captured at its
    module load, before this fixture runs) and fakes `probe` and `port_holder` itself."""
    from litetui import strata_engine

    monkeypatch.setattr(strata_engine, "foreign_clause", lambda host, label: None)


@pytest.fixture(autouse=True)
def _release_owned_test_seats():
    """Give back every seat `_owned_seat.owned_app` opened during this test.

    Here and not beside the helper's callers: a module-level fixture releases
    only for tests in its own module, and a test may build its app through a
    helper that lives in another one. One mechanism for the whole session, one
    release per test."""
    yield
    import _owned_seat

    _owned_seat.release_all()


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_mcp_load: this test drives MCPManager.load itself; do not stub it",
    )


# =============================================================================
# SCRIPT-STYLE FILES ARE NOT PYTEST MODULES, AND IMPORTING ONE KILLS THE RUN.
#
# Measured 2026-08-21: `python -m pytest tests/` reported
#
#     INTERNALERROR> ... test_ask_user_question.py, line 232, in main
#     INTERNALERROR>     sys.exit(0 if all(ok) else 1)
#     no tests collected
#
# ZERO tests, for the whole repository, from an INTERNALERROR. Some of the files
# in here are standalone scripts: the module body IS the test, it prints
# "N/M passed", and the last line exits the process. pytest imports every file
# it collects, so importing one of those runs it and calls sys.exit() *inside
# the collector*. Ignoring one only hands the crash to the next.
#
# The scripts are not broken -- they run and they assert when invoked directly,
# which is how the suite has always been run. What was broken is that the
# STANDARD entry point could not reach the files that ARE pytest tests.
#
# 🔴 NO COUNTS IN THIS COMMENT, DELIBERATELY. It used to say "18 of the 47
# files", "13 files do this" and "the 29 files that ARE pytest tests". On
# 2026-09-03 the real numbers were 12 ignored of 147, and nobody had noticed --
# the DERIVATION below was correct the whole time and only the prose rotted.
# Fresh counts here would just restart that clock, so the numbers live in a
# command instead:
#
#   python -c "import pathlib; ps=list(pathlib.Path('tests').glob('test_*.py')); \
#     s=[p for p in ps if 'def test_' not in p.read_text(encoding='utf-8',errors='ignore')]; \
#     print(len(s),'ignored of',len(ps))"
#
# ⚠️ AND THIS RULE IS NOT THE ONLY PARTITION ON THIS BOX. tests/run_all.py's
# `classify()` asks a STRICTER question -- an AST module-level exit OR no
# module-level `def test_*` -- and gets a different set. They disagree on
# test_ttyguard.py, which has test functions AND an exit; that exit sits under
# `if __name__ == "__main__"`, so pytest importing it is harmless, and the file
# is covered by whichever entry point ran. Two rules, no gap. run_all's is the
# authority for "which runner", and tools/changed_tests.py imports it rather
# than carrying a third copy.
#
# ⚠️ WRAPPING THE LAST LINE IN `if __name__ == "__main__"` DOES NOT FIX THIS.
# The assertions in a script-style file execute at module level ABOVE that
# line, so a guard stops the exit and lets the body run on import anyway --
# slower, noisier, and touching whatever the script touches. It would look like
# a fix and change nothing that matters. Don't collect them at all.
#
# 🔴 THE RULE IS GONE, AND ITS ABSENCE IS THE RECORD (T838).
#
# There was a `collect_ignore` here that skipped script-style files -- any
# `test_*.py` with no `def test_`. It had NO MEMBERS LEFT: T699 and T700
# converted every one of them into a real pytest module, so the rule matched
# nothing and the two arms guarding it had become vacuous --
# `test_conftest_actually_ignores_the_scripts` was asserting
# `set() == set()`, which is true however broken the rule is.
#
#     A GUARD WITH NO MEMBERS CANNOT BE DISTINGUISHED FROM A BROKEN ONE.
#     0-of-0 and 0-of-318 are the same digit.
#
# If a script-style file ever comes back, the collector collects it and
# FAILS LOUDLY -- which is the 2026-08-21 signal, and a better one than a
# silent skip. `test_collector_integrity.py` still guards the edge that
# actually bites: a collected file that runs itself at import.


@pytest.fixture
def make_app():
    """Build apps on real temporary owned sessions; release stores and seats."""
    from _owned_seat import owned_app

    apps = []

    def make(**kwargs):
        app = owned_app(**kwargs)
        apps.append(app)
        return app

    yield make
    for app in reversed(apps):
        app.store.release()
        app._agent_session.release()
