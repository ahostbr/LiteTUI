"""A load the engine refuses for lack of memory: its words, then one question with one button (2026-12-30)."""
from types import SimpleNamespace

import pytest

from litetui import llm_backend
from litetui.plugins import model_switch


@pytest.mark.parametrize("words, asks", [("llama.cpp: cudaMalloc failed: out of memory", True),
                                         ("unable to allocate CUDA0 buffer", True),
                                         ("no such model", False)])
@pytest.mark.asyncio
async def test_only_a_memory_refusal_offers_to_try_again(words, asks, monkeypatch):
    asked, said, tries, jobs = [], [], [], []

    async def load(target, **kwargs):
        tries.append(target)
        raise llm_backend.BackendError(words)

    monkeypatch.setattr(model_switch, "pick", lambda app, title, rows, callback, **kw: asked.append((title, rows, callback)))
    monkeypatch.setattr(model_switch, "_notice", lambda app, text: None)
    app = SimpleNamespace(backend=SimpleNamespace(load=load), system_message=said.append,
                          settings=SimpleNamespace(default_context_length=None),
                          run_worker=lambda work, **kwargs: jobs.append(work))
    model_switch._start_load(app, "big-model")
    await jobs.pop()
    assert said == [words] and bool(asked) is asks
    if asks:
        title, rows, callback = asked[0]
        assert "big-model" in title and rows[0] == ("again", "Try again")
        callback("again")
        await jobs.pop()
        assert tries == ["big-model", "big-model"]
