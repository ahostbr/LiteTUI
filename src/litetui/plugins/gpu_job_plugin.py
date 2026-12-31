"""gpu_job (T1461): run ONE GPU-heavy command with the agent's own engine
stepped aside, behind a human yes that no mode can skip.

The card (Ryan, via Claude Sentinel 2026-12-07): a seat that needs the card
for one command — a benchmark, a training gate, a model load test — must not
run it through bash beside its own engine, and there is no VRAM load without
an explicit yes for THAT load. The rulings (Claude, msg 6b75f248):

(i)   the approval is LiteTUI's standard per-call tool door — the same modal,
      routing and denial semantics bash uses — and it ALWAYS asks, even under
      the autonomous profile, whose empty confirm set is exactly the
      "auto-approve" mode that must not skip it. The card shows the exact
      command line, the timeout and the log path.
(ii)  the log lives next to the task logs: <data root>/output/gpu_jobs/
      <UTC timestamp>_<slug>.log — paths.data_root() is the SAME anchor
      tasks.LOG_DIR resolves under (output/tasks sits beside it). The result
      returns the tail (last ~60 lines) plus the absolute path.
(iii) the VRAM check is a HARD REFUSE: nvidia-smi is read AFTER the engine is
      suspended; any other process holding more than 1 GiB resumes the engine
      and refuses, naming pids and MiB. A seat that is not idle is refused
      BEFORE suspending — and before spending the human's yes.
(iv)  the timeout defaults to 30 min, settable per call up to 4 h; on timeout
      ONLY the job's own process tree is killed, the seat still resumes, and
      the result says TIMED OUT with the log tail.

Resume runs in a `finally` no matter how the job ended, and after it a health
read-back (port answers, model listed) — when that fails the result says so
loudly, with the engine log tail, and NEVER reports success.

Spawn discipline: every child goes through the ttyguard envelope (its
source-scan test forbids a stray subprocess.Popen in the runtime), so the job
is spawned with ttyguard.popen(kill_on_close=True) — a Job Object whose close
is an atomic, fork-safe tree kill — and killed with ttyguard.kill_tree (the
taskkill /T /PID walk is its fallback; never by name; its False means "we do
not know" and the result must say so).

DOOR PLACEMENT, AND WHY THE TOOL ASKS FOR ITSELF. _execute_tool's standard
door judges the REGISTERED policy under the seat's own profile. The registered
policy deliberately does NOT force a confirm there: under interactive and
autonomous it evaluates to ALLOW (PROCESS_EXECUTION is allowed in both), and
under strict it CONFIRMs — so run() asks its own enriched question in every
profile EXCEPT strict, where the standard door has already put the same call
to the human one moment earlier and a second modal would be noise, not
safety. The enriched door judges a fresh confirm_always policy under
INTERACTIVE — the codex_app_server precedent for a tool that must ask
regardless of mode — which is what makes "always asks, even in auto-approve"
true under autonomous, where the profile itself never opens a modal.

A human's standing "always allow" rule does NOT silence this tool — ruling
(c), Claude Sentinel 2026-12-07: every job asks, every time, in every
profile. Both policies carry always_ask=True, which evaluate() honors by
skipping its rule check for them: a click recorded once is not an explicit
yes for a NEW specific VRAM load. The trade that remains: under strict the
prompt (door one) shows command+timeout but not the log path (the path is
computed inside run(), after that door); the result always reports it.
"""
from __future__ import annotations

import math
import re
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from litetui import gpu_gate, paths, seat_guard, tool_policy, tool_schemas, ttyguard
from litetui.plugins import PluginManifest
from litetui.tool_policy import GPU_JOB_POLICY, PROCESS_EXECUTION, ToolPolicy

SPEC = tool_schemas.load("gpu_job")

#: (iv) the timeout bounds, in seconds: 30 min default, 4 h maximum.
DEFAULT_TIMEOUT_S = 1800
MIN_TIMEOUT_S = 1
MAX_TIMEOUT_S = 14400
#: (ii) how much of the log the result carries back.
TAIL_LINES = 60
#: How much of the ENGINE log a failed health read-back carries back.
ENGINE_TAIL_LINES = 20
#: (iii) a process holding more than this is "another model on the card".
VRAM_FLOOR_MIB = 1024

#: The judgment the ENRICHED door uses: a fresh confirm_always policy under
#: INTERACTIVE is CONFIRM in every case (the interactive profile's confirm set
#: is non-empty, and confirm_always forces the branch) — the registered policy
#: stays quiet under interactive/autonomous so the standard door does not ask
#: the same question twice. always_ask (ruling c): no standing rule silences
#: it either — every job asks, every time, in every profile.
_ASK_POLICY = ToolPolicy(
    frozenset({PROCESS_EXECUTION}),
    "gpu_job: put this command on the GPU",
    confirm_always=True,
    always_ask=True,
)

_SAFE_SLUG = re.compile(r"[^A-Za-z0-9._-]+")
_EXT = re.compile(r"\.(py|ps1|bat|cmd|exe|sh)$", re.IGNORECASE)
#: Tokens that are the interpreter, not the work: the slug should name the JOB
#: (`gate_pr.py`), never `python` — the first meaningful token wins.
_INTERPRETERS = frozenset({"python", "python3", "py", "node", "npx", "pwsh",
                           "powershell", "bash", "sh", "cmd"})


def _register(ctx) -> None:
    app = ctx.app
    # model_id and backend are read AT CALL TIME (the studio precedent): a
    # /model switch mid-session is honored, and a backend swapped under us is
    # the one that actually serves the seat now.
    ctx.tool(SPEC, lambda args: run(args, app=app), policy=GPU_JOB_POLICY)


def run(args, app) -> str:
    """Dispatch the `gpu_job` tool. Never raises — every path returns text.

    Runs on a worker thread (app.py dispatches with `asyncio.to_thread`), so
    blocking on the approval and on the job is expected; the app's loop keeps
    painting while the human decides.
    """
    if not isinstance(args, dict):
        return "[error] gpu_job: arguments must be a JSON object"
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "[error] gpu_job: 'command' is required — the ONE command line to run"
    command = command.strip()
    timeout_s, err = _timeout_s(args.get("timeout_s"))
    if err:
        return f"[error] gpu_job: {err}"
    name = args.get("name")
    slug = _slug(name if isinstance(name, str) else "", command)

    # (ii) the log home, created BEFORE the door so the card can honestly show
    # the path this call will write. Same anchor as tasks.LOG_DIR: output/
    # gpu_jobs sits next to output/tasks.
    log_root = paths.data_root().joinpath("output", "gpu_jobs")
    try:
        log_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return (f"[error] gpu_job: cannot create the log directory {log_root}: "
                f"{type(e).__name__}: {e}")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    log_path = log_root / f"{stamp}_{slug}.log"

    seat_model = getattr(app, "model_id", None)
    backend = getattr(app, "backend", None)
    seat_capable = callable(getattr(backend, "seat_snapshot", None))

    # (iii) refuse BEFORE suspending — and before spending the human's yes —
    # when the seat is not idle.
    rec = None
    if seat_model and seat_capable:
        rec = seat_guard.record(seat_model, backend)
        if rec is not None:
            ok, why = seat_guard.safe_to_suspend(rec)
            if not ok:
                return (f"[gpu_job] refused before suspending: {why} — the job was "
                        f"NOT started. Retry when your seat is idle.")

    # (i) the always-ask door. Strict's standard door already asked (see the
    # module docstring); every other profile gets the enriched question here.
    if not _door_one_already_asks(app):
        preview = {
            "command": command,
            "timeout_s": timeout_s,
            "log_path": str(log_path),
            "note": ("your own engine is suspended for this job and restored "
                     "afterwards; another process holding more than 1 GiB of "
                     "GPU memory is a hard refusal"),
        }
        refusal = _ask_in_worker(app, preview)
        if refusal:
            return refusal

    suspended = rec is not None
    if suspended:
        err = seat_guard.suspend(rec, backend)
        if err:
            return f"[gpu_job] seat suspend failed: {err} — the job was NOT started."

    outcome: tuple | None = None
    resume_err: str | None = None
    health_err: str | None = None
    try:
        # (iii) the read happens AFTER the suspension (or, with no seat, before
        # the job): the card must be verifiably free of other loads.
        vram = _vram_refusal(suspended=suspended)
        if vram:
            outcome = ("refused", vram)
        else:
            try:
                outcome = ("ran", _run_job(command, timeout_s, log_path))
            except OSError as e:
                outcome = ("ran-error",
                           f"[gpu_job] the job could not be started: {type(e).__name__}: {e}")
    finally:
        # The card's hardest line: resume runs ALWAYS — success, failure,
        # timeout, refusal. seat_guard leaves the recovery breadcrumb when a
        # resume fails and the agent's own brain is missing.
        if suspended:
            resume_err = seat_guard.resume(rec, backend)
            health_err = _health_readback(seat_model, backend)

    # Whenever this line is reached the try completed normally: an exception
    # inside it propagated (after the finally resumed the seat) instead.
    problems = [p for p in (
        f"[SEAT RESUME PROBLEM] {resume_err}" if resume_err else "",
        health_err or "",
    ) if p]

    if outcome is not None and outcome[0] == "refused":
        lines = [outcome[1]]
        if suspended:
            lines.append("[seat] the engine was resumed after the refusal"
                         + (f" — but: {' | '.join(problems)}" if problems
                            else "; health read-back OK."))
        else:
            lines.append(_no_seat_note())
        return "\n".join(lines)

    body = (outcome[1] if outcome[0] == "ran-error"
            else _job_section(outcome[1], timeout_s))
    if problems:
        # The ruling: a failed resume or read-back is said LOUDLY and the call
        # is never a success, even when the job itself exited 0.
        banner = ("⚠ gpu_job: SEAT NOT CONFIRMED HEALTHY — this call is NOT a success "
                  "even if the job below finished cleanly.\n" + "\n".join(problems))
        return banner + "\n\n" + body
    seat_note = (_no_seat_note() if not suspended else
                 f"[seat] {rec['identifier']} was suspended for this job and restored "
                 f"(ctx {rec.get('context')}); health read-back OK — the engine answered "
                 f"and the model is listed. Your first reply re-reads the conversation: "
                 f"expect a slow first token.")
    return body + "\n" + seat_note


# ── the pieces ──────────────────────────────────────────────────────────────


def _door_one_already_asks(app) -> bool:
    """True when _execute_tool's OWN authorization door already put this call
    to a human. Under strict — the fallback when the profile is unset, exactly
    as _execute_tool reads it — the registered policy's PROCESS_EXECUTION
    capability is in the profile's confirm set, so door one confirms. Under
    interactive and autonomous it evaluates to ALLOW (the policy deliberately
    does not force a confirm there), so run()'s enriched door is the only
    question."""
    profile = getattr(app, "_active_tool_profile", None) or tool_policy.STRICT
    return profile in (tool_policy.ASK, tool_policy.STRICT)


def _ask_in_worker(app, preview: dict) -> str | None:
    """The standard approval door, from a worker thread. None = approved,
    else the door's refusal text.

    🔴 THE ASK RUNS INSIDE A TEXTUAL WORKER (T1461 fix; sender ruling
    2026-12-08, option "run the ask inside a Textual worker"). Live run 1
    proved why the first bridge died: it hopped the whole _authorize_action
    onto the loop with run_coroutine_threadsafe, which makes it a BARE task
    with no worker and no app context. Two hazards follow a bare task, and
    the door hit both:

      1. show_dialog's modal push uses push_screen_wait, which calls
         get_current_worker() and RAISES NoActiveWorker outside a worker
         (textual 8.1.0 app.py — only the wait_for_dismiss=True branch
         checks). The bash path never hit it because _execute_tool awaits
         the door INSIDE the _stream worker.
      2. The pushed screen's message-pump task copies the pushing task's
         context; a bare task carries no active_app, so the screen pushes
         and then dies composing with NoActiveAppError (the ask_user_question
         precedent wraps its push in app._context() for exactly this).

    The worker hop solves both at once: Worker._run sets active_worker AND
    the app context, so the modal, the sidebar, the RPC wire and the spawner
    relay all behave exactly as they do for bash. run_worker is thread-safe
    from here (textual dom.py routes it through call_from_thread off the
    app thread). The polled wait releases when the app exits mid-question
    instead of hanging the tool thread forever.
    """
    if getattr(app, "_loop", None) is None:
        return ("[error] gpu_job: cannot ask for approval — the app's event loop is "
                "not running. The job was NOT started.")
    done = threading.Event()
    box: dict = {}

    async def _door() -> None:
        try:
            box["result"] = await app._authorize_action(
                "gpu_job", preview, _ASK_POLICY, profile=tool_policy.INTERACTIVE)
        except BaseException as exc:  # noqa: BLE001 - fail-CLOSED on purpose: a
            # cancelled door must not read as approval (box stays empty and
            # None means "approved"); the raised door IS the finding.
            box["error"] = exc
        finally:
            done.set()

    try:
        app.run_worker(_door, name="gpu-job-door", exit_on_error=False)
    except RuntimeError as e:
        return (f"[error] gpu_job: cannot ask for approval ({type(e).__name__}: {e}) — "
                "the job was NOT started.")
    while not done.wait(timeout=1.0):
        if not getattr(app, "is_running", True):
            return ("[error] gpu_job: LiteTUI exited while the approval was pending "
                    "— the job was NOT started.")
    if "error" in box:
        exc = box["error"]
        if not getattr(app, "is_running", True):
            return ("[error] gpu_job: LiteTUI exited while the approval was pending "
                    "— the job was NOT started.")
        return (f"[error] gpu_job: the approval door raised "
                f"({type(exc).__name__}: {exc}) — the job was NOT started.")
    # _authorize_action returns None on approval, else a (text, ok) refusal.
    refusal = box.get("result")
    if refusal is None:
        return None
    if isinstance(refusal, tuple):
        return str(refusal[0])
    return str(refusal)


def _timeout_s(raw) -> tuple[float, str | None]:
    if raw is None:
        return float(DEFAULT_TIMEOUT_S), None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0, (f"timeout_s must be a number of seconds (default {DEFAULT_TIMEOUT_S}, "
                     f"maximum {MAX_TIMEOUT_S})")
    value = float(raw)
    if not math.isfinite(value) or value < MIN_TIMEOUT_S or value > MAX_TIMEOUT_S:
        return 0.0, (f"timeout_s must be between {MIN_TIMEOUT_S} and {MAX_TIMEOUT_S} seconds "
                     f"(30 min default, 4 h maximum)")
    return value, None


def _slug(name: str, command: str) -> str:
    """The log's slug: the caller's `name`, or the command's first non-
    interpreter token with its path and extension stripped, sanitized and
    bounded."""
    raw = (name or "").strip()
    if not raw:
        tokens = command.split()

        def _base(cand: str) -> str:
            return cand.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]

        chosen = _base(tokens[0]) if tokens else "job"
        for cand in tokens:
            base = _base(cand)
            if _EXT.sub("", base).lower() not in _INTERPRETERS:
                chosen = base
                break
        raw = _EXT.sub("", chosen)
    raw = _SAFE_SLUG.sub("-", raw).strip("-._")
    return (raw or "job")[:40]


def _vram_refusal(*, suspended: bool) -> str | None:
    """(iii) the HARD REFUSE. None when the card is verifiably free of other
    loads; else the refusal naming pids and MiB.

    TWO-STEP on purpose (THE ZERO): the GPU query proves nvidia-smi answers at
    all before an empty compute-apps list can be read as "the card is free" —
    an empty result from a broken instrument is not absence. The instrument is
    --query-compute-apps: CUDA processes, which is what a GPU job here is. A
    suspended engine holds no model memory (StrataBackend's unload returns
    RAM and VRAM while the server keeps answering); anything over the floor
    after that point is someone else's load, and the job never loads beside
    it. POSIX note: the job-object fast path and taskkill are Windows
    machinery — on POSIX kill_tree cannot confirm and says so."""
    smi = gpu_gate.nvidia_smi()
    if smi is None:
        return ("[gpu_job] refused: there is no nvidia-smi on this machine, so the GPU "
                "cannot be verified free — the job was NOT started.")
    try:
        gpu = ttyguard.run([smi, "--query-gpu=name,memory.used",
                            "--format=csv,noheader,nounits"], timeout=15)
    except Exception as e:  # noqa: BLE001 - an instrument that does not answer is a refusal
        return (f"[gpu_job] refused: nvidia-smi did not answer ({type(e).__name__}) — the GPU "
                f"cannot be verified free and the job was NOT started.")
    gpu_text = str(getattr(gpu, "stdout", gpu) or "")
    if not gpu_text.strip():
        return "[gpu_job] refused: nvidia-smi reports no GPU at all — the job was NOT started."
    try:
        apps = ttyguard.run([smi, "--query-compute-apps=pid,used_memory",
                             "--format=csv,noheader,nounits"], timeout=15)
    except Exception as e:  # noqa: BLE001
        return (f"[gpu_job] refused: the GPU answered but its process list could not be read "
                f"({type(e).__name__}) — the card cannot be verified free and the job was NOT "
                f"started.")
    holders = []
    for line in str(getattr(apps, "stdout", apps) or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            mib = float(parts[1])
        except ValueError:
            continue
        if mib > VRAM_FLOOR_MIB:
            holders.append((parts[0], mib))
    if not holders:
        return None
    named = ", ".join(f"pid {pid} ({mib:.0f} MiB)" for pid, mib in holders)
    # What happened to the engine is the CALLER's clause (run() appends the
    # resume status after the finally), so this sentence only states the facts.
    when = "after suspending your engine, other processes still hold" if suspended else "these processes hold"
    return (f"[gpu_job] refused: {when} GPU memory: {named}. The job was NOT started — "
            f"a gpu_job never loads beside another model. Free the card and retry.")


def _run_job(command: str, timeout_s: float, log_path: Path) -> dict:
    """The job itself (iv): ONE command line under the ttyguard envelope,
    stdout+stderr to the log, the timeout killing ONLY the job's own tree."""
    t0 = time.monotonic()
    started = datetime.now(UTC)
    with open(log_path, "w", encoding="utf-8", errors="replace") as fh:
        fh.write(f"# gpu_job started {started.isoformat()}\n")
        fh.write(f"# command: {command}\n")
        fh.write(f"# timeout_s: {timeout_s:g}\n")
        fh.flush()
        # shell=True: the command is ONE command line for the system shell
        # (cmd.exe on Windows). kill_on_close puts the tree in a Job Object so
        # the kill below is atomic and fork-safe.
        proc = ttyguard.popen(command, shell=True, stdin=subprocess.DEVNULL,
                              stdout=fh, stderr=subprocess.STDOUT, kill_on_close=True)
        timed_out = False
        rc: int | None = None
        kill_confirmed: bool | None = None
        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if timed_out:
                # ONLY the job's own tree, by pid: the job-object close first,
                # the taskkill /T /PID walk as fallback — never by name. False
                # means "we do not know", and the result must say so.
                kill_confirmed = ttyguard.kill_tree(proc.pid, proc)
                try:
                    rc = proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    rc = None
            fh.flush()
    return {
        "command": command,
        "rc": rc,
        "timed_out": timed_out,
        "kill_confirmed": kill_confirmed,
        "elapsed": time.monotonic() - t0,
        "log_path": str(log_path),
        "tail": _tail_lines(log_path, TAIL_LINES),
    }


def _job_section(job: dict, timeout_s: float) -> str:
    if job["timed_out"]:
        status = (f"TIMED OUT after {timeout_s:g}s — the job's process tree was killed"
                  + (" (tree death CONFIRMED)" if job["kill_confirmed"]
                     else " (tree death NOT confirmed — the job's processes may still "
                          "be running; a human should check)"))
    elif job["rc"] == 0:
        status = "completed"
    else:
        status = f"finished with exit code {job['rc']}"
    head = (f"[gpu_job] command: {job['command']}\n"
            f"[gpu_job] {status} in {job['elapsed']:.1f}s (timeout {timeout_s:g}s)\n"
            f"[gpu_job] log: {job['log_path']}")
    tail = job["tail"]
    tail_block = (f"--- tail (last {TAIL_LINES} lines) ---\n"
                  + (tail if tail.strip() else "(the log is empty)"))
    return head + "\n" + tail_block


def _health_readback(seat_model, backend) -> str | None:
    """The post-resume health read-back: port answers, model listed. None when
    healthy; else the LOUD sentence with the engine log tail — the text that
    keeps a resumed-but-dead seat from reading as success."""
    if backend is None or not seat_model:
        return None
    try:
        snap = backend.seat_snapshot(seat_model)
    except Exception:  # noqa: BLE001 - a dead port IS the failure being reported
        snap = None
    if snap is not None:
        return None
    where = ""
    host_fn = getattr(backend, "host", None)
    if callable(host_fn):
        try:
            where = f" at {host_fn()}"
        except Exception:  # noqa: BLE001
            where = ""
    msg = (f"SEAT HEALTH READ-BACK FAILED: after the resume the engine{where} did not "
           f"answer with {seat_model!r} listed. Your own model may be down — restore it "
           f"with /load {seat_model}")
    try:
        if seat_guard.BREADCRUMB.exists():
            msg += f" (breadcrumb: {seat_guard.BREADCRUMB})"
    except OSError:
        pass
    tail = _engine_log_tail(backend)
    if tail:
        msg += f"\n--- engine log tail ---\n{tail}"
    return msg


def _engine_log_path(backend):
    """The engine's log file, duck-typed: the owned-engine record first, then
    the engine object, then the strata default. Private attributes of the
    strata backend are reached for on purpose — there is no public accessor —
    and every step degrades to None rather than raising."""
    owned = getattr(backend, "_owned", None)
    lp = getattr(owned, "log_path", None) if owned is not None else None
    if not lp:
        eng = getattr(backend, "_engine", None)
        fn = getattr(eng, "log_path", None) if eng is not None else None
        if callable(fn):
            try:
                lp = fn()
            except Exception:  # noqa: BLE001
                lp = None
    if not lp:
        try:
            from litetui import strata_engine
            lp = strata_engine.log_path()
        except Exception:  # noqa: BLE001
            lp = None
    return Path(lp) if lp else None


def _engine_log_tail(backend, n: int = ENGINE_TAIL_LINES) -> str:
    lp = _engine_log_path(backend)
    if lp is None:
        return ""
    try:
        text = lp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-n:]) if lines else ""


def _tail_lines(path: Path, n: int) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-n:]) if lines else ""


def _no_seat_note() -> str:
    return ("[seat] nothing to suspend (no seat recorded on this backend); "
            "the VRAM gate still ran.")


PLUGIN = PluginManifest(id="gpu_job", register=_register)