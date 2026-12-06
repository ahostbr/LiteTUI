"""T1371: tool_search searches only what is DEFERRED, and it must not read as "no such tool".

Ryan's Basalt seat, 2026-11-20: `view_image` was in its tool list. It asked tool_search for "image"
(answer: four unrelated deferred tools) and then for "select:view_image" (answer: "no deferred tool
matches"). Both answers were true and both said, to a model, that the tool did not exist; it went on
to sample pixels through the shell for about 90 calls.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from litetui.plugins import PluginRegistry, tool_search


def _spec(name: str, description: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": {}}}}


def _registry() -> PluginRegistry:
    reg = PluginRegistry()
    for name, text in (("read", "Read a text file"), ("view_image", "Show the model an image file"),
                       ("tool_search", "Load deferred tools"), ("studio", "Generate an image or a video"),
                       ("listen", "Transcribe audio")):
        reg.add_tool("test", _spec(name, text), lambda args: "ran")
    reg.deferred_static = frozenset({"studio", "listen"})
    return reg


def test_asking_for_a_loaded_tool_by_name_says_it_is_loaded() -> None:
    reg = _registry()
    out = tool_search._run(reg, {"query": "select:view_image"})
    assert out.startswith("Already loaded, call directly (no search needed): view_image. ")
    assert "no deferred tool matches 'select:view_image'" in out          # the old sentence stays true, second
    assert reg.activated == set(), "nothing deferred was loaded by that question"


def test_a_keyword_search_names_the_loaded_tool_before_the_deferred_ones() -> None:
    reg = _registry()
    out = tool_search._run(reg, {"query": "image"})
    assert out.startswith("Already loaded, call directly (no search needed): view_image. Loaded 1 tool(s): studio.")
    assert out.index("view_image") < out.index("Schemas:"), "said before the schema dump, where it is read"
    again = tool_search._run(reg, {"query": "image"})                     # studio is active now: it is named as loaded
    assert again.startswith("Already loaded, call directly (no search needed): view_image. no deferred tool matches")


def _names(reg) -> set[str]:
    return {s["function"]["name"] for s in reg.tool_specs()}


def test_a_resident_name_is_offered_from_the_first_request_and_only_that_one() -> None:
    """Ryan 2026-12-05: "Make sure that we're able to use this new parallelization technique that Basalt added".
    Ektome on Basalt 0.7.0 had tool_search in its rendered prompt and never called it, so a deferred subagent was out
    of reach; `resident_names` offers one deferred built-in without the ~2,600 tokens of static_resident."""
    reg = _registry()
    reg.add_tool("test", _spec("subagent", "Delegate a prompt to a child model"), lambda args: "ran")
    reg.deferred_static = frozenset({"studio", "listen", "subagent"})
    assert {"subagent", "studio", "listen"}.isdisjoint(_names(reg))
    resident = {"on": True}
    reg.resident_names = lambda: frozenset({"subagent"}) if resident["on"] else frozenset()
    assert "subagent" in _names(reg) and {"studio", "listen"}.isdisjoint(_names(reg))
    assert "subagent" not in {s["function"]["name"] for s in reg.deferred_specs()}
    resident["on"] = False                                                 # evaluated per call: the toggle turned off
    assert "subagent" not in _names(reg)


def test_a_resident_name_is_advertised_first_and_the_rest_keep_their_order() -> None:
    """Ryan 2026-12-06 ("Yes, move it up"): Ektome reads only the head of its tool list, so a resident subagent leads."""
    reg = _registry()
    reg.add_tool("test", _spec("subagent", "Delegate a prompt to a child model"), lambda args: "ran")
    reg.deferred_static = frozenset({"studio", "listen", "subagent"})
    before = [s["function"]["name"] for s in reg.tool_specs()]
    assert before == ["read", "view_image", "tool_search"]
    reg.resident_names = lambda: frozenset({"subagent"})
    assert [s["function"]["name"] for s in reg.tool_specs()] == ["subagent", *before]
    reg.resident_names = lambda: frozenset()                               # no local child: the old order, untouched
    assert [s["function"]["name"] for s in reg.tool_specs()] == before


def test_the_plugin_makes_subagent_resident_only_for_a_local_child() -> None:
    from types import SimpleNamespace as NS
    state = {"local": True}

    def is_local(args):
        if state["local"] is None:
            raise RuntimeError("route unreadable")
        return state["local"]
    app = NS(_subagent_child_is_local=is_local)
    assert tool_search._local_subagent_names(app) == frozenset({"subagent"})
    state["local"] = False
    assert tool_search._local_subagent_names(app) == frozenset()
    state["local"] = None                                                  # doubt keeps today's deferral
    assert tool_search._local_subagent_names(app) == frozenset()


def test_a_search_with_nothing_loaded_to_name_reads_as_before() -> None:
    reg = _registry()
    assert tool_search._run(reg, {"query": "audio"}).startswith("Loaded 1 tool(s): listen. Callable from your next turn on.")
    assert tool_search._run(reg, {"query": "select:nothing"}).startswith("no deferred tool matches 'select:nothing'. Deferred names: studio")
    assert tool_search.already_loaded(reg, "search") == [], "tool_search does not name itself"
    assert tool_search.already_loaded(reg, "select:read, VIEW_IMAGE") == ["read", "view_image"]
