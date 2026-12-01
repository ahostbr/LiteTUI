"""T1455: which of a round's tool calls may run at the same time.

Ryan 2026-12-01: "test this with a flag on and off . get the results and decide if its perm".
Behind `settings.parallel_tool_calls` (default off). With it on, the LEADING run of a round's
calls that are pure reads under the active profile is started together; everything from the
first other call on runs one at a time exactly as before. Results are still displayed and fed
back in call order, so the transcript is identical in shape either way.

Why only the leading run: a read placed after a write in the same round must see the write.
Why only reads the profile already ALLOWS: a call that needs a confirm would open approval
prompts side by side.

T1455-A (Ryan 2026-12-01, "Try read-only shell batching"): the OFF/ON A/B showed Inkling reads
through the shell (cat, ls, rg, git ...) and never calls read/grep/glob, so a shell call joins the
batch too when its command is PROVABLY read-only (`shell_read_only`, a strict allowlist) and the
policy would run it without a prompt (`auto_allowed`, the same evaluate() the real call meets).
Every call still runs through _execute_tool, so the deny floor sees it unchanged.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from litetui import tool_policy

#: Allowed together: nothing here writes, executes or controls the desktop.
CONCURRENT_CAPS = frozenset({tool_policy.READ_ONLY, tool_policy.NETWORK})
#: Read-only by policy, but they stage state the round boundary drains (images) or wait on a
#: person (questions), so they stay in order.
NEVER_CONCURRENT = frozenset({"view_image", "ask_user_question", "subagent", "small_task"})

PROMPT_NOTE = (
    "Parallel tool calls are on: when you need several independent reads (read, grep, glob, "
    "list, web_fetch, searches, or read-only shell commands such as cat, ls, rg, grep, head, "
    "tail, wc and git status/log/diff/show), request them together in ONE response instead of "
    "one per turn. They run at the same time. A shell read only joins them when it is one plain "
    "read with no redirection and no chained commands. Keep writes, edits and other shell "
    "commands in order."
)

#: Shell tools whose call may join the batch when the command is a provable read.
SHELL_TOOLS = frozenset({"bash", "powershell"})
#: The only arguments a batched shell call may carry: no `background`, no working-directory switch.
SHELL_ARGS = frozenset({"command", "timeout", "description"})
#: Commands that only read, per pipeline segment, lower-cased (PowerShell aliases included).
READ_COMMANDS = frozenset({
    "cat", "type", "get-content", "gc", "ls", "dir", "get-childitem", "gci", "rg", "grep",
    "select-string", "sls", "head", "tail", "wc", "findstr", "git",
})
GIT_READS = frozenset({"status", "log", "diff", "show"})
#: Arguments that make an allowed command write, run another program, or never return.
BAD_ARGS = {
    "git": ("--output", "--ext-diff", "--textconv"),   # git diff/log --output=FILE writes
    "rg": ("--pre", "-z", "--search-zip"),               # --pre runs a program per file
    "tail": ("-f", "-F", "--follow"),                    # never returns
    "get-content": ("-wait",), "gc": ("-wait",), "cat": ("-wait",), "type": ("-wait",),
}
#: Any of these anywhere refuses the command: redirection, chaining, background, substitution,
#: script blocks, subexpressions, splatting, line breaks and history expansion.
_FORBIDDEN = re.compile(r"[\r\n;&<>`$(){}\[\]!@]")


def shell_read_only(command: str, shell: str = "bash") -> bool:
    """True only when `command` is one pipeline of allowlisted read commands.

    Strict by design: anything it cannot prove read-only is refused, which only means that
    call runs in order as before. Not a security boundary (the deny floor and the policy
    still judge the call in _execute_tool); it decides what may run side by side.
    """
    if not isinstance(command, str) or not command.strip() or _FORBIDDEN.search(command):
        return False
    try:
        lexer = shlex.shlex(command, posix=shell != "powershell", punctuation_chars="|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:  # unbalanced quotes
        return False
    segments, current = [], []
    for tok in tokens:
        if tok == "|":
            segments.append(current)
            current = []
        elif "|" in tok and set(tok) == {"|"}:  # || and friends
            return False
        else:
            current.append(tok)
    segments.append(current)
    for seg in segments:
        if not seg:
            return False
        cmd = seg[0].lower()
        if cmd not in READ_COMMANDS:
            return False
        rest = [t.lower() for t in seg[1:]]
        if cmd == "git" and (not rest or rest[0] not in GIT_READS):
            return False
        for bad in BAD_ARGS.get(cmd, ()):
            if any(t == bad or t.startswith(bad + "=") for t in rest):
                return False
    return True


def _shell_read_safe(name: str, args: Mapping, policy: object, workspace: Path,
                     auto_allowed: Callable[[str, Mapping], bool] | None) -> bool:
    if auto_allowed is None or policy is None or getattr(policy, "confirm_always", False):
        return False
    if not set(args) <= SHELL_ARGS or not shell_read_only(args.get("command"), name):
        return False
    try:
        caps = policy.classify(args, workspace, shell=name)
    except Exception:
        return False
    # The shell's own capability plus nothing the deny floor flagged (classify_shell adds
    # DESTRUCTIVE_IRREVERSIBLE for a dangerous command).
    if not caps <= CONCURRENT_CAPS | {tool_policy.PROCESS_EXECUTION}:
        return False
    try:
        return bool(auto_allowed(name, args))
    except Exception:
        return False


def concurrent_safe(name: str, args: object, policy: object, profile_name: str | None,
                    workspace: Path, *, backgroundable: Callable[[str], bool],
                    auto_allowed: Callable[[str, Mapping], bool] | None = None) -> bool:
    """True when this one call may run beside other such calls.

    `auto_allowed(name, args)` answers whether the active policy would run the call without a
    prompt; only shell reads need it, and without it no shell call qualifies.
    """
    if not isinstance(args, Mapping) or name in NEVER_CONCURRENT:
        return False
    if name in SHELL_TOOLS:
        return _shell_read_safe(name, args, policy, workspace, auto_allowed)
    if backgroundable(name):
        return False
    if policy is None or getattr(policy, "confirm_always", False):
        return False
    profile = tool_policy.PROFILES.get(profile_name or tool_policy.STRICT)
    if profile is None:
        return False
    try:
        caps = policy.classify(args, workspace)
    except Exception:
        return False
    return caps <= CONCURRENT_CAPS and caps <= profile.allow


def leading_batch(flags: Sequence[bool]) -> int:
    """How many leading calls run together: the leading run of safe calls, or 0 below two."""
    n = 0
    for ok in flags:
        if not ok:
            break
        n += 1
    return n if n >= 2 else 0
