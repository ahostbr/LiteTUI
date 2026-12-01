"""T1455: which of a round's tool calls may run at the same time.

Ryan 2026-12-01: "test this with a flag on and off . get the results and decide if its perm".
Behind `settings.parallel_tool_calls` (default off). With it on, the LEADING run of a round's
calls that are pure reads under the active profile is started together; everything from the
first other call on runs one at a time exactly as before. Results are still displayed and fed
back in call order, so the transcript is identical in shape either way.

Why only the leading run: a read placed after a write in the same round must see the write.
Why only reads the profile already ALLOWS: a call that needs a confirm would open approval
prompts side by side.
"""

from __future__ import annotations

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
    "list, web_fetch, searches), request them together in ONE response instead of one per "
    "turn. They run at the same time. Keep writes, edits and shell commands in order."
)


def concurrent_safe(name: str, args: object, policy: object, profile_name: str | None,
                    workspace: Path, *, backgroundable: Callable[[str], bool]) -> bool:
    """True when this one call may run beside other such calls."""
    if not isinstance(args, Mapping) or name in NEVER_CONCURRENT or backgroundable(name):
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
