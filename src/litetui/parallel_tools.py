"""A round's independent tool calls run at the same time, and T1455's background plan.

SIDE BY SIDE (Ryan 2026-12-25: "the mcp tools arent running in parallel it seems"), for everybody,
no setting: `overlap_waves` cuts a round into runs of calls that do not depend on each other. The
calls of one run are started one by one, each only after the one before it has passed the
authorization door (`Launch`), so approvals and hooks are asked in call order; only the execution
overlaps. Results are still recorded and handed to the model in call order. Unknown tools run alone.
A shell runs beside another shell only when both are recognisably read-only (`shell_read_only`):
a prompt sentence alone must not be what keeps `git add` and `git commit` apart.

The older half, below, is T1455's:

Ryan 2026-12-01: "test this with a flag on and off . get the results and decide if its perm",
then, after the read-only batching measured 0 batches (T1455-C): "just make them run in parallel
even if they spawn as a seprate proccess ... i want it to work not excuses", and "we already have
teh system to background them and report results to the agents inbox ... reuse that".

`background_plan` has no concurrency code. Behind `settings.parallel_tool_calls` (default off),
`background_plan` only DECIDES which calls of a round get `background=true`; `_execute_tool`
then takes the existing T499 path for them (`_start_background`: own process in the shell's Job
Object, a task row, `/tasks kill`, the result delivered later as an [inbox from task] wake).
Calls are still started one by one in call order, so a backgrounded shell is already running
when the next call starts, and the last shell of the round runs in the foreground beside them.

What stays out, and why:
- Only tools whose schema declares `background` (`tasks.backgroundable`, T517: Ryan, "not
  everything should be backgroundable"). Reads, edits and view_image are instant and run
  inline, in order, exactly as before, so two writes to one file keep their order.
- subagent, small_task and ask_user_question: they spawn seats or wait on a person.
- A shell followed later in the round by a call that writes files stays in the foreground, so
  the write cannot race it. (A write BEFORE a shell has already finished when the shell starts.)
- With fewer than two eligible shells nothing is backgrounded: there is nothing to overlap.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

#: The one sentence the model needs when PROMPT_NOTE (the background trial) is not in the prompt.
OVERLAP_NOTE = (
    "Tool calls sent in one response run at the same time where they can: put independent calls "
    "together in one response, and put a call that needs another's result in a later one."
)


class Call(NamedTuple):
    """What one call may do, as far as overlapping it goes.

    `key`: two calls with the same non-empty key never overlap; "" conflicts with nothing; None
    means the call runs alone. `unsure`: it may change something a later local read could see.
    `reads`: it reads local files, so it waits for every unsure call before it.
    shell: "read" (recognisably read-only) or "write" (anything else); "" is not a shell.
    """

    key: str | None
    unsure: bool = False
    reads: bool = False
    shell: str = ""


ALONE = Call(None)
_SHELLS = frozenset({"bash", "powershell"})
_FILE_READS = frozenset({"read", "grep", "view_image"})
_HOST_OWN_LANE = frozenset({"tool_search", "chrome", "pccontrol", "harness"})
#: The fleet server sends no MCP annotations (measured 2026-12-25: 0 of 43 tools), so its plain
#: readers are named here.
_MCP_READS = frozenset({"mcp__litesuite-tools__web_search", "mcp__litesuite-tools__web_fetch"})
_MCP_TARGETS = ("session_id", "tab_id", "pane_id", "pane", "leaf_id")
_MCP_PATHS = ("path", "file_path", "save_path", "output_path")


#: Commands that only read (lower-cased). `Get-*` is matched by shape, git by its own verbs.
_READ_COMMANDS = frozenset(
    "cat type ls dir rg grep findstr head tail wc gc gci gi sls pwd cd set-location push-location "
    "pop-location test-path resolve-path split-path join-path select-string select-object "
    "where-object sort-object measure-object group-object format-table format-list out-string "
    "convertto-json convertfrom-json git nvidia-smi".split())  # noqa: SIM905 - a word list
#: Aliases that are only safe in PowerShell (bash `sort -o` writes a file).
_PS_READ_COMMANDS = frozenset("select sort where measure ft fl".split())  # noqa: SIM905
_GET = re.compile(r"get-[a-z]+")
_GIT_READS = frozenset({"status", "log", "diff", "show", "grep", "ls-files"})
_NVIDIA_QUERIES = ("--query", "--format", "--id", "--list-gpus")
#: Stderr redirections that write nothing.
_QUIET = re.compile(r"(?<![^\s;|&])2>(?:&1|\$null|/dev/null)(?=$|[\s;|&])")
#: Redirection, substitution, variables, script blocks, splatting, line breaks.
_FORBIDDEN = re.compile(r"[<>`$(){}\[\]@!\r\n]")


def shell_read_only(command: object, shell: str) -> bool:
    """True only when every part of a pipeline or chain is a known read. Unknown is False, which
    only means the call runs in order. Not a security boundary: the policy still judges it."""
    if not isinstance(command, str) or not command.isascii():  # PowerShell reads curly quotes
        return False
    command = _QUIET.sub(" ", command.strip())
    if not command or _FORBIDDEN.search(command):
        return False
    try:
        lexer = shlex.shlex(command, posix=shell != "powershell", punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""  # `a#;rm x` must not hide what follows
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes
        return False
    parts: list[list[str]] = [[]]
    for token in tokens:
        if token and set(token) <= set(";&|"):
            if token not in (";", "|", "&&", "||"):
                return False  # a lone & starts a job or calls something
            parts.append([])
        else:
            parts[-1].append(token)
    if not parts[-1] and len(parts) > 1:
        parts.pop()  # a trailing ;
    return all(part and _reads_only(part, shell) for part in parts)


def _reads_only(part: list[str], shell: str) -> bool:
    command = part[0].lower()
    args = [a.strip("\"'") for a in part[1:]]
    low = [a.lower() for a in args]
    short = [a for a in args if a.startswith("-") and not a.startswith("--")]
    if not (command in _READ_COMMANDS or (command != "get-credential" and _GET.fullmatch(command))
            or (shell == "powershell" and command in _PS_READ_COMMANDS)):
        return False
    if command == "git":
        while args[:1] == ["-C"] or args[:1] == ["--no-pager"]:
            args = args[2 if args[0] == "-C" else 1:]
        if not args or args[0] not in _GIT_READS:
            return False
        if any(a.startswith(("--output", "--ext-diff", "--textconv", "--open-files-in-pager")) for a in args):
            return False  # writes a file or runs a program
        return not (args[0] == "grep" and any(a.startswith("-") and not a.startswith("--") and "O" in a
                                              for a in args))
    if command == "rg":
        return not (any(a.startswith(("--pre", "--search-zip", "--hostname-bin")) for a in low)
                    or any("z" in a for a in short))
    if command == "tail":
        return not (any(a.startswith("--follow") for a in low) or any("f" in a.lower() for a in short))
    if command in ("cat", "type", "gc", "get-content"):
        return not any(a.startswith("-wai") for a in low)  # never returns
    if command == "nvidia-smi":  # it can also set clocks and power limits
        return all(a in ("-q", "-L", "-i", "-d") or a.startswith(_NVIDIA_QUERIES)
                   for a in args if a.startswith("-")) and "-l" not in args
    return True


def describe(name: str, args: Mapping, *, hints: Mapping | None = None) -> Call:
    """`hints`: the MCP server's annotations for the tool."""
    if name.startswith("mcp__"):
        hints = hints or {}
        if name == "mcp__litesuite-tools__read_doc":
            return Call("files", reads=True)
        if hints.get("readOnlyHint") is True or name in _MCP_READS:
            return Call("")
        if hints.get("destructiveHint") is True or any(args.get(k) for k in _MCP_PATHS):
            return ALONE  # says it is destructive, or names a file a later call could read
        server = name.split("__")[1]
        for k in _MCP_TARGETS:
            if args.get(k):
                return Call(f"{server}:{args[k]}", unsure=True)
        return Call(name, unsure=True)  # no target named: one at a time per tool
    if name in _SHELLS:
        if shell_read_only(args.get("command"), name):
            return Call("", shell="read")
        return Call("", unsure=True, shell="write")
    if name in _FILE_READS:
        return Call("files", reads=True)
    if name == "web_fetch":
        return Call("")
    if name in _HOST_OWN_LANE:
        # These act on the machine, so they also wait for a shell that may have changed it.
        return Call(name, unsure=name != "tool_search", reads=name != "tool_search")
    return ALONE


def overlap_waves(calls: Sequence[tuple[str, object]],
                  describe_call: Callable[[str, Mapping], Call]) -> list[list[int]]:
    """Positions of `calls`, cut into consecutive runs whose members may overlap."""
    waves: list[list[int]] = []
    keys: set[str] = set()
    seen: set[str] = set()
    unsure = alone = reading = False
    shells: set[str] = set()
    for k, (name, args) in enumerate(calls):
        call, same = ALONE, ""
        if isinstance(args, Mapping):
            try:
                call = describe_call(name, args)
                same = name + json.dumps(args, sort_keys=True, default=str)
            except Exception:  # noqa: BLE001 - unsure runs alone, as before
                call = ALONE
        # An identical call waits, so the loop breaker sees the earlier result first.
        if (not waves or alone or call.key is None or same in seen or (call.key and call.key in keys)
                or (call.reads and unsure)
                # Shells share a run only when all read; a writing one also waits for local reads.
                or (call.shell and shells and "write" in shells | {call.shell})
                or (call.shell == "write" and reading)):
            waves.append([k])
            keys, seen, unsure, reading, shells = set(), set(), False, False, set()
        else:
            waves[-1].append(k)
        alone = call.key is None
        if call.key:
            keys.add(call.key)
        seen.add(same)
        unsure = unsure or call.unsure
        reading = reading or call.reads
        if call.shell:
            shells.add(call.shell)
    return waves


class Launch:
    """One call of a run: `launched` is set when it passes the door; `previous` is the call before."""

    def __init__(self, previous: asyncio.Task | None) -> None:
        self.launched = asyncio.Event()
        self.previous = previous


_LAUNCH: contextvars.ContextVar = contextvars.ContextVar("litetui_launch", default=None)


def launched() -> None:
    """The door says: authorized, about to execute. The next call of the run may start."""
    if (launch := _LAUNCH.get()) is not None:
        launch.launched.set()


async def in_call_order() -> None:
    """Wait for the call before this one, so the loop breaker's history stays in call order."""
    launch = _LAUNCH.get()
    if launch is not None and launch.previous is not None:
        await asyncio.wait({launch.previous})


async def start(aw, previous: asyncio.Task | None) -> asyncio.Task:
    """Start one call of a run and return once it has passed the door or ended."""
    launch = Launch(previous)

    async def run():
        _LAUNCH.set(launch)
        return await aw

    task = asyncio.create_task(run())
    gate = asyncio.ensure_future(launch.launched.wait())
    try:
        await asyncio.wait({task, gate}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        gate.cancel()
    return task

#: Never moved to the background by the plan, even where the schema would allow it.
NEVER_BACKGROUND = frozenset({"subagent", "small_task", "ask_user_question"})

#: LOCAL FAN-OUT (Ryan 2026-12-05, via Sentinel 540faa33 and 8c7430c7: "Make sure that we're able to use this new
#: parallelization technique that Basalt added", then "Local by default" and "Yes, change it"). A host `subagent` is a
#: prompt-only completion, not a tool-using spawned seat (subagent_dispatch's own docstring), so NEVER_BACKGROUND's
#: "they spawn seats" does not hold for it. When two or more of a round's subagent calls go to a LOCAL engine (Basalt
#: 0.7.0 batches up to `max-running` requests; measured 12-05: 1 / 4 / 8 children = 219 / 420 / 522 tok/s aggregate on
#: one Ektome server), all but the last start in the background through the same T499 path, so they decode together.
#: Independent of `parallel_tool_calls`: this is about one engine serving many children, not about shells.
#: Cloud children (codex, claude, anthropic, free, cline) keep today's order: each is a separate provider call billed
#: and rate-limited on its own, and nothing was measured for them.
LOCAL_FANOUT = frozenset({"subagent"})


def local_fanout_plan(calls: Sequence[tuple[str, object]], *, backgroundable: Callable[[str], bool],
                      local: Callable[[Mapping], bool]) -> set[int]:
    """Positions of a round's LOCAL subagent calls to start with background=true: all but the last of them, when
    there are two or more. `local(args)` says whether that call's child runs on a local engine (it should answer
    False when unsure: that only keeps the call in the foreground, as before)."""
    picks = []
    for k, (name, args) in enumerate(calls):
        if name not in LOCAL_FANOUT or not isinstance(args, Mapping) or not backgroundable(name):
            continue
        try:
            is_local = bool(local(args))
        except Exception:  # noqa: BLE001 - unsure is "not local": today's foreground order
            is_local = False
        if is_local:
            picks.append(k)
    if len(picks) < 2:
        return set()
    return {k for k in picks[:-1] if not calls[k][1].get("background")}

PROMPT_NOTE = (
    "Parallel tool calls are ON. When you have several independent steps (reads, searches, "
    "commands that don't depend on each other), send them as SEPARATE tool calls in ONE "
    "response. They run at the same time. Do not chain independent commands with && or ; inside "
    "one shell call. Use the shell tool's cwd argument or absolute paths instead of cd. When one "
    "response holds several shell calls, all but the last start in the background: each returns "
    "a task id at once and its output arrives later as a message tagged [inbox from task]. If "
    "you need those outputs before going on, end your turn and they will wake you."
)


def background_plan(calls: Sequence[tuple[str, object]], *, backgroundable: Callable[[str], bool],
                    writes: Callable[[str, Mapping], bool]) -> set[int]:
    """Positions in `calls` ((name, args) in call order) to start with background=true.

    `backgroundable(name)` is the T517 schema gate; `writes(name, args)` says whether a call
    writes files (it should answer True when unsure: that only keeps a shell in the foreground).
    """
    shells = [k for k, (name, args) in enumerate(calls)
              if isinstance(args, Mapping) and name not in NEVER_BACKGROUND and backgroundable(name)]
    if len(shells) < 2:
        return set()
    shell_set = set(shells)
    write_at = [k for k, (name, args) in enumerate(calls)
                if k not in shell_set and isinstance(args, Mapping) and _writes(writes, name, args)]
    return {k for k in shells[:-1]
            if not calls[k][1].get("background") and not any(w > k for w in write_at)}


def _writes(writes: Callable[[str, Mapping], bool], name: str, args: Mapping) -> bool:
    try:
        return bool(writes(name, args))
    except Exception:
        return True
