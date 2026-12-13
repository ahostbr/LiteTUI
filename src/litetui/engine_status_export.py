"""`litetui --engine-status [backend ...]`: is each LiteTUI engine up, and what does it hold.

Ryan 2026-12-12: *"model hub should be able to load and unload models also... i want that for
all backend"*. LiteSuite's Model Hub shows this beside each engine's models and its Load and
Unload buttons. Read-only: it asks each engine's /health and /v1/models and never starts,
loads or stops anything. One JSON line on stdout.
"""
from __future__ import annotations

import json
from dataclasses import replace

ENGINE_BACKENDS = ("basalt", "strata", "xolotl", "ninfer")


def status(names=ENGINE_BACKENDS) -> dict:
    from litetui.llm_backend import make_backend
    from litetui.settings import load

    base = load()
    out: dict[str, dict] = {}
    for name in names:
        row: dict = {"state": None, "host": None, "loaded": [], "next": None}
        try:
            backend = make_backend(replace(base, backend=name))
            host = backend.host()
            row["host"] = host
            probe = getattr(backend, "_health_state", None)
            if probe is not None:
                row["state"] = probe(host)
            else:
                row["state"] = "loaded" if backend._health(host) else None
            if row["state"] == "loaded":
                try:
                    row["loaded"] = list(backend.loaded_models())
                except Exception:  # noqa: BLE001 - a status read never fails the whole answer
                    row["loaded"] = []
            chosen = getattr(backend, "chosen_model", None)
            row["next"] = chosen() if callable(chosen) else None
        except Exception as exc:  # noqa: BLE001 - one engine's error is that engine's row
            row["error"] = f"{type(exc).__name__}: {exc}"
        out[name] = row
    return out


def main(argv: list[str]) -> None:
    names = [a for a in argv if not a.startswith("-")] or list(ENGINE_BACKENDS)
    print(json.dumps({"ok": True, "engines": status(names)}, ensure_ascii=False, default=str))
