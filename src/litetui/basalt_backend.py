"""Basalt as a LiteTUI backend — Qwen3.8-Flash-Next on an RTX 50 card plus system RAM.

Engine: https://github.com/jesdga95/basalt (MIT), a Strata fork for NVIDIA Blackwell. RYAN,
2026-11-19: *"makes sure everything loads and acts exactly like any other backend and model in
Litetui"*.

WHAT IT IS: Basalt's server grew from Strata's `serve/`, and the endpoint LiteTUI uses is the
same — OpenAI `/v1`, `/health` saying whether the model is loaded, `/v1/models` with a status,
`POST /v1/load` and `/v1/unload`. This backend IS `StrataBackend`: health, model rows, the
unloaded-is-not-ready rule, freeing the card for a GPU job, the frozen control plane and the
shared engine lifecycle are inherited, not copied. What differs is the launcher (`basalt_engine`:
a model is one `.basalt` file and LiteTUI writes the run config), how the server names itself
(`"service": "basalt"`), the settings (`basalt_*`), the name, and the reasoning levels.
"""
from __future__ import annotations

from . import basalt_engine
from .llm_backend import BackendError
from .strata_backend import StrataBackend

#: `reasoning_effort` as Basalt's server accepts it (serve/config.py --reasoning-effort choices).
BASALT_REASONING_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
#: Every effort NAME Basalt's request parser takes (serve/frontend.py `EFFORT`): the ones a template's own
#: map may use. `minimal` is real only for a template that maps it (Inkling: 0.1); elsewhere it is thinking off.
BASALT_WIRE_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


class BasaltBackend(StrataBackend):
    name = "basalt"
    label = "Basalt"
    _process_name = "Basalt"
    _setting_prefix = "basalt"
    _install_where = (f"a release or a build from {basalt_engine.BASALT_REPO_URL} "
                      "(RTX 50 cards, CUDA 13), then basalt_root in /settings")
    _START_NOTICE = ("Starting Basalt — it fills the GPU and pins tens of GB of experts in RAM, which takes "
                     "most of a minute, and the PC can stall while it does…")

    @property
    def _engine(self):
        return basalt_engine

    @property
    def start_notice(self) -> str:
        """Said by `/engine start` immediately before the spawn. Names any output-changing setting
        the free-text field turned on: Basalt prints that warning into a log nobody is reading. A pack
        that offers speeds has the one in use named."""
        notice = self._START_NOTICE
        try:
            pack = basalt_engine.basalt_pack(self._settings)
            speed = basalt_engine.speed_in_use(self._settings, pack) if pack is not None else None
        except BackendError:     # an unusable model file: the start itself says so and refuses
            speed = None
        if speed:
            notice += f" Speed: {speed} (/settings, Basalt tab)."
        lowered = basalt_engine.context_note(self._settings)
        if lowered:
            notice += f" {lowered}"
        lossy = basalt_engine.lossy_settings(self._settings)
        if not lossy:
            return notice
        return (f"{notice} WARNING: {', '.join(lossy)} is on in Basalt's extra settings: "
                "faster, but it changes what the model writes (Basalt calls these lossy).")

    # -- who answers -----------------------------------------------------------

    @staticmethod
    def _health_state(host: str, timeout: float = 2.0) -> str | None:
        """'loaded' | 'loading' | 'unloaded' | None from `GET /health`. A server that does not say
        it is Basalt is None, as if nothing were there. A server still loading its weights says
        `loaded: false` with `loading`: not ready for a turn, but NOT unloaded — the load is in
        flight, and calling it unloaded told Ryan to load a model that was loading (2026-12-14)."""
        kind, body, _said = basalt_engine.probe(host, timeout)
        if kind != "basalt" or not isinstance(body, dict):
            return None
        if body.get("loaded") is not False:
            return "loaded"
        return "loading" if body.get("loading") else "unloaded"

    def _foreign_note(self, host: str) -> str:
        if self._starting or (self._owned is not None and self._owned.alive):
            return ""
        clause = basalt_engine.foreign_clause(host, self.label)
        return f" ({clause})" if clause else ""

    def empty_state_hint(self) -> str:
        return "/model to pick a Basalt pack, then /engine start"

    # -- lending VRAM (Ryan 2026-12-12: "cap the vram on basalt for when i want to use the agent
    #    and the ue5 editor") ------------------------------------------------------------------

    def lend_vram(self, reserve_mib: int | None) -> str:
        """`POST /v1/vram {"reserve_mib": N}`: keep N MiB free for other programs; None = the start's
        reserve (the whole card back). Blocking, call it in a thread. Needs a start with
        basalt_vram_elastic on (Basalt resizes the expert cache in segments between requests)."""
        import json
        import urllib.error
        import urllib.request

        body = json.dumps({"reserve_mib": reserve_mib}).encode()
        req = urllib.request.Request(f"{self.host()}/v1/vram", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "LiteTUI"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except Exception:  # noqa: BLE001 - refused or timed out: nothing usable answered
            return f"No {self.label} server is answering at {self.host()} — /engine start first."
        try:
            said = json.loads(raw or b"{}")
        except ValueError:
            said = {}
        said = said if isinstance(said, dict) else {}
        what = "the whole card back" if reserve_mib is None else f"{reserve_mib:,} MiB kept free"
        if status == 200 and said.get("status") == "asleep":
            return f"Basalt is asleep; {what} applies when it wakes."
        if status == 200:
            return f"Basalt VRAM: {what} (expert cache resized; replies are slower while VRAM is lent)."
        if status == 202:
            return f"Basalt VRAM: {what} — queued, applies when the running request finishes."
        if status in (404, 405, 501):
            return "This Basalt server has no /v1/vram (an older build) — update Basalt."
        err = said.get("error")
        reason = err.get("message") if isinstance(err, dict) else (err or said.get("reason") or said or "no reason given")
        if not getattr(self._settings, "basalt_vram_elastic", False):
            return (f"Basalt refused the resize ({status}: {reason}). Lending VRAM needs Settings > Basalt > "
                    "'Lend VRAM without a restart' on, then /engine restart.")
        return f"Basalt refused the resize ({status}: {reason})."

    # -- capabilities ------------------------------------------------------------

    def image_input_off_note(self, settings=None) -> str | None:
        """The first line `view_image` gives a model when this server says it takes text only but
        the chosen pack carries its image projector, or None when the pack has none (then "this
        model cannot see images" is simply true). Ryan, 2026-11-20: his server had been started
        with images off and the report read as a broken tool; it has to say what to do."""
        settings = self._settings if settings is None else settings
        pack = basalt_engine.basalt_pack(settings)
        if pack is None or not basalt_engine.pack_has_vision(pack):
            return None
        if basalt_engine.effective_vision(settings, pack) == "off":
            return ("[view_image: image input is switched off for Basalt (Settings > Basalt > image input), so "
                    "this is a measurement report (colours, shapes, positions), not the picture. The pack has its "
                    "image projector: set image input to Automatic or dynamic, then /engine stop and /engine start.]\n")
        return ("[view_image: this Basalt server was started with image input off, so this is a measurement report "
                "(colours, shapes, positions), not the picture. The pack has its image projector and a new start "
                "turns image input on: /engine stop, then /engine start.]\n")

    def reasoning_levels(self, model: str | None = None) -> list[str]:
        return list(BASALT_REASONING_LEVELS)

    def effort_scale(self, model: str | None = None):
        """The model's `effort_scale.EffortScale` from its own template (T1398-B), or None.

        Ryan, 2026-11-26: "it wants a value 0.1-1 and i still only see worded thinking values like low med
        high etc ... but litetui doesnt display the "0.5" value like i wanted for inklinking yet".

        Blocking: call it in a thread. One GET and no more: a running Basalt's `/props` carries the
        served template (`chat_template`, serve/handler.py `_props`); it has no /apply-template, so
        nothing is rendered and nothing can load or generate. Before any server answers, the chosen
        pack's own template is read (the text the server will serve), so /think shows the numbers
        before /engine start. None for a template with no effort map (Qwen3.8): the list above stays.
        A number travels only for an architecture Basalt has a number rule for (`ARCH_EFFORT_STEP`).
        """
        from pathlib import Path
        from urllib.parse import quote

        from litetui.effort_scale import scale_from_template

        props = None
        try:
            props = self._get_json(f"{self.host()}/props" + (f"?model={quote(model)}" if model else ""), timeout=5.0)
        except BackendError:
            pass
        chosen = basalt_engine.basalt_pack(self._settings)
        # Only a server that names itself Basalt (/props "basalt") is read: anything else on the port is a stranger.
        if isinstance(props, dict) and isinstance(props.get("basalt"), dict) and isinstance(props.get("chat_template"), str):
            template, source = props["chat_template"], "the template Basalt /props reports"
            served = model or props.get("model_alias")
            path = props.get("model_path")
            pack = (Path(path) if isinstance(path, str) and path
                    else chosen if chosen is not None and basalt_engine.model_name(chosen) == served else None)
        else:
            if chosen is None or (model and basalt_engine.model_name(chosen) != model):
                return None
            pack, template, source = chosen, basalt_engine.pack_template(chosen), f"template in {chosen.name}"
        step = basalt_engine.ARCH_EFFORT_STEP.get(basalt_engine.pack_arch(pack)) if pack is not None else None
        return scale_from_template(template, wire_names=BASALT_WIRE_EFFORTS, number_step=step, source=source)
