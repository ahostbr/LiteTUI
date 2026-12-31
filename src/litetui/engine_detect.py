"""Which model servers are on this PC: what a first window offers (Ryan 2026-12-30).

Only lists are read; nothing is loaded or started.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from litetui import llm_backend

#: llama-server's own default port: a server somebody started by hand.
LLAMA_SERVER_DEFAULT = "http://localhost:8080"
LM_STUDIO_SITE = "https://lmstudio.ai"
LLAMA_SITE = "https://github.com/ggml-org/llama.cpp/releases"
NOTHING_FOUND = (f"No model server was found on this PC. LM Studio (free, runs models here) is at {LM_STUDIO_SITE}, "
                 f"llama.cpp at {LLAMA_SITE}. Start one, then look again.")


@dataclass(frozen=True)
class Found:
    backend: str
    label: str
    #: A running llama-server at an address LiteTUI would not look at by itself.
    attach: str | None = None
    #: An installed llama-server LiteTUI would not look at by itself.
    executable: str | None = None


def _answer(url: str):
    try:
        return llm_backend._http_json(url, timeout=1.0)
    except Exception:
        return None


def _count(data) -> str:
    items = (data.get("data") or data.get("models") or []) if isinstance(data, dict) else (data or [])
    n = len([m for m in items if m.get("type") != "embeddings"])
    return f"{n} model{'' if n == 1 else 's'}"


def lm_studio(settings) -> Found | None:
    data = _answer(f"{settings.lm_host.rstrip('/')}/api/v0/models")
    if data is not None:
        return Found("lmstudio", f"LM Studio  · running, {_count(data)}")
    bin_dir = Path.home() / ".lmstudio" / "bin"
    if shutil.which("lms") or (bin_dir / "lms.exe").is_file() or (bin_dir / "lms").is_file():
        return Found("lmstudio", "LM Studio  · installed, its server is not running")
    return None


def llama_cpp(settings) -> Found | None:
    own = [h.rstrip("/") for h in (settings.llama_host, *settings.llama_attach_hosts)]
    for host in [*own, LLAMA_SERVER_DEFAULT]:
        props = _answer(f"{host}/props")
        # Other programs listen on 8080 too: only llama-server describes itself like this.
        if isinstance(props, dict) and {"default_generation_settings", "role", "model_path"} & props.keys():
            return Found("llamacpp", f"llama.cpp  · running, {_count(_answer(f'{host}/v1/models'))}",
                         attach=None if host in own else host)
    try:
        if llm_backend.llama_available(settings):
            return Found("llamacpp", "llama.cpp  · installed, starts by itself")
    except llm_backend.BackendError:
        pass  # a chosen program that is gone: /settings says so
    on_path = shutil.which("llama-server")
    if on_path:
        return Found("llamacpp", "llama.cpp  · installed, starts by itself", executable=on_path)
    return None
