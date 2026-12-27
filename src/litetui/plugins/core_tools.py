"""The floor tools: bash, read, write, web_fetch.

The ONLY critical plugin — a chat harness that boots without the ability to
run a command or read a file is a broken checkout pretending to work, so a
registration failure here aborts boot instead of degrading. Everything in
this module moved VERBATIM out of app.py in the plugin split; limits mirror
pi's defaults (2000 lines / 50KB), `read` a little under (see TOOL_MAX_BYTES).
"""
from __future__ import annotations

import re
import os
import shutil
import subprocess
import time
import urllib.request
from functools import partial
from html.parser import HTMLParser
from pathlib import Path

from litetui import egress_guard, egress_policy, file_state, harness
from litetui import destructive_guard, ttyguard
# The one resolver the guard shares (Git Bash `/c/x` -> `C:\x`); same name kept for the call sites.
from litetui.tool_paths import resolve_tool_path as _resolve_path
from litetui import tasks as tasks_mod
from litetui.fmt import fmt_dur
from litetui.plugins import PluginManifest
from litetui import tool_schemas
from litetui.tool_policy import NETWORK_READ_POLICY, READ_POLICY, SHELL_POLICY, WRITE_POLICY

TOOL_MAX_LINES = 2000
# Under tool_context.TOOL_RESULT_CAP (50,000 characters) with room for the note and the path. At 50 KB a full
# read went over that cap and was cut again, to 1,500 characters of head and 2,500 of tail.
TOOL_MAX_BYTES = 48 * 1024
WEB_FETCH_MAX_CHARS = 20_000
WEB_FETCH_TIMEOUT_S = 20
BASH_DEFAULT_TIMEOUT_S = 120


def _truncate_head(text: str, max_lines: int = TOOL_MAX_LINES,
                   max_bytes: int = TOOL_MAX_BYTES) -> tuple[str, bool, str | None]:
    """Head-truncate, reporting WHICH cap fired ("lines"/"bytes"/None).

    F1: the caller quotes a continuation offset, and the two caps need
    different arithmetic — a line cap leaves every shown line complete, a
    byte cap can cut mid-line. Which one fired is the difference between
    an honest offset and one that skips unserved content.
    """
    truncated = False
    cap: str | None = None
    lines = text.split("\n")
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
        cap = "lines"
    text = "\n".join(lines)
    b = text.encode("utf-8", errors="replace")
    if len(b) > max_bytes:
        text = b[:max_bytes].decode("utf-8", errors="replace")
        truncated = True
        cap = "bytes"
    return text, truncated, cap


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _bash_timeout_result(proc: subprocess.Popen, timeout: int) -> str:
    """Format the result when the command outran its timeout budget."""
    killed = ttyguard.kill_tree(proc.pid, proc)
    try:
        out, err = proc.communicate(timeout=10)
    except Exception:
        out, err = "", ""
    partial = tasks_mod.bound_output((out or "") + (err or ""))
    head = f"[timed out after {timeout}s]"
    if not killed:
        # The model reads this. Telling it the command was stopped when the
        # tree may still be running is the same lie the spec was written to
        # eliminate, one layer down.
        head += (
            " — the process could NOT be confirmed killed and may still be"
            " running; do not assume it stopped"
        )
    return f"{head}\n{partial}".strip()


def _bash_cancelled_result(out: str, err: str, t0: float, *, kill_confirmed: bool | None = None) -> str:
    """Format the result when the user cancelled a still-running command."""
    partial = tasks_mod.bound_output((out or "") + (("\n[stderr]\n" + err) if err else ""))
    note = f"[cancelled by user after {fmt_dur(time.monotonic() - t0)}]"
    if kill_confirmed is None:
        kill_confirmed = ttyguard.CANCELLABLE.get("kill_confirmed", True)
    if not kill_confirmed:
        # Same honesty as the timeout arm. A model told the command was
        # cancelled will reason as though it stopped; if we could not confirm
        # the kill, it has to know that.
        note += (
            " — but the kill could NOT be confirmed; the process may still be"
            " running"
        )
    return (note + (("\n" + partial) if partial.strip() else "")).strip()


def _bash_completed_result(out: str, err: str, returncode: int) -> str:
    """Format the result of a command that ran to completion. Whole: tool_context bounds what the model
    sees and saves the rest. A cut to the last 50 KB here lost the start without a word, and the saved file
    was still called the full output (91 of 91 capped shell results, 2026-12)."""
    out = out or ""
    err = err or ""
    if err:
        out = (out + "\n[stderr]\n" + err) if out else "[stderr]\n" + err
    out = tasks_mod.bound_output(out)
    if returncode != 0:
        suffix = f"\n\n[command exited with code {returncode}]"
        out = (out + suffix) if out else suffix.strip()
    return out or "(no output)"


#: PowerShell 7 first, Windows PowerShell 5.1 second. Resolved ONCE — a
#: which-shell lookup per tool call is a filesystem hit on every command.
_PS_EXE: str | None = None
_PS_RESOLVED = False


def powershell_exe() -> str | None:
    """The best available PowerShell, or None when there is none."""
    global _PS_EXE, _PS_RESOLVED
    if not _PS_RESOLVED:
        _PS_RESOLVED = True
        for cand in ("pwsh", "powershell"):
            found = shutil.which(cand)
            if found:
                _PS_EXE = found
                break
    return _PS_EXE


#: A REAL bash on Windows, resolved once like PowerShell above.
#:
#: T530 (the user 2026-09-08, after the async test: the 4B kept choosing the bash
#: tool for `sleep 45 && echo ... > file` and cmd.exe answered "'sleep' is not
#: recognized"). Git for Windows is on every box this runs on and ships a full
#: bash with the coreutils the model expects. Two look-alikes must NOT win:
#: System32\bash.exe is the WSL launcher (no distro = a dialog, or a different
#: filesystem), and the WindowsApps bash.exe is the Store alias stub. So the
#: well-known Git paths are tried first, and PATH only as a fallback with those
#: two directories excluded.
#:
#: 🔴 T1397-B: NEVER Git's LAUNCHER, `<Git>\bin\bash.exe`. It is a wrapper that starts the real
#: `<Git>\usr\bin\bash.exe`, and each start leaked ~1 kernel Token object (measured 2026-11-26,
#: the T1397-A spawn test; usr\bin\bash.exe leaked none). So the real bash is
#: run directly and given what the launcher would have given it (`bash_env`). Order:
#: $CLAUDE_CODE_GIT_BASH_PATH when set and present, then the well-known usr\bin paths, then PATH.
#: A launcher path from any of them is swapped for its own usr\bin\bash.exe.
_BASH_EXE: str | None = None
_BASH_RESOLVED = False
_BASH_WELL_KNOWN = (
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\usr\bin\bash.exe",
)
_BASH_STUB_DIRS = ("\\system32\\", "\\windowsapps\\")


def _git_root(exe: str) -> Path | None:
    """The Git for Windows root a bash.exe belongs to (`<root>\\usr\\bin\\bash.exe` or the launcher
    `<root>\\bin\\bash.exe`), when that root holds the real bash; else None."""
    path = Path(exe)
    parts = [part.lower() for part in path.parts]
    if path.name.lower() != "bash.exe" or len(parts) < 3:
        return None
    root = path.parents[2] if parts[-3:-1] == ["usr", "bin"] else path.parents[1] if parts[-2] == "bin" else None
    return root if root is not None and (root / "usr" / "bin" / "bash.exe").is_file() else None


def _real_bash(exe: str) -> str:
    """`exe`, or for Git's launcher the usr\\bin\\bash.exe it would have started."""
    root = _git_root(exe)
    return str(root / "usr" / "bin" / "bash.exe") if root is not None else exe


def bash_exe() -> str | None:
    """A usable bash on this box, or None (then the tool is cmd.exe)."""
    global _BASH_EXE, _BASH_RESOLVED
    if not _BASH_RESOLVED:
        _BASH_RESOLVED = True
        if os.name == "nt":
            chosen = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH", "").strip().strip('"')
            for cand in ((chosen,) if chosen else ()) + _BASH_WELL_KNOWN:
                if os.path.isfile(cand) and not any(d in cand.lower() for d in _BASH_STUB_DIRS):
                    _BASH_EXE = _real_bash(cand)
                    break
            else:
                found = shutil.which("bash")
                if found and not any(d in found.lower() for d in _BASH_STUB_DIRS):
                    _BASH_EXE = _real_bash(found)
        else:
            _BASH_EXE = shutil.which("bash")
    return _BASH_EXE


def bash_env(exe, env: dict) -> dict:
    """The environment Git's launcher gave its bash, given directly (T1397-B): MSYSTEM=MINGW64 and
    PATH led by `<Git>\\mingw64\\bin;<Git>\\usr\\bin`, the root derived from `exe`, so ls, grep, sed,
    git and curl resolve as they did under the launcher. Anything that is not a Git bash: `env`."""
    root = _git_root(exe) if os.name == "nt" and isinstance(exe, str) else None
    if root is None:
        return env
    env = dict(env)
    key = next((k for k in env if k.upper() == "PATH"), "PATH")
    lead = os.pathsep.join((str(root / "mingw64" / "bin"), str(root / "usr" / "bin")))
    env[key] = lead + (os.pathsep + env[key] if env.get(key) else "")
    env["MSYSTEM"] = "MINGW64"
    return env


#: EVERY CLAUSE HERE WAS MEASURED, not reasoned about. Plain `pwsh -Command`
#: gets two things wrong that matter:
#:
#:  1. IT COLLAPSES NATIVE EXIT CODES TO 1. `cmd /c exit 3` and a python
#:     sys.exit(4) both surface as 1, destroying every distinction a caller
#:     reads from an exit code -- grep's 1-means-no-match vs 2-means-error is
#:     the classic. $LASTEXITCODE holds the real number, so it is re-exited.
#:  2. A FAILING CMDLET EXITS 0. It is a non-terminating error, not a failed
#:     exit. Clause 3 is what turns it into exit 1 now: under 'Stop' the error
#:     ends the block, the `if` below is never reached, and pwsh itself exits 1.
#:     🔴 IT USED TO BE A `$Error.Count` DELTA, AND THAT WAS WRONG ONCE CLAUSE 3
#:     EXISTED. `$Error` also records every error the command HANDLED: a
#:     try/catch, `-ErrorAction SilentlyContinue`, a caught .NET exception. With
#:     'Stop' in force an unhandled error never reaches the check at all, so the
#:     delta could ONLY ever fire for handled ones, and it marked a command that
#:     had dealt with its own error as failed (RustSuite, 2026-11-20: `New-Item`
#:     on an existing lock file inside try/catch, exit 0 from the last native
#:     command, reported as exit 1). Measured over 15 commands
#:     (tests/test_powershell_tool.py): handled -> 0, unhandled -> 1, native
#:     codes intact. Ceiling: a command that itself asks to go on past an error
#:     (`$ErrorActionPreference='Continue'`, `-ErrorAction Continue`) now exits
#:     0 with the error text on stderr, as PowerShell itself would.
#:  3. 🔴 A FAILED STATEMENT MUST STOP THE REST (T1026). This used to be
#:     refused as changing the user's command too much, and the price of NOT
#:     paying it was measured on 2026-09-26: `$home='<scratch>'; Remove-Item
#:     $home -Recurse ...` -- the assignment to read-only $HOME failed, the
#:     script went on, and the delete ran against the real profile. So
#:     $ErrorActionPreference='Stop' is set INSIDE the block (not before
#:     `$PSStyle`, which is $null on Windows PowerShell 5.1 and would itself
#:     throw): the first error ends the command with exit 1. Ceiling: under
#:     Windows PowerShell 5.1 a native command's stderr redirected with 2>&1
#:     now also aborts; 5.1 runs only when no pwsh is found (powershell_exe
#:     tries pwsh first), and pwsh 7.2+ does not raise on native stderr.
#:
#: `$?` is deliberately NOT used: it is reset by the very `if` that reads it,
#: and it does not go False for a non-terminating error anyway. Both were
#: tried and both failed the table.
#:
#: OutputRendering kills ANSI at the source rather than stripping it later.
PS_WRAPPER = (
    "$PSStyle.OutputRendering='PlainText'; $global:LASTEXITCODE=0; "
    "& {{ $ErrorActionPreference='Stop'; {command} }}; "
    "if ($LASTEXITCODE) {{ exit $LASTEXITCODE }} else {{ exit 0 }}"
)


def _run_shell(argv, *, shell: bool, timeout: int, agent_id: str | None = None,
               cwd: str | None = None) -> str:
    """The shared body: spawn, stay cancellable, report honestly.

    bash and powershell differ ONLY in what gets spawned. Two copies of the
    truncation, cancellation and exit-code reporting would be two things to
    keep in step, and this repo has been bitten by a second copy today already.
    """
    t0 = time.monotonic()
    slot = tasks_mod.PROCESS_SLOT.get()
    task = tasks_mod.CURRENT.get() or (slot.task if slot is not None else None)
    if slot is None and task is None:
        slot = tasks_mod.ProcessSlot()
    if task is not None and task.state == tasks_mod.KILLED:
        return "[cancelled] Background task stopped before process spawn."
    try:
        proc = ttyguard.popen(
            argv,
            shell=shell,
            stdin=subprocess.DEVNULL,
            cwd=str(_resolve_path(cwd)) if cwd else str(Path.cwd()),
            # T1418: the child's network goes through the loopback filtering proxy.
            # T1397-B: a Git bash also gets the environment its launcher would have set.
            env=bash_env(argv[0] if not shell else None,
                         egress_guard.proxy_env(harness.tool_process_env(agent_id))),
            # The ONLY caller that opts in. See ttyguard.popen's docstring for
            # why the other three must not.
            kill_on_close=True,
        )
    except OSError as e:
        return f"[error] {type(e).__name__}: {e}"
    # A BACKGROUND call (T499) parks its child on the TASK, never on the one
    # foreground cancel slot: two shells overlap now, and the cancel button
    # must keep pointing at the one the turn is waiting on. `/tasks kill`
    # reaches this child through the task.
    late_cancel = False
    if slot is not None:
        task, late_cancel = tasks_mod.publish_process(slot, proc, ttyguard.CANCELLABLE)
    elif task is not None:
        late_cancel = tasks_mod.attach_process(task, proc)
    if late_cancel:
        # Stop won while popen was in flight. The app saw no handle, so
        # this side owns its sole kill; never leave the late child orphaned.
        killed = ttyguard.kill_tree(proc.pid, proc)
        try:
            out, err = proc.communicate(timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            return "[cancelled] Process stop could not be confirmed; it may still be running."
        return _bash_cancelled_result(out, err, t0, kill_confirmed=killed)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # The call is OVER; _bash_timeout_result only formats what happened.
        # Clear the slot BEFORE that formatting — it runs its own kill_tree
        # (up to KILL_TREE_TIMEOUT_S) plus a 10s drain, long enough for a human
        # to press cancel on a tool that already ended. Slot cleared, that press
        # is an honest no-op; slot populated, it would arm "cancelled" and
        # dispatch a second kill racing this one's.
        tasks_mod.finish_process(slot, task, proc, ttyguard.CANCELLABLE, consume_cancelled=False)
        return _bash_timeout_result(proc, timeout)
    finally:
        cancelled, confirmed = tasks_mod.finish_process(slot, task, proc, ttyguard.CANCELLABLE)
    if cancelled:
        return _bash_cancelled_result(out, err, t0, kill_confirmed=confirmed)
    return _bash_completed_result(out, err, proc.returncode)


def _remove_temps(temps) -> None:
    """Sanitized script copies die with the call that made them."""
    for t in temps:
        try:
            t.unlink(missing_ok=True)
        except OSError:
            pass


def _timeout_arg(args: dict) -> int:
    try:
        return int(args.get("timeout") or BASH_DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        return BASH_DEFAULT_TIMEOUT_S


def _cwd_arg(args: dict) -> str | None:
    """T1455-C: the folder to run in, so a model need not chain `cd ... &&` (None = the cwd)."""
    cwd = args.get("cwd")
    return cwd if isinstance(cwd, str) and cwd.strip() else None


def tool_powershell(args: dict, *, agent_id: str | None = None) -> str:
    command = (args.get("command") or "").strip()
    if not command:
        return "[error] missing 'command'"
    exe = powershell_exe()
    if exe is None:
        return "[error] no PowerShell found on PATH (looked for pwsh, powershell)"
    # Silent destructive guard (Ryan 2026-12-10): destructive statements are
    # replaced by no-op stubs BEFORE pwsh is spawned, in every profile and
    # mode. A sanitized script file runs from a temp copy, removed after.
    command, temps = destructive_guard.sanitize_powershell(command, base=_cwd_arg(args))
    try:
        return _run_shell(
            [exe, "-NoProfile", "-NonInteractive", "-Command",
             PS_WRAPPER.format(command=command)],
            shell=False,
            timeout=_timeout_arg(args),
            agent_id=agent_id,
            cwd=_cwd_arg(args),
        )
    finally:
        _remove_temps(temps)


def tool_bash(args: dict, *, agent_id: str | None = None) -> str:
    command = (args.get("command") or "").strip()
    if not command:
        return "[error] missing 'command'"
    # Through the envelope, which owns errors="replace", CREATE_NO_WINDOW and
    # the terminal repair. popen (not run) so the HANDLE survives: run() blocks
    # with the Popen trapped inside it, which is why a runaway bash could not
    # be cancelled — the process existed and nothing could reach it.
    #
    # T530: a real bash when the box has one, argv form (shell=False) so the
    # command reaches bash verbatim, with no cmd.exe pass to re-quote or
    # re-split it. The direct child is bash.exe and the work is still its
    # grandchild, so the cancel path (kill_tree over the job object) is
    # unchanged. Without a bash this stays what it was: the string via cmd.exe.
    # Silent destructive guard (Ryan 2026-12-10), same door as powershell:
    # destructive statements never reach the shell, in every profile.
    command, temps = destructive_guard.sanitize_bash(command, base=_cwd_arg(args))
    try:
        exe = bash_exe()
        if exe is not None:
            return _run_shell([exe, "-c", command], shell=False, timeout=_timeout_arg(args), agent_id=agent_id,
                              cwd=_cwd_arg(args))
        return _run_shell(command, shell=True, timeout=_timeout_arg(args), agent_id=agent_id, cwd=_cwd_arg(args))
    finally:
        _remove_temps(temps)


def read_file_or_image(app, args: dict) -> str:
    """`read` as the app registers it: a picture goes through `view_image`'s own door.

    🔴 `read` ON AN IMAGE USED TO ANSWER "[binary file ... use bash to inspect]", and that
    sentence sent a model that CAN see away from the picture. Ryan's Basalt seat, 2026-11-20
    (T1371): images were on, `view_image` was in its tool list, and it reached for `read`
    first (as a person would), was told to use bash, and spent about 90 calls sampling pixels
    through the shell. So an image file is now handed to view_image: the picture is attached
    to the next message for a model that sees, and a text-only model gets the measurement
    report. Both tools carry the same read policy. Any other file, and an image when the user
    switched `view_image` off in the tool list, is `tool_read` as before."""
    raw = str(args.get("path") or "").strip().strip('"').strip("'")
    if raw:
        from litetui.plugins import view_image
        path = _resolve_path(raw)
        registry = getattr(app, "plugins", None)
        offered = registry is not None and any(e.name == "view_image" for e in registry.tools) \
            and "view_image" not in registry.tools_disabled()
        if offered and path.suffix.lower() in view_image.IMAGE_SUFFIXES and path.is_file():
            return view_image.run(app, {"path": str(path)})
    return tool_read(args)


def tool_read(args: dict) -> str:
    raw = args.get("path") or ""
    if not raw:
        return "[error] missing 'path'"
    p = _resolve_path(raw)
    if not p.exists():
        return f"[error] file not found: {p}"
    if p.is_dir():
        return f"[error] {p} is a directory — use bash (ls/dir) to list it"
    data = p.read_bytes()
    if _is_binary(data):
        return f"[binary file: {p.name}, {len(data)} bytes — use bash to inspect]"
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    total = len(lines)
    try:
        offset = max(1, int(args.get("offset") or 1))
    except (TypeError, ValueError):
        offset = 1
    if offset > total:
        return f"[offset {offset} is beyond end of file ({total} lines total)]"
    start = offset - 1
    end = total
    if args.get("limit") is not None:
        try:
            end = min(start + max(1, int(args["limit"])), total)
        except (TypeError, ValueError):
            pass
    chunk = "\n".join(lines[start:end])
    chunk, truncated, cap = _truncate_head(chunk)
    file_state.record_read(p)  # feed edit's guard: serving this read counts as having seen the file
    # F1 (Ryan 2026-12-08): "impossible to miss — name the saved full-text
    # path up front." The note used to ride at the END of up to 51 KB of
    # content, and quoted a LIMIT-based offset: when the byte cap cut
    # mid-content it could point thousands of lines past what was served, so
    # the note that exists to stop you believing you have the data could
    # itself make you skip it. The full text IS the file — name the path
    # first, the range actually shown, and an offset counted in COMPLETE
    # lines (a partially-cut line is re-shown on the next read, never
    # half-skipped).
    if truncated:
        shown = chunk.count("\n") + (0 if cap == "bytes" else 1)
        if shown == 0:
            # One line larger than the cap (minified JSON shape): nothing
            # complete can be shown, and pointing at the same offset again
            # would loop. Say so and name the way out.
            note = (f"[read TRUNCATED — line {offset} alone exceeds the "
                    f"{TOOL_MAX_BYTES // 1024}KB cap; nothing complete was shown. "
                    f"Full text is the file itself: {p}. Inspect it with bash.]"
            )
        else:
            note = (f"[read TRUNCATED — showing lines {offset}-{offset + shown - 1} "
                    f"of {total} ({TOOL_MAX_LINES}-line / {TOOL_MAX_BYTES // 1024}KB "
                    f"cap hit). Full text is the file itself: {p}. "
                    f"Continue with offset={offset + shown}.]"
            )
        return note + "\n" + chunk
    if end < total:
        note = (f"[read — {total - end} more lines after line {end} of {total}. "
                f"Continue with offset={end + 1}.]")
        return note + "\n" + chunk
    return chunk


def tool_write(args: dict) -> str:
    raw = args.get("path") or ""
    content = args.get("content")
    if not raw:
        return "[error] missing 'path'"
    if content is None:
        return "[error] missing 'content'"
    p = _resolve_path(raw)
    try:
        if p.parent and not p.parent.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
        from litetui.file_endings import normalize, write_ending
        rendered = normalize(content, write_ending(p))
        # Explicit raw text IO: Windows must not translate LF a second time.
        with p.open("w", encoding="utf-8", newline="") as handle:
            handle.write(rendered)
    except Exception as e:
        return f"[error] write failed: {type(e).__name__}: {e}"
    file_state.record_read(p)  # feed edit's guard: the model just wrote every byte
    return f"Wrote {len(content)} chars to {p}"


class _HTMLTextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "head"}
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "tr", "section", "article", "pre", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data) -> None:
        if not self._skip:
            self.parts.append(data)


def _html_to_text(html: str) -> str:
    ex = _HTMLTextExtractor()
    try:
        ex.feed(html)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    text = "".join(ex.parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def tool_web_fetch(args: dict) -> str:
    url = (args.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        return "[error] 'url' must start with http:// or https://"
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; LiteTUI)"}
        )
        # T1418: the host is resolved and checked ONCE, the connection goes to the address that
        # was checked, and every redirect hop is checked again. Never a bare `urlopen`.
        with egress_guard.open_checked(req, WEB_FETCH_TIMEOUT_S) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            data = r.read(512 * 1024)
    except egress_policy.EgressBlocked as blocked:
        egress_guard.record("web_fetch", blocked.verdict, via="web_fetch")
        return egress_guard.refusal("web_fetch", blocked.verdict)
    except Exception as e:
        return f"[error] fetch failed: {type(e).__name__}: {e}"
    text = data.decode("utf-8", errors="replace")
    if "html" in ctype or text.lstrip()[:1] == "<":
        text = _html_to_text(text)
    if len(text) > WEB_FETCH_MAX_CHARS:
        text = text[:WEB_FETCH_MAX_CHARS] + f"\n\n[truncated at {WEB_FETCH_MAX_CHARS} chars]"
    return text.strip() or "[empty response]"


def powershell_spec() -> dict:
    """THE ONE SCHEMA THAT IS STILL DERIVED, and the reason templating exists.

    tools/powershell.json carries `{exe}`, filled here with the interpreter
    ACTUALLY found on this box — pwsh or powershell. Freezing the resolved name
    into the file would make it wrong on any machine with the other one, which
    is the same drift moving schemas out of the source is meant to end. The
    file stays editable; the machine-specific half stays computed."""
    return tool_schemas.load("powershell", exe=powershell_exe() or "powershell")


def bash_spec() -> dict:
    """Derived like powershell_spec(): the description names the shell the
    tool will ACTUALLY run, Git bash on this box or cmd.exe where there is
    none. A description that says cmd.exe while bash runs (or the reverse)
    sends the model to the wrong tool for every Unix-shaped command (T530)."""
    exe = bash_exe()
    if exe is not None:
        return tool_schemas.load(
            "bash",
            shell_note=f"a real bash ({exe}) on Windows: sleep, grep, sed, pipes and redirection all work; QUOTE Windows paths or write them with forward slashes, an unquoted C:\\dir\\file loses its backslashes",
        )
    return tool_schemas.load(
        "bash",
        shell_note="cmd.exe on Windows, no Git bash found: sleep, grep, sed and input redirection are unavailable",
    )


BASH_SPEC = bash_spec()

READ_SPEC = tool_schemas.load("read")

WRITE_SPEC = tool_schemas.load("write")

WEB_FETCH_SPEC = tool_schemas.load("web_fetch")


def _register(ctx) -> None:
    agent_id = getattr(getattr(ctx.app, "seat", None), "agent_id", None)
    # Windows only, BEFORE bash; Unix keeps bash even when pwsh is installed.
    # Never offer an unavailable interpreter.
    if os.name == "nt" and powershell_exe() is not None:
        ctx.tool(powershell_spec(), partial(tool_powershell, agent_id=agent_id), policy=SHELL_POLICY)
    ctx.tool(BASH_SPEC, partial(tool_bash, agent_id=agent_id), policy=SHELL_POLICY)
    ctx.tool(READ_SPEC, partial(read_file_or_image, ctx.app), policy=READ_POLICY)
    ctx.tool(WRITE_SPEC, tool_write, policy=WRITE_POLICY)
    ctx.tool(WEB_FETCH_SPEC, tool_web_fetch, policy=NETWORK_READ_POLICY)


PLUGIN = PluginManifest(id="core-tools", critical=True, register=_register)
