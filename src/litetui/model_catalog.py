"""The models each local engine can serve, read from disk, with no server running.

One list for every surface that shows them: ``litetui --list-models`` (LiteSuite's
Frontier picker and Model Hub, before any thread exists), a start-up ``--model``
on an engine backend, and the RPC model list/pick of a live thread. /model's own
pickers (``plugins.model_switch``) read the same engine functions.

An engine (NInfer, Strata, Xolotl, Basalt) serves ONE model per process, chosen
before it starts, so its catalogue is the files on disk, not a server listing.
The slug of a row is the name /model matches a typed name against: the file stem,
minus Strata's ``strata-`` prefix.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ENGINE_BACKENDS = ("ninfer", "strata", "xolotl", "basalt")
LISTABLE_BACKENDS = (*ENGINE_BACKENDS, "llamacpp")
_CONFIG_FIELD = {"ninfer": "ninfer_artifact", "strata": "strata_config",
                 "xolotl": "xolotl_config", "basalt": "basalt_config"}


def config_field(backend: str) -> str:
    """The setting an engine's model pick is saved in."""
    return _CONFIG_FIELD[backend]


def slug_of(path: Path) -> str:
    return path.stem.removeprefix("strata-")


def _engine_paths(settings, backend: str) -> list[Path]:
    if backend == "ninfer":
        from litetui import basalt_engine
        from litetui.ninfer_engine import artifact_model_type, list_ninfer_artifacts, read_artifact_directory

        # Same rule as /model (Ryan 2026-11-24): while Basalt holds an Inkling pack, NInfer's
        # Inkling artifacts are not offered.
        skip_inkling = basalt_engine.has_inkling_pack(settings)
        return [p for p in list_ninfer_artifacts()
                if not (skip_inkling and artifact_model_type(read_artifact_directory(p)) == basalt_engine.INKLING_ARCH)]
    if backend == "strata":
        from litetui.strata_engine import list_strata_configs
        return list_strata_configs(settings)
    if backend == "xolotl":
        from litetui.xolotl_engine import list_xolotl_configs
        return list_xolotl_configs(settings)
    if backend == "basalt":
        from litetui.basalt_engine import list_packs
        return list_packs(settings)
    raise ValueError(f"{backend} is not an engine backend")


def engine_models(settings, backend: str) -> list[dict]:
    """``[{slug, name, path, current}]`` for an engine backend; ``current`` = the saved pick."""
    chosen = str(getattr(settings, config_field(backend), "") or "").strip()
    rows = []
    for path in _engine_paths(settings, backend):
        rows.append({"slug": slug_of(path), "name": slug_of(path), "path": str(path),
                     "current": bool(chosen) and Path(chosen) == path})
    return rows


def resolve_engine_model(settings, backend: str, slug: str) -> Path | None:
    """The file whose slug is ``slug`` (case-insensitive), or None."""
    want = (slug or "").strip().lower()
    if not want or backend not in ENGINE_BACKENDS:
        return None
    for path in _engine_paths(settings, backend):
        if slug_of(path).lower() == want:
            return path
    return None


def list_models(settings, backend: str) -> list[dict]:
    if backend in ENGINE_BACKENDS:
        return engine_models(settings, backend)
    if backend == "llamacpp":
        from litetui.llm_backend import scan_models
        return [{"slug": r.key, "name": r.key, "path": r.path, "current": False} for r in scan_models(settings)]
    raise ValueError(f"no offline model list for {backend}; its models come from its running server")


def main(argv: list[str]) -> None:
    """``litetui --list-models [backend ...]`` — JSON ``{backend: [{slug, name, path, current}]}``.

    No backend named = every listable one. A backend that cannot be read is reported as
    ``{"error": ...}`` in its slot instead of failing the whole answer.
    """
    from litetui.settings import load

    settings = load()
    names = [a for a in argv if not a.startswith("-")] or list(LISTABLE_BACKENDS)
    out: dict = {}
    for name in names:
        try:
            out[name] = list_models(settings, name)
        except Exception as exc:  # one unreadable engine must not hide the others
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(out) + "\n")
