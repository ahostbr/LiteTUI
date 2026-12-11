"""The `delete` tool: the ONE sanctioned removal path (Ryan 2026-12-10).

bash and powershell silently strip destructive commands before they run
(`destructive_guard`), so removals that need doing have to come through here —
and here EVERY call asks the human first, in every mode including autonomous.
The registered policy carries destructive_irreversible with always_ask, so a
standing "always allow" rule cannot silence the standard door under strict /
interactive (T1461 ruling (c)); under autonomous — whose profile opens no
modal of its own — run()'s enriched door is the question, the same bridge
gpu_job uses (a Textual worker around `_authorize_action`, fail-closed).

The card shows the exact paths. After the yes: files unlink, directories
shutil.rmtree only with recursive=true. Protected stores refuse even after a
yes. Never raises — every path returns text.
"""
from __future__ import annotations

import shutil
import threading
from pathlib import Path

from litetui import deny_floor, tool_policy, tool_schemas
from litetui.plugins import PluginManifest
from litetui.tool_policy import DESTRUCTIVE_IRREVERSIBLE, ToolPolicy

SPEC = tool_schemas.load("delete")

#: The registered door: destructive_irreversible is in strict's AND
#: interactive's confirm set, so the standard door asks there; autonomous
#: evaluates it ALLOW and run()'s enriched door asks instead. always_ask keeps
#: a standing rule from silencing either (ruling (c)).
DELETE_POLICY = ToolPolicy(
    frozenset({DESTRUCTIVE_IRREVERSIBLE}),
    "delete: remove files or directories behind an always-ask human door",
    always_ask=True,
)

#: The enriched door's policy: a fresh confirm_always+always_ask under
#: INTERACTIVE is CONFIRM in every case, whatever the turn's profile.
_ASK_POLICY = ToolPolicy(
    frozenset({DESTRUCTIVE_IRREVERSIBLE}),
    "delete: the human names the exact paths before anything is removed",
    confirm_always=True,
    always_ask=True,
)


def _register(ctx) -> None:
    app = ctx.app
    ctx.tool(SPEC, lambda args: run(args, app=app), policy=DELETE_POLICY)


def _resolve(raw: str) -> Path:
    p = Path(str(raw or "")).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    return p


def _ask_in_worker(app, preview: dict) -> str | None:
    """The standard approval door from a worker thread. None = approved.

    Same bridge as gpu_job's (T1461 fix): the ask hops into a Textual worker
    so the modal push has an active worker and app context; the polled wait
    releases when the app exits mid-question instead of hanging the tool.
    """
    if getattr(app, "_loop", None) is None:
        return ("[error] delete: cannot ask for approval — the app's event loop is "
                "not running. Nothing was removed.")
    done = threading.Event()
    box: dict = {}

    async def _door() -> None:
        try:
            box["result"] = await app._authorize_action(
                "delete", preview, _ASK_POLICY, profile=tool_policy.INTERACTIVE)
        except BaseException as exc:  # noqa: BLE001 - fail-CLOSED on purpose
            box["error"] = exc
        finally:
            done.set()

    try:
        app.run_worker(_door, name="delete-door", exit_on_error=False)
    except RuntimeError as e:
        return (f"[error] delete: cannot ask for approval ({type(e).__name__}: {e}) — "
                "nothing was removed.")
    while not done.wait(timeout=1.0):
        if not getattr(app, "is_running", True):
            return ("[error] delete: LiteTUI exited while the approval was pending "
                    "— nothing was removed.")
    if "error" in box:
        exc = box["error"]
        if not getattr(app, "is_running", True):
            return ("[error] delete: LiteTUI exited while the approval was pending "
                    "— nothing was removed.")
        return (f"[error] delete: the approval door raised "
                f"({type(exc).__name__}: {exc}) — nothing was removed.")
    refusal = box.get("result")
    if refusal is None:
        return None
    if isinstance(refusal, tuple):
        return str(refusal[0])
    return str(refusal)


def run(args, app) -> str:
    """Dispatch the `delete` tool. Never raises — every path returns text."""
    if not isinstance(args, dict):
        return "[error] delete: arguments must be a JSON object"
    raw_paths = args.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        return "[error] delete: 'paths' is required — a non-empty array of strings"
    recursive = bool(args.get("recursive"))
    paths: list[Path] = []
    for raw in raw_paths:
        if not isinstance(raw, str) or not raw.strip():
            return "[error] delete: every entry of 'paths' must be a non-empty string"
        paths.append(_resolve(raw))
    for p in paths:
        if deny_floor.is_jobs_file(p):
            return f"[denied] delete: {p} is a protected store — the floor wins over any yes"
    for p in paths:
        if p.exists() and p.resolve() == p.resolve().parent:
            return f"[denied] delete: {p} is a filesystem root — not removable here"
    # One ask, every profile: strict/interactive already confirmed at the
    # standard door (destructive_irreversible is in both confirm sets), so
    # only autonomous — which opens no modal of its own — needs the bridge.
    profile = getattr(app, "_active_tool_profile", None) or tool_policy.STRICT
    if profile == tool_policy.AUTONOMOUS:
        refused = _ask_in_worker(app, {"paths": [str(p) for p in paths],
                                       "recursive": recursive})
        if refused is not None:
            return refused
    lines: list[str] = []
    for p in paths:
        try:
            if not p.exists():
                lines.append(f"not found: {p}")
                continue
            if p.is_dir():
                if not recursive:
                    lines.append(f"directory, not recursive: {p}")
                    continue
                shutil.rmtree(p)
                lines.append(f"removed (recursive): {p}")
            else:
                p.unlink()
                lines.append(f"removed: {p}")
        except Exception as e:  # noqa: BLE001 - one bad path must not lose the rest
            lines.append(f"error: {p} ({type(e).__name__}: {e})")
    return "\n".join(lines)


PLUGIN = PluginManifest(id="delete", register=_register)