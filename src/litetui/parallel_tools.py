"""T1455: a round's shell calls run at the same time, through the existing background tasks.

Ryan 2026-12-01: "test this with a flag on and off . get the results and decide if its perm",
then, after the read-only batching measured 0 batches (T1455-C): "just make them run in parallel
even if they spawn as a seprate proccess ... i want it to work not excuses", and "we already have
teh system to background them and report results to the agents inbox ... reuse that".

So there is no concurrency code here. Behind `settings.parallel_tool_calls` (default off),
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

from collections.abc import Callable, Mapping, Sequence

#: Never moved to the background by the plan, even where the schema would allow it.
NEVER_BACKGROUND = frozenset({"subagent", "small_task", "ask_user_question"})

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
