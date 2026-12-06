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
