"""Strata as a LiteTUI backend — Qwen3.8-Flash-Next on one GPU plus system RAM.

Engine: https://github.com/Niko1221/Strata (MIT). LiteSuite's Model Hub installs it and
downloads the model; `strata_engine.py` is the launcher and carries the memory numbers.

THE SAME SHAPE AS NINFER, AND THE SAME CODE WHERE IT IS THE SAME THING: one model per
process, fixed when the engine starts, so `/model` picks the prepared model the next
`/engine start` serves and every load/unload verb is a refusal that says why. Start,
stop and the ownership proof are `engine_lifecycle.OwnedEngineLifecycle`, shared with
`NInferBackend`.

WHAT DIFFERS:
  * NO REGISTRY. Strata's port is a setting of the install (8080), so the address is
    `strata_host` or the chosen config's port — nothing is discovered.
  * THE SERVER CAN BE UP WITH THE MODEL UNLOADED, and its next request would reload it
    (tens of GB). `/health` says which, and an unloaded server is treated as NOT ready:
    a chat turn must never be what puts a model back in memory.
  * NO 5090 GATE. Strata runs on RTX 20-series and newer and on AMD; what it needs is
    RAM, which `strata_engine.refuse_reason` checks at start.
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request

from . import prefix_persist, strata_engine
from .engine_lifecycle import NOTHING_RUNNING, OwnedEngineLifecycle
from .llm_backend import BackendError, ModelRow

#: `reasoning_effort` as Strata's server accepts it (serve/server.py: "none, low, medium or high").
STRATA_REASONING_LEVELS = ("none", "low", "medium", "high")


class StrataBackend(OwnedEngineLifecycle):
    name = "strata"
    label = "Strata"
    _process_name = "Strata"
    #: The settings are `<prefix>_host`, `_root`, `_config`, `_max_context`.
    _setting_prefix = "strata"
    #: Where to get it, said when nothing answers.
    _install_where = f"LiteSuite's Model Hub (Strata), or {strata_engine.STRATA_REPO_URL}"
    #: Said by `/engine start` immediately before the spawn.
    start_notice = ("Starting Strata — it loads tens of GB into RAM, which takes a minute or more, "
                    "and the PC can stall while it does…")

    @property
    def _engine(self):
        """The launcher the shared start/stop lifecycle drives (engine_lifecycle.py)."""
        return strata_engine

    def __init__(self, settings) -> None:
        self._settings = settings
        self._init_lifecycle()
        #: Prompt cache across restarts (T1306-E). Active only for Strata's own engine and only
        #: while LiteTUI owns it (`StrataSlots.why_off`); Xolotl inherits it switched off.
        self.slot_persistence = prefix_persist.SlotPersistence(prefix_persist.StrataSlots(self))

    # -- where it is ---------------------------------------------------------

    def host(self) -> str:
        """Owned engine first, then the setting or the chosen config's port. Re-asked every
        time: /model can change the config, and the engine may start after the app did."""
        return self._host or self._engine.default_host(self._settings)

    def base_url(self) -> str:
        return f"{self.host()}/v1"

    def empty_state_hint(self) -> str:
        return f"/model to pick a prepared {self.label} model, then /engine start"

    def chosen_model(self, settings=None) -> str | None:
        """The id the next /engine start will serve, known before any server answers: the chosen
        config's `model_name`. None when no model is chosen or the config names none. /agent-new
        creates an agent with it (T1355): on this backend /model picks a config, it serves nothing."""
        settings = settings if settings is not None else self._settings
        path = self._engine.chosen_config(settings)
        cfg = self._engine.read_config(path) if path else None
        return str((cfg or {}).get("model_name") or "").strip() or None

    def reload_hint(self, rec: dict | None = None) -> str:
        return (f"POST {self.host()}/v1/load (or Load on the {self.label} server's own page); if no server "
                f"answers, /engine start on the {self.label} backend")

    # -- health --------------------------------------------------------------

    @staticmethod
    def _health_state(host: str, timeout: float = 2.0) -> str | None:
        """'loaded' | 'loading' | 'unloaded' | None (no Strata server answering) from `GET /health`.
        A server that does not identify itself as Strata (T1316: whisper-server on :8080 also
        answers /health 200) is None, as if nothing were there. A server whose /health says
        `loaded: false` with `loading` is still loading its weights (the same serve/ code Basalt
        forked): not ready for a turn, but not unloaded either — the load is in flight."""
        kind, body, _said = strata_engine.probe(host, timeout)
        if kind != "strata" or not isinstance(body, dict):
            return None
        if body.get("loaded") is not False:
            return "loaded"
        return "loading" if body.get("loading") else "unloaded"

    @classmethod
    def _health(cls, host: str, timeout: float = 2.0) -> bool:
        """Ready to take a turn: answering AND holding its model."""
        return cls._health_state(host, timeout) == "loaded"

    async def ensure_running(self) -> str:
        return await asyncio.to_thread(self._ensure_running_sync)

    def _ensure_running_sync(self) -> str:
        host = self.host()
        state = self._health_state(host)
        if state == "loaded":
            if self._owned is not None and self._owned.alive:
                return f"ok (engine started by LiteTUI, pid {getattr(self._owned.proc, 'pid', '?')})"
            return "ok"
        if state == "loading":
            raise BackendError(
                f"the {self.label} server at {host} is up but is still loading its model — a request "
                "would wait on a server that has not finished loading. Wait for it (/engine status "
                "says how far it has got), or stop it and /engine start.")
        if state == "unloaded":
            raise BackendError(
                f"the {self.label} server at {host} is up but has unloaded its model, and a request would "
                "load it again (tens of GB of RAM). Load it from that server's own page, or stop it "
                "and /engine start.")
        raise BackendError(
            f"no {self.label} server is answering at {host}{self._foreign_note(host)} — /engine start to load "
            f"the chosen model, or start it yourself and set {self._setting_prefix}_host. "
            f"Install: {self._install_where}.")

    def _foreign_note(self, host: str) -> str:
        """" (port N is held by X, which is not a Strata server (...))" when a foreign process holds
        the port, else "" — so "no server is answering" never hides who is in the way (T1316).
        Silent while our own engine is starting or running: its listener is the server loading
        (the handle is published only once the spawn is ready, so `_starting` is the loading case)."""
        if self._starting or (self._owned is not None and self._owned.alive):
            return ""
        clause = strata_engine.foreign_clause(host, self.label)
        return f" ({clause})" if clause else ""

    # -- stop / status (start is OwnedEngineLifecycle.start_engine) ------------

    def stop_engine(self) -> str:
        if self._owned is None:
            host = self.host()
            if self._health_state(host) is not None:
                # T1355: an engine an earlier seat of this LiteTUI started (this window before
                # /agent-new) is ours to stop, by its record and only when the live process matches it.
                taken = strata_engine.stop_recorded(self._engine.log_path(), host, self.label,
                                                    healthy=lambda h: self._health_state(h) is not None)
                if taken is not None and taken.freed:
                    with self._lifecycle_lock:
                        self._host = None
                    return taken.message
                why = f" LiteTUI's record of an engine there was not used: {taken.reason}." if taken is not None else ""
                return (f"the {self.label} server at {host} was not started by this LiteTUI — stop it where "
                        f"it was started (its window, or the app that ran it).{why}")
            note = self._foreign_note(host)
            return f"no {self.label} server is running at {host}{note}." if note else NOTHING_RUNNING
        host = self._owned.host
        result = self.shutdown()
        if getattr(result, "main_exited", False) and not getattr(result, "retained", True):
            return f"stopped the {self.label} server LiteTUI started at {host}."
        return (f"stop requested for the {self.label} server at {host}, but exit was NOT confirmed "
                "(it may still be running) — try /engine stop again.")

    def engine_status(self) -> str:
        host = self.host()
        said = {"loaded": "answering, model loaded", "loading": "answering, model LOADING",
                "unloaded": "answering, model UNLOADED", None: "NOT answering"}[self._health_state(host)]
        if self._owned is not None:
            return f"LiteTUI-owned {self.label} server at {host}: {said} (log {self._owned.log_path})"
        if said == "NOT answering":
            path = self._engine.chosen_config(self._settings)
            chosen = path.stem.removeprefix("strata-") if path else "none chosen — /model"
            return (f"no {self.label} server at {host}{self._foreign_note(host)}. "
                    f"Model for the next /engine start: {chosen}.")
        if strata_engine.recorded_engine(self._engine.log_path(), host) is not None:
            return (f"{self.label} server at {host}, started by LiteTUI in an earlier seat of this data folder: "
                    f"{said} — /engine stop stops it.")
        return f"attached {self.label} server at {host}: {said}"

    # -- models --------------------------------------------------------------

    def _get_json(self, url: str, timeout: float = 10.0) -> dict:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "LiteTUI"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise BackendError(f"{self.label} returned {e.code} for {url}.") from e
        except Exception as e:
            raise BackendError(
                f"no {self.label} server is answering at {self.host()} — /engine start, or check {self._setting_prefix}_host "
                f"({type(e).__name__}).") from e

    def _entries(self) -> list[dict]:
        data = self._get_json(f"{self.host()}/v1/models").get("data")
        return [e for e in data if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"]] \
            if isinstance(data, list) else []

    @staticmethod
    def _loaded(entry: dict) -> bool:
        status = entry.get("status")
        return not isinstance(status, dict) or status.get("value", "loaded") == "loaded"

    def _list_sync(self) -> list[ModelRow]:
        return [ModelRow(key=e["id"], path=None, source="server", loaded=self._loaded(e))
                for e in self._entries()]

    async def list_models(self) -> list[ModelRow]:
        return await asyncio.to_thread(self._list_sync)

    def loaded_models(self) -> list[str]:
        """Sync on purpose (`model_residency.resident_models` calls it inside the Textual loop)."""
        try:
            return [r.key for r in self._list_sync() if r.loaded]
        except BackendError:
            return []

    def subagent_model_states(self) -> dict[str, str]:
        """What the server SAYS, for admission. Unlike `_loaded`, a row without a
        status value is never read as loaded here: it is "unknown"."""
        states = {}
        for entry in self._entries():
            status = entry.get("status")
            value = status.get("value") if isinstance(status, dict) else None
            states[entry["id"]] = value if isinstance(value, str) else "unknown"
        return states

    def _model_info_sync(self, key: str) -> tuple[int | None, str | None, bool] | None:
        """``(window, type, loaded)`` — the three-tuple every caller unpacks.

        The window is `meta.n_ctx`, the `--max-context` the engine was started with. The type
        is what the server states: a model without "image" among its input modalities is 'llm',
        which is what makes `view_image` refuse up front instead of sending a picture the engine
        was started without."""
        for entry in self._entries():
            if entry["id"] != key:
                continue
            window = (entry.get("meta") or {}).get("n_ctx")
            modalities = (entry.get("architecture") or {}).get("input_modalities") or []
            return (window if isinstance(window, int) else None,
                    "vlm" if "image" in modalities else "llm", self._loaded(entry))
        return None

    async def model_info(self, key: str):
        return await asyncio.to_thread(self._model_info_sync, key)

    async def ensure_chat_ready(self, key: str | None) -> None:
        await asyncio.to_thread(self._chat_ready_sync, key)

    def _chat_ready_sync(self, key: str | None) -> None:
        if not key:
            raise BackendError("no model is selected — /model to pick one before sending.")
        entries = self._entries()
        ids = sorted(e["id"] for e in entries)
        if key not in ids:
            only = ", ".join(ids) or "none"
            raise BackendError(
                f"{key!r} is not what this {self.label} server serves (it serves {only}). One model per "
                "process — /model to choose another, then /engine stop and /engine start.")
        entry = next(e for e in entries if e["id"] == key)
        status = entry.get("status")
        if isinstance(status, dict) and status.get("value") == "loading":
            # The load is IN FLIGHT, not done and gone: Ryan 2026-12-14 saw a send during the load
            # after a restart refused with "has unloaded its model; sending would load it again".
            raise BackendError(
                f"the {self.label} server is still loading its model — sending now would wait on a "
                "server that has not finished loading. /engine status says how far it has got.")
        if not self._loaded(entry):
            raise BackendError(
                f"the {self.label} server has unloaded its model; sending would load it again (tens of GB "
                "of RAM). Load it from the server's own page, or /engine stop then /engine start.")

    # -- capabilities and per-request ----------------------------------------

    def reasoning_levels(self, model: str | None = None) -> list[str]:
        return list(STRATA_REASONING_LEVELS)

    def request_overrides(self, key: str | None) -> dict:
        from litetui.llm_backend import _merged_overrides

        return _merged_overrides(self._settings, key)

    # -- the seat --------------------------------------------------------------

    def seat_snapshot(self, model_id: str) -> dict | None:
        try:
            info = self._model_info_sync(model_id)
        except BackendError:
            return None
        if info is None or not info[2]:
            return None
        return {"identifier": model_id, "context": info[0], "parallel": 1, "status": "idle", "queued": 0}

    # Suspend and resume use the SERVER'S OWN LOAD SWITCH, not the process (T0702).
    # `POST /v1/unload` ends the engine between requests — RAM and VRAM go back — while the
    # server keeps answering; `POST /v1/load` starts the engine again on the same spawn config
    # (serve/server.py `Service.unload` / `ensure_loaded`). Nothing is killed and nothing is
    # restarted with settings LiteTUI chose, so a server LiteTUI did not start is freed the same
    # way as one it did. The server refuses (409) while a request runs — that is the
    # other-seats-mid-stream gate here, so `seat_snapshot`'s "idle" is not trusted for it.

    #: How long a suspend keeps asking while the server says a request is still running.
    SEAT_BUSY_WAIT_S = 15.0
    #: A load is an engine start: the launcher's own wait (`STRATA_START_TIMEOUT_S`).
    SEAT_LOAD_TIMEOUT_S = strata_engine.STRATA_START_TIMEOUT_S

    def _switch(self, verb: str, timeout: float) -> tuple[int | None, dict]:
        """POST /v1/<verb> (load | unload) -> (HTTP status, JSON body); (None, {}) when nothing
        answered. JSON with no Origin: the server refuses the switch to anything else."""
        req = urllib.request.Request(f"{self.host()}/v1/{verb}", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "LiteTUI"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except Exception:  # noqa: BLE001 - refused or timed out: nothing usable answered
            return None, {}
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        return status, body if isinstance(body, dict) else {}

    def _switch_refusal(self, verb: str, status: int | None, body: dict) -> str:
        """The sentence for a load switch that did not do its job."""
        if status is None:
            return f"no {self.label} server is answering at {self.host()}"
        if status in (404, 405, 501):
            return (f"this {self.label} server has no /v1/{verb} (an older build) — update {self.label} "
                    f"from {self._install_where}")
        if status == 409:
            return f"a request is still running on the {self.label} server — try again when it has finished"
        message = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else None
        return f"the {self.label} server did not {verb} the model ({status}: {message or body or 'no reason given'})"

    def seat_suspend(self, rec: dict) -> str | None:
        deadline = time.monotonic() + self.SEAT_BUSY_WAIT_S
        while True:
            status, body = self._switch("unload", timeout=120)
            if status != 409 or time.monotonic() >= deadline:
                break
            time.sleep(1.0)                   # our own turn's request may still be closing
        if status == 200 and body.get("status") in ("unloaded", "not loaded"):
            return None
        if status == 200 and body.get("status") == "unsupported":
            return (f"this {self.label} engine cannot unload between requests — /engine stop frees its "
                    "RAM and VRAM")
        return self._switch_refusal("unload", status, body)

    def seat_resume(self, rec: dict) -> str | None:
        key = rec.get("identifier") or ""
        if self.seat_snapshot(key) is None:
            status, body = self._switch("load", timeout=self.SEAT_LOAD_TIMEOUT_S)
            if status != 200:
                return self._switch_refusal("load", status, body)
        got = self.seat_snapshot(key)
        if got is None:
            return f"the {self.label} server is not serving {key!r} after the load — " + self.reload_hint(rec)
        if rec.get("context") and got.get("context") != rec.get("context"):
            return f"seat reloaded but at context {got.get('context')} instead of {rec['context']}"
        return None

    # -- control, which this engine does not have ------------------------------

    async def load(self, key: str, *, ctx: int | None = None, notice=None) -> None:
        raise BackendError(self._frozen_reason("load a different model"))

    async def unload(self, key: str) -> None:
        raise BackendError(self._frozen_reason("unload the model"))

    async def apply_load_settings(self, key: str, cfg: dict, *, notice=None) -> None:
        raise BackendError(self._frozen_reason("change the load settings"))

    def _frozen_reason(self, what: str) -> str:
        return (f"{self.label} cannot {what} while it is running — the model and its context are fixed when "
                f"the server starts. /model picks the model and {self._setting_prefix}_max_context (in /settings) "
                "the context; then /engine stop and /engine start.")
