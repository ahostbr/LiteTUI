"""The scheduler — cron commands, the calendar screens' door, the monitor.

The cron machinery (_cron_command's verbs, _fire_job, the jobs store, the
queued-delivery funnel it feeds) stays app-owned; this plugin owns the
command surfaces, the palette rows, and WHEN the monitor starts. The
screens live in plugins.scheduler_ui, moved whole.
"""
import json
from functools import partial

from litetui import cron as cron_mod
from litetui import tool_schemas
from litetui.picker import pick
from litetui.plugins import PluginManifest
from litetui.plugins.scheduler_ui import (
    CalendarBody,
    CalendarScreen,
    JobBody,
    JobScreen,
    _apply_job_edit,
)
from litetui.side_panel import present_dialog
from litetui.tool_policy import SELF_STORE, ToolPolicy


#: Bare /cron's picker: every scheduler door in one place (Ryan, 2026-12-04, audit page, scheduler = "one").
CRON_ACTIONS = (
    ("list", "Scheduled jobs  · each one and when it fires next"),
    ("new", "New job…"),
    ("calendar", "Calendar  · the month view"),
    ("run", "Run a job now…"),
    ("toggle", "Turn a job on or off…"),
)


def _cmd_cron(app, name: str, arg: str) -> None:
    """/cron <verb> runs the verb as before (list | add | rm | on | off | run). Bare /cron used to list; it now
    opens one picker over the whole scheduler (list, new job, calendar, run, on/off), so the scheduler has one
    door instead of four (/cron, /job, /calendar and a palette row). /job and /calendar still open their own
    dialogs. A headless child keeps the plain list: there is no one to pick."""
    if arg.strip() or getattr(app, "_rpc", False):
        app.cron.command(arg)
        return
    pick(app, "Scheduler", list(CRON_ACTIONS), partial(_cron_action, app))


def _cron_action(app, choice: str | None) -> None:
    if choice == "list":
        app.cron.command("list")
    elif choice == "new":
        _palette_new_job(app)
    elif choice == "calendar":
        _cmd_calendar(app, "/calendar", "")
    elif choice in ("run", "toggle"):
        jobs = list(getattr(app, "jobs", None) or [])
        if not jobs:
            app.system_message("No scheduled jobs yet. /cron → New job, or /cron add <schedule> <prompt>.")
            return
        rows = [(j.id, f"{j.id}  {'ON ' if j.enabled else 'OFF'}  {j.schedule}  {j.label or j.prompt[:50]}")
                for j in jobs]
        by_id = {j.id: j for j in jobs}

        def _do(job_id: str | None) -> None:
            if not job_id or job_id not in by_id:
                return
            verb = "run" if choice == "run" else ("off" if by_id[job_id].enabled else "on")
            app.cron.command(f"{verb} {job_id}")

        pick(app, "Run which job now?" if choice == "run" else "Turn which job on or off?", rows, _do)


def _cmd_calendar(app, name: str, arg: str) -> None:
    present_dialog(app, partial(CalendarBody, app.jobs),
                   partial(CalendarScreen, app.jobs))


NEW_JOB_PREFILL = "0 9 * * *"


def _palette_new_job(app) -> None:
    """Create a job from the command palette — no day picked, so the
    builder opens on a sensible daily default instead of a date."""
    present_dialog(
        app,
        partial(JobBody, None, NEW_JOB_PREFILL),
        partial(JobScreen, None, NEW_JOB_PREFILL),
        lambda result: _apply_job_edit(app.jobs, None, result, app=app),
    )


def _register(ctx) -> None:
    app = ctx.app
    # The service owns the mandatory approval, including autonomous callers.
    # A generic profile CONFIRM here would ask twice (and misroute hand launches).
    ctx.tool(tool_schemas.load("schedule_self"),
             lambda args: json.dumps(app.call_from_thread(app.cron.schedule_self, args)),
             policy=ToolPolicy(frozenset({SELF_STORE}), "Request an owner-approved self schedule"))
    # Ryan, 2026-12-04 (audit page, scheduler = "one"): one door, /cron, with one palette row. /job and
    # /calendar (/cal) still open their own dialogs when typed; they have no palette rows of their own.
    ctx.command(
        ("/cron",), _cmd_cron,
        palette="Scheduler",
        help="Scheduled jobs: list, new job, calendar, run, on/off. /cron add|list|rm|on|off|run typed.",
        group="automation",
        order=10,
    )
    ctx.command(("/calendar", "/cal"), _cmd_calendar)
    ctx.command(("/job",), lambda a, name, arg: _palette_new_job(a))


def _activate(app) -> None:
    cron_mod.monitor(app)


PLUGIN = PluginManifest(id="scheduler", register=_register, activate=_activate)
