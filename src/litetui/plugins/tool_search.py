"""tool_search — deferred tool loading, Claude Code's shape.

the user 2026-09-10 12:5x: "lazy load ... same way claude does it i think is best". Measured with
qwen3.5-9b's own tokenizer the same hour (scratchpad litetui_context_cost.py): a first request
carried 21,727 prompt tokens, of which the 41 MCP schemas were 9,125 and the four heaviest
built-ins (studio, subagent, listen, pccontrol) about 2,600. Every one of them rode every turn
whether or not the turn could use them.

The shape: those tools are DEFERRED — still dispatchable, but their schemas are withheld from
the request until the model loads them through this tool, or calls one by name (which counts
as knowing it and activates it). The system prompt carries a names-only index
(`deferred_tools_block`) so the model knows what exists. The `skill` tool got the same
treatment for the skills index the same day.

Deferral lives on the registry (`deferred_static`, `defer_dynamic`, `activated`) but is OFF on
a bare registry; this plugin is the one place that turns it on, so every existing test and
caller of `tool_specs()` keeps the old offer.
"""
import json

from litetui import tool_schemas
from litetui.plugins import PROMPT_ORDER, PluginManifest, deferred_tools_block
from litetui.tool_policy import READ_POLICY

#: Built-ins withheld until loaded. Every MCP tool is deferred (registry.defer_dynamic).
DEFAULT_DEFERRED = frozenset({"studio", "subagent", "listen", "pccontrol"})


def already_loaded(reg, query: str) -> list[str]:
    """Names of tools the request ALREADY carries that the query asks for: `select:` names
    exactly, otherwise any keyword found in the tool's name.

    🔴 THIS TOOL ONLY SEARCHES WHAT IS DEFERRED, AND IT USED TO SAY SO BADLY. Ryan's Basalt seat
    (T1371) asked for "image" and then "select:view_image" while `view_image` sat in its tool
    list; the answers were four unrelated tools and "no deferred tool matches", which reads as
    "there is no such tool". It then never called the tool it had."""
    q = (query or "").strip().lower()
    active = [s["function"]["name"] for s in reg.tool_specs()]
    if q.startswith("select:"):
        wanted = {w.strip() for w in q[7:].split(",") if w.strip()}
        return [n for n in active if n.lower() in wanted]
    words = "".join(c if c.isalnum() else " " for c in q).split()
    return [n for n in active if n != "tool_search" and any(w in n.lower() for w in words)][:8]


def _run(reg, args: dict, mcp=None) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "[error] tool_search: a query is required (keywords, or select:<name>)"
    have = already_loaded(reg, query)          # before the search: a hit below becomes active too
    ready = (f"Already loaded, call directly (no search needed): {', '.join(have)}. " if have else "")
    before = (set(reg.activated), set(reg.withheld), list(reg.activations))
    hits = reg.search_tools(query)
    if mcp is not None:
        try:
            error = mcp.load_tools(query, hits)
        except Exception as exc:
            error = f"[error] tool_search MCP startup: {type(exc).__name__}: {exc}"
        reg.activated, reg.withheld, reg.activations = before
        if error:
            return error
        # Read live schemas after starting: a cached tool can have disappeared.
        hits = reg.search_tools(query)
    if not hits:
        names = ", ".join(sorted(s["function"]["name"] for s in reg.deferred_specs())) or "(none)"
        return f"{ready}no deferred tool matches {query!r}. Deferred names: {names}"
    loaded = ", ".join(s["function"]["name"] for s in hits)
    return (
        f"{ready}Loaded {len(hits)} tool(s): {loaded}. Callable from your next turn on. Schemas:\n"
        + json.dumps(hits, ensure_ascii=False)
    )


def _local_subagent_names(app) -> frozenset[str]:
    """{"subagent"} when a subagent call without its own route would run on a local engine, else empty (and on any
    doubt: the tool then stays deferred, as before)."""
    try:
        return frozenset({"subagent"}) if app._subagent_child_is_local({}) else frozenset()
    except Exception:  # noqa: BLE001 - an unreadable route keeps today's deferral
        return frozenset()


def _register(ctx) -> None:
    app = ctx.app
    reg = app.plugins
    reg.deferred_static = DEFAULT_DEFERRED
    reg.defer_dynamic = True
    # NInfer: the built-ins ride from the first request (see PluginRegistry.static_resident); MCP tools stay deferred.
    # Its own predicate, NOT _prefix_cache_backend: widening compaction to every prefix-cache backend (T1306-C) must not
    # also add ~2,600 tokens of window to every request there. Tool advertisement is decided by P5.
    reg.static_resident = lambda: bool(getattr(app, "_resident_builtins_backend", lambda: False)())
    # `subagent` alone rides from the first request when its child would run on a local engine (the toggle on and a
    # local route): measured 2026-12-05, Ektome on Basalt 0.7.0 had tool_search in its rendered prompt (POST
    # /apply-template: all 19 tools present) and still never called it, so a deferred subagent was out of its reach.
    # One schema (~600 tokens), not the ~2,600 of every deferred built-in that static_resident would add.
    reg.resident_names = lambda: _local_subagent_names(app)
    mcp = getattr(app, "mcp", None)
    ctx.tool(tool_schemas.load("tool_search"), lambda args: _run(reg, args, mcp), policy=READ_POLICY)

    def lazy_block():
        names = mcp.lazy_names() if mcp is not None else []
        return ("\nLazy MCP servers (not running): " + ", ".join(names)
                + ". Query tool_search with an exact server name to discover its tools.\n") if names else ""
    # Names only; the schemas load through the tool above. Gated on tools_enabled
    # for the same reason the skills index is: without the tool the list would
    # advertise things the model has no way to open.
    def live():
        return (deferred_tools_block(reg.deferred_specs()) + lazy_block()
                if app.tools_enabled and (reg.deferred_specs() or lazy_block()) else "")

    # T1306-D: frozen per conversation on a prefix-cache backend (litetui.tool_advert); live elsewhere.
    def render():
        advert = getattr(app, "_tool_advert", None)
        return advert.deferred(app, live) if advert is not None else live()

    ctx.prompt_section(PROMPT_ORDER["DEFERRED_TOOLS"], render, enabled=lambda: bool(render()))


PLUGIN = PluginManifest(id="tool_search", register=_register)
