"""Start/stop ownership for a backend whose engine is ONE process LiteTUI may own.

Moved here verbatim from `NInferBackend` (T0374) so a second single-process engine
(Strata) uses the SAME claims, locks and terminal-shutdown proof instead of a copy —
the user, 2026-09-17: *"agents ... rebuild every system for every backend over and
again instead of making modular resuable pieces"*.

A subclass supplies:
  * `_engine`       — the launcher module: `start(settings, healthy=, notice=)` returning
                      an `OwnedEngine`, `terminate_owned(owned)`, `EngineStartFailed`;
  * `label`         — the engine's name in sentences ("NInfer", "Strata");
  * `_process_name` — what the started process is called ("ninfer-serve");
  * `_health(host)` and `self._settings`.
"""
from __future__ import annotations

import threading

from .llm_backend import BackendError, _VramGate

#: What `stop_engine` answers when nothing is running at all; `/engine restart` starts on it.
NOTHING_RUNNING = "no engine is running."


class OwnedEngineLifecycle(_VramGate):
    _engine = None
    label = "engine"
    _process_name = "the engine"

    def _init_lifecycle(self) -> None:
        self._host: str | None = None
        #: The engine WE started via /engine start (the user a-35456da0: "LiteTUI may
        #: start it"), else None = attached to one somebody else runs.
        self._owned = None
        #: Mutually-exclusive lifecycle claims, both set SYNCHRONOUSLY (no await between
        #: the check and the set) so start and stop can never run concurrently on the
        #: same backend. _starting is held for the WHOLE spawn — including the
        #: cancellation JOIN — because a spawn thread outlives a cancelled await, so a
        #: start that is cancelled must still block a stop until its thread has finished
        #: (otherwise the stop snapshots none/old state and the late spawn orphans a
        #: process). _stopping is held for the whole off-loop stop.
        self._starting = False
        self._stopping = False
        #: True between `stop_for_seat` and `start_after_seat`: the engine is down because a
        #: GPU job asked for its memory, and the resume must start it again.
        self._stopped_for_seat = False
        #: Serializes every read/write of _starting/_stopping/_owned/_host across the event
        #: loop AND the spawn/stop worker threads. Held only for SYNC critical sections (no
        #: await inside), so it never stalls the loop; the long terminate_owned runs OUTSIDE it.
        self._lifecycle_lock = threading.Lock()
        #: Set by /engine stop while a start is waiting for its engine (T1311): the launcher's
        #: wait sees it, tree-kills what it spawned and raises. Cleared when a start claims.
        self._start_cancel = threading.Event()

    def cancel_start(self) -> bool:
        """Ask the start in flight to end, killing what it spawned. False when none is.

        🔴 Ryan, 2026-11-14: *"slash engine stop wouldnt even kill it had to close litetui
        completely to me it was busy"*. `begin_stop` refuses while a start holds `_starting`
        (correctly: a stop must not race the spawn thread for `_owned`), and the wait it was
        refusing behind could last minutes. Stop now ends that wait instead of reporting busy;
        the start's own thread does the kill, so `_owned` still has exactly one writer."""
        with self._lifecycle_lock:
            if not self._starting:
                return False
            if getattr(self, "_start_cancel", None) is None:   # a bare test double
                self._start_cancel = threading.Event()
            self._start_cancel.set()
            return True

    def begin_stop(self) -> bool:
        """Claim a stop-in-progress, atomically under the lifecycle lock (no await inside).

        False (reject, do not overlap) if a stop is already running OR a start is in flight
        (_starting). _starting is a DEDICATED claim held across the spawn's cancellation join,
        so a cancelled spawn thread still blocks a stop. start_engine is the only
        load/start door (load() is frozen), so this covers new loads."""
        with self._lifecycle_lock:
            if self._stopping or self._starting:
                return False
            self._stopping = True
            return True

    def _persist_event(self, event: str) -> None:
        """`note_start` / `note_stopped` on the backend's prompt-cache persistence, if it has one
        (T1306-E: Strata). Never raises: bookkeeping must not fail a start or a stop."""
        persist = getattr(self, "slot_persistence", None)
        if persist is None:
            return
        try:
            getattr(persist, event)()
        except Exception:  # noqa: BLE001 - see docstring
            pass

    def end_stop(self) -> None:
        with self._lifecycle_lock:
            self._stopping = False

    @property
    def attached(self) -> bool:
        """True unless /engine start made the process ours. The ownership rule
        stays: the ONLY engine shutdown() will ever stop is one we started."""
        return self._owned is None

    def shutdown(self) -> "object":
        """Stop the engine ONLY if /engine start made it ours; otherwise nothing.

        🔴 A shutdown that killed an engine LiteSuite (or the user, by hand) started
        would take down a process approved separately, that another client may be
        using — from a TUI closing a tab. Attached = leave it. Owned = ours to stop.
        """
        result = self.shutdown_owned()
        if not result.owned:         # attached / no owned engine: forget the host (nothing to race)
            with self._lifecycle_lock:
                self._host = None
        return result

    def shutdown_owned(self):
        """Stop our OWNED engine via the launcher's unified terminate_owned proof, under
        the lifecycle lock for the capture and the clear (the long terminate runs OUTSIDE the
        lock so the loop never stalls).

        Clear self._owned AND self._host TOGETHER, ONLY on a confirmed terminal state AND
        ONLY while _owned is still the SAME object — so a concurrent replacement is never torn
        down and its host is never cleared. Any uncertain outcome retains the entire ownership
        for a retry. Attached engines are never killed (owned=False)."""
        from .llm_backend import TerminalShutdown

        with self._lifecycle_lock:
            owned = self._owned
        if owned is None:
            return TerminalShutdown(owned=False)
        result = self._engine.terminate_owned(owned)     # OUTSIDE the lock (bounded but slow)
        if not result.retained:
            with self._lifecycle_lock:
                if self._owned is owned:                  # same object -> clear owned + host together
                    self._owned = None
                    self._host = None
            self._persist_event("note_stopped")
        return result

    # -- freeing the seat for a GPU job (studio / listen tools, T0702) --------------
    #
    # For an engine whose process IS its model there is no unload: the RAM and VRAM come
    # back only when the process exits. So the seat is freed by stopping the engine LiteTUI
    # started and starting it again afterwards. The `_stopping` claim is held across the
    # whole gap, so a /engine start cannot slip in while the job runs.

    def stop_for_seat(self) -> str | None:
        """Stop our owned engine for a GPU job. None = exit proven (claim kept for the resume)."""
        if self._owned is None:
            return (f"the {self.label} engine was not started by this LiteTUI, so it is not stopped for a "
                    "generation — stop it where it was started to free its RAM and VRAM")
        if not self.begin_stop():
            return f"the {self.label} engine is starting or stopping — try again once it settles"
        result = self.shutdown()
        if getattr(result, "main_exited", False) and not getattr(result, "retained", True):
            with self._lifecycle_lock:
                self._stopped_for_seat = True
            return None
        self.end_stop()
        return (f"the {self.label} engine did not confirm it exited, so its VRAM may still be held — "
                "/engine stop until it reports the process is gone, then try again")

    def start_after_seat(self) -> str | None:
        """Start the engine `stop_for_seat` stopped, on the current settings, and release the
        claim whatever happens. No VRAM question: it puts back the weights the job's own
        suspend took out, not a second set (the gate's rule, `second_instance`)."""
        try:
            owned = self._engine.start(self._settings, healthy=self._health, notice=None)
        except BackendError as exc:
            retained = getattr(exc, "retained_owned", None)
            if retained is not None:          # resident but unconfirmed: keep it for /engine stop
                with self._lifecycle_lock:
                    self._owned, self._host = retained, retained.host
            return str(exc)
        else:
            with self._lifecycle_lock:
                self._owned, self._host = owned, owned.host
            self._persist_event("note_start")
            return None
        finally:
            with self._lifecycle_lock:
                self._stopped_for_seat = False
                self._stopping = False

    async def start_engine(self, *, notice=None, progress=None) -> str:
        """Spawn the engine under LiteTUI's VRAM gate; refuse if any engine is up.

        `notice()` is forwarded to the launcher, which calls it immediately before
        the spawn and never on a refusal (T865). `progress(line)` gets the load's
        progress lines (T1311). Both run on the worker thread, so a UI caller must
        marshal them back itself.
        """
        from litetui import agent_preparation

        # Claim _starting SYNCHRONOUSLY, before the first await, and reject a concurrent
        # start or a stop already in flight. Held (via the finally, which runs only AFTER
        # the spawn's cancellation JOIN) for the whole spawn, so a stop cannot be admitted
        # while a possibly-cancelled spawn thread is still running.
        # Serialized lifecycle gate (all sync, no await between the checks and the claim):
        # refuse a start while a stop is in flight, while another start is in flight, OR while
        # an owned engine is still TRACKED — starting a second would overwrite self._owned and
        # silently lose the handle to the first (its VRAM). Resolve the existing one
        # (/engine stop) first.
        stopping = f"the {self.label} engine is stopping — wait for it to finish, then /engine start."
        with self._lifecycle_lock:
            if self._stopping:
                raise BackendError(stopping)
            if self._starting:
                raise BackendError(f"a {self.label} engine start is already in progress.")
            if self._owned is not None:
                # Ryan, 2026-12-04, after Basalt's engine died under a live server: "make a slash engine
                # restart cmd". It existed (T1311); this refusal sent him to two commands instead.
                raise BackendError(f"an owned {self.label} engine is already tracked — /engine restart replaces it "
                                   "(or /engine stop, then /engine start).")
            self._starting = True
            cancel = getattr(self, "_start_cancel", None)
            if cancel is None:
                cancel = self._start_cancel = threading.Event()
            cancel.clear()
        try:
            def _spawn_and_publish():
                try:
                    owned = self._engine.start(
                        self._settings, healthy=self._health, notice=notice,
                        progress=progress, cancel=cancel)
                except self._engine.EngineStartFailed as exc:
                    # A failed start may leave a resident engine whose cleanup was not
                    # confirmed. PUBLISH the retained OwnedEngine (under the lock) so /engine
                    # stop can retry it. Unconditional + cannot lose a handle: the entry gate
                    # refused if _owned was already set, and the _starting claim blocks any
                    # concurrent start/stop from touching _owned during the spawn.
                    if exc.retained_owned is not None:
                        with self._lifecycle_lock:
                            self._owned = exc.retained_owned
                            self._host = exc.retained_owned.host
                    raise
                # Publish INSIDE the thread, before returning (under the lock): a cancellation
                # delivered after the join must not lose an engine that actually started.
                with self._lifecycle_lock:
                    self._owned = owned
                    self._host = owned.host
                self._persist_event("note_start")
                return owned

            async with self.vram_guard(self._process_name):
                if self._stopping:   # a stop claimed the backend after our entry check
                    raise BackendError(stopping)
                # await_preparation runs the blocking spawn off-loop and JOINS the thread
                # on cancellation (a raw to_thread would orphan it), then re-raises.
                try:
                    owned = await agent_preparation.await_preparation(_spawn_and_publish)
                except BackendError as exc:
                    if cancel.is_set():
                        raise BackendError(self._cancelled_words(
                            getattr(exc, "retained_owned", None) is not None)) from exc
                    raise
                if cancel.is_set():
                    # The stop arrived as the engine came up: it was asked for, so honour it.
                    result = await agent_preparation.await_preparation(self.shutdown)
                    kept = getattr(result, "retained", True) or not getattr(result, "main_exited", False)
                    raise BackendError(self._cancelled_words(kept))
            return f"started {self._process_name} pid {getattr(owned.proc, 'pid', '?')} at {owned.host} ({owned.model_id})"
        finally:
            with self._lifecycle_lock:
                self._starting = False

    def _cancelled_words(self, retained: bool) -> str:
        """What /engine stop did to a start, from the launcher's proof (T1311)."""
        if retained:
            return (f"/engine stop ended the {self.label} start, but the {self._process_name} it spawned did "
                    "NOT confirm it exited (it may still hold memory) — /engine stop again.")
        return (f"/engine stop ended the {self.label} start: the {self._process_name} that was loading "
                "is gone, and nothing is serving.")
