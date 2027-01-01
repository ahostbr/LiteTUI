"""Owning a Basalt server from LiteTUI — the launcher `BasaltBackend` calls.

Basalt (https://github.com/jesdga95/basalt, MIT) is a Strata fork for NVIDIA Blackwell cards
(RTX 50, CUDA 13): Qwen3.8-Flash-Next on one GPU plus system RAM. Ryan, 2026-11-19: "makes
sure everything loads and acts exactly like any other backend and model in Litetui".

Its server is Strata's `serve/` grown apart: the same `/health` (with `loaded`), `/v1/models`
with a status, `POST /v1/load` and `/v1/unload`, OpenAI `/v1` + Anthropic `/v1/messages`. So
this is `strata_engine` with the differences below, and everything else is `strata_engine`'s
own code (`spawn_server`, `terminate_owned`, the port and GPU checks):

  * WHERE. Found by itself (`basalt_installs`): the `basalt*` installs beside the other engines,
    newest first, the first that can run the chosen pack. `basalt_root` is an expert's override;
    `basalt_installer` installs and updates.
  * A MODEL IS ONE FILE. There is no `strata-<model>.json`: each `*.basalt` in any install's
    `packs/` or `models/` folder, in `basalt-models` or in `basalt_packs_dir` is a prepared
    model, and THAT is the model list, each model once. `basalt_config` names the one to serve (the setting keeps Strata's name so `/model` is one door).
  * THE RUN CONFIG IS WRITTEN BY LITETUI. Basalt takes a version 2 JSON (`--config`); LiteTUI writes
    one beside its log from the settings (`run_config`), never into the install.
  * READY IS NOT "ANSWERING". The server prints its `ready` line and answers `/health` at once
    and loads the weights behind it. The wait keys on `weights  loaded` (server.py) or `/health`
    saying `loaded`, so a turn is never sent into a 45-second load.
  * WHO IT SAYS IT IS. `/health` says `"service": "basalt"` (`probe`).
  * RAM IS BASALT'S OWN GATE. It sizes its RAM tier from what is free and "refuses settings that
    would leave the machine without memory" (docs/running.md, memory floors), falling back to
    reading experts from the file. So only the card is checked here before a start.

🔴 MEMORY, measured 2026-11-19 on this box (96 GB, RTX 5090, ISTA IQ3_S pack of 81.6 GiB,
context 150,000, int8 KV, 2,000 MiB reserve): 26.4 GiB of weights on the card (30.1 GB used
in all), 36.9 GiB of experts pinned in RAM, loaded in about 40 s.
"""
from __future__ import annotations

import json
import mmap
import os
import re
import struct
from pathlib import Path

from . import basalt_installs, strata_engine, ttyguard
from .llm_backend import BackendError
from .strata_engine import EngineStartFailed, OwnedEngine, terminate_owned  # noqa: F401 - the launcher API

__all__ = ["EngineStartFailed", "OwnedEngine", "start", "terminate_owned"]

BASALT_REPO_URL = "https://github.com/jesdga95/basalt"
#: `serve/server.py`'s line after every weights load (`tagged("weights", "loaded, ctx=...")`).
BASALT_READY_MARKER = "weights  loaded"
#: A load is about 40 s here; the first after a reboot reads 80 GiB from disk.
BASALT_START_TIMEOUT_S = 900
#: Basalt's own default is 8080, which Strata's installs and LiteSuite's Whisper also use.
BASALT_DEFAULT_PORT = 8091
#: Basalt's own default is 8,192 tokens; an agent session needs more. Used when nothing is set.
BASALT_DEFAULT_CONTEXT = 131072
#: Where a model's own limits differ from Flash-Next's, by the architecture its pack names
#: (the `arch` of the pack's `meta` section). Inkling 2 Mini's engine takes `--kv fp16|fp8|int8` (src/models/inkling2/adapter.cpp; int8 since Basalt
#: 0.5.7, #552: an fp16 scale per 64 channels, 18 KiB a position against fp16's 32). With the KV
#: setting blank, Inkling runs int8 (ARCH_KV_DEFAULT); the setting still chooses fp16 or fp8.
#: Measured 2026-11-29 on an RTX 5090, Inkling-2-Mini-Uncensored-NVFP4-MX8-DFlash2, 500K context,
#: same server log: past 200K tokens int8 decoded 233 t/s against fp16's 170 and left 7.4 GB of VRAM
#: free at ~223K against 1.0 GB; below 200K the two matched. Basalt's precision page puts int8 at
#: 0.00343 KLD against fp16's 0.00304.
INKLING_ARCH = "inkling2"
#: The longest context of each architecture, for a pack that does not state its own. An architecture
#: not listed has no limit here: the number goes to the engine, which decides. Sources are Basalt's docs
#: (docs/models/); `rope-scaling` goes past a trained length (docs/configuration).
ARCH_TRAINED_CONTEXT = {
    # qwen38-flash-next.md (models.json maxContext); Qwen4-35B-A3B shares the arch and its packs say 1,048,576
    "qwen4exp": 262144,
    "qwen35": 262144,          # qwen38-27b.md, "up to the model's 262,144"
    "qwen35moe": 262144,       # qwen36-35b-a3b.md, "up to 262,144"
    "gemma4": 262144,          # gemma4.md, "up to the models' 262,144"
    "deepseek41": 1048576,     # deepseek41.md, "up to the pack's 1,048,576"
    "ernie55": 1048576,        # ernie55.md, "1,024 to 1,048,576"
    "glm5next": 1048576,       # models.json, GLM-5.3-Flash maxContext
    "hy4flash": 1048576,       # hy4-flash.md, "up to 1,048,576"; the tencent/Hy4.1-flash card says 1M
    INKLING_ARCH: 1048576,     # inkling2.md, "1,024 to 1,048,576"
    "mistral5": 1048576,       # mistral5.md, "the model's training length"
    "museglimmer": 1048576,    # museglimmer.md, "up to 1,048,576"
}
ARCH_KV_CHOICES = {INKLING_ARCH: ("fp16", "fp8", "int8")}
ARCH_KV_DEFAULT = {INKLING_ARCH: "int8"}
#: How Basalt carries a reasoning NUMBER for an architecture (T1398-B): its request parser takes a whole
#: number 1-100 (serve/frontend.py `effort_kwargs`) and the dialect says what one unit is. Inkling 2:
#: "a number from 1 to 100 is that many hundredths, at most 0.99" (serve/models/inkling2.py `effort_level`).
#: An architecture not listed takes level names only (the Qwen dialect answers 400 to a number).
ARCH_EFFORT_STEP = {INKLING_ARCH: 0.01}
#: The CUDA 13 libraries the engine loads (docs/platforms.md). Releases link the CUDA runtime in and
#: need cuBLAS only; an older build that names `cudart64_13.dll` needs that too.
RUNTIME_DLL = "cudart64_13.dll"
CUBLAS_DLLS = ("cublas64_13.dll", "cublasLt64_13.dll")


def basalt_root(settings) -> Path:
    """The install the next start uses (`basalt_installs.pick`); with none, where one would be."""
    found = basalt_installs.pick(settings, basalt_pack(settings))
    return found if found is not None else basalt_installs.llm_dir() / "basalt"


def engine_exe(root: Path) -> Path:
    return root / "bin" / ("basalt.exe" if os.name == "nt" else "basalt")


def server_python(root: Path) -> Path:
    return strata_engine.server_python(root)


def list_packs(settings) -> list[Path]:
    """The person's models, each once, sorted (`basalt_installs.packs`). THE MODEL LIST FOR THIS BACKEND."""
    return basalt_installs.packs(settings)


def basalt_pack(settings) -> Path | None:
    """The pack to serve: the setting, else the ONE there is (two and no choice is None). A saved
    path in an engine folder is matched to the listed copy of that model, by name once it is gone."""
    chosen = str(getattr(settings, "basalt_config", "") or "").strip()
    if not chosen:
        found = list_packs(settings)
        return found[0] if len(found) == 1 else None
    path = Path(chosen)
    if path.is_file() and not basalt_installs.managed(path):
        return path
    return basalt_installs.same_model(path, list_packs(settings)) or path


def read_config(path) -> dict | None:
    """What `/model` and `/engine status` ask of a listed model. A pack carries no run config
    (LiteTUI writes it), so this says whether `path` is a pack and the id it will be served under."""
    path = Path(path)
    if path.suffix.lower() != ".basalt" or not path.is_file():
        return None
    return {"pack": str(path), "model_name": model_name(path)}


def config_context(cfg: dict | None) -> int | None:
    """A pack has no context of its own; the context is LiteTUI's setting."""
    return None


#: The names `StrataBackend` and `/model` call on whichever launcher a backend has.
install_root = basalt_root
list_configs = list_packs
chosen_config = basalt_pack


def model_name(pack: Path) -> str:
    """The id the server is told to report (`alias`), so LiteTUI knows it before the server answers."""
    return pack.stem


def default_host(settings) -> str:
    explicit = str(getattr(settings, "basalt_host", "") or "").strip().rstrip("/")
    return explicit or f"http://127.0.0.1:{BASALT_DEFAULT_PORT}"


def context_for(settings) -> int:
    value = getattr(settings, "basalt_max_context", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return BASALT_DEFAULT_CONTEXT


def trained_context(pack) -> int | None:
    """The most context this pack's model takes: the pack's own number first (Qwen4-35B-A3B and Flash-Next
    share the qwen4exp arch but train to 1,048,576 and 262,144 tokens), else the per-architecture table,
    else None: not known, so LiteTUI limits nothing."""
    return pack_trained_context(pack) or ARCH_TRAINED_CONTEXT.get(pack_arch(pack))


def within_trained(context, pack, entry):
    """The context setting is a wish, the model's own maximum, when known, is the limit: the smaller of the two. An
    `entry` (Basalt keys for the model) with RoPE scaling on goes past it on purpose: sent as written."""
    if type(context) is not int or entry.get("rope-scaling") in ("linear", "yarn"):
        return context
    trained = trained_context(pack)
    return context if trained is None else min(context, trained)


def context_note(settings) -> str | None:
    """The line saying the next start takes less context than was asked for, or None when it does not."""
    pack = basalt_pack(settings)
    if pack is None:
        return None
    try:
        extra = extra_settings(settings)
        if "max-context" in extra:                         # sent as written, or the start refuses it
            return None
        entry = {**model_defaults(pack, settings), **extra}
        wanted = entry.get("max-context", context_for(settings))
    except (BackendError, ValueError):                     # the start itself says so and refuses
        return None
    used = within_trained(wanted, pack, entry)
    if used == wanted:
        return None
    return f"Context: {used:,} tokens, the most this model takes ({wanted:,} was asked for)."


# ── the load options ────────────────────────────────────────────────────────
# Ryan, 2026-11-19 (T1355 choice 2): the options that matter for a load, plus a free-text field
# so nothing is unreachable; Basalt's whole catalog (about 60 settings) is a later card.
# Each is a `basalt_<name>` setting written into the model's entry of the run config under
# Basalt's own key (docs/configuration/index.md). Blank leaves Basalt's default, except where
# `run_config` says LiteTUI has its own.

KV_CHOICES = ("fp16", "int8", "q4_0", "k8v4")
VISION_CHOICES = ("off", "dynamic", "cpu")
#: The speeds a pack can offer in its `.launch.json` (`model_defaults`), slowest and most exact first.
SPEED_CHOICES = ("normal", "mild", "turbo")
#: The section a pack holds its image projector in, and the header that lists the sections.
VISION_SECTION = "vision/mmproj"
_PACK_MAGIC = b"BASALTMF"
_PACK_HEADER_BYTES = 64 << 10
_PACK_HEADER = struct.Struct("<8sIIQ40s")
_PACK_ENTRY = struct.Struct("<64sQQ32s16s")
#: Basalt refuses a smaller reserve on Windows (docs/running.md, memory floors).
VRAM_RESERVE_FLOOR_MIB = 256
#: What LiteTUI starts Strata with too (T1306-A): RAM for parked conversations, so a side call
#: does not cost the main conversation its cache. Basalt's own default is 0 (off).
DEFAULT_CONVERSATION_CACHE_MIB = 8192
#: Basalt's own bound on max-running (docs/configuration/index.md: "1..64"). Blank leaves the model's most, 64 for
#: Qwen4 and Ektome; each conversation kept on the card holds its KV there (2026-12-05: about 104 MiB per Ektome
#: picture conversation, 24.0 GB at 1 vs 31.5 GB at 64 over 200 pictures).
MAX_RUNNING_LIMIT = 64
#: What LiteTUI starts Basalt with when the setting is blank (Ryan 2026-12-07: "lmstudio uses 4 by default set it to
#: 4 by default changeable still by end users in settings page"). Before this a blank setting sent no max-running,
#: and the seat's 500K-context Qwen4 server came up with one slot, so local subagent fan-out queued one by one.
DEFAULT_MAX_RUNNING = 4
#: The free-text field: a JSON object of further Basalt settings for the model's entry.
EXTRA_FIELD = "basalt_extra_settings"
#: Settings that change what the model writes (docs/precision: "lossy routing flags"). No switch
#: each (Ryan, T1355 choice 4): they come from the free-text field, or from a speed the pack's own
#: file offers (`basalt_speed`, Ryan 2026-12-24), and a start that has one on says so.
LOSSY_KEYS = ("route-tail-skip", "route-prior", "relaxed-drafting")
#: Keys the run config owns; the free-text field may not replace them.
_OWNED_KEYS = ("model", "alias")
#: Gone in Basalt 0.7.0 (#1286: "`--batch`, `--slots` and the config's `parallel` are gone ... A config that
#: still has `parallel` stops at start"); slots now come from the KV pool and `max-running` caps them.
_REMOVED_KEYS = ("parallel", "batch", "slots")


def _removed(keys) -> str | None:
    gone = [k for k in keys if k in _REMOVED_KEYS]
    if not gone:
        return None
    return (f"{', '.join(gone)} {'is' if len(gone) == 1 else 'are'} gone since Basalt 0.7.0 (it makes its slots "
            "from the KV pool) — remove it and set Settings > Basalt > conversations at once (max-running) instead")


def extra_settings(settings) -> dict:
    """The free-text field parsed: a JSON object, or ValueError naming the field."""
    raw = str(getattr(settings, EXTRA_FIELD, "") or "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"{EXTRA_FIELD}: not valid JSON ({exc})") from exc
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError(f'{EXTRA_FIELD}: write a JSON object such as {{"prefill": "auto:16384"}}')
    owned = [k for k in value if k in _OWNED_KEYS]
    if owned:
        raise ValueError(f"{EXTRA_FIELD}: {', '.join(owned)} is set by /model, not here")
    gone = _removed(value)
    if gone:
        raise ValueError(f"{EXTRA_FIELD}: {gone}")
    return value


#: One model's own settings: `<pack>.launch.json` beside the pack (ninfer's T0839 name), holding Basalt keys for
#: that model's entry only, e.g. {"version": 1, "settings": {"drafter": "mtp"}}. Ryan 2026-11-21: the per-model
#: file is "the model's default settings". Every other knob here is one setting for every pack; this is how one
#: model differs (Ektome's NVFP4 pack carries a DFlash 2 drafter that runs slower than its MTP on a 5090).
#: The file may also offer speeds, for the `basalt_speed` switch (Ryan 2026-12-24: "Turbo should be the default"
#: and "I could flick the switch in its /settings"): {"speed": "turbo", "speeds": {"normal": {}, "turbo":
#: {"route-prior": 0.03}}}. They live with the pack because the numbers are measured per model; a pack without
#: speeds is not touched by the switch.
MODEL_DEFAULTS_VERSION = 1


def model_defaults_path(pack: Path) -> Path:
    return Path(pack).with_name(Path(pack).name + ".launch.json")


def _read_model_file(pack) -> tuple[dict, dict, str | None]:
    """(settings, speeds, default speed) of the pack's `.launch.json`; all empty when it has none. A file that
    exists is obeyed or refused, never skipped (as ninfer_engine.read_model_defaults): starting without it would
    run a different engine than the file describes."""
    sidecar = model_defaults_path(pack)
    if not sidecar.is_file():
        return {}, {}, None

    def bad(why: str) -> BackendError:
        return BackendError(f"the model defaults file {sidecar} is unusable: {why} — fix or delete it; nothing was started.")

    try:
        body = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise bad(f"cannot read it as JSON ({exc})") from exc
    if not isinstance(body, dict):
        raise bad("the top level is not an object")
    if body.get("version") != MODEL_DEFAULTS_VERSION:
        raise bad(f"version is {body.get('version')!r}, this build reads {MODEL_DEFAULTS_VERSION}")
    values, speeds, default = body.get("settings", {}), body.get("speeds", {}), body.get("speed")
    if not isinstance(speeds, dict) or not all(k in SPEED_CHOICES for k in speeds):
        raise bad(f"`speeds` must be an object whose names are among {', '.join(SPEED_CHOICES)}")
    if speeds and default not in speeds:
        raise bad(f"`speed` must name one of its speeds ({', '.join(speeds)})")
    for where, group in (("settings", values), *speeds.items()):
        if not isinstance(group, dict) or not all(isinstance(k, str) for k in group):
            raise bad(f'`{where}` must be an object of Basalt settings, such as {{"drafter": "mtp"}}')
        owned = [k for k in group if k in _OWNED_KEYS]
        if owned:
            raise bad(f"{', '.join(owned)} is set by /model, not here")
        gone = _removed(group)
        if gone:
            raise bad(gone)
    return values, speeds, default if speeds else None


def speed_in_use(settings, pack) -> str | None:
    """The speed the next start uses: the `basalt_speed` switch, else the pack's own default. None for a pack
    that offers none; a speed this pack lacks also falls back to its default."""
    _values, speeds, default = _read_model_file(pack)
    chosen = getattr(settings, "basalt_speed", None)
    return chosen if chosen in speeds else default


def model_defaults(pack, settings=None) -> dict:
    """The pack's own Basalt settings, with those of the speed in use over them. Its context gives way once the
    user has picked one for this model in /model: Ryan 2026-12-29 chose 500,000, was shown 500,000, and the
    pack's file started the engine at 150,000."""
    values, speeds, _default = _read_model_file(pack)
    own = {**values, **speeds.get(speed_in_use(settings, pack), {})}
    if (getattr(settings, "model_context_overrides", None) or {}).get(f"basalt:{model_name(pack)}"):
        own.pop("max-context", None)
    return own


def speed_blank_label(settings) -> str:
    """What the blank choice of `basalt_speed` means for the pack chosen now, for Settings."""
    pack = basalt_pack(settings)
    if pack is None:
        return "The model's own default"
    try:
        _values, speeds, default = _read_model_file(pack)
    except BackendError:
        return "The model's own default (its .launch.json is unusable)"
    if not speeds:
        return f"The model's own default ({pack.stem} has one speed only)"
    return f"The model's own default ({pack.stem}: {default})"


def pack_sections(pack) -> list[str]:
    """The section names a `.basalt` file lists in its header (Basalt's tools/model_file.py: a
    64-byte header, then one 128-byte entry per section, all inside the first 64 KiB). Empty for
    a file that is missing, unreadable or not a pack: this only ever chooses a default."""
    try:
        with open(pack, "rb") as fh:
            head = fh.read(_PACK_HEADER_BYTES)
        magic, _version, count, _size, _pad = _PACK_HEADER.unpack_from(head, 0)
        if magic != _PACK_MAGIC:
            return []
        names = []
        for i in range(count):
            raw = _PACK_ENTRY.unpack_from(head, _PACK_HEADER.size + i * _PACK_ENTRY.size)[0]
            names.append(raw.rstrip(b"\0").decode("utf-8", "replace"))
        return names
    except (OSError, struct.error):
        return []


_ARCH_CACHE: dict = {}
_META_LIMIT = 256 << 20


def _pack_limits(pack) -> tuple[str | None, int | None, bool]:
    """(architecture, trained context, vision tower inside the pack) a pack's `meta` section states,
    (None, None, False) for a file that is missing, unreadable or not a pack. The architecture is `arch`,
    else - a pack converted from GGUFs (tools/convert/convert.py --gguf) carries the source's keys only -
    `gguf_kv["general.architecture"]`; the trained context is `gguf_kv["<arch>.context_length"]` when the
    meta has it; an in-pack vision tower is `gguf_kv["<arch>.vision.block_count"]` (Mistral 5 keeps its
    tower in the pack, not in a `vision/mmproj` section). Cached per file version: `meta` lists every
    tensor, so it is read once, and this only ever picks per-model limits."""
    try:
        st = os.stat(pack)
        key = (str(pack), st.st_mtime_ns, st.st_size)
        if key in _ARCH_CACHE:
            return _ARCH_CACHE[key]
        arch, trained, tower = None, None, False
        with open(pack, "rb") as fh:
            head = fh.read(_PACK_HEADER_BYTES)
            magic, _version, count, _size, _pad = _PACK_HEADER.unpack_from(head, 0)
            if magic == _PACK_MAGIC:
                for i in range(count):
                    raw, off, size, _digest, _x = _PACK_ENTRY.unpack_from(head, _PACK_HEADER.size + i * _PACK_ENTRY.size)
                    if raw.rstrip(b"\0") == b"meta" and 0 < size <= _META_LIMIT:
                        fh.seek(off)
                        meta = json.loads(fh.read(size))
                        kv = meta.get("gguf_kv") if isinstance(meta.get("gguf_kv"), dict) else {}
                        found = meta.get("arch") or kv.get("general.architecture")
                        arch = found if isinstance(found, str) else None
                        ctx = kv.get(f"{arch}.context_length") if arch else None
                        trained = ctx if type(ctx) is int and ctx > 0 else None
                        blocks = kv.get(f"{arch}.vision.block_count") if arch else None
                        tower = type(blocks) is int and blocks > 0
                        break
        _ARCH_CACHE[key] = (arch, trained, tower)
        return arch, trained, tower
    except (OSError, struct.error, ValueError, AttributeError):
        return None, None, False


def pack_arch(pack) -> str | None:
    """The architecture a pack names (`arch` in its `meta` section, or its source GGUF's
    `general.architecture`), or None for a file that is missing, unreadable, not a pack or names none."""
    return _pack_limits(pack)[0]


def pack_trained_context(pack) -> int | None:
    """The context the pack's own metadata says the model was trained to (`<arch>.context_length`
    from its source GGUF), or None when the pack does not say."""
    return _pack_limits(pack)[1]


#: The section a pack keeps its chat template in (the server serves this text: serve/server.py).
TEMPLATE_SECTION = "tokenizer/chat_template.jinja"
_TEMPLATE_LIMIT = 4 << 20


def pack_template(pack) -> str | None:
    """The chat template a pack carries, or None for a file that is missing, unreadable, not a pack
    or has none. Only the header and that one section are read."""
    try:
        with open(pack, "rb") as fh:
            head = fh.read(_PACK_HEADER_BYTES)
            magic, _version, count, _size, _pad = _PACK_HEADER.unpack_from(head, 0)
            if magic != _PACK_MAGIC:
                return None
            for i in range(count):
                raw, off, size, _digest, _x = _PACK_ENTRY.unpack_from(head, _PACK_HEADER.size + i * _PACK_ENTRY.size)
                if raw.rstrip(b"\0").decode("utf-8", "replace") == TEMPLATE_SECTION and 0 < size <= _TEMPLATE_LIMIT:
                    fh.seek(off)
                    return fh.read(size).decode("utf-8")
        return None
    except (OSError, struct.error, ValueError):
        return None


def has_inkling_pack(settings) -> bool:
    """Does Basalt hold an Inkling 2 Mini pack? Then Basalt is the Inkling engine and `/model`
    lists no other engine's Inkling files (Ryan, 2026-11-24: "i also dont want 50x inkling options
    when i do slash model anymore ... just the one")."""
    return any(pack_arch(p) == INKLING_ARCH for p in list_packs(settings))


def pack_has_vision(pack) -> bool:
    """Does the pack carry vision: its image projector (the mmproj given to the converter), or a
    vision tower inside the pack that the engine runs itself (Mistral 5)?"""
    return VISION_SECTION in pack_sections(pack) or _pack_limits(pack)[2]


def effective_vision(settings, pack) -> str | None:
    """The `vision` value a start uses. Ryan, 2026-11-20: "turn it on in the settings by default if
    the mmproj is present". So a chosen value always wins (an explicit off stays off), and blank is
    `dynamic` for a pack that carries its projector; for a pack without one nothing is set, which
    is Basalt's off."""
    chosen = getattr(settings, "basalt_vision", None)
    if chosen:
        return chosen
    return "dynamic" if pack is not None and pack_has_vision(pack) else None


def vision_blank_label(settings) -> str:
    """What the blank choice of `basalt_vision` resolves to for the pack chosen now, for Settings."""
    pack = basalt_pack(settings)
    if pack is None:
        return "Automatic: dynamic when the pack has an image projector, else off"
    if pack_has_vision(pack):
        return f"Automatic: dynamic ({pack.stem} has an image projector)"
    return f"Automatic: off ({pack.stem} has no image projector)"


def validate(settings) -> None:
    """ValueError naming the first load option Basalt would refuse, before anything is spawned."""
    kv = getattr(settings, "basalt_kv", None)
    if kv and kv not in KV_CHOICES:
        raise ValueError(f"basalt_kv: choose one of {', '.join(KV_CHOICES)}")
    vision = getattr(settings, "basalt_vision", None)
    if vision and vision not in VISION_CHOICES:
        raise ValueError(f"basalt_vision: choose one of {', '.join(VISION_CHOICES)}")
    speed = getattr(settings, "basalt_speed", None)
    if speed and speed not in SPEED_CHOICES:
        raise ValueError(f"basalt_speed: choose one of {', '.join(SPEED_CHOICES)}")
    reserve = getattr(settings, "basalt_vram_reserve_mib", None)
    if reserve is not None and reserve < VRAM_RESERVE_FLOOR_MIB:
        raise ValueError(f"basalt_vram_reserve_mib: Basalt refuses less than {VRAM_RESERVE_FLOOR_MIB} MiB on Windows")
    cache = str(getattr(settings, "basalt_expert_cache", "") or "").strip()
    if cache and cache != "auto" and not (cache.isdigit() and int(cache) > 0):
        raise ValueError("basalt_expert_cache: write auto or a whole number of expert slots")
    for name in ("basalt_conversation_cache_mib", "basalt_spec"):
        value = getattr(settings, name, None)
        if value is not None and value < 0:
            raise ValueError(f"{name}: must be zero or more")
    running = getattr(settings, "basalt_max_running", None)
    if running is not None and not 1 <= running <= MAX_RUNNING_LIMIT:
        raise ValueError(f"basalt_max_running: write a number from 1 to {MAX_RUNNING_LIMIT}, or leave it blank")
    extra_settings(settings)


def lossy_settings(settings) -> list[str]:
    """The output-changing Basalt settings the free-text field turns on, for the start warning."""
    try:
        extra = extra_settings(settings)
    except ValueError:
        return []
    return [key for key in LOSSY_KEYS if extra.get(key) not in (None, False, 0, "")]


def run_config(settings, pack: Path, port: int) -> dict:
    """The version 2 config LiteTUI starts Basalt with (docs/configuration/index.md).

    One model, so one process holds one model as every engine backend here does. The server
    listens on loopback only and treats this machine's requests as remote for image sources
    (`image-remote-only`): it then makes no outbound fetch and reads no file path a request names.
    """
    try:
        validate(settings)
    except ValueError as exc:
        raise BackendError(f"{exc}; nothing was started.") from exc
    context = context_for(settings)
    arch = pack_arch(pack)
    model: dict = {"model": str(pack), "alias": model_name(pack), "max-context": context}
    kv = getattr(settings, "basalt_kv", None)
    kv_choices = ARCH_KV_CHOICES.get(arch)
    if kv and kv_choices and kv not in kv_choices:
        raise BackendError(
            f"basalt_kv {kv} is not an option for {arch}: its engine takes {' or '.join(kv_choices)} "
            "(Settings > Basalt > KV cache); nothing was started.")
    if kv:
        model["kv"] = kv
    elif arch in ARCH_KV_DEFAULT:
        model["kv"] = ARCH_KV_DEFAULT[arch]
    elif context > 8192 and not kv_choices:
        # As strata_engine.with_context: past 8,192 tokens a 16-bit KV cache takes the VRAM the
        # expert cache needs. Basalt's default is fp16.
        model["kv"] = "int8"
    reserve = getattr(settings, "basalt_vram_reserve_mib", None)
    if reserve is not None:
        model["vram-reserve-mib"] = reserve
    elastic = bool(getattr(settings, "basalt_vram_elastic", False))
    if elastic:
        # Ryan 2026-12-12: "cap the vram on basalt for when i want to use the agent and the ue5
        # editor". vram-elastic lets POST /v1/vram resize the expert cache between requests
        # (docs/running.md "Lending VRAM"), but it switches the KV pool off: every running slot
        # then holds its whole --max-context (docs/architecture/continuous.md), so one slot is
        # the default here unless basalt_max_running says otherwise.
        model["vram-elastic"] = True
    cache = str(getattr(settings, "basalt_expert_cache", "") or "").strip()
    if cache:
        model["expert-cache"] = cache if cache == "auto" else int(cache)
    parked = getattr(settings, "basalt_conversation_cache_mib", None)
    model["conversation-cache-mib"] = DEFAULT_CONVERSATION_CACHE_MIB if parked is None else parked
    spec = getattr(settings, "basalt_spec", None)
    if spec is not None:
        model["spec"] = spec
    running = getattr(settings, "basalt_max_running", None)
    model["max-running"] = (1 if elastic else DEFAULT_MAX_RUNNING) if running is None else running
    vision = effective_vision(settings, pack)
    if vision:
        model["vision"] = vision
    # the pack's own settings over LiteTUI's computed ones; the free-text field, the user's last word, over both
    model.update(model_defaults(pack, settings))
    extra = extra_settings(settings)
    model.update(extra)
    # null in the pack's file or the free-text field removes a computed setting: an engine for a newer
    # architecture can refuse a flag the others take (Basalt's mistral5 refuses --max-running).
    model = {k: v for k, v in model.items() if v is not None}
    if "max-context" in model:
        sent = within_trained(model["max-context"], pack, model)
        if sent != model["max-context"] and "max-context" in extra:    # the user's last word: say so, do not lower
            raise BackendError(
                f"{EXTRA_FIELD}: max-context {model['max-context']} is past the model's trained {sent} tokens — "
                "add rope-scaling to the free-text field to go past it; nothing was started.")
        model["max-context"] = sent
    return {"version": 2, "models": [model],
            "server": {"host": "127.0.0.1", "port": port, "image-remote-only": True}}


# ── the start gate ──────────────────────────────────────────────────────────

def engine_process_alive() -> bool:
    """Is any Basalt process running? True on doubt, so we never start a second."""
    try:
        import psutil
        return any(Path(p.info.get("name") or "").stem.lower() == "basalt"
                   for p in psutil.process_iter(["name"]))
    except Exception:  # noqa: BLE001 - cannot ask -> assume alive, refuse to spawn
        return True


def probe(host: str, timeout: float = 2.0) -> tuple[str, object, str]:
    """`strata_engine.probe` for a Basalt server: ('basalt' | 'foreign' | 'silent', /health JSON, what it said).
    Basalt always names itself, so a server without `"service": "basalt"` is never taken for one."""
    status, body = strata_engine._get(f"{host}/health", timeout)
    if status is None:
        return "silent", None, "no answer to /health"
    if isinstance(body, dict) and body.get("service") == "basalt":
        return "basalt", body, ""
    said = (f"/health says service={body['service']!r}" if isinstance(body, dict) and "service" in body
            else f"/health: {status}, with no service name")
    return "foreign", body, said


def foreign_clause(host: str, label: str = "Basalt") -> str | None:
    """`strata_engine.foreign_clause` with Basalt's own probe: who holds the port when it is not a Basalt server."""
    kind, _body, said = probe(host)
    if kind == "basalt":
        return None
    holder = strata_engine.port_holder(host)
    if kind == "silent" and not holder.found:
        return None
    port = host.rsplit(":", 1)[-1]
    who = holder.describe() if holder.found else "another server (its owner could not be found)"
    verdict = (f"which is not a {label} server ({said})" if kind == "foreign"
               else f"which does not answer HTTP like a {label} server ({said})")
    return f"port {port} is held by {who}, {verdict}"


def refuse_reason(settings, cfg: dict, host: str, *, healthy) -> str | None:
    """Why a start must NOT happen, or None (the user 2026-09-10: check, ask, then load)."""
    if healthy(host):
        return f"a Basalt server is already answering at {host} — attach to it; nothing was started."
    kind, body, _said = probe(host)
    if kind == "basalt":
        # Up with its model unloaded or still loading: a second server could not bind the port.
        # The server says which (`loading`): telling a man to load what is loading is the lie
        # Ryan saw 2026-12-14, so the two get their own words.
        if isinstance(body, dict) and body.get("loading"):
            return (f"a Basalt server is already answering at {host} and is still loading its model — "
                    "wait for it to finish, or stop it where it was started; nothing was started.")
        return (f"a Basalt server is already answering at {host} without its model loaded — load it from "
                "that server's own page, or stop it where it was started; nothing was started.")
    if engine_process_alive():
        return ("a Basalt process is already running (still loading, or started elsewhere) — "
                "wait for it or stop it where it was started; nothing was started.")
    clause = foreign_clause(host)
    if clause:
        return f"{clause} — stop it or change basalt_host in /settings; nothing was started."
    # The card only: Basalt sizes its own RAM tier and refuses what would not fit (module note).
    return strata_engine.gpu_refusal(strata_engine.gpu_memory_mib())


# ── the process we own ──────────────────────────────────────────────────────

def log_path() -> Path:
    from .paths import data_root
    return data_root() / ".basalt" / "litetui-basalt-server.log"


def _dll_on_path(name: str) -> bool:
    """Is `name` in a PATH folder, as the Windows loader would find it? Not shutil.which: that only matches PATHEXT
    extensions (.COM .EXE ...), so on Python 3.11 `which("cudart64_13.dll")` is None even with the CUDA toolkit's
    bin\\x64 on PATH (measured 2026-12-05). Basalt 0.7.0's release archive ships no CUDA DLLs and loads them from
    PATH, so that miss refused every start."""
    return any((Path(folder) / name).is_file()
               for folder in os.environ.get("PATH", "").split(os.pathsep) if folder.strip())


def runtime_missing(root: Path) -> str | None:
    """The sentence for a missing CUDA runtime, or None. Checked before the spawn because the
    engine otherwise dies in a Windows dialog, or with a bare exit code nobody can read."""
    if os.name != "nt":
        return None
    needed = [*CUBLAS_DLLS]
    try:
        with open(engine_exe(root), "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as binary:
            if binary.find(RUNTIME_DLL.encode()) >= 0:
                needed.append(RUNTIME_DLL)
    except (OSError, ValueError):
        pass
    missing = [n for n in needed if not ((engine_exe(root).parent / n).is_file() or _dll_on_path(n))]
    if not missing:
        return None
    return (f"the CUDA 13 runtime ({', '.join(missing)}) is neither beside "
            f"{engine_exe(root)} nor on PATH; nothing was started.")


def python_too_old(root: Path) -> str | None:
    """Why the install's .venv cannot run its server, or None. Basalt 0.7.0's `serve/server.py`
    stops at once under Python 3.11 ("Python 3.12 or newer is required", #1259); the minimum is read
    from that guard and the venv's version from its pyvenv.cfg, so an older install without the
    guard is never refused and nothing is executed to find out."""
    import re

    try:
        guard = re.search(r"sys\.version_info\s*<\s*\((\d+),\s*(\d+)\)",
                          (root / "serve" / "server.py").read_text(encoding="utf-8", errors="replace"))
        cfg = (root / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    have = re.search(r"^\s*version(?:_info)?\s*=\s*(\d+)\.(\d+)", cfg, re.MULTILINE)
    if not guard or not have:
        return None
    need, got = (int(guard[1]), int(guard[2])), (int(have[1]), int(have[2]))
    if got >= need:
        return None
    return (f"Basalt's server at {root} needs Python {need[0]}.{need[1]} or newer and its .venv is "
            f"{got[0]}.{got[1]} — make the .venv again with Python {need[0]}.{need[1]}+ "
            "(python -m venv .venv, then pip install -r requirements.txt); nothing was started.")


def launch_plan(settings) -> tuple[list[str], Path, dict, str]:
    """(argv, cwd, the config that will run, host) for the next start, or BackendError naming
    what is missing. Pure apart from reading the install; spawns nothing."""
    own = basalt_installs.override_root(settings)
    pack = basalt_pack(settings)
    if pack is not None and read_config(pack) is None:
        pack = None
    if own is not None:
        root = own
        if not server_python(root).is_file() or not engine_exe(root).is_file() or not (root / "serve" / "server.py").is_file():
            raise BackendError(
                f"Your own Basalt build at {root} is incomplete (bin/basalt, serve/server.py and .venv). Empty "
                "Settings > Basalt > Advanced > 'your own build' and LiteTUI uses its own.")
        missing = runtime_missing(root) or python_too_old(root)
        if missing:
            raise BackendError(missing)
    else:
        lacking = basalt_installs.need(settings)
        if lacking is not None:
            raise lacking
        root = basalt_root(settings)
    python, exe = server_python(root), engine_exe(root)
    if pack is None:
        raise BackendError(
            "no Basalt model chosen — /model to pick one. No model yet? Save a .basalt model file into "
            f"{basalt_installs.models_dir()}.")
    host = default_host(settings)
    port = host.rsplit(":", 1)[-1]
    if not port.isdigit():
        raise BackendError(f"basalt_host {host} names no port — use http://127.0.0.1:<port>.")
    run = run_config(settings, pack, int(port))
    run_path = log_path().with_name(f"{pack.stem}.litetui.json")
    run_path.parent.mkdir(parents=True, exist_ok=True)
    run_path.write_text(json.dumps(run, indent=1), encoding="utf-8")
    # What `basalt serve --config` runs (src/program/cli/serve.cpp), started directly so the
    # process LiteTUI owns is the server itself, as with Strata.
    argv = [str(python), "-m", "serve.server", "--engine-bin", str(exe), "--config", str(run_path)]
    return argv, root, {"model_name": model_name(pack), "pack": str(pack), "run": run}, host


#: Basalt's own line, early in the load, when the model is larger than what is free.
_MEMORY_WARNING = re.compile(r"warning: model (\d+(?:\.\d+)?) GiB, free VRAM \+ RAM (\d+(?:\.\d+)?) GiB: "
                             r"the rest is read from the SSD")


def memory_note(fresh: str) -> str | None:
    """The sentence for a load that will read from the SSD, or None: both numbers are the
    engine's own. It is a fact while loading, never a refusal."""
    found = _MEMORY_WARNING.search(fresh)
    if not found:
        return None
    return (f"This model wants {found[1]} GiB of memory, {found[2]} GiB are free. It runs, but slower, "
            "because the rest is read from the SSD.")


def start(settings, *, healthy, spawn=ttyguard.popen, notice=None, progress=None,
          cancel=None) -> OwnedEngine:
    """Spawn Basalt's server for the chosen pack and wait for its weights (strata_engine's
    `spawn_server`, with this launcher's plan, gate, log, timeout and ready line)."""
    return strata_engine.spawn_server(settings, healthy=healthy, spawn=spawn, notice=notice, label="Basalt",
                                      plan=launch_plan, refuse=refuse_reason, log=log_path,
                                      timeout=BASALT_START_TIMEOUT_S, progress=progress, cancel=cancel,
                                      ready_marker=BASALT_READY_MARKER, early=memory_note)
