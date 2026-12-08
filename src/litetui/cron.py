"""The cron scheduler — T070 step O3.

`CronService` OWNS the job list. That is the difference between this module and
`appsvc`: appsvc holds helpers that take `app` and READ it, and its own docstring
says a function that needs to write `app.<something>` "belongs back on the class
or behind a real service object". This is that service object, and `jobs` is the
state it owns outright -- nothing in `app.py` writes it any more.

`app.jobs` still works: the property delegates here, so `scheduler_ui.py`'s
twelve reads and its in-place edits are untouched.

⚠️ `monitor` IS A MODULE FUNCTION, NOT A METHOD, AND THE FRAMEWORK DECIDES THAT.
`textual.work` asserts `isinstance(args[0], DOMNode)` before scheduling, so a
`CronService` cannot carry a `@work` method -- but a module-level function whose
first argument is the app satisfies it exactly. Proven by probe, negative control
included (PLAN §3b): the worker ran to SUCCESS with its group intact, and the
same decorator with a non-DOMNode first argument raised AssertionError.

🔴 `_fire_job` IS NOT HERE, DELIBERATELY. It writes `_pending_input` and
`_active_tool_profile` and calls `_chat_running`, `_handle_command`,
`_user_bubble`, `_append` and `_stream`: it is the seam between the scheduler and
the TURN ENGINE, and it sits on the turn-engine side of it. A service that owns
the job list cannot own the input queue. Holding it is what makes this a clean
extraction -- with it, every method here writes ONLY `self.jobs`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from textual import work

from litetui import paths, runtime_log, seat_authority
from litetui import scheduler as sched_mod


class CronService:
    """Owns the scheduled-job list and the /cron verbs.

    Takes `app` because the verbs still speak to the user and fire prompts
    through it. That coupling is visible in `self._app` rather than hidden.
    """

    def __init__(self, app) -> None:
        self._app = app
        self.jobs: list = sched_mod.load(paths.data_root())

    def command(self, arg: str) -> None:
        """/cron — add, list, remove, enable, disable, or fire a job now."""
        arg = arg.strip()
        if not arg or arg.lower() in ("list", "ls"):
            self.list_jobs()
            return

        verb, _, rest = arg.partition(" ")
        verb = verb.lower()
        rest = rest.strip()

        if verb == "add":
            self.add(rest)
            return

        if verb in ("rm", "del", "remove"):
            job = self.find(rest)
            if not job:
                return
            self.jobs.remove(job)
            sched_mod.save(self.jobs, paths.data_root())
            self._app._system(f"/cron: removed {job.id} ({job.label or job.prompt[:40]})")
            return

        if verb in ("on", "off", "enable", "disable"):
            job = self.find(rest)
            if not job:
                return
            job.enabled = verb in ("on", "enable")
            sched_mod.save(self.jobs, paths.data_root())
            self._app._system(f"/cron: {job.id} is now {'ON' if job.enabled else 'OFF'}")
            return

        if verb == "run":
            job = self.find(rest)
            if not job:
                return
            # Fires REGARDLESS of schedule and of enabled — "run" is the human
            # asking for it now, which is a different act from the schedule
            # coming round. It still stamps the slot, so an actual due-time
            # inside this same minute will not double up.
            self._app._fire_job(job, manual=True)
            return

        self._app._system(
            "/cron add [--level strict|interactive|autonomous] <schedule> <prompt>\n"
            "  e.g. /cron add @daily summarise my inbox\n"
            "/cron list | rm <id> | on <id> | off <id> | run <id>\n"
            "schedule: 5-field cron (min hour day month weekday) or "
            "@hourly @daily @weekly @monthly"
        )

    def find(self, token: str):
        """Resolve an id prefix or a label to exactly one job, or say why not.

        Ambiguity is reported rather than resolved to the first match: picking
        one silently is how the wrong job gets deleted.
        """
        token = token.strip()
        if not token:
            self._app._system("/cron: which job? Use /cron list to see ids.")
            return None
        hits = [j for j in self.jobs
                if j.id.startswith(token) or (j.label and j.label == token)]
        if not hits:
            self._app._system(f"/cron: no job matches {token!r}. /cron list shows them.")
            return None
        if len(hits) > 1:
            ids = ", ".join(j.id for j in hits)
            self._app._system(f"/cron: {token!r} matches {len(hits)} jobs ({ids}) — be more specific.")
            return None
        return hits[0]

    def add(self, rest: str) -> None:
        if not rest:
            self._app._system("/cron add [--level strict|interactive|autonomous] <schedule> <prompt>")
            return

        tokens = rest.split()
        # T1082: the level is chosen HERE, at creation (Owner: "set this at the time
        # u create the schedule"). No --level records this seat's level.
        chosen = None
        if tokens[0] == "--level":
            if len(tokens) < 3:
                self._app._system("/cron add: --level takes strict, interactive or autonomous, then the schedule.")
                return
            chosen, tokens = tokens[1], tokens[2:]
        if tokens[0].startswith("@"):
            schedule, prompt = tokens[0], " ".join(tokens[1:])
        elif len(tokens) > 5:
            schedule, prompt = " ".join(tokens[:5]), " ".join(tokens[5:])
        else:
            self._app._system(
                "/cron add: a schedule is 5 fields (min hour day month weekday) "
                "or an @alias, followed by the prompt.\n"
                "  /cron add 0 9 * * 1-5 what is on for today?"
            )
            return

        if not prompt:
            self._app._system("/cron add: that schedule parsed, but there is no prompt after it.")
            return

        try:
            job = self.create(prompt, schedule, level=chosen)
        except ValueError as e:
            # A CronError (a ValueError) names the FIELD. "invalid cron expression"
            # would leave the person guessing which of five to fix.
            self._app._system(f"/cron add: {e}")
            return

        nxt = job.cron().next_after(datetime.now())
        when = nxt.strftime("%a %d %b %H:%M") if nxt else "never (no matching date)"
        self._app._system(
            f"/cron: added {job.id} — next fire {when}\n  {prompt}\n"
            f"  {seat_authority.schedule_note(self._app, job.tool_profile)}"
        )

    async def schedule_self(self, request: dict) -> dict:
        """T0495: a scoped request, never a waiver of the jobs.json file guard.

        The tool adapter runs this on the App loop. Approval is mandatory even
        for autonomous seats; only is_ryans_own grants the direct path. A missing
        parent is never evidence of a human launch.

        B2-3 (Ryan 2026-12-08: "Seat only"): the job binds the SEAT, not the
        conversation — it fires in any conversation of this seat and dies
        only if the seat itself is gone. Creation still requires this seat's
        owned materialized conversation: that is provenance and the anti-
        waiver guard, not the firing scope. New rows store no owner_convo_id;
        existing rows keep theirs as provenance and `self_target_matches`
        ignores it for firing (no migration rewrites user rows).
        """
        from litetui import approval_relay, tool_policy

        if not isinstance(request, dict) or set(request) - {"prompt", "schedule", "label", "level"}:
            raise ValueError("schedule_self accepts only prompt, schedule, label and level; no target")
        request = dict(request)  # freeze what the approval describes
        for field in ("prompt", "schedule"):
            if not isinstance(request.get(field), str) or not request[field].strip():
                raise ValueError(f"schedule_self requires a nonempty {field}")
        if not isinstance(request.get("label", ""), str):
            raise ValueError("schedule_self label must be a string")  # noqa: TRY004 - invalid JSON request
        if "level" in request and not isinstance(request["level"], str):
            raise ValueError("schedule_self level must name a profile")
        sched_mod.Cron.parse(request["schedule"])
        app = self._app

        def context():
            agent = getattr(getattr(app, "seat", None), "agent_id", None)
            convo = getattr(app, "convo_id", None)
            store = getattr(app, "store", None)
            if (not agent or not convo or store is None or store.convo_id != convo
                    or not store.owned or store.pending or store.loading):
                raise ValueError("schedule_self requires this seat's owned materialized conversation")
            ceiling = seat_authority.narrower(seat_authority.schedule_level(app),
                                             seat_authority.loop_level(app))
            return agent, convo, ceiling

        agent, convo, ceiling = context()
        level = request.get("level", ceiling)
        if level not in tool_policy.PROFILES or seat_authority.narrower(level, ceiling) != level:
            raise ValueError(f"schedule_self level must be {ceiling} or narrower")
        if not seat_authority.is_ryans_own(app):
            decision = tool_policy.PolicyDecision(
                tool_policy.CONFIRM, ceiling, frozenset({tool_policy.SELF_STORE}),
                "Self scheduling requires the spawning owner's approval")
            status = await approval_relay.ask_spawner(
                app, "schedule_self", {**request, "level": level,
                                       "owner_agent_id": agent},
                decision, getattr(app, "_hook_source", None))
            if status != "approved":
                raise ValueError(approval_relay.stop_line(app, "schedule_self", status))
        # No await between this recheck and persistence. A reply cannot bless a
        # different seat/conversation or a changed authority context.
        if context() != (agent, convo, ceiling):
            raise ValueError("schedule_self context changed while awaiting approval")
        # B2-3: the row stores the SEAT only — a stored conversation id would
        # look like a gate that no longer gates.
        job = self.create(request["prompt"], request["schedule"], label=request.get("label", ""),
                          level=level, owner_agent_id=agent)
        # B2-1, restated under B2-3: the receipt carries the owner id, but the
        # id alone does not say what binding MEANS. State the consequence and
        # the unscoped alternative at the moment of creation, not after the
        # orphaning. The wording names the SEAT and must not name the
        # conversation as the bound scope.
        return {"id": job.id, "schedule": job.schedule, "tool_profile": job.tool_profile,
                "owner_agent_id": job.owner_agent_id, "owner_convo_id": job.owner_convo_id,
                "binding": (f"BOUND: fires in any conversation of seat {agent[:8]} — and "
                            "only there. The job follows the seat into later conversations "
                            "and dies only if the seat itself is gone. Use /cron add for a "
                            "job that fires in any seat.")}

    def create(self, prompt: str, schedule: str, *, label: str = "", level: str | None = None,
               owner_agent_id: str = "", owner_convo_id: str = ""):
        """One in-process cron creation path. Manual callers retain their chosen
        level; schedule_self validates its ceiling and binds its own scope first.
        No partially created job stays in memory when persistence fails."""
        if not prompt.strip():
            raise ValueError("a scheduled prompt cannot be empty")
        sched_mod.Cron.parse(schedule)
        level = seat_authority.schedule_level(self._app, level)
        job = sched_mod.Job(prompt=prompt, schedule=schedule, label=label, tool_profile=level,
                            owner_agent_id=owner_agent_id, owner_convo_id=owner_convo_id)
        self.jobs.append(job)
        try:
            sched_mod.save(self.jobs, paths.data_root())
        except OSError:
            self.jobs.remove(job)
            raise
        return job

    def list_jobs(self) -> None:
        if not self.jobs:
            self._app._system(
                "/cron: no jobs.\n"
                "  /cron add @daily summarise what I did yesterday\n"
                "  /cron add */30 * * * * check the build"
            )
            return

        now = datetime.now()
        lines = [f"{len(self.jobs)} job(s) — jobs fire only while LiteTUI is open"]
        lines.append("")
        for job in self.jobs:
            try:
                nxt = job.next_after(now)
                when = nxt.strftime("%a %d %b %H:%M") if nxt else "never"
            except sched_mod.CronError as e:
                # A job that can never fire must SAY so here. Silently listing
                # it beside working jobs is how it sits dead for weeks.
                when = f"BROKEN — {e}"
            state = "on " if job.enabled else "off"
            head = f"  {job.id}  {state}  {job.schedule:<16} next {when}  · {sched_mod.level_of(job.tool_profile)}"
            # T1463: BROKEN is not the only way to sit dead for weeks. Two gates
            # in `_fire_job` drop a candidate at a bare `return` — no withheld
            # line, no runtime_log record — so this list is the only place that
            # can say it. A job listed beside working ones with a plausible
            # `next` reads as armed while being dead: that is how the Sentinel
            # watch crons went unnoticed on 2026-12-07.
            #   1. Seat binding (T0495; SEAT ONLY per B2-3, Ryan 2026-12-08):
            #      a self job fires in any conversation of its bound seat
            #      (`self_target_matches`). A legacy row's stored conversation
            #      id is provenance, not a gate — the marker names the seat,
            #      because naming the conversation would misdescribe the row.
            #   2. The loop guard: a loop whose `owner_convo_id` names another
            #      conversation is neither fired nor paused, because
            #      `prepare_fire` — which would pause it and SAY so — runs in
            #      `_fire_job_owned`, after the guard. An empty `owner_agent_id`
            #      short-circuits gate 1 true, so unscoped does NOT mean
            #      runnable: job 255e1ab1 sat 51 days overdue that way.
            # Prefixes match prepare_fire's loop message.
            if job.enabled:
                agent_id = getattr(getattr(self._app, "seat", None), "agent_id", None)
                convo_id = getattr(self._app, "convo_id", None)
                marker = ""
                if not sched_mod.self_target_matches(
                        job.owner_agent_id, job.owner_convo_id, agent_id, convo_id):
                    marker = (f"NOT THIS SEAT — fires only in "
                              f"seat {job.owner_agent_id[:8]}")
                elif (job.kind == "loop" and job.owner_convo_id
                        and job.owner_convo_id != convo_id):
                    marker = (f"NOT THIS SEAT — loop owned by conversation "
                              f"{job.owner_convo_id[:8]}, which is not running here")
                if marker:
                    head += f"  · {marker}"
                # B1-3: next_run_at sanity, INDEPENDENT of ownership. The
                # markers above say WHO cannot run this row; this says the row
                # is dead everywhere — 51 days past next_run_at and still
                # enabled is job 255e1ab1's shape. The B1-2 heal needs a
                # ticking seat, so the list must show it even while none is.
                age = sched_mod.loop_stale_age(job, now)
                if age is not None:
                    head += (f"  · STALE — next_run_at {job.next_run_at[:16]} "
                             f"is {sched_mod.stale_span(age)} past; the owner "
                             "has not fired it")
            lines.append(head)
            lines.append(f"        x{job.run_count}  {job.prompt}")
        self._app._system("\n".join(lines))


def say_retired_levels(app) -> None:
    """T1082 (R2), once when the monitor starts: name every job whose recorded level
    is no longer a level (the removed "scheduled"). It runs interactive
    (scheduler.level_of)."""
    for job in app.cron.jobs:
        if sched_mod.level_of(job.tool_profile) != job.tool_profile:
            app._system(f"/cron: {job.id} recorded the removed level {job.tool_profile!r}; "
                        "it now runs interactive.")


@work(exclusive=True, group="cron")
async def monitor(app) -> None:
    """Fire scheduled prompts while the app is up.

    Its own worker group, deliberately. Sharing "chat" with _stream would
    make every tick cancel the turn in flight -- the exact trap autocompact
    fell into, where a checker started work from inside the work it was
    checking.
    """
    from litetui.plugin_reload_activity import idle_infra_phase
    say_retired_levels(app)
    while True:
        # The tick sleep is this worker's ONLY idle phase — register it as idle
        # infra so an MCP-mutation activity gate does not read the cron poller as
        # busy. The refresh/due/_fire_job below run OUTSIDE the phase: a fired
        # job schedules a chat turn, which is visible as turn_active on its own.
        with idle_infra_phase(app):
            await asyncio.sleep(sched_mod.TICK_SECONDS)
        try:
            sched_mod.refresh(app.cron.jobs, paths.data_root())
            ready = sched_mod.due(app.cron.jobs, datetime.now())
        except Exception as e:
            # T065 producer #13. The approved list named this at app.py:1914;
            # the T070 decomposition moved the monitor here, so the producer
            # follows the CODE, not the line number. `site` says where it now
            # lives — a site label that still said "app.cron_monitor" would
            # send the next reader to a function that no longer exists.
            #
            # `except Exception:` was ALREADY the clause. Binding `as e` is
            # inert, which is the only reason this is allowed: the T065 ruling
            # forbids widening an except clause to make room for a log.
            runtime_log.record(
                "scheduler_tick_failed",
                site="cron.monitor",
                component="scheduler",
                operation="due",
                error_type=type(e).__name__,
            )
            continue  # a scheduling bug must never take the chat down
        for job in ready:
            app._fire_job(job)
