"""A short first request: for a new customer, and for any local model loaded with a small window (2026-12-30).

The full request is about 12,000 tokens, nearly all of it rules for developing LiteTUI itself and the
descriptions of nineteen tools. A customer never gets our developer rules, and a model loaded at 8,192 or
4,096 tokens cannot take that much at all. A short request says who the assistant is and offers the core
tools; the others are named and loaded through tool_search.

Who gets it:
  * "plain": a profile born without a settings file (`plain_start` in it), or an installed copy whose rule and
    memory files are still what was shipped. One changed byte and the profile keeps everything.
  * "small": every profile whose LM Studio or llama.cpp model is loaded with SMALL_WINDOW tokens or less.
    Not for spawned or owner seats. Tool descriptions are cut to one sentence.
A rule file the person changed is sent as they wrote it, in either, at every size, even when it does not fit.
"""
from __future__ import annotations

import copy
import hashlib
import os
import re
from pathlib import Path

from litetui import paths, prompt_compiler, tool_policy, window_offer

LOCAL = ("lmstudio", "llamacpp")
SHELL = "powershell" if os.name == "nt" else "bash"
CORE = frozenset({"read", "write", "edit", "grep", SHELL, "tool_search"})
STORE_FILES = (("memory.md", 6000), ("soul.md", 8000), ("handoff.md", 8000))


SMALL_WINDOW = 16384

#: sha256 of what 2.0.1 put into a profile (read from a profile it made, checked against its wheel).
SHIPPED_201 = {
    "claude-tools.md": "8bbe2ccd381922d876d2dac9be0ec84dac463d7b0d7592010baceb153106611d",
    "compact-owner.md": "d7886346dff5890d84807fcd43f0fe754ac1cdfb4ad5164393875e15fed6c1b0",
    "compact.md": "3e1e162bfceae91efd4d3ce97d8889c010075e113423182e7500b95a2ce4255f",
    "conversation-store.md": "73878b8926a5f91cb9e35c34b6f7ab062ab8e2acc73826057f9075f7cd7e371d",
    "harness-capabilities.md": "1f227c726872b3e4a7fa216f9d0234d0fe4f4d78b83e4a8c9b6cb7d3043f36d7",
    "method.md": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "ordinary-instructions.md": "fd5e9212477cad32063de06562a19c47b000e00e20efc754f44180cd93a7ac9e",
    "owner-store.md": "3727239dd12e0e54e87395a93d39b4cab1803b5a36d114b80522dad4a827f319",
    "plan-mode.md": "ea3935bb8f98b71aedf3ec1867e15ac378416fad2f36ad4a50aeb631109e846a",
    "role.md": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "seat-instructions.md": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "systemprompt.md": "a9aeca726f4b256fb6f4e3340a5feb56adc46c5f758d88a6a3133cb669f7bb2b",
    "tool-denied.md": "d746161d0803165a41f49f49387ad2345dc8860b82a95c70f9f7521dcbdcc15d",
    "tools.md": "eed5ec361101b938695af0c19b42b2819947bf44518bac8313674958b39086be",
    "wake-after-compact.md": "eaab418f044084931eddeb0acd74a8f7546253c279b7d95a372a4be1a8c93836",
    "memory.md": "fa98153055cb663c69b92124e3de5664e4b4dd57f92b2a09fdfd797f628248e2",
    "soul.md": "1991738bae3645fe1b29f299b50e54bccfa75ea9948368c7646e99008d3ae33f",
    "handoff.md": "71b3a2be89c8cd49812d54b55313365585ff09356a4d612767760fa9c625707b",
}


#: The rule files that make up the first message (plan-mode.md is added by text() when plan mode is on).
RULES = ("systemprompt.md", "ordinary-instructions.md", "role.md", "method.md", "seat-instructions.md",
         "tools.md", "conversation-store.md")


def own_rules(app) -> dict[str, str]:
    """The rule files the person wrote themselves: what differs from every shipped text."""
    out = {}
    for file in RULES:
        value = app._ordinary_prompt_text(file.removesuffix(".md"))
        found = hashlib.sha256(value.replace("\r\n", "\n").encode("utf-8")).hexdigest()
        if found != SHIPPED_201.get(file) and found != _shipped_now(paths.PROMPTS_DIR / file):
            out[file] = value.strip()
    return out


def send_anyway(app, messages: list[dict], tools) -> bool:
    """A first message under the person's own rules goes out whatever its size: they are told when it is too big."""
    if not (getattr(app, "_own_rules", False) and window_offer.first_message(app)):
        return False
    window = app.ctx_max if getattr(app, "ctx_loaded", False) else None
    size = app._guard_prompt_estimate(messages, tools) if window else None
    if size and size > window:
        app._system(f"Your own rules make this request about {size:,} tokens and the model has room for "
                    f"{window:,}; it is sent as it is.")
    return True


def _shipped_now(f: Path) -> str | None:
    """The hash this version would seed for the rule file `f`; its line endings are the checkout's, not the person's."""
    now = paths.prompt_file(f.name)
    if f.parent.name != "prompts" or not now.is_file():
        return None
    return hashlib.sha256(now.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def untouched(root: Path) -> bool:
    """True when no rule or memory file under `root` differs from a shipped one: the person wrote nothing."""
    try:
        for home in (root / ".agents").glob("*"):
            if any((home / "memories").glob("*")):
                return False
            for f in [*(home / "prompts").glob("*.md"), *(home / name for name, _ in STORE_FILES)]:
                if not f.is_file():
                    continue
                found = hashlib.sha256(f.read_bytes().replace(b"\r\n", b"\n")).hexdigest()  # Windows writes CRLF
                if found != SHIPPED_201.get(f.name) and found != _shipped_now(f):
                    return False
    except OSError:
        return False
    return True


def _not_a_person(app) -> bool:
    return (getattr(app, "_bench", None) is not None or bool(getattr(app, "_rpc", False))
            or bool(getattr(app, "_spawned_seat", False)) or bool(getattr(app, "_cli_system_prompt", None)))


def _small(app) -> bool:
    name = getattr(app.backend, "name", "")
    window = getattr(app, "ctx_max", None)
    if name not in LOCAL or not window or getattr(app, "_owner_seat", False):
        return False
    if not getattr(app, "ctx_loaded", False):
        return False  # size unknown: nobody's request changes on a guess
    return window <= SMALL_WINDOW


def _kind(app) -> str | None:
    """Which short request this window and profile get, or None for the full one."""
    if _not_a_person(app):
        return None
    if _small(app):
        return "small"
    return "plain" if getattr(app, "_plain_profile", False) else None


def title_tools(app) -> str:
    """The title's tool count: what goes out, and out of how many when the request is short."""
    registry = app.plugins
    was = registry.only
    try:
        registry.only = None
        total = len(registry.tool_specs())
        if not _kind(app):
            return f"tools:{total}"
        registry.only = CORE
        return f"tools: {len(registry.tool_specs())} of {total}"
    finally:
        registry.only = was


def apply(app, messages: list[dict]) -> list[dict]:
    """The messages to send, and the registry told which tools go with them. Called for every request."""
    registry = app.plugins
    registry.only = None  # measure and offer the full set unless decided otherwise below
    first = messages[0] if messages else {}
    person = first.get("role") == "system" and isinstance(first.get("content"), str) and not _not_a_person(app)
    app._own_rules = bool(person and own_rules(app))
    kind = _kind(app) if person else None
    registry.only = CORE if kind else None
    if kind != getattr(app, "_request_mode", None):
        app._request_mode = kind
        advert = getattr(app, "_tool_advert", None)
        if advert is not None:
            advert.reset(registry)  # a different tool set from here on
    shown = (kind, len(registry.tool_specs()) if kind else None)
    if shown != getattr(app, "_tools_shown", (None, None)):  # a tool loaded by name counts too
        app._tools_shown = shown
        app.update_header()
    if not kind:
        return messages
    return [{**first, "content": text(app, kind)}, *messages[1:]]


def text(app, kind: str) -> str:
    from litetui import appsvc
    from litetui.language_dialog import language_line

    name = str(getattr(app.settings, "user_name", "") or "").strip()
    own = own_rules(app)
    if "systemprompt.md" in own:  # theirs takes the place of who we say the assistant is
        lines = [prompt_compiler.compile_prompt(own.pop("systemprompt.md"), root=paths.ROOT,
                                                user_name=app.settings.user_name).strip()]
    else:
        lines = [
            "You are LiteTUI, an assistant running on this person's own computer."
            + (f" Their name is {name}." if name else ""),
            "Answer a greeting or a plain question directly, with no tool.",
            f"Use a tool when the task needs it: read and grep look at files, write and edit change them, {SHELL} "
            "runs a command. Afterwards say shortly what you did.",
        ]
    if not app.tools_enabled:
        own.pop("tools.md", None)
    store_rules = own.pop("conversation-store.md", None)
    lines.extend(own.values())
    if getattr(app, "_active_tool_profile", None) == tool_policy.ASK:
        lines.append("The person is asked before anything is run, changed or sent. A No is final: do not try "
                     "another way, answer them.")
    here = Path.cwd()
    lines.append(f"Working folder: {here}")
    if (here / "AGENT_INDEX.md").is_file():
        lines.append("It holds AGENT_INDEX.md: read that before working on the project.")
    session = getattr(app, "_agent_session", None)
    folder = getattr(app, "_owner_memory_dir", None) or (session.memory_root if session is not None
                                                         else getattr(app, "convo_dir", None))
    if folder is not None:
        if store_rules is not None:  # their memory rules, with the store as a full request carries it
            lines.append(appsvc.store_block(app).strip())
        elif appsvc._store_is_blank(app, STORE_FILES):
            lines.append(f"When the person asks you to remember something, add a line to memory.md in {folder}.")
        else:
            lines.append(f"Your memory folder is {folder}. memory.md is its index, one line per memory; add what "
                         "is worth keeping.")
            # A small window takes the start of the index only; the rest is a read away.
            lines.append(app._read_store_file("memory.md", 1500) or "" if kind == "small"
                         else appsvc.store_block(app).strip())
    if not app.tools_enabled:
        lines.append("Tools are switched off; only the person can turn them on (Ctrl+T).")
    else:
        more = [spec["function"]["name"] for spec in app.plugins.deferred_specs()]
        if more:
            lines.append("More tools, loaded with tool_search (select:<name>): " + ", ".join(more) + ".")
    if getattr(app, "_plan_mode", False):
        lines.append(app._ordinary_prompt_text("plan-mode").strip())
    language = language_line(getattr(app.settings, "preferred_language", "")
                             or getattr(app, "_language_fallback", ""))
    if language:
        lines.append(language)
    return "\n".join(line for line in lines if line)


def compaction_system(app, system: dict) -> dict:
    """Message 0 of a compaction request that does not ride the chat prefix: it must fit the same window."""
    from litetui import appsvc

    kind = getattr(app, "_request_mode", None)
    if kind == "small":  # text() already carries the start of the memory index
        return {**system, "content": text(app, kind)}
    base = text(app, kind) if kind else system.get("content", "")
    return {**system, "content": base + appsvc.store_block(app, live=True)}


def compaction_store(app) -> str:
    """The live store a compaction adds to its last message; a small window has no room for it."""
    from litetui import appsvc

    return "" if getattr(app, "_request_mode", None) == "small" else appsvc.store_block(app, live=True)


def tools_for(app, specs: list[dict]) -> list[dict]:
    return [trim(spec) for spec in specs] if getattr(app, "_request_mode", None) == "small" else specs


def _sentence(value: str) -> str:
    return re.split(r"(?<=[.!?])\s", value.strip(), maxsplit=1)[0][:160]


def trim(spec: dict) -> dict:
    """A tool description and each argument's cut to the first sentence, for a small window."""
    out = copy.deepcopy(spec)
    function = out.get("function", {})
    if function.get("description"):
        function["description"] = _sentence(function["description"])
    for prop in (function.get("parameters", {}).get("properties") or {}).values():
        if isinstance(prop, dict) and prop.get("description"):
            prop["description"] = _sentence(prop["description"])
    return out
