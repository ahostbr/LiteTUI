"""LiteTUI — a terminal chat client and agent harness for a local LM Studio model."""

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from litetui import old_console
from litetui import settings_runtime
from litetui import win32_input, restart_checkpoint
from litetui import convo_settings as convo_settings_mod

# Textual reads Windows INPUT_RECORDs on its own thread. Install our narrow
# ConPTY structural-modifier filter before any app/driver instance is built.
win32_input.install()
from litetui import harness as harness_mod
from litetui import approval_relay
from litetui import second_instance
from litetui import vram_dialog
from dataclasses import dataclass, fields as fields_of, is_dataclass, replace
from functools import partial

from litetui import settings as settings_mod
from litetui.settings import Settings
from litetui import side_panel
from textual.app import ScreenStackError, UnknownModeError

from litetui.side_panel import await_subtree_composed, present_dialog, show_dialog

from litetui import llm_backend
from litetui import model_residency, model_transport
from litetui import last_used, litebench_mode, window_offer
from litetui import paths
from litetui import tasks as tasks_mod
from litetui import prompt_compiler
from litetui import runtime_log, spawner_errors
from litetui import first_order, owner_mode
from litetui.friendly_errors import present
from litetui.conversation import (
    CONVO_SEED_FILES,
    TRANSCRIPT_NAME,
    ConversationRepository,
)
from litetui import ttyguard, hook_host
from litetui import mcp_client
from litetui import sanitize
from litetui.fmt import fmt_dur
from litetui.turnstats import format_turn_stop_line

# 🔴 RE-EXPORT, NOT JUST AN IMPORT. These nine helpers and one constant were
# defined here until T070 step O0 moved them to `textfmt`. They are imported
# back because callers reach them THROUGH THIS MODULE — tests do
# `from litetui.app import render_progress, tool_display_parts` and
# `app_mod.tps_text`, with 24 outside references to `render_progress` alone.
# Dropping the names here would have been a rename dressed as a refactor.
# ⚠️ So this move reduces app.py's LINE COUNT and nothing else: the API surface
# is unchanged and every name is still reachable at `litetui.app.<name>`.
from litetui.textfmt import (  # noqa: F401  (re-exported for existing callers)
    TOOL_NAME_DEFAULT,
    _markdown_to_text,
    is_reliable_rate_sample,
    load_prompt,
    memory_prompt,
    midturn_action,
    reading_text,
    render_progress,
    thinking_header_text,
    tool_denied,
    tool_display_parts,
    profile_text,
    tps_text,
)
# 🔴 RE-EXPORT, same reason as `textfmt` above. Every widget below is used
# inside this file AND reached from tests as `from litetui.app import ToolMessage`
# / `app_mod.CompactionCard` — 16 outside references to ToolMessage alone, 13 to
# ThinkingBlock. The re-export is what makes O0 a move instead of a break.
# ⚠️ It buys a shorter app.py and nothing else: same API surface, same method
# count on LiteTUI, same plugin reach-through.
from litetui.now_card import NowCard
from litetui.tool_advert import ToolAdvert
from litetui.widgets import (  # noqa: F401  (re-exported for existing callers)
    AnswerBody,
    AssistantMessage,
    CancelToolButton,
    PauseButton,
    MicButton,
    ChatMessage,
    UserMessage,
    Completion,
    CompactionCard,
    ConfirmStop,
    ConfirmStopBody,
    ContextFooter,
    FoldBlock,
    LiteTUICommands,
    PromptInput,
    SkillAutocomplete,
    ThinkingBlock,
    ThinkingHeader,
    ToolMessage,
    _at_bottom,
    _FoldHeader,
    _mark_delivered,
    one_line,
)
# O2: nine stateless helpers now live in `appsvc`. They take `app` as their
# first parameter because they still READ app state — the coupling is visible
# in the signature instead of hidden behind `self`. LiteTUI loses nine methods;
# plugin reach-through and the shared-state knot are unchanged.
from litetui import appsvc
from litetui import scheduler as sched_mod
from litetui import tool_context
from litetui import data_home, seat_authority, tool_policy
from litetui import egress_guard, egress_policy
from litetui.turn_engine import (TurnEngine, side_call_reasoning_effort, unusable_tool_call_result,
                                 with_valid_tool_arguments)
from litetui import thinking_probe
from litetui import themes as themes_mod
from litetui.colorpicker import ColorPickerScreen  # noqa: F401 — CSS binds by class name
from litetui import plain_start
from litetui import tool_approval
from litetui.tool_approval import ToolApprovalBody, ToolApprovalScreen
from litetui import skills as skills_mod
from litetui import plugins as plugins_mod

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import (
    Button, Footer, Header, Input, OptionList, Static, )
from textual.widgets.option_list import Option
from textual.worker import WorkerState
from textual import work, on
import httpx
from openai import AsyncOpenAI
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text
from litetui import cron as cron_mod
from litetui import litesuite_footer
from litetui import turnstats


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
MAX_IMAGE_DIM = 1536



#: Marks an already-injected store block inside the system message. The marker
#: is the ONLY state: it is persisted with the message, so /resume keeps its
#: snapshot, and anything that rewrites message 0 (Ctrl+T, plan mode, /new,
#: compaction) drops it and thereby asks for a fresh one. Defined once, in appsvc.
STORE_HEADER = appsvc.STORE_HEADER


# LM Studio's accepted set, read out of its own 400 body rather than the docs
# (which omit reasoning_effort entirely):
#   Invalid 'reasoning_effort' value: 'x'. Supported values: none, minimal,
#   low, medium, high, xhigh.

# 🔴 A LEVEL THIS SERVER ACCEPTS IS NOT A LEVEL THE LOADED MODEL ACCEPTS, AND THE
# DIFFERENCE IS SILENT. The set above came from LM Studio's generic 400 body. A
# model loaded as a VIRTUAL MODEL carries its OWN narrower set, and a value
# outside it is DROPPED with a 200 rather than refused with a 400. Measured
# 2026-08-19 in LM Studio's own log while this app sent reasoning_effort=none:
#
#   Reasoning setting 'off' is not a valid option for reasoning level field
#   'ext.virtualModel.customField.qwen.qwen3.827b.reasoningEffort'.
#   Valid options are: xhigh, medium, low. Skipping this field.
#
# "Skipping this field" is the whole problem: the request succeeds, so `/think
# off` reports success, and the model then reasons at the SERVER DEFAULT (xhigh)
# -- the most expensive setting there is, on the box with the least context to
# spare, precisely when the user asked for the least.
#
# /api/v0/models does not expose the field, so this cannot be validated up
# front. It IS detectable in band, which is what _warn_reasoning_ignored does:
# if the user asked for `off` and a reasoning trace arrives anyway, the field
# was dropped. Detect the MECHANISM (a trace exists), never the string.
LEAST_THINKING_FALLBACK = "low"

#: T1398 (Prefix 5c1db80f): how long a model whose effort scale could not be read is not asked again.
EFFORT_SCALE_MISS_TTL = 60.0

# How many trailing messages /compact keeps verbatim after the summary.
COMPACT_KEEP_RECENT = 4

# How many tool round-trips /compact may take while persisting to the store.
COMPACT_MAX_TOOL_ITERS = 8

# How long a COMPACTION waits for a model that is still loading before giving
# up. The backend's own ceiling is llm_backend.LOAD_TIMEOUT_S = 300s, which is
# right for a turn someone is watching and wrong here: a compaction holds the
# exclusive chat group, so the user's next message queues behind it for as long
# as it waits. A real model load takes far longer than this bound, so the short
# value is deliberate — "not now, try again after the next turn", not a race we
# are hoping to win. The turn path keeps the full 300s on purpose.
COMPACT_READY_TIMEOUT_S = 10

# How often a CONTINUOUS glass-box channel may fire. thinking and output arrive
# once per token and their intensity is tok/s, which cannot meaningfully change
# between two tokens — so emitting per token floods an observer to tell it the
# same thing hundreds of times. Discrete channels (a tool call, a store write, a
# ledger) are never throttled: dropping one loses the event itself.
GLASSBOX_MIN_INTERVAL_S = 0.2

# Loaded from prompts/compact.md — edit the FILE; it is read at import.
COMPACT_PROMPT = load_prompt("compact")
# The post-compaction ping. User role on purpose: it is the nudge that says
# "keep going", and the standing-by exit is what keeps the model from
# inventing a task to resume when there was none - a ping without an exit
# would cost a full turn every time someone compacted just to free context.
WAKE_AFTER_COMPACT = load_prompt("wake-after-compact")
# Auto-continue after a thinking-only round (Ryan, 2026-12-04: "we need to add a thinking stop without a
# reponse automatic continue to litetui"). A round whose stream carried reasoning and then ended with no
# answer text and no tool call used to end the turn silently; the loop now sends one of these, user role
# like the wake ping, at most AUTO_CONTINUE_MAX times in a row (`settings.auto_continue_after_thinking`).
AUTO_CONTINUE_MAX = 2
AUTO_CONTINUE_STOPPED = ("You stopped after thinking, without an answer or a tool call. Continue: give your "
                         "answer, or make the tool call you were about to make.")
AUTO_CONTINUE_LENGTH = ("Your reply hit the output limit while you were still thinking. Continue from where you "
                        "were and keep the rest of the thinking short: give your answer or make the tool call.")



# ════════════════════════════════════════════════════════════════
# Agent tools (pi-style): bash, read, write, web_fetch
# Limits mirror pi's defaults (2000 lines / 50KB).
# ════════════════════════════════════════════════════════════════

# Fallback only. The live value is self.settings.tool_iterations, editable in
# /settings; env LM_TOOL_ITERS still wins over both (see settings.ENV_OVERRIDES).
# This constant remains so module-level users and tests keep a sane number.
TOOL_MAX_ITERATIONS = int(os.environ.get("LM_TOOL_ITERS", "48"))






























# The launch wordmark. Module-level so a test can assert on it without a running
# app, and so the art is not buried inside a method body.
LITETUI_SPLASH = (
    "\n"
    "  \u2588\u2588     \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588  \u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588\n"
    "  \u2588\u2588       \u2588\u2588     \u2588\u2588   \u2588\u2588       \u2588\u2588   \u2588\u2588  \u2588\u2588   \u2588\u2588  \n"
    "  \u2588\u2588       \u2588\u2588     \u2588\u2588   \u2588\u2588\u2588\u2588\u2588    \u2588\u2588   \u2588\u2588  \u2588\u2588   \u2588\u2588  \n"
    "  \u2588\u2588       \u2588\u2588     \u2588\u2588   \u2588\u2588       \u2588\u2588   \u2588\u2588  \u2588\u2588   \u2588\u2588  \n"
    "  \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588   \u2588\u2588   \u2588\u2588\u2588\u2588\u2588\u2588   \u2588\u2588   \u2588\u2588\u2588\u2588\u2588\u2588 \u2588\u2588\u2588\u2588\u2588\u2588\n"
    # \ud83d\udd34 THE BANNER USED TO READ "LM Studio + llama.cpp" (T861). It named a
    # backend SET that reality outgrew: NInfer and Codex both shipped after it
    # was written, and nothing updates a string literal. Same defect as the
    # header map two hundred lines below, in the same file, found only because
    # the header sent someone looking.
    #
    #     THE SITE YOU CAN SEE IS NEVER THE ONLY ONE.
    #
    # It does not enumerate now. `/backend` renders the live list, which cannot
    # fall behind because it IS the registry.
    "      a self-evolving, open-source TUI in pure Python \u00b7 /backend to choose an engine \u00b7 /help\n"
)


#: The tool card's colours when no theme is reachable -- the values that were
#: hardcoded in this function before `tool-text` became a theme token. Kept as
#: the default so the pure function stays callable with no app and no theme.
























#: What every tool returns while the tools toggle is OFF, and the note that
#: replaces the tools prompt section. One string each, in one place, because
#: the model reads both and they must not drift apart.
#:
#: Both name the REAL controls, verified rather than invented: Ctrl+T is what
#: the app's own toggle message advertises (`action_toggle_tools`), and the
#: switch is `settings_screen.py:308`, labelled "Tools enabled" on the
#: "Agent loop" tab. A refusal that sends the user somewhere that does not
#: exist is worse than no refusal at all.
#:
#: 🔴 THE REFUSAL HALF NOW LIVES IN `prompts/tool-denied.md`, section
#: `## tools-off`, reached through `textfmt.tool_denied("tools-off", app=self)` — one
#: file holding every refusal LiteTUI hands the model. The constant that used
#: to sit here is still the FLOOR (`textfmt.TOOL_DENIED_FALLBACK`), used when
#: the file is missing or an edit breaks the section, so a refusal survives
#: its own source being broken.
#:
#: ⚠️ TOOLS_DISABLED_PROMPT below DID NOT MOVE, deliberately: it is a SYSTEM
#: PROMPT section, not a refusal, and it is composed at turn start rather than
#: returned in place of a tool result. Migrating it is a separate question and
#: has not been asked — the drift warning above is why it is flagged here
#: rather than moved quietly.
TOOLS_DISABLED_PROMPT = (
    "\nTOOLS ARE ADVERTISED BUT DISABLED. The schemas are offered so "
    "that a tool call is a real call rather than text you type out; every one "
    "of them will be refused without running. If you need a tool, call it "
    "normally, read the refusal, and tell the user that tools are off in "
    "LiteTUI and only they can enable them (Ctrl+T, or Settings -> Agent loop "
    "-> Tools enabled). Never write tool-call syntax into your reply as "
    "prose." "\n"
)


# ── T137: plain-words error surface ────────────────────────────────
# The user-facing line names WHAT seems wrong and WHAT to do, in one or two
# sentences. No URLs, no WinError codes, no exception reprs — the raw detail
# goes beside it into runtime_log.record_error (runtime-errors.log), never
# into chat. These helpers are the ONLY place that decides what a backend
# failure says out loud; every site in this file routes through them.


def _connection_family(exc: BaseException) -> bool:
    """True when the exception chain is a dead or unreachable server, not a
    protocol or content error.

    Two passes, deliberately ordered:
      1. DEFINITIVE — walk __cause__/__context__ (and URLError.reason, which
         holds the OS error as an attribute rather than a cause) looking for
         ConnectionError/TimeoutError subclasses. This is what catches the
         BackendError-wrapped-URLError case, because llm_backend raises with
         `from e`. A SUPPRESSED context (`raise ... from None`) is never
         walked: it is hidden on purpose — our own wait_for bound expiring
         behind a 'still loading' refusal must not read as a dead server.
      2. TEXTUAL — openai.APIConnectionError may carry no OS-level cause at
         all (its message can be a bare "Connection error."), so sniff the
         text of NON-BackendError exceptions only: a cleaned backend message
         that merely mentions "timeout" must never be misread as a dead
         server.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, (ConnectionError, TimeoutError)):
            return True
        reason = getattr(cur, "reason", None)   # URLError wraps the OS error here
        if isinstance(reason, BaseException):
            stack.append(reason)
        # Walk the DECLARED cause always; the implicit context only when
        # it was not suppressed. `raise ... from None` hides its context on
        # purpose (e.g. wait_for's TimeoutError behind our own bound), and a
        # hidden context is an implementation detail, not this failure's why.
        if cur.__cause__ is not None:
            stack.append(cur.__cause__)
        elif not cur.__suppress_context__ and cur.__context__ is not None:
            stack.append(cur.__context__)
    # 3. A STATUS CODE PROVES THE SERVER ANSWERED, so it is definitively not
    #    a connection failure and the textual sniff below must not see it.
    #
    #    THE SNIFF IS A HEURISTIC OVER PROSE AND THE ENGINE'S PROSE COLLIDES
    #    WITH IT. `refused`, `timed out` and `timeout` are all ordinary words
    #    in a 400 body: `request_queue_timeout` is in NInfer's own error table
    #    (ninfer_backend.NINFER_ERROR_ACTION) and its sentence says the engine
    #    'did not admit the request in time'. Without this guard that answer
    #    reads as 'The model server seems closed', which tells the user to
    #    restart an engine that is up and replying.
    #
    #        A HEURISTIC MUST NOT OUTRANK A FACT. status_code is present only
    #        when a response came back; APIConnectionError carries none.
    if isinstance(getattr(exc, "status_code", None), int):
        return False
    if not isinstance(exc, llm_backend.BackendError):
        text = str(exc).lower()
        needles = ("winerror 10061", "refused", "timed out", "timeout",
                   "connection error")
        return any(needle in text for needle in needles)
    return False


def _backend_remedy(backend) -> str:
    """What this backend says to do when it cannot be reached (T862).

    `llm_backend.backend_hint` is the backend layer's own answer — a module
    app.py already imports, so no plugin module crosses the re-accretion
    boundary (T889). It never raises: the hint is read by getattr and a
    raising hint falls back to today's words, so a message can never be the
    thing that fails (the lesson from T858).
    """
    return llm_backend.backend_hint(backend)


def _plain_backend_error(e: BaseException, backend: object | None = None) -> str:
    """The words the user reads when a backend call fails.

    Order matters and is deliberate:
      1. connection family FIRST — llm_backend wraps URLError into a
         BackendError `from e`, so checking BackendError first would hide the
         "server seems closed" copy behind the wrapper's message;
      2. BackendError — its message was cleaned at source (T137);
      3. anything else gets one plain sentence, never a repr.
    """
    # 🔴 `backend` IS THE OBJECT NOW, NOT ITS NAME (T862), because the fallback
    # below has to ASK it what to do. The one-line normalisation keeps the
    # fourteen existing call sites — and the arms that pass a bare "ninfer" —
    # working unchanged; a caller with only a name gets the generic sentence,
    # which is exactly what it could offer before.
    backend_name = getattr(backend, "name", backend)

    # The backend's own words first: a Cline refusal arrives as an openai
    # error (an in-stream event, or the Free tier's request guard wrapped as a
    # connection error), and only the backend knows what it means.
    sentence = getattr(backend, "error_sentence", None)
    if callable(sentence):
        try:
            said = sentence(e)
        except Exception:  # noqa: BLE001 - a message must never fail a turn
            said = None
        if said:
            return said

    # The server went away while the answer was streaming: httpx raises it raw.
    if isinstance(e, httpx.RemoteProtocolError):
        local = {"lmstudio": "LM Studio", "llamacpp": "The llama.cpp server"}.get(backend_name)
        if local:
            return f"{local} closed the connection in the middle of the answer. Start it again, then send."
        return "The connection closed in the middle of the answer. Send your message again."

    if _connection_family(e):
        if backend_name == "lmstudio":
            return "LM Studio Seems Closed. Switch Backends Or Start LM Studio."
        if backend_name == "llamacpp":
            return ("The llama.cpp server seems closed — start it, or switch "
                    "backends (/backend).")
        # 🔴 THE SIXTH SITE, AND IT PASSED THE T861 TEST (T862). Its default —
        # "The model server seems closed — start it, or check /backend." —
        # names NO specific backend, so the T861 discriminator ("does the
        # default name a member it cannot know?") correctly cleared it and I
        # left it. It fails the OTHER test: on NInfer with no engine, "start
        # it" is not a step the user can take and /backend is the wrong
        # surface. The remedy is /model then /engine start.
        #
        #     TWO DEFECT CLASSES CAN LIVE AT ONE SITE, AND A SITE CAN PASS ONE
        #     TEST WHILE FAILING THE OTHER. "Does the default name a member it
        #     cannot know?" and "is the remedy ACTIONABLE IN THE STATE THAT
        #     PRODUCED IT?" are different questions about the same line.
        #
        # Found by DRIVING it, not by reading it: a card closed on reasoning
        # stays closed on the reasoning.
        remedy = _backend_remedy(backend)
        if remedy and remedy != "try /reconnect":
            return f"The model server seems closed — {remedy}"
        return "The model server seems closed — start it, or check /backend."
    if isinstance(e, llm_backend.BackendError):
        return str(e)
    # THE ENGINE'S OWN REASON, WHICH USED TO DIE HERE (T824).
    # An error the ENGINE raises mid-stream arrives as an `openai`
    # exception, NOT a BackendError: `_get_json`'s table only covers the
    # control-plane calls LiteTUI makes itself. So every engine 400 fell
    # through to the sentence below, and the user's `view_image` on a
    # no-vision artifact read as 'Something went wrong talking to the
    # model server.'
    #
    #     I NAMED THIS GAP IN T806's OWN COMMIT BODY -- 'errors raised by
    #     the OpenAI CLIENT during streaming are not BackendErrors and
    #     carry their body elsewhere, so the table does not reach those'
    #     -- and then left it open. A DOCUMENTED DEFECT IS NOT A HANDLED
    #     DEFECT.
    #
    # MEASURED, NOT GUESSED: on openai 2.26.0 `APIError.__init__` stores
    # `body` verbatim and derives code/param/type from it when it is a
    # dict; `APIStatusError` adds `status_code`. `ninfer_error_sentence`
    # already reads both the top-level and error-nested shapes, so the
    # body goes to the code that owns the table rather than growing a
    # second one.
    body = getattr(e, "body", None)
    if body is not None:
        try:
            from litetui.ninfer_backend import ninfer_error_sentence
        except Exception:  # noqa: BLE001 - a message must never fail a turn
            pass
        else:
            sentence = ninfer_error_sentence(body, "")
            if sentence:
                return sentence
    # A status with no code we recognise: say the status rather than
    # nothing. '400' tells a reader it was REFUSED, not dropped.
    status = getattr(e, "status_code", None)
    if isinstance(status, int):
        detail = _detail_sentence(getattr(e, "message", ""))
        return (f"the model server refused the request (HTTP {status})"
                + (f": {detail}" if detail else "."))
    return "Something went wrong talking to the model server."


def _first_sentence(raw: object) -> str:
    """The first sentence of a trace, one line, for a card that has no answer."""
    text = " ".join(str(raw or "").split())
    m = re.match(r"(.+?[.!?])(?:\s|$)", text)
    return (m.group(1) if m else text).strip()


def _first_line(answer: str) -> str:
    """A card's own title when it brought no <recap> (T1433): its first line of prose outside any
    code fence, with heading/quote/bullet markers and emphasis or code marks taken off."""
    fenced = False
    for line in str(answer or "").splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        line = re.sub(r"\*\*|__|`", "", line.lstrip("#>*-+ ")).strip()
        if line and not fenced:
            return line
    return ""


def _detail_sentence(raw: object, *, limit: int = 200) -> str:
    """The server's detail as one line of PROSE, never as markup.

    THE USER, 2026-09-18, on the compaction failure that printed a whole error
    page into the chat: *"that error doesnt tell you that in any meaninful
    way ... i know because i wrote the app ... endusers wont"*.

    A local model server answers a refused request with an HTML error
    document, and `APIStatusError.message` carries it verbatim - so the one
    useful token ("Internal Server Error") arrived wrapped in forty lines of
    DOCTYPE, head, meta and body that pushed the status line off screen. The
    markup is not detail; it is the absence of detail, formatted.

    Tags out, whitespace collapsed, capped. A server that answers in plain
    text is unaffected: nothing here matches, and the string is returned as
    it arrived.
    """
    detail = str(raw or "").strip()
    if not detail:
        return ""
    if detail[:1] == "<" or "<!DOCTYPE" in detail[:200].upper() or "</" in detail:
        detail = re.sub(r"<[^>]*>", " ", detail)
        detail = re.sub(r"\s+", " ", detail).strip()
    if len(detail) > limit:
        detail = detail[: limit - 1].rstrip() + "…"
    return detail


def _media_refused_for_good(e: object) -> bool:
    """True when the engine will refuse this media for the life of the process.

    ninfer/docs/serving.md:49 is explicit: 'A later request cannot enable a
    capability omitted at startup.' So a part rejected with `vision_disabled`
    can never succeed here, however many times it is resent.

    NARROW ON PURPOSE. `media_budget_exceeded` and `request_too_large` are
    about SIZE, and a smaller image would go through, so stubbing those would
    destroy content the user could still have used. Only the capability
    refusal is permanent, so only it earns a stub.
    """
    try:
        from litetui.ninfer_backend import classify_ninfer_error
    except Exception:  # noqa: BLE001 - never fail a turn over a message
        return False
    code, _action = classify_ninfer_error(getattr(e, "body", None))
    return code == "vision_disabled"


def _context_exceeded(e: BaseException) -> bool:
    """True when the engine itself refused the prompt as longer than its context.

    REACTIVE, like `max_tokens_hint`: nothing estimates a prompt size, the server's own
    `context_length_exceeded` is the only evidence read.
    """
    try:
        from litetui.ninfer_backend import classify_ninfer_error
    except Exception:  # noqa: BLE001 - never fail a compaction over a message
        return False
    code, _action = classify_ninfer_error(getattr(e, "body", None))
    return code == "context_length_exceeded"


#: T1460: the marker _compact_body prepends to a compaction summary. The
#: previous-summary extractor keys on it, so the pair construction and the
#: extractor MUST agree — one constant, both users.
SUMMARY_MARKER = "[Summary of earlier conversation, which has been compacted away]"


def _compaction_delta(pct: int) -> str:
    """THE one signed-percent formatter for every compaction channel (card,
    ledger, system line, screen-clear note). A toy conversation can GROW
    under compaction (summary + kept pairs outweigh a tiny history), and a
    hardcoded minus then prints a double minus and lies about the direction
    -- the T1460 merge commit called the artifact out ("- -5%"). Shrink is
    U+2212; growth is +."""
    return f"\u2212{pct}%" if pct >= 0 else f"+{-pct}%"

#: T1460: the per-slice request prompt for chunked map-reduce compaction. Each
#: slice request is one short call, far from the window; this is what it must
#: capture, because the slice summary is all the merge pass will see of it.
SLICE_PROMPT = (
    "You are summarising ONE SLICE of a long conversation that is being compacted. "
    "The slice below is raw history text. Capture everything a successor would need, "
    "because this summary is all it will ever see of this slice:\n"
    "- the task and the state of work at this point\n"
    "- decisions made and the reasons, and whose call each was\n"
    "- exact paths, names, numbers, commands, identifiers\n"
    "- what was tried and the result; what is open or owed\n"
    "- corrections given, and the reason for each\n"
    "Plain text or short markdown. No preamble, no continuation of the work. If the "
    "slice opens with a previous compaction summary, carry it forward inside yours."
)

#: T1460: what stands in for the raw head in a chunked merge request — in chunk
#: mode the raw history never goes in a request; that is the entire point.
CHUNK_CONTEXT_PREFIX = (
    "[The history being compacted is larger than one safe summarisation pass, so it "
    "was split into slices and each slice was summarised separately. The slice "
    "summaries below are, in order, your only view of that history. Merge them into "
    "the structured summary you are asked for.]"
)


def _decode_rate(timings: object) -> float | None:
    """The engine's own decode rate, when the chunk carries one (T806).

    🔴 BACKEND-AGNOSTIC BY CONSTRUCTION, WHICH IS THE WHOLE INSTRUCTION.
    THE USER, 12:1x: *"agents have seem to try to rebuild every system for every
    backend over and again ... were writing the same code to do the same thing
    in a slightly different way over and over for each backend."*

    `timings` is llama.cpp's object and both engines emit it, so there is no
    `if backend == "ninfer"` here and none is needed: an engine that reports a
    rate gets it published, one that does not keeps LiteTUI's own arithmetic.

    ⬜ LAZY IMPORT, like `oauth_backend` in the factory: a broken NInfer install
    must not stop the app booting, and this runs on the LAST chunk of a turn
    rather than at import time.
    """
    if timings is None:
        return None
    try:
        from litetui.ninfer_backend import decode_rate_from_timings
    except Exception:  # noqa: BLE001 - a status figure must never fail a turn
        return None
    return decode_rate_from_timings(timings)


# T806 — NO `_ninfer_error_text` HELPER HERE, AND ITS ABSENCE IS THE DESIGN.
#
# The card asked for `ninfer_error_sentence` at the three `_ensure_chat_ready`
# sites. I wrote the helper, then found it had no caller — the mapping ALREADY
# reaches the user one layer down: `ninfer_backend._get_json` turns the engine's
# `code` into a sentence AT THE SOURCE and raises a `BackendError` carrying it,
# and `_plain_backend_error` above returns a BackendError's message verbatim
# (T137: "its message was cleaned at source").
#
#     A FUNCTION NOTHING CALLS IS DEAD CODE, NOT COVERAGE. Shipping it would
#     have looked like the wiring was done while every error took the other path.
#
# ⚠️ ONE GAP, NAMED RATHER THAN PAPERED OVER: errors raised by the OpenAI CLIENT
# during streaming are not BackendErrors and carry their body elsewhere, so the
# code table does not reach those. That needs the client's exception shape
# measured, not guessed.


def key_label(key: str) -> str:
    """A Textual key name as a human reads it: "ctrl+p" -> "Ctrl+P"."""
    if not key:
        return ""
    return "+".join(
        part.capitalize() if len(part) > 1 else part.upper()
        for part in key.split("+")
    )


class ChatLog(VerticalScroll):
    """Conversation viewport; following is controlled only by the explicit lock."""

    def watch_virtual_size(self, old_size, new_size):
        if self.is_mounted:
            self.app._scroll_down()

    def on_resize(self):
        self.app._scroll_down()


#: Seconds the inbox monitor waits before registering, to let _connect settle so
#: the model is known. Module-level so a mounted test can drive the worker to its
#: (wrapped, idle) poll phase quickly instead of blocking the suite on real time;
#: production keeps the full settle.
_INBOX_SETTLE_S = 2.0
#: T0124: pauses before each retry of a started MCP server that listed no tools.
MCP_RETRY_DELAYS = (5.0, 15.0, 45.0)


def _sync_seat_resolution(app) -> None:
    """T1025: the seat reports what THIS process resolved -- the model the next
    request goes to and the thinking level it carries (the same expression the rpc
    `ready` event reports) -- never what the convo file or a launch flag said.
    Four sources disagree on a resumed seat (T1027); only this one is what runs."""
    app.seat.model = app.model_id or "unknown"
    # T1043 (Dijkstra E1): the effort the request SENDS, /modelcfg override
    # included -- one function with the fleet floor's own judgement.
    app.seat.thinking_level = seat_authority.effective_thinking(app)
    # T1027: and the ENGINE it resolved -- a seat asked for local that the pin
    # put on codex read as ungoverned without it (Carmack8 d3c3d40c).
    app.seat.backend = getattr(getattr(app, "backend", None), "name", None)


def _no_model_words(backend: str) -> str:
    """What to tell a seat whose backend has no chosen model (engine backends pick their one served model themselves)."""
    if backend in llm_backend.ENGINE_BACKENDS:
        return (f'Nothing is serving on {backend} yet. /engine start serves the chosen model, and the seat '
                f'picks it up by itself; /model here chooses which artifact or config to serve.')
    return f'No model chosen for {backend}. Use /model to choose one (start its engine first if it lists none).'


class LiteTUI(App):
    """TUI chat client for LM Studio."""

    TITLE = "LiteTUI"
    SUB_TITLE = "Connecting..."

    # Below 80 columns the screen carries `-narrow` and the chat cards drop
    # their bubble indents (see `.-narrow` in CSS). T1048.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (80, "-wide")]

    # Our registry owns all palette rows, including Theme (delegated to
    # Textual's existing action_change_theme). No duplicate stock provider.
    COMMANDS = {LiteTUICommands}

    CSS = """
    Screen {
        background: $surface-darken-1;
        layers: base overlay;
    }

    /* The old console window: Textual draws the selected tab's name see-through there. */
    Tabs:ansi .-active {
        color: ansi_bright_white;
        background: ansi_blue;
        text-style: bold;
    }

    .cancel-tool {
        /* In the flow, directly under its tool. .tool-msg is `margin: 0 2;
           padding: 0 2;` and the elapsed line is indented two more, so 4
           lands the control under the timer rather than under the margin. */
        margin: 0 0 0 4;
        width: auto;
        height: 1;
        display: none;
        background: $error 40%;
        color: $text;
    }

    .cancel-tool:hover {
        background: $error 70%;
    }

    .cancel-tool.visible {
        display: block;
    }

    #skill-ac {
        display: none;
        height: auto;
        max-height: 12;
        margin: 0 2;
        border: round $primary;
        background: $surface;
    }

    #skill-ac-list {
        height: auto;
        max-height: 10;
        scrollbar-size: 1 1;
        background: $surface;
    }

    #chat-log {
        /* 100%, NOT the inherited 1fr (T1048). Textual's vertical layout
           resolves a child's fr WIDTH against the screen minus the LARGEST
           horizontal margin of any sibling (layouts/vertical.py resolve_margin),
           so PromptBox's `margin: 0 1` cost the log 2 dead columns on the
           right at every width (measured: log 43 wide in a 45-column screen).
           A percentage resolves against the container minus the widget's OWN
           margin, so PromptBox carries `width: 100%` for the same reason:
           while #skill-ac (`margin: 0 2`) is open it would lose 2 more. */
        width: 100%;
        height: 1fr;
        padding: 1 1;
        scrollbar-size: 1 1;
    }

    .user-msg {
        /* 🔴 `height: auto` OR THE BUBBLE EATS THE VIEWPORT. `UserMessage` is a
           Vertical, and Textual's Vertical defaults to `height: 1fr` — so one
           line of "hey buddy" rendered as a full-screen slab of background
           with the text stranded at the top. `.assistant-msg` below has always
           carried this line; `.user-msg` never did, which is why only the user
           side showed it, and why a QUEUED bubble (mounted while the log still
           has free rows to give away) looked completely empty.
           the user, 2026-09-18: "queue message broken". */
        height: auto;
        background: $primary-darken-3;
        color: $text;
        margin: 1 2 0 8;
        padding: 1 2;
        border: round $primary;
        border-title-color: $primary-lighten-2;
        border-title-align: left;
    }

    .user-msg.collapsed > * {
        display: none;
    }

    .user-msg.collapsed {
        padding: 0 2;
    }

    .assistant-msg {
        height: auto;
        background: $surface;
        color: $text;
        margin: 1 8 0 2;
        padding: 1 2;
        border: round $success-darken-2;
        border-title-color: $success;
        border-title-align: left;
    }

    /* Folded card. The children are hidden, NOT the card: hiding the card
       would take the border with it, and the border is where the header
       lives. Vertical padding goes to zero in the same rule or the fold
       still costs two blank rows, which reads as a rendering bug rather
       than a collapsed card. Textual 8.0.2 has no :not(), so this is a
       positive `collapsed` class instead of the .expanded shape the
       thinking block uses. */
    .assistant-msg.collapsed > * {
        display: none;
    }

    .assistant-msg.collapsed {
        padding: 0 2;
    }

    .turn-stop-line {
        height: auto;
        color: $text-muted;
        text-style: italic;
        margin-top: 1;
    }

    .system-msg {
        color: $text-muted;
        text-style: italic;
        text-align: center;
        margin: 0 4;
    }

    .thinking-block {
        height: auto;
        margin-bottom: 1;
        border: dashed $thinking-box;
    }

    .thinking-header {
        /* The LABEL is text, so it follows $thinking-text, not the frame.
           It shipped following $thinking-box for one turn on the theory that
           header+border are one "frame" identity -- but a row named
           thinking-text that leaves the visible word "Thinking" untouched
           reads as a control that does nothing, and that is the exact class
           of defect this repo keeps re-finding. $thinking-box now means the
           border, and only the border. */
        color: $thinking-text;
        text-style: bold;
        padding: 0 1;
    }

    .thinking-header:hover {
        background: $warning-darken-3;
    }

    .thinking-body {
        display: none;
        height: auto;
        max-height: 10;
        scrollbar-size: 1 1;
        padding: 0 1;
        color: $thinking-text;
    }

    .thinking-block.expanded .thinking-body {
        display: block;
    }

    .compact-profile NowCard { display: block; }
    .compact-profile .tool-msg.compact-tool.compact-folded { margin: 0; height: 1; }
    .compact-profile .tool-msg.compact-tool.compact-folded .thinking-header { padding: 0; height: 1; }
    .compact-profile .thinking-block.compact-folded { margin-bottom: 0; height: 1; border: none; }
    .compact-profile .thinking-block.compact-folded .thinking-header { padding: 0; height: 1; }

    .tool-msg {
        height: auto;
        margin: 0 2;
        background: $surface-darken-2;
    }

    .tool-msg .thinking-header {
        color: $tool-text;
    }

    .tool-body {
        display: none;
        height: auto;
        max-height: 12;
        scrollbar-size: 1 1;
        padding: 0 2 1 2;
        color: $text-muted;
    }

    .tool-msg.expanded .tool-body {
        display: block;
    }

    /* NARROW: below 80 columns (HORIZONTAL_BREAKPOINTS), T1048. The 8-cell
       bubble indents and 2-cell padding above are sized for a wide terminal;
       at 45 columns they left the answer 24 columns of text (measured,
       .scratch/t1048/capture.py). Here every card spans the log, and the
       log's edges line up with the prompt box: 1 cell left, the scrollbar
       gutter right, reserved so the edge does not jump when a scrollbar
       appears. FULL SHORTHANDS, NOT LONGHANDS: in Textual a `margin-left`
       in one rule resets that rule's other three edges to 0 (styles builder
       `_process_space_partial` starts from (0,0,0,0)), so a longhand here
       silently deleted every card's top margin and vertical padding. The
       folded cards therefore need their own narrow rule. Who is speaking
       stays readable from fill, border colour and title, not the indent.
       the user, 2026-09-26: "thers a large gap to the right of the messages". */
    .-narrow #chat-log {
        padding: 1 0 1 1;
        scrollbar-gutter: stable;
    }

    .-narrow .user-msg, .-narrow .assistant-msg {
        margin: 1 0 0 0;
        padding: 1 1;
    }

    .-narrow .user-msg.collapsed, .-narrow .assistant-msg.collapsed {
        padding: 0 1;
    }

    .-narrow .tool-msg {
        margin: 0;
    }

    .-narrow .tool-body {
        padding: 0 1 1 1;
    }

    .-narrow .cancel-tool {
        /* Still under the timer: tool margin 0 + tool-body padding 1. */
        margin: 0 0 0 1;
    }

    .-narrow .system-msg {
        margin: 0 1;
    }

    #image-indicator {
        height: auto;
        display: none;
        padding: 0 2;
        background: $warning-darken-3;
        color: $warning;
    }

    #image-indicator.visible {
        display: block;
    }

    #message-input {
        margin: 0 1 1 1;
    }

    ContextFooter { height: 2; layout: vertical; }
    .footer-first-row, .footer-second-row { height: 1; width: 100%; }
    .ctx-label { height: 1; width: auto; max-width: 100%; overflow: hidden; padding-right: 1; background: $footer-background; }
    .compact-footer-hints { display: none; width: auto; height: 1; }
    .compact-profile .compact-footer-hints { display: block; }
    .footer-hints { width: 1fr; height: 1; overflow: hidden; }
    .compact-profile .footer-hints { display: none; }
    .hide-key-hints .compact-footer-hints, .hide-key-hints .footer-hints { display: none; }
    .permission-label {
        dock: none;
        width: auto;
        height: 1;
        padding-right: 1;
        background: $footer-background;
    }
    .task-manager-toggle {
        dock: none;
        width: auto;
        height: 1;
        padding: 0 1;
        background: $footer-background;
        color: $accent;
    }
    .task-manager-toggle:hover { background: $accent 40%; }
    .footer-meters {
        dock: none;
        width: auto;
        height: 1;
        background: $footer-background;
    }
    .footer-version {
        dock: right;
        width: auto;
        height: 1;
        padding: 0 1;
        background: $footer-background;
        color: $text-muted;
    }
    .pause-button {
        width: auto;
        padding: 0 1;
        background: $footer-background;
        text-style: bold;
    }

    .pause-button:hover {
        background: $error 40%;
    }

    .pause-button.paused {
        background: $error 60%;
        color: $text;
    }

    .mic-button {
        width: auto;
        padding: 0 1;
        background: $footer-background;
        text-style: bold;
    }

    .mic-button:hover {
        background: $accent 40%;
    }

    .mic-button.recording {
        background: $error 70%;
        color: $text;
    }

    /* Every modal centres in the window. SettingsScreen was missing from this
       list and rendered docked to the TOP-LEFT — the rule existed, the new
       screen simply was not in it. */
    ColorPickerScreen {
        align: center middle;
    }

    /* `max-width` binds only in the sidebar strip; the modal is unchanged at a
       flat 54. See #picker-box for the mid-word clip this prevents.

       `overflow-y: auto` for the reason #job-box already carries it: the
       column is title 1 + field 12 + hue 1 + row 3 + the swap control 4 = 21
       rows of content, and a 24-row terminal offers 20. MEASURED, both hosts:
       "SwapButton(id=dialog-swap) rows 22..24 outside Vertical content rows
       2..21". Without this the control is the child that falls off the bottom
       -- the swap button clipping out of existence is precisely the defect
       T222 was written for, arriving by a different route. Scrolling keeps it
       REACHABLE rather than trimming the field to make arithmetic work. */
    #cp-box {
        width: 54;
        max-width: 100%;
        max-height: 100%;
        background: $surface;
        border: solid $primary;
        padding: 1 2;
        overflow-y: auto;
    }

    #cp-title {
        text-style: bold;
        color: $primary;
        margin-bottom: 1;
    }

    #cp-hue {
        margin-top: 1;
    }

    #cp-presets {
        margin-top: 1;
    }

    #cp-row {
        height: 3;
        margin-top: 1;
    }

    #cp-swatch {
        width: 8;
        margin-right: 1;
    }

    #cp-hex {
        width: 12;
    }

    #cp-hint {
        color: $text-muted;
        margin-left: 1;
    }

    ConfirmStop, PickerScreen, HelpScreen, SettingsScreen,
    CalendarScreen, DayScreen, JobScreen {
        align: center middle;
    }

    /* `max-width: 100%` — the sidebar strip caps at 60 columns and this box is
       78, so without it the rows are CLIPPED MID-WORD ("LiteTUI ea"). The flat
       78 stays the basis so the modal is unchanged; the cap only binds when the
       host is narrower. Same fix ToolApprovalBody already carried — this box
       was converted EARLIER and never swept. */
    #picker-box {
        width: 78;
        max-width: 100%;
        max-height: 100%;
        height: auto;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
    }

    #picker-title, #help-title {
        text-style: bold;
        color: $primary-lighten-2;
        padding-bottom: 1;
    }

    #picker-list {
        height: auto;
        /* 19, not 20: the box is height:auto capped at max-height:100%, so when
           the list is long NOTHING shrinks and the LAST child is clipped -- the
           swap button's bottom border fell one row outside the content box.
           title 2 + list 20 + hint 4 + button 3 = 29 into 28 rows of content.
           This cap is the only slack in the column, so it yields the one row.
           ⚠️ It does NOT make the picker safe on a SHORT terminal: at 24 rows
           main ALREADY clips the list and the hint with no button present.
           That is a separate, pre-existing defect -- measured, not inferred. */
        max-height: 19;
        background: $surface;
        border: none;
    }

    #picker-hint, #confirm-sub {
        color: $text-muted;
        padding-top: 1;
    }

    /* ── Settings ─────────────────────────────────────────── */

    /* `max-width` binds only in the 60-column sidebar strip; the modal keeps a
       flat 92. `height: 88%` STAYS HERE: this box is shared by the model panel
       and /settings, and both bodies are `height: 100%`, i.e. transparent to
       the percentage. See #help-box for the case where it has to move. */
    #set-box {
        width: 92;
        max-width: 100%;
        height: 88%;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
    }

    #set-title {
        text-style: bold;
        color: $primary-lighten-2;
    }

    #set-sub {
        color: $text-muted;
        padding-bottom: 1;
    }

    /* The whole point: the body scrolls, so a knob added last is still
       reachable. A settings panel that outgrows the terminal and cannot
       scroll hides exactly the options nobody has tried yet. */
    /* One scroll per TAB PANE now, not one for the whole panel. Each section
       is its own short surface, so nothing pushes another off the bottom.

       `#mc-tabs` is the model panel. It copied /settings' layout — same
       #set-box, same TabPane + .set-scroll shape — and NOT this line, so its
       TabbedContent took its natural height and overflowed the box at every
       terminal height. Measured on the pre-conversion tree (02c8fe1, clean),
       modal path, walking children against their parent's content region:
           h=24  TabbedContent#mc-tabs rows 5..21 vs Vertical content 2..18
           h=32  rows 5..28 vs 2..25
           h=50  rows 5..44 vs 2..41
       Pre-existing and shipped; surfaced because the swap control was then the
       child that fell off the bottom. */
    #set-tabs, #mc-tabs {
        height: 1fr;
    }

    .set-scroll {
        height: 1fr;
        scrollbar-size: 1 1;
        padding-right: 1;
    }

    #set-tabs Tabs, #mc-tabs Tabs {
        background: $surface;
    }


    .set-row {
        height: auto;
        margin-bottom: 1;
    }

    .set-indent {
        padding-left: 4;
        margin-bottom: 0;
    }

    /* 🔴 padding-left MATCHES `.set-help` AND `.set-label-inline`, WHICH IS THE
       WHOLE POINT. A row is Label / Input / help-Static stacked in one
       Vertical; the help text carries `padding-left: 1`, an Input's own border
       puts its text at column 1, and a switch row's label is `.set-label-inline`
       which is also 1. The bold label was the ONLY member at column 0, so every
       heading in Settings hung one cell to the left of the control and the
       sentence describing it — visible as a ragged left edge down the whole
       panel once you see it. the user, 2026-09-03, from a screenshot: "thats a bug,
       how the settings are offset". */
    .set-label {
        color: $text;
        text-style: bold;
        padding-left: 1;
    }

    .set-label-inline {
        color: $text;
        text-style: bold;
        padding-left: 1;
    }

    .set-switchline {
        height: auto;
        align-vertical: middle;
    }

    .set-path {
        height: auto;
    }

    .set-path Input {
        width: 1fr;
    }

    .set-path Button {
        min-width: 10;
        margin-left: 1;
    }

    .set-wrong {
        color: $warning;
    }

    .set-subhead {
        color: $text-muted;
        text-style: bold;
        margin: 1 0 0 0;
    }

    .set-help {
        color: $text-muted;
        padding-left: 1;
    }

    .set-input {
        width: 100%;
    }

    /* A disabled control must LOOK disabled: it is env-locked, and a field
       that silently ignores typing reads as a broken app. */
    .set-input:disabled, Select:disabled {
        opacity: 0.5;
    }

    #set-error {
        color: $error;
        height: auto;
        padding: 0 1;
    }

    #set-buttons {
        height: auto;
        padding-top: 1;
        align-horizontal: right;
    }

    #set-buttons Button {
        margin-left: 2;
    }

    /* Compaction, marked as itself: the warning hue is the 'this is the
       app doing maintenance' colour, distinct from any conversation card. */
    .compaction-card {
        /* height: auto is LOAD-BEARING. A Vertical defaults to height: 1fr, and
           inside #chat-log (a VerticalScroll) that collapses the card to a
           minimal box: only the FIRST child paints. The whole card -- plan,
           folded prompt, thinking block, tool cards, the summary streaming in --
           rendered into children with no room to exist, so compaction looked
           like a yellow title bar and nothing else on EVERY run, while the
           compaction itself worked perfectly. .assistant-msg, the bubble mounted
           beside it in the same log, has carried height: auto all along. */
        height: auto;
        margin: 1 2 0 2;
        padding: 0 1;
        border-left: thick $warning;
    }

    .compaction-title {
        color: $warning;
    }

    .compaction-plan {
        color: $text-muted;
    }

    .compaction-status {
        color: $text-muted;
        margin-top: 1;
    }

    /* The calendar. Wide and airy on purpose: calcure's month breathes, and
       a cramped grid is just a list with extra steps. The side pane is a
       fixed column so the seven day-cells divide a stable width. */
    /* The 96%/92% moved UP to CalendarBody; this box is 100% of that, so the
       modal is the size it always was. See #help-box for the re-basing rule. */
    #cal-box {
        width: 100%;
        height: 100%;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
    }

    #cal-body {
        height: 1fr;
    }

    #cal-grid {
        width: 1fr;
        height: 1fr;
    }

    /* border-left IS the separator -- calcure draws a literal `|` column, but
       a real border cannot drift out of alignment with the text beside it. */
    #cal-side {
        width: 34;
        height: 1fr;
        padding: 0 0 0 2;
        border-left: solid $primary;
    }

    #cal-hints {
        height: 1;
        padding: 0 1;
    }

    /* `max-height` stays HERE at 80%: DayBody is `height: 100%`, so this
       resolves against the same number it always did and there is one centring
       step, not two. `max-width` binds only in the 60-column sidebar strip. */
    #day-box {
        width: 82;
        max-width: 100%;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
    }

    #day-title {
        text-style: bold;
        color: $error;          /* the calcure title treatment, as the grid */
    }

    #day-list {
        height: auto;
        max-height: 18;
        margin: 1 0;
        background: $surface;
    }

    #day-hint {
        color: $text-muted;
    }

    /* `max-height` stays HERE at 90%; see #day-box. `overflow-y: auto` below
       is unchanged and now also carries the swap control into reach. */
    #job-box {
        width: 82;
        max-width: 100%;
        height: auto;
        max-height: 90%;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
        /* The builder made the form taller; on a short terminal the Save
           button must scroll into reach rather than clip out of existence. */
        overflow-y: auto;
    }

    #job-title {
        text-style: bold;
        color: $error;
    }

    .job-cap {
        color: $text-muted;
        margin-top: 1;
    }

    #job-preset {
        width: 36;
    }

    #job-params {
        height: auto;
        margin-top: 1;
    }

    #job-weekday, #job-month {
        width: 18;
    }

    .job-param-label {
        color: $text-muted;
        margin: 1 1 0 1;
        width: auto;
    }

    #job-switches {
        height: auto;
        margin-top: 1;
    }

    .job-switchcap {
        color: $text-muted;
        margin: 1 3 0 1;
        width: auto;
    }

    #job-status {
        margin-top: 1;
        height: 2;
    }

    #job-buttons {
        height: auto;
        margin-top: 1;
    }

    #job-buttons Button {
        margin-right: 2;
    }

    /* The 80% moved UP to HelpBody, which is now what stands between this box
       and the screen; a percentage resolved against an auto-height parent that
       is itself sized BY this box has no fixed point (see PickerBody). 100% of
       a body that is 80% of the screen is the same height the modal always had.
       `max-width` binds only in the 60-column sidebar strip, where a flat 88
       clips mid-word. */
    #help-box {
        width: 88;
        max-width: 100%;
        height: 100%;
        padding: 1 2;
        background: $surface;
        border: thick $primary;
    }

    #help-scroll {
        height: 1fr;
        scrollbar-size: 1 1;
    }

    #help-buttons {
        height: auto;
        align: center middle;
        padding-top: 1;
    }

    #confirm-box {
        width: 56;
        max-width: 100%;   /* clips in a narrow panel without this — see #picker-box */
        height: auto;
        padding: 1 2;
        background: $surface;
        border: thick $error;
    }

    #confirm-title {
        text-style: bold;
        color: $text;
        padding-bottom: 1;
    }

    #confirm-sub {
        color: $text-muted;
        padding-bottom: 1;
    }

    #confirm-buttons {
        height: auto;
        align: center middle;
    }

    #confirm-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        # NOT priority=True: a priority app binding wins over the focused
        # SCREEN, so Esc inside a modal fired stop_turn instead of the
        # modal's own cancel and the picker could not be dismissed.
        Binding("escape", "stop_turn", "Stop turn"),
        # priority=True so the focused Input never swallows it. Whether the
        # terminal DELIVERS a distinct ctrl+shift+enter is a property of the
        # terminal + kitty keyboard protocol (Textual's Windows driver enables
        # it); prove it on a real boot before trusting the chord end.
        Binding("ctrl+shift+enter", "submit_alt", "Send (swapped)", priority=True, show=False),
        # MEASURED 2026-08-21 (keyprobe, this box, Windows Terminal): the
        # terminal does not honour the kitty keyboard protocol, so BOTH
        # ctrl+enter and ctrl+shift+enter arrive as 'ctrl+j' (legacy LF) and
        # the binding above can never fire here. Physically pressing
        # ctrl+shift+enter lands as ctrl+j — so this alias is what makes the
        # chord real on this terminal. Cost: a bare ctrl+j also triggers it.
        # Both names stay: a kitty-capable terminal delivers the real chord.
        Binding("ctrl+j", "submit_alt", "Send (swapped)", priority=True, show=False),
        Binding("ctrl+q", "quit", "Quit"),
        Binding("ctrl+o", "paste_image", "Paste Image"),
        # Ctrl+V: Input._on_paste already handles BRACKETED paste, but a
        # terminal that does not send it (plain conhost) delivers nothing at
        # all — which is why images worked (Ctrl+O reads the clipboard
        # directly) while text silently did not. This reads the OS clipboard
        # by the same logic, so both paths work regardless of the terminal.
        # priority=True is REQUIRED, and it is the whole bug: Input binds
        # ctrl+v to its OWN action_paste, which reads TEXTUAL's internal
        # clipboard -- empty unless something inside the app copied there --
        # so Ctrl+V was handled, did nothing, and reported nothing. The
        # focused widget beats a non-priority App binding. Safe here because
        # action_paste_text returns early on a ModalScreen (the inverse of
        # the escape bug above, where priority was WRONG).
        Binding("ctrl+v", "paste_text", "Paste", priority=True),
        # Textual ships the selection machinery and binds NO key to it:
        # App.BINDINGS is only ctrl+q/ctrl+c, so a drag selected text that
        # nothing could copy. ctrl+shift+c, because ctrl+c is help_quit.
        Binding("ctrl+shift+c", "screen.copy_text", "Copy selection"),
        # Same collision as ctrl+v: Input binds ctrl+x to cut.
        Binding("ctrl+x", "clear_image", "Clear Image", priority=True),
        Binding("ctrl+l", "clear_chat", "Clear screen"),  # runs /clear, which clears the screen (Ryan 2026-12-04)
        Binding("ctrl+t", "toggle_tools", "Tools on/off"),
        # shift+tab cycles the authority level, the way Claude Code's own
        # shift+tab cycles its permission modes -- the user gave that as the spec
        # with screenshots ("see same way claude works").
        #
        # 🔴 priority=True IS REQUIRED HERE AND I TRIED IT WITHOUT FIRST.
        # The plan (and the brief) was to declare this WITHOUT priority so a
        # focused dialog's own shift+tab would win by proximity. Measured: it
        # then never fires AT ALL. Textual's own `Screen` already binds
        # shift+tab to `focus_previous`, and a SCREEN binding beats an APP
        # binding — so the polite version is dead everywhere, not just in
        # dialogs, and every test would still have passed.
        #
        # priority=True fires everywhere, which on its own would walk focus
        # out of a pending tool approval (see SidePanel's focus trap). So the
        # precedence is decided EXPLICITLY in side_panel.handle_reverse_tab
        # rather than inherited from a resolution order that cannot express
        # "app, except in dialogs". test_a_dialog_keeps_its_own_shift_tab is
        # the gate.
        #
        # MEASURED, not assumed: Textual 8.0.2's XTermParser turns the legacy
        # back-tab sequence ESC [ Z into the key name "shift+tab", so this is
        # reachable without the kitty protocol -- unlike ctrl+shift+enter
        # above, which has no legacy encoding and needed the ctrl+j alias.
        Binding("shift+tab", "cycle_tool_profile", "Authority",
                priority=True, show=False),
        Binding("ctrl+p", "toggle_plan_mode", "Plan", priority=True, show=False),
        Binding("ctrl+g", "toggle_compact_view", "Compact view", priority=True),
        Binding("ctrl+b", "select_previous_tool", "Select tool", priority=True),
        Binding("ctrl+e", "expand_recent_tool", "Expand tool"),
    ]

    pending_image: reactive[str | None] = reactive(None)
    ctx_used: reactive[int | None] = reactive(None)
    # Generation speed of the most recent turn. Survives the turn so the footer
    # keeps showing the last measurement while idle rather than blanking.
    tps: reactive[float | None] = reactive(None)

    def __init__(
        self,
        *,
        rpc: bool = False,
        first_prompt: str | None = None,
        system_prompt: str | None = None,
        role_prompt_file: str | None = None,
        cognitive_file: str | None = None,
        prompts_dir: str | None = None,
        initial_model: str | None = None,
        initial_backend: str | None = None,
        initial_thinking: str | None = None,
        launch_options=None,
        mcp_servers: frozenset[str] | None = None,
        mcp_lazy: bool = True,
        tool_profile: str | None = None,
        plan_mode: bool = False,
        convo_id: str | None = None,
        agent_session=None,
        spawn_identity=None,
        owner_memory_dir=None,
        owner_notice=None,
        bench=None,
        **app_kwargs,
    ):
        if agent_session is None:
            from litetui.agent_store import StoreError
            raise StoreError('Mutable LiteTUI startup requires an owned agent session; launch via litetui CLI')
        self._agent_session = agent_session
        self._owned_registration_lock = asyncio.Lock()
        self._owned_launch_error = None
        if agent_session is not None:
            from litetui.agent_launch_context import validate_execution
            self._unplaced_model = None
            if agent_session.authority.backend_unchosen:  # --model with no backend: named, not refused
                self._unplaced_model, initial_model = initial_model, None
            validate_execution(agent_session, backend=initial_backend, model=initial_model,
                               thinking_level='off' if initial_thinking == 'none' else initial_thinking)
        super().__init__(**app_kwargs)
        self._rpc = rpc
        #: `--mode litebench` (litebench_mode.BenchLaunch), or None. Set once, never saved.
        self._bench = bench
        self._bench_tools_settled = asyncio.Event()
        self._bench_announced = False
        #: Every event, one JSON line each, for a host that cannot read a visible TUI's stdout.
        self._bench_events = (open(bench.events_out, "a", encoding="utf-8", buffering=1)
                              if bench is not None and bench.events_out else None)
        self.last_recap = None
        self._now_turn_active_at: float | None = None
        self._retry_wait_token: object | None = None
        self._compact_mode = False
        self._compact_override = None
        self._compact_resize_timer = None
        self._first_prompt = first_prompt
        self._cli_system_prompt = system_prompt
        # Owner mode (`--owner NAME --memory DIR`): a validated absolute folder or
        # None. Set once from the launch flag, per launch, never saved anywhere.
        self._owner_memory_dir = Path(owner_memory_dir) if owner_memory_dir is not None else None
        # One line shown at startup in owner mode (a stale lock taken over); None otherwise.
        self._owner_notice = owner_notice
        self._owner_reminded = False  # the 70% context reminder has fired for this rise
        self._cli_initial_model = initial_model
        if initial_backend is not None and initial_backend not in llm_backend.BACKEND_NAMES:
            raise ValueError('Unsupported invocation backend')
        self._cli_initial_backend = initial_backend
        self._cli_thinking_level = 'off' if initial_thinking == 'none' else initial_thinking
        self._launch_options = launch_options
        self._launch_prepared = False
        self._connect_done = asyncio.Event()
        self._cli_effective_thinking = None
        self._cli_launch_error: str | None = None
        self._cli_tool_profile = tool_profile
        # T558 plan mode. SESSION-ONLY, deliberately not persisted to settings:
        # a mode that survives a restart is a mode you forget you are in, and
        # this one silently refuses to build. Authority persists because it is a
        # standing permission; this is a posture for the work in front of you.
        self._plan_mode = bool(plan_mode)
        # T570 — which footer chip the keyboard is on, by ID and never by index.
        #
        # An INDEX would be wrong the moment the list changes under it, which it
        # does on its own: `bg` and `agents` appear and vanish as work starts and
        # finishes. Index 2 quietly becomes a different chip and the next Enter
        # opens something the user was not pointing at. An id that is no longer
        # in the list simply drops the selection, which is visible.
        self._footer_nav: str | None = None
        self._footer_telemetry = None
        self._footer_history = []
        self._footer_sampler = None
        self._footer_sample_timer = None
        self._footer_sample_pending = False
        self._cli_convo_id = convo_id
        # Every knob, loaded once: defaults < settings.json < environment.
        self.settings: Settings = settings_mod.load()
        self._plain_profile = settings_mod.plain_profile()  # before anything writes the file
        # Did this launch NAME a model? An ordinary window copies its own saved one below,
        # and nothing may then speak of a --model the person never typed.
        self._launch_asked_model = bool(initial_model is not None or spawn_identity is not None
                                        or rpc or bench or owner_memory_dir)
        self._launch_asked_thinking = bool(initial_thinking is not None or spawn_identity is not None
                                           or rpc or bench or owner_memory_dir)
        if agent_session is not None:
            from litetui.agent_launch_context import apply_settings
            apply_settings(agent_session, self.settings)
            authority = agent_session.authority
            initial_backend = None if authority.backend_unchosen else authority.backend
            initial_model, initial_thinking = authority.model, authority.thinking_level
            self._cli_initial_backend = initial_backend
            self._cli_initial_model = initial_model
            self._cli_thinking_level = initial_thinking
        self._invocation_saved_values = {}
        self._launch_overrides = {}
        if launch_options is not None:
            from litetui.settings_runtime import capture_invocation
            chosen_backend = initial_backend or self.settings.backend
            self._launch_backend = chosen_backend
            self._launch_overrides = launch_options.overrides(self.settings, chosen_backend, initial_model)
            self._invocation_saved_values.update(capture_invocation(self.settings, self._launch_overrides))
        if initial_backend is not None:
            from litetui.settings_runtime import capture_invocation
            self._invocation_saved_values.update(capture_invocation(self.settings, {
                'backend': initial_backend, 'backend_chosen': True}))
        hook_host.initialize(self)
        self.conversation: list[dict] = []
        #: T691: the conversation's own settings, once one is open. None
        #: while the app is still starting — the setters below check for it, so
        #: startup assignments do not write a file for a conversation that does
        #: not exist yet.
        self._convo_settings = None
        self._model_id: str = ""
        self._thinking_level: str | None = None
        self.model_id: str = ""
        self.available_models: list[str] = []
        #: T869 — HAS `connect` FINISHED, success or failure. Empty
        #: `available_models` means "none have arrived YET" while this is
        #: False, and "none are coming until the next connect" once it is
        #: True. Every waiter for the model list needs that difference: with
        #: no engine registered the list is decided the moment connect
        #: returns, and polling past it is a fixed tax priced as a timeout.
        self._connect_settled: bool = False
        self._resume_connection_error: str | None = None
        self.tools_enabled = self.settings.tools_enabled
        self.ctx_max: int | None = None  # effective context window (tokens), from LM Studio
        #: Is ctx_max the LOADED window, or merely the model's ceiling? Anything
        #: that divides by ctx_max must check this first.
        self.ctx_loaded: bool = False
        # None = send no reasoning_effort at all, which is what this app did
        # before /think existed. LM Studio's own default for an ABSENT value is
        # xhigh, so "unset" is not "off" — /think off is a different thing and
        # sends "none" explicitly.
        # From settings, not hardcoded. This was `None`, so a SAVED thinking
        # level was ignored on every launch — and it looked like it worked
        # because saving it in the same session did apply it.
        self._thinking_level = self.settings.thinking_level
        # One warning per session: this is a config truth, not a per-turn event.
        self._reasoning_ignored_warned = False
        # T540: the levels this model actually supports (from probe or seed).
        # None = not yet probed; a list = the effective set.
        self._model_thinking_levels: list[str] | None = None
        # T1398: each served model's effort scale, read from its own template (effort_scale.py),
        # keyed (backend, host, model) so a switch or another engine never reuses a stale one.
        self._effort_scales: dict = {}
        # Images staged by view_image during a tool round, drained into a
        # role:"user" turn once the round's tool results are appended.
        self._pending_tool_images: list[tuple[str, str]] = []
        # "vlm" | "llm" | None, learned from the same request as the ctx window.
        self.model_type: str | None = None
        # tok/s accounting, reset per turn by TpsState.start. `tps` itself
        # stays a reactive on the class -- assigning it IS the repaint.
        self._tps = turnstats.TpsState()
        # The STORE owns where this conversation lives and how it is written.
        # The properties below keep `self.convo_id` and friends resolving, so
        # nothing that reads them had to change.
        self.store = ConversationRepository(on_error=self._report_persist_error,
                                            agent_session=agent_session)
        # Staged-but-not-created. See _new_convo / _materialise_convo.
        self.last_usage: dict | None = None
        self._stop_requested = False  # Esc-to-stop, checked inside the stream loop
        self.paused = False           # /pause: the loop holds before its next model round
        # Presentation state for the turn in flight. App-owned (not only local
        # to _stream) so the second-Esc hard kill can settle before cancelling
        # the worker that owns the locals.
        self._active_turn_started_at = 0.0
        self._active_turn_widget: AssistantMessage | None = None
        self._active_turn_tps: float | None = None
        self._turn_stop_line_settled = False
        #: WHY _stop_requested was set, as the line to show the user, or None
        #: for the plain Esc case. It exists because the agent loop's tail used
        #: to report "reached N tool iterations" for EVERY early break — so
        #: stopping the turn any other way (Esc during tool execution, and now
        #: denying a tool) explained itself with a cap that was never reached
        #: and sent the user to /settings to raise it.
        self._stop_reason: str | None = None
        # Did the LAST turn end because the user killed it, or because it
        # finished? Only the post-compaction wake ping cares: "resume the
        # in-flight task" is the wrong thing to say about a task the user
        # deliberately stopped. Distinct from _stop_requested, which is
        # cleared at the START of the next turn and is about the turn in
        # flight; this outlives the turn so the ping can read it.
        self._turn_abandoned = False
        self._interrupted_compact_resume: tuple | None = None
        #: Context guard: (conversation id, messages counted, tokens, the last counted message), from a request's usage.
        self._guard_base: tuple | None = None
        #: The prompt estimate at the last guard stop: a second stop with no smaller prompt is not compacted again.
        self._guard_last_exit: int | None = None
        self._guard_said = False
        # Elapsed-time display while a turn is in flight (pre-token) and while
        # tool calls run. The repaint is a task on the worker's own event loop
        # (interleaves with the stream); the display string is render_progress.
        self._elapsed = turnstats.ElapsedState(self)
        self._inflight_tools: list = []      # ToolMessages awaiting their result
        self._cancel_buttons: dict = {}      # ToolMessage -> its CancelToolButton
        # Invalidates queued scrolling when the explicit lock changes.
        self._follow_generation = 0
        # The generation whose scroll is already queued for the next refresh.
        self._scroll_queued: int | None = None
        self._compact_card = None            # the live CompactionCard, if any
        #: Messages held while a turn runs (FIFO). Each {"content": ..., "text": ...}.
        #: Flushed one per turn end — consecutive role:"user" messages are a
        #: chat-template gamble some models refuse, so each gets its own turn.
        self._pending_input: list = []
        # Background tool tasks (T499). Empty at boot: the store lives with its
        # conversation (T0132), and no conversation is bound until /resume
        # (`_bind_task_store`) - a staged one has no directory and no rows.
        self.bg_tasks: dict = {}
        self._task_store_reported: set = set()
        #: Host authority for the turn currently consuming tools. Human turns
        #: start from settings; cron/inbox turns explicitly replace it with a
        #: narrower profile. The model never writes this field.
        self._active_tool_profile = self.chosen_tool_profile
        # T507-T1: CLI overrides, applied in on_mount after _connect.
        if self._cli_tool_profile:
            from litetui import tool_policy
            if self._cli_tool_profile in tool_policy.PROFILES:
                self._active_tool_profile = self._cli_tool_profile
        #: Cron jobs, loaded once at construction. A scheduled prompt is an
        #: INPUT nobody typed, so it rides the same held/flushed path as inbox
        #: mail rather than growing a second delivery route.
        self._cron = cron_mod.CronService(self)
        # ETA state and its three fields moved to turnstats.EtaState (O4-a);
        # the docstring that explained them moved with them.
        self._eta = turnstats.EtaState()
        # Last emit time per glass-box channel, for the continuous ones only.
        self._gb_last: dict[str, float] = {}
        # The thinking block currently streaming (its header timer): set
        # at block creation, cleared by _thinking_done when the trace
        # ends (first content token, first tool call, or turn end).
        self._thinking_live: ThinkingBlock | None = None
        # ONE seam for both engines (LM Studio / our llama-server). The chat
        # client is rebuilt in _connect after ensure_running(), because the
        # llama backend may ATTACH to a different host than it was configured
        # with — building here alone would pin the pre-attach URL.
        # T690: install the VRAM gate BEFORE the first backend is made, so the
        # one at boot is stamped like every one a /backend switch makes later.
        llm_backend.set_vram_gate(self._vram_gate_allows)
        llm_backend.set_load_settings_hook(self.remember_load_settings)
        self._backend = None
        self.backend = llm_backend.make_backend(self.settings)
        #: key -> ModelRow for the connected backend; the /model picker reads
        #: source tags and load state from here.
        self.model_rows: dict[str, llm_backend.ModelRow] = {}
        self.client = AsyncOpenAI(
            base_url=self.backend.base_url(),
            api_key="litetui",
        )
        # Record the client<->backend binding. model_transport.for_app refuses a
        # request unless the CURRENT (client object, backend TYPE, endpoint) still
        # matches — e.g. plugins/model_switch reassigns self.backend without
        # rebuilding self.client, which would otherwise route to the previous engine
        # or apply the wrong backend-type admission classification.
        self._client_binding = model_transport.bind_client(self.client, self.backend)
        # Discovered ONCE, before the first system prompt is built -- the skill
        # index rides in that prompt, so discovering later would ship a prompt
        # that omits every skill for the first turn.
        # Honour the setting at DISCOVERY, not at use: an empty index means the
        # skill tool is never offered and the index block never enters the system
        # prompt, which is what "off" has to mean for a context-costing feature.
        # `[]`, not `{}` — discover() returns a LIST, and load() iterates its
        # argument expecting Skill objects. A dict would yield keys.
        self.skills, self.skills_cached_at = appsvc.load_skills(self, )
        # 🔴 READ THE CONFIGS HERE; DIAL OUT LATER. A CONSTRUCTOR MUST NOT BLOCK
        # ON A SOCKET.
        #
        # This used to call `self.mcp.load()`, which connects every declared
        # server inline. `.mcp.json` declares an HTTP server on localhost:7423
        # (LiteSuite's bridge), and when LiteSuite is not running the POST waits
        # to be REFUSED. Measured 2026-09-03, three direct timings of that exact
        # request: 4.033s / 4.051s / 4.105s, "[WinError 10061] the target
        # machine actively refused it" — the Windows dual-stack localhost path
        # (::1 then 127.0.0.1, with retries), not a timeout anyone configured.
        #
        # So EVERY LiteTUI launch with LiteSuite down paid ~4 seconds before its
        # first frame, and every test that built an app paid it too: constructing
        # one cost 4316.7 ms against 47.5 ms for the whole Textual `run_test()`
        # boot and teardown. The compositor was never the cost.
        #
        # `reload_configs()` is the file read only — no network — so /settings,
        # `describe()` and the /mcp dialog still list what is DECLARED from the
        # first frame. Only the CONNECT moves, into `_mcp_connect` after mount.
        self._mcp_servers = mcp_servers
        self._mcp_lazy = mcp_lazy
        self.mcp = mcp_client.MCPManager(paths.data_root(), seat_servers=mcp_servers, lazy=mcp_lazy)
        self.mcp.enabled = lambda name: (self.settings.mcp_enabled
                                        and name not in (self.settings.mcp_disabled_servers or ()))
        if self.settings.mcp_enabled:
            self.mcp.reload_configs()
        self._mcp_dispatch = self.mcp.dispatch()
        # T1043 (Owner, form 4): was this seat SPAWNED by a launcher? Read BEFORE
        # spawned_seat_identity, which consumes the marker. Owner's own instance
        # (not spawned) is exempt from the fleet floor for the turns HE drives;
        # see seat_authority.floor_applies.
        self._spawned_marker = spawn_identity is not None or os.environ.get(harness_mod.SPAWN_IDENTITY_MARKER) == "1"
        # T1043 finding F: "not spawned" is NOT "Owner's own" (fleet seats launched by
        # typing `litetui` into a pane carry no marker). Owner's own launchers set
        # LITETUI_OWNER=1. POPPED, so no shell, tool or child of this process
        # inherits it. PROCESS-ONLY, never saved per conversation: it says who is
        # at the keyboard of THIS process, so a fleet agent that resumes one of
        # Owner's conversations is enforced.
        self._owner_seat = seat_authority.owner_mark_valid(os.environ)
        os.environ.pop(harness_mod.OWNER_MARKER, None)
        # Inside a LiteSuite terminal the mark is also checked for bridge taint,
        # lazily at turn time (seat_authority.is_owner): a constructor must not
        # block on a socket.
        self._pty_term = (os.environ.get(seat_authority.PTY_TERM_VAR) or None) if self._owner_seat else None
        # Marked launches keep their envelope priority. Without a marker, an
        # inherited Claude ID is only a candidate: current presence and strict
        # live process ancestry must prove it (T0106). Stale/unknown means none.
        # Both relay vars are still POPPED below so nested children cannot adopt
        # this seat's parent/host. Owner rules and launch-marker consumption stay
        # independent of this initial approval lineage.
        self._spawner_id = ((os.environ.get(approval_relay.SPAWNED_BY_ENV) or "").strip() or None
                            if self._spawned_marker else harness_mod.ancestral_claude_spawner(
                                os.environ.get("CLAUDE_CODE_SESSION_ID")))
        self._agent_launched = any(os.environ.get(name) for name in seat_authority.AGENT_SHELL_MARKERS)
        self._approval_host = os.environ.get(approval_relay.APPROVAL_HOST_ENV) == "1"
        for name in (approval_relay.SPAWNED_BY_ENV, approval_relay.APPROVAL_HOST_ENV):
            os.environ.pop(name, None)
        # Every tool shell and child this process starts runs inside an agent.
        os.environ[harness_mod.AGENT_SHELL_MARKER] = "1"
        #: Marker OR a conversation born spawned (convo "seat_spawned"; set on
        #: every open in _adopt_convo_settings). Dijkstra S1, T1043 cycle 2.
        self._spawned_seat = self._spawned_marker
        # A seat in the fleet, like any other agent. Registration is
        # deferred to the first poll tick so the roster shows the real
        # model rather than the empty string it holds before _connect.
        self._launch_seat_name = (
            (os.environ.get("LITEHARNESS_AGENT_NAME") or os.environ.get("LITETUI_SEAT_NAME") or "").strip()
            if self._spawned_marker else ""
        )
        seat_id, seat_name, seat_tier = spawn_identity or harness_mod.spawned_seat_identity(
            (self.settings.seat_name or "").strip() or "LiteTUI"
        )
        if agent_session is not None:
            seat_id, seat_name = agent_session.authority.agent_id, agent_session.authority.name
        self.seat = harness_mod.Seat(
            agent_id=seat_id,
            name=seat_name,
            model="",
            tier=seat_tier,
            canvas_session=os.environ.get("LITESUITE_CANVAS_SESSION") if self._spawned_marker else None,
            leaf_id=os.environ.get("LITESUITE_LEAF_ID") if self._spawned_marker else None,
            agent_session=agent_session,
        )
        # Connections start after mount; bind only the finalized owned seat.
        self.mcp.agent_id = self.seat.agent_id
        self.seat.spawned_by = self._spawner_id
        # T0085: POPPED so no tool shell or child of this process inherits the id.
        self.seat.provisional_id = (os.environ.pop(harness_mod.PROVISIONAL_ID_ENV, "") or "").strip() or None
        self._spawner_errors = spawner_errors.SpawnerErrorReporter()
        self._seat_started = False
        self._resumed_seat_name: str | None = None
        self._seat_claim_lock = asyncio.Lock()
        # The plugin substrate. Per INSTANCE, never module-level — the suite
        # builds many apps in one process, and a shared registry would leak
        # skills/mcp/seat state between them. Skills discovery and mcp.load()
        # above stay host-owned lines: inside a plugin's register() their
        # failure would be swallowed by per-plugin isolation, turning a
        # broken checkout into a silent half-boot.
        self.plugins = plugins_mod.PluginRegistry()
        # T1306-D: the tool advertisement, frozen per conversation on a prefix-cache backend (litetui.tool_advert).
        self._tool_advert = ToolAdvert()
        # The host's own prompt sections, registered BEFORE plugins so slot
        # collisions land on the intruder, not the floor. Renders read self.*
        # LIVE — a /reconnect or convo switch changes the next composition.
        _ord = plugins_mod.PROMPT_ORDER
        self.plugins.add_prompt_section(
            "host", _ord["BASE"],
            lambda: prompt_compiler.compile_prompt(
                self._ordinary_prompt_text("systemprompt"),
                root=paths.ROOT,
                user_name=self.settings.user_name,
            ).strip() + "\n\n" + self._ordinary_prompt_text("ordinary-instructions").strip(),
            enabled=lambda: paths.SYSTEM_PROMPT_FILE.exists(),
        )
        # T558. Gated on the mode, so LEAVING plan mode drops the instruction —
        # the composition is rebuilt through the same single builder the tools
        # toggle uses, and an absent section leaves nothing behind.
        self.plugins.add_prompt_section(
            "host", _ord["PLAN"],
            lambda: "\n" + self._ordinary_prompt_text("plan-mode").strip() + "\n",
            enabled=lambda: self._plan_mode and paths.PLAN_PROMPT_FILE.exists(),
        )
        self.plugins.add_prompt_section(
            "host", _ord["MEMORY"],
            lambda: memory_prompt(self.convo_id, self._owner_memory_dir, owner=True, app=self)
            if self._owner_memory_dir is not None
            else memory_prompt(self.convo_id, self._agent_session.memory_root
                               if self._agent_session is not None else self.convo_dir, app=self),
            enabled=lambda: self.convo_dir is not None,
        )
        self.plugins.add_prompt_section(
            "host", _ord["TOOLS"],
            # The newlines are LOAD-BEARING. compose_prompt glues sections
            # with a bare `base + render()`, and the constant this replaced was
            # "\nYou have four tools...\n" -- carrying its own separators. A
            # plain .strip() of the file drops them and welds the memory block
            # straight onto the first word of this one. Caught by
            # test_prompt_compose's reference fold, which is exactly what that
            # test exists to notice.
            lambda: (
                "\n" + self._ordinary_prompt_text("tools").strip() + "\n"
                if self.tools_enabled
                else TOOLS_DISABLED_PROMPT
            ),
            # Gated on BOTH the toggle and the file. A missing file must not
            # render as an empty section: the tools would still be OFFERED to
            # the model with no instructions on how to use them, which is a
            # worse state than not offering them, and a silent one. The boot
            # check below is what makes the absence audible.
            #
            # 🔴 T073: the schemas are advertised even when the toggle is OFF,
            # so offering them with no instructions became reachable through
            # the TOGGLE and not only through a missing file. The render above
            # answers it — full instructions when on, a short note when off —
            # so the OFF state ships neither all of tools.md nor silence. The
            # file gate still applies only to the ON branch, which needs it.
            enabled=lambda: (
                paths.TOOLS_PROMPT_FILE.exists() if self.tools_enabled else True
            ),
        )
        # The substrate's own status readout — host-registered so it can
        # never be disabled away with a plugin.
        self.plugins.add_command(
            "host", ("/plugins",), plugins_mod.status_command,
            palette="Plugins",
            help="Add-ons that extend the app, and whether each one is working.",
            group="tools",
            order=30,
        )
        # The per-tool denylist, as a LIVE READ. A lambda and not a snapshot so
        # unticking a box in /tools takes effect on the next request instead of
        # the next restart. `or ()` because the field can be null in a
        # hand-edited settings.json, and a None here would crash tool_specs on
        # every turn rather than failing to hide one tool.
        self.plugins.tools_disabled = lambda: frozenset(
            self.settings.tools_disabled or ()
        )
        if bench is not None:
            self.plugins.tools_allowed = lambda: bench.tools_allow
        # T1418: the egress policy reads its settings LIVE, like tools_disabled above. With no
        # provider installed the block is ON, and `is not False` keeps a null in a hand-edited
        # settings.json from switching it off.
        egress_policy.configure(lambda: egress_policy.Settings(
            enabled=self.settings.egress_block_enabled is not False,
            extra=tuple(self.settings.egress_extra_blocked or ()),
            allow=tuple(self.settings.egress_allow or ()),
        ))
        self._plugin_manifests = plugins_mod.register_plugins(
            self, self.plugins,
            disabled=frozenset(self.settings.plugins_disabled or ()),
        )
        self._new_convo()
        from litetui import seat_prompts
        seat_prompts.prepare(self, role_file=role_prompt_file, cognitive_file=cognitive_file, directory=prompts_dir)
        self._load_system_prompt()

    def compose(self) -> ComposeResult:
        yield Header()
        # No cancel control here any more: it is mounted next to the tool it
        # kills, by _tool_begin. See CancelToolButton.
        yield NowCard(id="now-card")
        yield ChatLog(id="chat-log")
        yield Static(
            "  Image attached — Ctrl+X to remove", id="image-indicator"
        )
        # Above the input, so it grows UPWARD out of the message area rather
        # than pushing the box down as it filters.
        self._skill_ac = SkillAutocomplete()
        yield self._skill_ac
        from litetui.input_controls import PromptBox
        yield PromptBox()
        footer = ContextFooter()
        # Inside LiteSuite the status moves to LiteSuite's own terminal footer
        # (Ryan 2026-12-10); see _publish_litesuite_footer.
        if litesuite_footer.hosted():
            footer.display = False
        yield footer

    def _apply_compact_profile(self) -> None:
        width = self.size.width
        if self._compact_override is not None:
            compact = self._compact_override
        elif self._compact_mode:
            compact = width < 101
        else:
            compact = width < 100 if not getattr(self, "_compact_initialized", False) else width <= 93
        self._compact_initialized = True
        if os.environ.get("LITETUI_COMPACT_TRACE") == "1":
            try:
                base_count = len(self.screen_stack[0].query(ToolMessage))
                active_count = len(self.query(ToolMessage))
                screen_name = type(self.screen).__name__
            except Exception:
                base_count, active_count, screen_name = -1, -1, "unavailable"
            runtime_log.record("compact_profile", site="app", operation="resize",
                               count=active_count, messages=base_count,
                               status=f"{int(self._compact_mode)}to{int(compact)}",
                               name=screen_name, duration_ms=width,
                               channel=str(self._compact_override).lower())
        if compact == self._compact_mode:
            return
        self._compact_mode = compact
        self.set_class(compact, "compact-profile")
        try:
            self.query_one(ContextFooter)._on_resize_for_compact()
        except Exception:
            pass
        for tool in self.query(ToolMessage):
            tool.set_compact(compact)
        for thinking in self.query(ThinkingBlock):
            thinking.set_compact(compact)
        self._paint_now()
        try:
            self.query_one("PromptBox").sync_compact()
        except Exception:
            pass

    def on_resize(self, _event) -> None:
        timer = self._compact_resize_timer
        if timer is not None:
            timer.stop()
        self._compact_resize_timer = self.set_timer(0.1, self._apply_compact_profile)

    def action_toggle_compact_view(self) -> None:
        self._compact_override = not self._compact_mode
        self._apply_compact_profile()

    def action_select_previous_tool(self) -> None:
        if not self._compact_mode:
            return
        tools = list(self.query(ToolMessage))
        if not tools:
            return
        focused = self.focused
        selected = next((i for i, tool in enumerate(tools) if tool.header is focused), len(tools))
        tool = tools[(selected - 1) % len(tools)]
        tool.header.focus()
        tool.scroll_visible()

    def action_expand_recent_tool(self) -> None:
        # Ctrl+B selects older rows without stealing the prompt's history keys.
        tools = list(self.query(ToolMessage))
        if tools:
            tool = next((tool for tool in tools if tool.header is self.focused), tools[-1])
            tool.set_expanded(not tool.expanded)
            tool.scroll_visible()

    def _retry_notice(self, text: str) -> None:
        self._system(text)
        if "429" in text or "rate limited" in text.lower():
            if self._retry_wait_token is None:
                self._retry_wait_token = self._begin_wait("provider", "rate-limit retry")
        else:
            # A later non-429 retry supersedes the earlier rate-limit wait.
            self._clear_retry_wait()

    def _now_card(self) -> NowCard | None:
        try:
            return self.screen_stack[0].query_one(NowCard)
        except Exception:
            return None  # startup, teardown, or no mounted base card

    def _clear_retry_wait(self) -> None:
        token, self._retry_wait_token = self._retry_wait_token, None
        self._end_wait(token)

    def _begin_wait(self, owner: str, reason: str) -> object | None:
        import threading
        if threading.get_ident() != self._thread_id:
            if self._loop is None or self._loop.is_closed():
                return None  # teardown: no UI remains to update
            try:
                return self.call_from_thread(self._begin_wait, owner, reason)
            except RuntimeError as exc:
                if str(exc) != "Event loop is closed":
                    raise
                return None  # loop closed after the preflight check
        self._elapsed.ensure_running()
        card = self._now_card()
        return card.begin_wait(owner, reason) if card is not None else None

    def _end_wait(self, token: object | None) -> None:
        if token is None:
            return
        import threading
        if threading.get_ident() != self._thread_id:
            if self._loop is None or self._loop.is_closed():
                return  # teardown: no UI remains to update
            try:
                self.call_from_thread(self._end_wait, token)
            except RuntimeError as exc:
                if str(exc) != "Event loop is closed":
                    raise
                # Loop closed between preflight and dispatch: no UI remains.
            return
        card = self._now_card()
        if card is not None:
            card.end_wait(token)

    def _paint_now(self) -> None:
        card = self._now_card()
        if card is None:
            return
        seat = getattr(self, "seat", None)
        tools = getattr(self, "_inflight_tools", ())
        # Only the learned, non-native projection used by the answer bubble
        # qualifies as an ETA; native turns and cache-only samples do not.
        eta = None
        if (self._now_turn_active_at is not None
                and self._elapsed.body is not None
                and not hasattr(self.backend, "app_server")
                and self._eta.prefill_readout() is None):
            tokens = self._eta.estimate_tokens()
            rate = self._eta.learned_rate()
            if tokens and rate and rate > 0:
                eta = tokens / rate
        card.repaint(agent_id=getattr(seat, "agent_id", None),
                     tool=tools[-1] if tools else None,
                     thinking=getattr(self, "_thinking_live", None),
                     elapsed=self._now_turn_active_at, eta=eta)

    def _splash(self) -> None:
        """The launch wordmark. First thing drawn, before the backend answers.

        Deliberately six lines and no colour codes: it is seen on EVERY launch,
        so it has to earn its height once and then get out of the way. Box-drawing
        glyphs only -- no square brackets anywhere in the art, because Textual
        parses markup out of a raw str content and a stray "[" would be eaten as
        a tag rather than drawn.
        """
        from litetui.splash import Splash

        self.query_one("#chat-log", VerticalScroll).mount(Splash(LITETUI_SPLASH))

    @staticmethod
    def _hosted_seat() -> bool:
        """A LiteSuite canvas or LiteHarness seat, not a plain human terminal."""
        return any(os.environ.get(name) for name in (
            "LITESUITE_CANVAS_AGENT", "LITEHARNESS_TIER",
            "LITEHARNESS_AGENT_NAME", "LITEHARNESS_SPAWNED_BY",
        ))

    def _should_ask_user_name(self) -> bool:
        """Only a plain human terminal may receive the one-time name dialog."""
        if self.settings.user_name_asked or os.environ.get("LITETUI_TEST_USER_NAME_ASKED"):
            return False
        if (self._rpc or self._first_prompt or self._cli_convo_id
                or self._cli_system_prompt or self._cli_initial_model):
            return False
        if self._hosted_seat():
            return False
        options = self._launch_options
        if options is not None and any((
            options.base_url, options.load_model, options.context_length,
            options.max_tokens, options.server_executable, options.model_path,
            options.server_command, options.api_key_env,
            options.server_mode != "auto",
        )):
            return False
        try:
            return bool(sys.stdin.isatty())
        except (AttributeError, OSError):
            return False

    def _brand_new_install(self) -> bool:
        """Never run on this machine: the first-run name question was never answered (the machine-wide
        `user_name_asked`), and no language is set yet. The test suite sets LITETUI_TEST_USER_NAME_ASKED."""
        return not (self.settings.user_name_asked or getattr(self.settings, "preferred_language", "")
                    or os.environ.get("LITETUI_TEST_USER_NAME_ASKED"))

    def _first_run_authority(self) -> None:
        """A new customer's first start says what the level in force means and how to change it. Only where the
        first-run name is asked, and only for a level that never stops to ask."""
        if not (self._brand_new_install() and self._should_ask_user_name()):
            return
        level = self._active_tool_profile
        if level == tool_policy.ASK:
            self._system("LiteTUI asks before it runs a command, changes or deletes a file, or sends anything "
                         "off this PC. Press Shift+Tab for another level; the line at the bottom shows which one "
                         "is on.")
            return
        if tool_policy.stops_you(level):
            return
        self._system(f"Authority is {level}: LiteTUI changes files and runs commands without asking you; its "
                     "delete tool always asks. Press Shift+Tab for another level; the line at the bottom shows which "
                     "one is on.")

    def _first_run_language(self) -> None:
        """Ryan 2026-12-04: "on first load of a brand new litetui instance thats never run on that machine it must
        ask the lang". Asked in the same place, and only where, the first-run name is asked (a plain human
        terminal). A first run that cannot ask (--rpc, a hosted or spawned seat) does not block: English for this
        session only, said in the transcript, nothing saved, so a person's first run still asks."""
        if not self._brand_new_install():
            return
        if not self._should_ask_user_name():
            self._language_fallback = "English"
            self._system("Model language: English for this session (a first run with no one to ask). "
                         "Set it in /settings → Model language.")
            return
        from litetui.language_dialog import LanguageScreen

        def _save_language(language: str | None) -> None:
            self.settings.preferred_language = language or "English"
            try:
                settings_runtime.persist_or_raise(self, self.settings)
            except OSError:
                self._system("could not save the model language; it holds for this session only")
            self._refresh_language_line()
            if getattr(self, '_unchosen_picker_pending', False):
                self.call_after_refresh(self._offer_unchosen_model)

        self.push_screen(LanguageScreen(), _save_language)

    def _refresh_language_line(self) -> None:
        """Rebuild message 0 so a language chosen now reaches the next request, the way the tools toggle does."""
        if self.conversation and self.conversation[0].get("role") == "system":
            self.conversation[0] = self._host_prompt_message()
            self._edit(0, "model language set")  # one message, as the tools toggle does

    def on_mount(self) -> None:
        self.set_class(not self.settings.footer_show_key_hints, "hide-key-hints")
        self.call_after_refresh(self._apply_compact_profile)
        # The fast elapsed loop retires after one idle second; board assignment
        # can change with no turn or keypress. Read the board at its slow cadence.
        self.set_interval(1.0, self._paint_now)

        self._sync_footer_sampler()
        state = hook_host.snapshot(self)
        if state.disabled:
            self._system("Hooks disabled by LITETUI_HOOKS=off")
        elif state.error:
            self._system(f"[hooks configuration error] {state.error}")
        if getattr(self, '_owner_notice', None):
            self._system(self._owner_notice)
        hook_host.queue_lifecycle(self, "app_start")
        prompt = self.query_one("#message-input", Input)
        # T1013: a host polls this PTY; even a one-cell blink is ~1.5 KB / 10 s
        # of pure noise there. A steady cursor is still a visible cursor.
        prompt.cursor_blink = not self._hosted_seat()
        prompt.focus()
        self._refresh_prompt_controls()
        self._splash()
        # An authored prompt file that has gone missing is invisible everywhere
        # else: the section simply does not render, and the model is handed
        # tools with no instructions. Say it once, at the only moment anyone is
        # looking at a fresh screen.
        _checks = [
            ("system prompt", paths.SYSTEM_PROMPT_FILE),
            ("tools prompt", paths.TOOLS_PROMPT_FILE),
        ]
        # Only worth saying when the mode is on: an absent file nobody is using
        # is not a fault, and a startup warning for it trains people to ignore
        # the two above, which always matter.
        if self._plan_mode:
            _checks.append(("plan prompt", paths.PLAN_PROMPT_FILE))
        for label, f in _checks:
            if not f.exists():
                self._system(f"[!] {label} missing: {f}\n    That section is absent from the model's context.")
        if self._resume_cli_conversation():
            self._connect()
        # Voice-in: bind the configurable record hotkey (default ctrl+space).
        self._bind_mic_hotkey()
        # Plugin activate() hooks — the side-effecting half of the lifecycle,
        # run where the monitors it will absorb have always started.
        plugins_mod.activate_plugins(self, self.plugins, self._plugin_manifests)
        if data_home.said:  # printed before the window opened, where nobody sees it
            self._system(data_home.said)
        if not self.is_headless and not getattr(self, "_rpc", False) and old_console.in_use():
            self._system(old_console.BORDERS)
        self._first_run_authority()
        # Pushed before the name question so it shows second (the name dialog is on top).
        self._first_run_language()
        if self._should_ask_user_name():
            from litetui.user_name_dialog import UserNameScreen

            def _save_user_name(name: str | None) -> None:
                if name is None:
                    return
                self.settings.user_name = name
                self.settings.user_name_asked = True
                settings_runtime.persist_or_raise(self, self.settings)
                if getattr(self, '_unchosen_picker_pending', False):
                    self.call_after_refresh(self._offer_unchosen_model)

            self.push_screen(UserNameScreen(), _save_user_name)
        # MCP servers connect AFTER the first frame. See __init__ for why.
        if self.settings.mcp_enabled and self.mcp.configs:
            self._mcp_connect()
        else:
            self._bench_tools_settled.set()
        # T507-T1: apply CLI args after connection is up.
        if (self._cli_initial_model or self._first_prompt or self._cli_system_prompt
                or self._cli_thinking_level or self._launch_options or self._cli_convo_id):
            self._cli_args_done = asyncio.Event()
            self._apply_cli_args()
        # T507-T2: start the RPC bridge in headless mode.
        if self._rpc:
            from litetui import rpc as rpc_mod
            rpc_mod.start_rpc_reader(self)
            self._rpc_emit_ready()
        # Background update check — the port of LiteSuite's desktop updater
        # (litetui/update_check.py). 15 s after launch, daemon thread, silent
        # on every failure; skips itself on a dev tree and on
        # LITETUI_DISABLE_UPDATE_CHECK=1.
        try:
            from litetui import update_check as _update_check

            _update_check.start_background_check(self)
        except Exception:
            pass  # an update check must never block or break a launch

    def _start_child_delivery(self, *, parent, receipts, inbox, registry):
        """Install one parent-owned delivery timer from trusted runtime state."""
        from litetui.agent_parent_delivery import poll_receipts
        prior = getattr(self, '_child_delivery_timer', None)
        if prior is not None:
            prior.stop()
        last_error = None

        def poll():
            nonlocal last_error
            try:
                poll_receipts(self, parent=parent, receipts=receipts, inbox=inbox, registry=registry)
                wake = getattr(self, '_schedule_child_wake', None)
                if wake is not None:
                    wake(parent=parent, receipts=receipts)
                last_error = None
            except (OSError, ValueError, sqlite3.Error) as exc:
                # Durable stores retain responsibility; retry without claiming
                # delivery or spamming the same failure every timer tick.
                detail = str(exc)
                if detail != last_error:
                    self._system(f"[child result delivery deferred: {detail}]")
                    last_error = detail

        import sqlite3
        self._child_delivery_timer = self.set_interval(1.0, poll)
        return self._child_delivery_timer

    def _schedule_child_wake(self, *, parent, receipts):
        previous = getattr(self, '_child_wake_worker', None)
        if previous is not None and not previous.is_finished:
            return
        from litetui.agent_parent_wake import wake_parent
        uncertain = receipts.uncertain_wakes(parent, self.convo_id)
        notice_key = (parent, self.convo_id, tuple(uncertain))
        if uncertain and notice_key != getattr(self, '_child_wake_recovery_notice', None):
            self._system(
                '[child-result wake needs review: ' + ', '.join(uncertain)
                + '; the result is saved, but a previous turn may have executed tools. '
                'No automatic retry. Review this conversation before continuing.]')
            self._child_wake_recovery_notice = notice_key

        async def wake():
            try:
                await wake_parent(self, parent=parent, receipts=receipts)
            except Exception as exc:
                self._system(f"[child-result wake interrupted; retained for recovery: {exc}]")

        self._child_wake_worker = self.run_worker(
            wake(), group='child-wake', exclusive=False, exit_on_error=False)

    def _apply_child_receipts(self, *, parent, receipts) -> list[str]:
        """Apply durable outcomes without pretending a UI notice is acceptance.

        Internal launch orchestration supplies the parent identity and queue.
        This does not start a model turn or alter native provider history.
        """
        from litetui.agent_parent_delivery import apply_receipts
        applied = apply_receipts(self, parent=parent, receipts=receipts)
        if applied:
            self._system(f"[child results saved to this conversation: {len(applied)}]")
        return applied

    def _update_available_notice(self, latest: str) -> None:
        """Delivered by the background update check via call_from_thread
        (update_check.py) — the port of the desktop app's UPDATE_STATUS
        broadcast to the UI.

        One system line: the new version and the exact command to get it.
        No auto-install — the desktop updater keeps install explicit for the
        same reason (updater.ts: an auto-retried failed install loops).
        """
        from litetui.version import __version__

        self._system(
            f"[update] LiteTUI {latest} is available — you are on {__version__}.\n"
            "    pip install -U litetui   (takes effect on relaunch)"
        )

    async def _settle_before_teardown(self) -> None:
        """Let anything mid-mount finish composing before Textual prunes it. T723.

        🔴 THE RACE, AND WHY `on_unmount` CANNOT BE THE PLACE. Textual 8.1.0's
        `App._shutdown` (app.py:3687) runs in this order:

            await self._close_all()                        <- the prune
            await self._close_messages()
            await self._dispatch_message(events.Unmount())  <- on_unmount, too late

        `_close_all` marks `_pruning` across the tree; `Widget.mount` then early
        returns silently (widget.py:1424), so a `Select` whose compose has not
        run gets no children — and `_pre_process` dispatches its `Mount` anyway
        (message_pump.py:599/604), reaching `Select._on_mount` ->
        `_setup_options_renderables` -> `query_one(SelectOverlay)` at
        _select.py:546 -> NoMatches, raised out of a handler during shutdown.
        A wait installed in `on_unmount` changed NOTHING when measured: by then
        the tree it waits for is already pruned.

        📌 IT IS THE SAME MECHANISM AS T704, ONE PRUNER FURTHER OUT, and it
        reuses that guard rather than growing a second one:
        `side_panel.await_subtree_composed` is the single implementation, used
        by `close_view` for our own teardown and here for the app's.

        ⚠️ WHAT IT DOES NOT BUY, measured: `on_unmount` was observed ENTERING
        and COMPLETING on every reproduction, crash included, so no
        `app_shutdown` lifecycle work was ever lost. This removes a traceback on
        exit and an intermittent suite red that misattributed T704 for weeks —
        it does not recover state, because none was being lost.

        The wait is bounded (`_ViewMixin._settle_tries`) for the same reason
        `close_view`'s is: an unbounded wait on the quit path is a hung exit,
        which is worse than the traceback it prevents.
        """
        if os.environ.get("LITETUI_T723_GUARD") == "off":
            # THE A/B CONTROL, and it exists so both arms run IDENTICAL code.
            # The first A/B harness rewrote this file between runs; killing it
            # mid-run left the tree in the control arm's state with nothing
            # saying so. A toggle the harness sets per RUN cannot do that.
            return
        try:
            screen = self.screen
        except (ScreenStackError, UnknownModeError):
            # `App.screen` RAISES rather than returning None (app.py:1590-1593):
            # ScreenStackError with nothing pushed, UnknownModeError for an
            # unknown mode. Both mean there is no tree to settle, which is not
            # an error on the way out.
            return
        await await_subtree_composed(screen)

    def exit(self, result=None, return_code: int = 0, message=None) -> None:
        """Every quit (Ctrl+Q, /quit, an RPC shutdown, a relaunch) comes through here first.

        T1306-E: when an engine LiteTUI started holds a conversation worth keeping, its prompt
        cache is saved BEFORE Textual's exit takes effect, so a second quit or Ctrl+C is still
        read and skips the save at once (prefix_persist.defer_exit). `_shutdown` is too late for
        that: it runs after the message loop has stopped reading keys."""
        from litetui import prefix_persist

        def real_exit() -> None:
            App.exit(self, result, return_code, message)

        if prefix_persist.defer_exit(self, real_exit):
            return
        real_exit()

    def action_help_quit(self) -> None:
        """Ctrl+C. While the quit-time cache save runs, it skips the save and quits now."""
        from litetui import prefix_persist

        if prefix_persist.quit_save_running(self):
            self.exit()
            return
        super().action_help_quit()

    async def _shutdown(self) -> None:
        """Settle the tree before Textual prunes it, then shut down normally.

        Overrides a PRIVATE Textual method because it is the only seam that
        exists before `_close_all`: `run_test` calls `_shutdown` directly
        (app.py:2163), so no quit action of ours is on that path. The
        dependency is guarded by an arm — if a future Textual renames or
        reorders `_shutdown`, that arm goes red rather than this silently
        becoming a no-op.
        """
        try:
            self._gui_quitting = True
            # Block NEW model loads on every retained backend admission session BEFORE any
            # await below can yield the loop — a load dispatched during async teardown
            # would reserve capacity we are about to stop tracking. begin_close ONLY: no
            # release, no unload (that needs confirmed quiescence, a separate slice). The
            # returned report is retained for a shutdown diagnostic, never a cleanup claim.
            from litetui import resource_session_lifecycle
            self._shutdown_admission_report = resource_session_lifecycle.begin_shutdown(self)
            delivery = getattr(self, '_child_delivery_timer', None)
            if delivery is not None:
                delivery.stop()
            operations = getattr(self, '_agent_operations', None)
            if operations is not None:
                await operations.close()
            await self._settle_before_teardown()
            from litetui.launch_options import stop_custom
            await asyncio.to_thread(stop_custom, self)
            sidecar = getattr(self, "_sidecar_preview", None)
            if sidecar is not None:
                await asyncio.to_thread(sidecar.close)
            backend = getattr(self, "backend", None)
            native = getattr(backend, "owns_native_turns", False)
            # 🔴 THIS BRANCH USED TO SIT INSIDE `if backend.name == "codex"`, WHICH
            # NO CLAUDE BACKEND CAN EVER SATISFY (ClaudeBackend.name is "claude").
            # It read as the exit path for native runtimes and was dead code, so a
            # normal app exit never closed the owned claude.exe at all.
            if backend is not None and not native and getattr(backend, "name", None) == "codex":
                if hasattr(backend, "app_server"):
                    await backend.app_server.close()
                else:
                    backend.shutdown()
            # Owned cleanup outlives the backend that started it: switching away
            # from Claude leaves its close task on the app, so exit settles the
            # accumulated handles whether or not Claude is still selected.
            if native or getattr(self, "_claude_closing", None):
                from litetui.claude_backend import close_native, settle_close
                close_native(self, backend)
                for failure in await settle_close(self):
                    # Straight to the sink, not to chat: the widget tree is being
                    # pruned around this call, so a _system line can raise or land
                    # on a screen nobody will see again — and a cleanup failure is
                    # exactly the thing that must outlive the window.
                    runtime_log.record_error("claude_cleanup_failed", detail=failure)
            await super()._shutdown()
        finally:
            await self._release_owned_storage()

    async def _release_owned_storage(self) -> None:
        session = getattr(self, '_agent_session', None)
        if session is None:
            self.store.release()
            return
        # No child task can be cancelled before its first step. The caller is
        # the durable rendezvous, ignoring cancellation only until ordered release.
        cancelled = False
        while True:
            try:
                await self._owned_registration_lock.acquire()
                break
            except asyncio.CancelledError:
                cancelled = True
        try:
            if not getattr(self, '_owned_storage_released', False):
                self._owned_storage_released = True
                try:
                    self.store.release()
                finally:
                    session.release()
        finally:
            self._owned_registration_lock.release()
        if cancelled:
            raise asyncio.CancelledError

    async def on_unmount(self) -> None:
        # LiteSuite's footer row must not keep showing this session after it exits.
        self._publish_litesuite_footer(clear=True)
        try:
            local_rpc = getattr(self, '_local_rpc', None)
            if local_rpc is not None:
                await local_rpc.close()
            self._stop_footer_sampler()
            from litetui import voice_backend
            voice_backend.stop()
            self._hook_shutting_down = True
            hook_host.leave_conversation(self)
            hook_host.queue_lifecycle(self, "app_shutdown")
            await hook_host.drain_lifecycle(self)
        finally:
            await self._release_owned_storage()

    @work(exclusive=True, group="mcp")
    async def _mcp_connect(self) -> None:
        """Connect the declared MCP servers, off the startup path.

        🔴 EVERY CONNECT RUNS IN A THREAD. `MCPServer.start` does a blocking
        HTTP POST or spawns a process; awaiting it on the event loop would move
        the four-second stall from "before the first frame" to "the UI is up and
        frozen", which is worse, not better — the same wait with a screen that
        now looks alive.

        📌 A REFUSED SERVER IS ANNOUNCED, NOT SWALLOWED. `connect()` returns the
        error text rather than raising (that is its documented contract), so
        nothing upstream would ever have seen it. A tool that simply never
        appears is indistinguishable from one the model chose not to call, which
        is the failure mode this whole surface exists to remove.
        """
        disabled = set(self.settings.mcp_disabled_servers or ())
        failed: list[str] = []
        connected: list[str] = []
        dialled: list[str] = []
        for name, sc in list(self.mcp.configs.items()):
            # The denylist is applied by NOT DIALLING, where it used to connect
            # and then stop. mcp.json stays the single source of what EXISTS —
            # `configs` still holds these, so /settings can re-enable them — but
            # a server the user switched off no longer costs a round trip to
            # find that out.
            if name in disabled or not isinstance(sc, dict) or sc.get("disabled"):
                continue
            if not self.mcp.allowed(name):
                continue
            if self.mcp.defer_start(name):
                continue
            err = await asyncio.to_thread(self.mcp.connect, name)
            dialled.append(name)
            (failed if err else connected).append(f"{name}: {err}" if err else name)

        if connected:
            # 🔴 THE ONE STALE THING AFTER A CONNECT. Specs are re-read per turn;
            # the DISPATCH map is cached. Without this the model is offered tools
            # the loop cannot route. See rebuild_mcp_dispatch.
            self.rebuild_mcp_dispatch()
            self._update_header()
            # `system_message`, not the `_system` alias: the alias is bound at
            # class level (`_system = system_message`), so a caller who replaces
            # the PUBLIC method on an instance — which is how a test watches
            # what the app says — never sees a line posted through the private
            # name. Found exactly that way; the announce arm read an empty list
            # while the line was being printed.
            self.system_message(f"mcp: {', '.join(connected)}")
        for line in failed:
            self.system_message(f"[!] mcp {line}")
        if getattr(self, "_bench", None) is not None:
            self._bench_tools_settled.set()
            return  # a retry would change the tools in the middle of a run
        await self._mcp_retry_toolless(dialled)

    def _mcp_retry_wanted(self, name: str, *, toolless: bool = False) -> bool:
        """T0124. Asked before EVERY reconnect and every announce: the wait is up to 45 s,
        and a /mcp disconnect, a disable or a config edit in that time is a human decision.
        Declared and enabled; with `toolless`, also still started-without-tools."""
        sc = self.mcp.configs.get(name)
        if (not self.settings.mcp_enabled or not isinstance(sc, dict) or sc.get("disabled")
                or name in (self.settings.mcp_disabled_servers or ())):
            return False
        return self.mcp.toolless_started(name) if toolless else True

    async def _mcp_retry_toolless(self, names: list[str]) -> None:
        """T0124 (was T1097): a server that STARTED and never listed its tools is retried
        with backoff, then named. Otherwise the seat stays silently toolless.

        Measured 2026-09-27 (mcp.log): three VibeUE proxies started 15:33:27/31/35,
        each answered LiteTUI's `tools/list` ~8 ms after start, and the proxy only
        discovers its upstream tools on a later CallToolRequest - two seats did that
        (15:34:10, 15:34:56); the third had nothing to call, so it never would.
        `start()` took that first list as final and nothing looked again.

        Only servers that answered `initialize` are retried (`toolless_started`); a
        refused connect never started and is already announced above. Each retry is
        `reconnect` - a fresh object, the existing verb - so no new lifecycle path.
        """
        from litetui.plugin_reload_activity import idle_infra_phase
        pending = [n for n in names if self.mcp.toolless_started(n)]
        for delay in MCP_RETRY_DELAYS:
            if not pending:
                return
            with idle_infra_phase(self):           # asleep is not busy: /mcp stop must work
                await asyncio.sleep(delay)
            for name in list(pending):
                if not self._mcp_retry_wanted(name, toolless=True):
                    pending.remove(name)           # a human stop or a config change wins
                    continue
                try:
                    err = await asyncio.to_thread(self.mcp.reconnect, name)
                except mcp_client.MCPBusy:
                    continue                       # a /mcp verb holds the slot; next round
                if not err and self.mcp.tool_count(name):
                    pending.remove(name)
                    self.rebuild_mcp_dispatch()
                    if self._mcp_retry_wanted(name) and self.mcp.tool_count(name):
                        self._update_header()
                        self.system_message(f"mcp: {name} ({self.mcp.tool_count(name)} tools) after retry")
                elif not self.mcp.toolless_started(name):
                    pending.remove(name)           # now a hard failure, not a toolless start
                    self.system_message(f"[!] mcp {name}: {err}")
        for name in pending:
            self.system_message(
                f"[!] mcp {name}: started but listed no tools after "
                f"{len(MCP_RETRY_DELAYS)} retries; /mcp to reconnect")

    def _works_alone(self) -> bool:
        """A person's own LiteTUI on a PC without LiteHarness: nothing to register, nothing to block."""
        return not getattr(self, '_spawned_marker', True) and harness_mod.no_fleet_here()

    async def _register_owned_startup(self) -> bool:
        """One strict receipt before a ready event or launch prompt, never races."""
        session = getattr(self, '_agent_session', None)
        if session is None or getattr(self, '_bench', None) is not None:
            return True  # a bench run is not a seat in the fleet
        async with self._owned_registration_lock:
            if self._owned_launch_error:
                self._cli_launch_error = self._owned_launch_error
                return False
            try:
                session.authority
                if session.authority.model is None:
                    # Nothing to register yet: the presence call sends --model, and a seat whose backend was
                    # just switched has none. Not a failure (a recorded one blocks every send until restart);
                    # the send that follows a model choice registers it (_ensure_chat_ready).
                    return False
                if not self.seat.registered and LiteTUI._works_alone(self):
                    return True
                if not self.seat.registered:
                    import threading
                    finished = threading.Event()
                    outcome = []
                    def register_thread():
                        try:
                            outcome.append((True, self.seat.register()))
                        except BaseException as exc:
                            outcome.append((False, exc))
                        finally:
                            finished.set()
                    # No cancellable asyncio wrapper can declare this thread done.
                    thread = threading.Thread(target=register_thread, daemon=True)
                    thread.start()
                    cancelled = False
                    while not finished.is_set():
                        try:
                            await asyncio.sleep(0.01)
                        except asyncio.CancelledError:
                            cancelled = True
                    thread.join()
                    if cancelled:
                        raise asyncio.CancelledError
                    succeeded, value = outcome[0]
                    if not succeeded:
                        raise value
                    if not value:
                        raise OSError(str(self.seat.error))
                session.authority
                return True
            except (ValueError, OSError) as exc:
                from litetui.registration_diagnostics import (
                    OWNED_PRESENCE_FAILURE,
                    OWNED_REGISTRATION_FAILURE,
                    record_failure,
                )
                record_failure(stage='owned-startup', exc=exc)
                self.seat.error = OWNED_PRESENCE_FAILURE
                self._owned_launch_error = OWNED_REGISTRATION_FAILURE
                self._cli_launch_error = self._owned_launch_error
                # A hand-launched UI stays alive to show the failure and let
                # the user navigate. Keep its owned capability until shutdown;
                # releasing it here makes later conversation staging crash.
                # Failed RPC/spawned children still release promptly, and the
                # launch error above continues to block registration/provider use.
                if getattr(self, '_rpc', True) or getattr(self, '_spawned_marker', True):
                    try:
                        self.store.release()
                    finally:
                        session.release()
                return False

    @work(exclusive=True, group="inbox")
    async def _inbox_monitor(self) -> None:
        """Register the seat, then wake this agent when its own mail lands.

        Deliberately NOT `liteharness.hooks watch`: that is a second consumer
        on a shared mailbox (the defect the ls-liteharness fix retracted) and
        it writes to stdout, which paints over a Textual screen. harness.poll
        claims ONLY messages addressed to this seat.
        """
        await asyncio.sleep(_INBOX_SETTLE_S)  # let _connect settle so the model is known
        # T1025: a --model/--thinking-level launch is applied before it is reported,
        # the same wait the rpc `ready` event makes.
        done = getattr(self, "_cli_args_done", None)
        if done is not None:
            try:
                await asyncio.wait_for(
                    done.wait(), getattr(getattr(self, "_launch_options", None), "timeout", 30) + 5)
            except TimeoutError:
                pass
        _sync_seat_resolution(self)
        ok = (await self._register_owned_startup()
              if getattr(self, '_agent_session', None) is not None
              else await asyncio.to_thread(self.seat.register))
        self._seat_started = True
        if not (self.seat.registered or self._owned_launch_error) and LiteTUI._works_alone(self):
            self._alone = True
            self._refresh_ctx_label()
            return  # no fleet on this PC: no inbox, no fleet tools, and no news either
        if ok and self._resumed_seat_name and self.seat.name != self._resumed_seat_name:
            async with self._seat_claim_lock:
                await asyncio.to_thread(self.seat.claim_name, self._resumed_seat_name)
            self._refresh_ctx_label()
        if ok:
            from litetui.local_rpc import LocalRpc
            self._local_rpc = LocalRpc(self)
            try:
                await self._local_rpc.start()
            except Exception as exc:
                self._system(f'Local CLI attachment unavailable: {type(exc).__name__}')
            self._system(
                f"harness seat online · {self.seat.name} · {self.seat.agent_id[:8]}"
            )
            # The harness tool just joined the offer — repaint the
            # derived tool count. (No longer the ONLY late tool — MCP moved off
            # the constructor in T239 and repaints the same header when its
            # servers land. Both arrive after the first frame, independently.)
            self._update_header()
            # The model cannot see the UI line above, and the system prompt was
            # built before registration finished. Without this it holds fleet
            # tools it has no idea it is entitled to use.
            # 🔴 MERGED INTO THE FIRST SYSTEM MESSAGE, NOT APPENDED AS A SECOND ONE.
            # A second role:"system" turn is rejected outright by some chat
            # templates: qwen/qwen3.8-27b returns HTTP 500 "Jinja Exception:
            # System message must be at the beginning" for it, while the
            # @iq2_xxs build of the same model accepts it. So this failed only
            # after a /model switch, which reads as the new model being broken
            # rather than as our message shape being wrong.
            # Same approach as _inject_store_once: extend conversation[0].
            # Replace a stale line from a previous process before appending a
            # second one — a resumed conversation already carries one.
            self._sync_fleet_identity()
            # A correct sentence returns False too; inspect the resulting prompt,
            # not the 'changed' flag, before adding a missing one.
            if not (self.conversation and self._fleet_identity_sentence()
                    in str(self.conversation[0].get("content") or "")):
                self._append_to_system(
                    self._fleet_identity_sentence()
                    + load_prompt("harness-capabilities", app=self)
                )
        else:
            # Say so once. A seat nobody can reach that reports nothing is
            # indistinguishable from one that is simply idle.
            #
            # ...unless the operator switched it off, which is neither broken
            # nor idle, and so is not news. LITETUI_NO_HARNESS already stops
            # `register` from touching the live fleet -- but the gate covered
            # the REGISTRY side effect and not this UI one, and a remedy that
            # covers only part of what it was written for reads as fully
            # applied. Under the suite every app instance therefore mounted a
            # chat line and scrolled the log from a background worker, at a
            # moment set by how long `register` took to refuse. Landing after a
            # test's own content, that scroll is indistinguishable from the app
            # autoscrolling on its own: it is what made the three thinking-block
            # autoscroll tests fail ~20% of the time, at a rate that rose with
            # how long the process had been alive (0/20 alone, 4-5/20 with
            # siblings) because a longer process gives the worker more chances
            # to land late.
            if harness_mod.harness_disabled():
                return
            runtime_log.record(
                "harness_registration_failed",
                site="app.inbox_monitor",
                component="harness",
                operation="register",
                status="failed",
            )
            # The REASON, not just the fact. This event fires once, at startup,
            # and is the only durable trace of a seat that never joined the
            # fleet. It used to ride in the metadata log as `error=` — but the
            # sanitizer rejects any string with spaces, so that call was ALWAYS
            # silently dropped; record_error is where raw text actually lands.
            # Owned failures already have complete sanitized diagnostics.
            # Never copy their former arbitrary error payload into the raw sink.
            if getattr(self, '_agent_session', None) is None:
                runtime_log.record_error(
                    "harness_registration_failed",
                    detail=self.seat.error or "unknown",
                )
            if getattr(self, '_owned_launch_error', None):
                self._system(
                    "Owned agent registration blocked — sending is disabled. "
                    "See runtime-errors.log for sanitized registration diagnostics; "
                    "resolve registration and restart.")
            else:
                self._system("harness seat OFFLINE — the agent fleet is unreachable.")
            return
        self._restart_inbox_ready = True
        try:
            # A beat every HEARTBEAT_EVERY polls, not every poll: refreshing
            # presence costs a subprocess, and `discover` only cares on the
            # order of minutes. Without ANY beat the seat decays to [ghost]
            # while the app is plainly running -- `last_seen` is written once,
            # at registration, and never again.
            beat = 0
            from litetui.plugin_reload_activity import idle_infra_phase
            while True:
                # The poll wait + the poll read are this worker's idle phase —
                # registered as idle infra so an MCP-mutation gate does not read
                # the inbox poller as busy. Initial registration above is NOT
                # wrapped (it mutates the tool offer + system prompt, and must
                # block). _deliver_inbox runs OUTSIDE the phase: it schedules a
                # chat turn, visible as turn_active on its own.
                with idle_infra_phase(self):
                    await asyncio.sleep(harness_mod.POLL_SECONDS)
                    msgs = []
                    if not restart_checkpoint.is_held(self):
                        self._restart_poll_inflight = True
                        try:
                            msgs = await asyncio.to_thread(self.seat.poll)
                        finally:
                            self._restart_poll_inflight = False
                for m in msgs:
                    self._receive_mail(m)

                # A CLI takeover can rename this live seat between heartbeats.
                # Read-only identity sync is cheap and repaints the footer here,
                # rather than waiting up to a minute (or writing stale name).
                old_name = self.seat.name
                await asyncio.to_thread(self.seat.refresh_name)
                if self.seat.name != old_name:
                    self._refresh_ctx_label()

                beat += 1
                if beat >= harness_mod.HEARTBEAT_EVERY:
                    beat = 0
                    # Silent on failure by design: a missed beat is not news,
                    # and reporting one would paint the transcript every minute
                    # that liteharness happened to be busy.
                    with idle_infra_phase(self):
                        _sync_seat_resolution(self)  # a /model or /think since the last beat
                        await asyncio.to_thread(self.seat.heartbeat)
        except asyncio.CancelledError:
            raise
        finally:
            self._restart_inbox_ready = False

    def _receive_mail(self, msg: dict) -> None:
        """T1049-B: an answer to a pending [APPROVAL] resumes its turn and is not
        delivered. T0210 also admits addressed answers to pending RPC widgets
        from their recorded spawner; anything else is ordinary mail."""
        if not (approval_relay.take_answer(self, msg)
                or tool_approval.take_spawner_answer(self, msg)):
            self._deliver_inbox(msg)

    def _deliver_inbox(self, msg: dict) -> None:
        """Show the message, then WAKE the agent with it as a user turn.

        Queued rather than dropped when a turn is already running: mail that
        arrives mid-turn is exactly the mail worth not losing.
        """
        if getattr(self, "_gui_quitting", False):
            return  # controlled Quit retains persisted task outcomes without waking another turn
        text = harness_mod.format_message(msg)
        # 🔴 READS THE SETTING. It used to be a hardcoded SCHEDULED, so the
        # option labelled "every capability, UNATTENDED, never asks" did not
        # govern the unattended path that woke this turn -- the user hit it as a
        # workspace_write denial while Settings showed autonomous. A control
        # that names a case it does not govern is worse than no control.
        #
        # The turn keeps the CHOSEN profile, whole. Mail no longer degrades to
        # a read-only floor. A CONFIRM follows the seat's existing route: a
        # spawner or host can answer, while an unrelayed unattended turn refuses.
        # Tell the model that actual route before it plans around the action.
        # T1027: the SEAT's profile (a launch flag outranks the file); accept_prompt
        # narrows it again at the moment the turn starts.
        profile = seat_authority.seat_profile(self)
        content = text
        if tool_policy.PROFILES.get(profile) and tool_policy.PROFILES[profile].confirm:
            route = seat_authority.confirm_route(self)
            rule = tool_policy.inbox_turn_rule(route, getattr(self, "_spawner_id", None))
            content = f"{text}\n\n{rule}"
        from litetui import approval_delivery
        ident = approval_delivery.request_id(msg)
        item = {"content": content, "text": text, "tool_profile": profile, "source": "harness"}
        if ident:
            item["approval_request_id"] = ident
            approval_delivery.stage(ident, "received")
        if self._chat_running():
            # Held until a safe input boundary, never cancellation or inert
            # context injection. Approval requests precede routine backlog.
            item["bubble"] = self._user_bubble(text, False, queued=True)
            approval_delivery.enqueue(self._pending_input, item, ident)
            return
        self._user_bubble(text, False)
        hook_host.start_prompt(self, item)

    def _self_job_here(self, job) -> bool:
        return sched_mod.self_target_matches(
            getattr(job, "owner_agent_id", ""), getattr(job, "owner_convo_id", ""),
            getattr(getattr(self, "seat", None), "agent_id", None), getattr(self, "convo_id", None))

    def _fire_job(self, job, *, manual: bool = False) -> None:
        if restart_checkpoint.is_held(self):
            return
        from litetui.shared_state import Lease, OwnershipError
        if not LiteTUI._self_job_here(self, job):
            # B2-2: a bound job whose owner is provably stale gets ONE line
            # per stale episode here, before the lease (a note mutates
            # nothing). A fresh drop stays silent — the owner may simply be
            # another running seat, which is the healthy case.
            if not manual:
                LiteTUI._maybe_note_stale_bound(self, job)
            return  # another seat never takes the lease or consumes this job
        if getattr(self, "_gui_schedules_paused", False):
            return
        # T1082 (Dijkstra S1): a seat that cannot grant the job's level says so and
        # returns BEFORE the lease. The tick is 20 s against a one-minute slot, so a
        # skipping seat that held the lease could make Owner's last attempt in the
        # slot lose it. The in-lease re-check is in _fire_job_owned (the disk row
        # may differ from this candidate).
        why = None if manual else seat_authority.withheld(self, sched_mod.level_of(job.tool_profile))
        if why:
            LiteTUI._say_withheld(self, job, why)
            return
        try:
            with Lease(paths.data_root() / ".scheduler.lease"):
                from litetui.row_store import rows_on_disk
                job_path = sched_mod.jobs_path(paths.data_root())
                disk = next((r for r in rows_on_disk(job_path) if r.get("id") == job.id), None)
                if not manual and disk is None and job_path.exists():
                    return  # deleted after this process selected its candidate
                if disk is not None:
                    if not sched_mod.self_target_matches(
                            disk.get("owner_agent_id", ""), disk.get("owner_convo_id", ""),
                            getattr(getattr(self, "seat", None), "agent_id", None), self.convo_id):
                        return  # re-read authority under the lease, even for a manual fire
                    if not manual and disk.get("kind") == "loop" and disk.get("owner_convo_id") not in ("", None, self.convo_id):
                        # B1-2: the guard still DROPS — a sibling must not pause
                        # a live owner's loop. But a provably stale row (owner
                        # has not fired it in days, confirmed across a grace
                        # window) is healed here: paused on disk and announced,
                        # the same shape `prepare_fire` would have used had this
                        # gate not pre-empted it.
                        LiteTUI._maybe_heal_stale_loop(self, job, disk)
                        return
                    if not manual and not disk.get("enabled", True):
                        return
                    if not manual and disk.get("last_fired_slot") == sched_mod.slot_of(datetime.now()):  # noqa: DTZ005 - scheduler local wall time
                        return
                    # A competing scheduler may have advanced a loop while our
                    # in-memory candidate was waiting for its lease.
                    if (not manual and disk.get("kind") == "loop" and disk.get("next_run_at")
                            and datetime.fromisoformat(disk["next_run_at"]) > datetime.now()):  # noqa: DTZ005 - scheduler local wall time
                        return
                    if not manual or disk.get("owner_agent_id"):
                        for field in sched_mod.Job.__dataclass_fields__:
                            if field in disk:
                                setattr(job, field, disk[field])
                        if not manual and not sched_mod.due([job], datetime.now()):  # noqa: DTZ005 - scheduler local wall time
                            return
                return LiteTUI._fire_job_owned(self, job, manual=manual)
        except OwnershipError:
            return  # another scheduler owns this tick

    def _say_withheld(self, job, why: str) -> None:
        """Say a skipped job ONCE per job per slot: a due job is re-offered on every
        20 s tick, and one line a minute is enough to say why it is not running."""
        slot = sched_mod.slot_of(datetime.now())  # noqa: DTZ005 - scheduler local wall time
        if getattr(self, "_withheld_slot", None) != slot:
            self._withheld_slot, self._withheld_said = slot, set()
        if job.id not in self._withheld_said:
            self._withheld_said.add(job.id)
            self._system(f"{getattr(job, 'kind', 'cron')} {job.label or job.id} not run here: {why}")

    def _maybe_heal_stale_loop(self, job, disk: dict) -> None:
        """B1-2: the loop guard's silent drop, made self-healing for stale rows.

        Called at the guard's drop site (app.py `_fire_job`, under the
        scheduler lease) with the in-lease disk row. Two phases, both
        conservative — see scheduler.STALE_LOOP_GRACE: the FIRST sighting of a
        stale row is only recorded; the pause happens on a later tick if the
        row is STILL stale after the grace window, by which time a live owner
        that relaunched would have fired and advanced `next_run_at`. A fresh
        or unreadable row clears any pending heal and stays a silent drop:
        the guard's invariant for a live owner is untouched.
        """
        now = datetime.now()  # noqa: DTZ005 - the scheduler reads local wall time throughout
        # Judge from the DISK row, not the in-memory candidate: the candidate
        # may predate a competing seat's save. Copy it across first, so the
        # pause below writes what the guard actually saw — and so the copy the
        # fire path would have done later cannot clobber the paused state.
        for field in sched_mod.Job.__dataclass_fields__:
            if field in disk:
                setattr(job, field, disk[field])
        pending = getattr(self, "_stale_loop_pending", None)
        if pending is None:
            pending = self._stale_loop_pending = {}
        if not job.enabled or not job.owner_convo_id:
            pending.pop(job.id, None)  # already off: nothing to heal
            return
        age = sched_mod.loop_stale_age(job, now)
        if age is None:
            # Owner may be alive and busy, or the timestamp is unreadable —
            # neither is evidence of death. Forget any pending heal so a
            # returned owner is never paused on a stale sighting.
            pending.pop(job.id, None)
            return
        first = pending.get(job.id)
        if first is None:
            pending[job.id] = now  # first sighting: start the grace window
            return
        if now - first < sched_mod.STALE_LOOP_GRACE:
            return  # still in grace: the owner may relaunch any moment
        job.enabled = False
        span = sched_mod.stale_span(age)
        try:
            sched_mod.save(self.jobs, paths.data_root())
        except OSError:
            pending.pop(job.id, None)
            self._system(
                f"/loop {job.id} should be paused (owner conversation "
                f"{job.owner_convo_id[:8]} has not fired it for {span}, still "
                "enabled) but the pause could not be saved.")
            return
        pending.pop(job.id, None)
        self._system(
            f"/loop {job.id} paused by a sibling seat: owner conversation "
            f"{job.owner_convo_id[:8]} has not fired it for {span} "
            "(stale past its next_run_at, still enabled). Resume it with "
            f"/loop resume {job.id} if the owner is expected back."
        )

    def _maybe_note_stale_bound(self, job) -> None:
        """B2-2: the bound drop SPEAKS once the owner is provably stale.

        Gate 1 (``self_target_matches``) drops a job bound to another SEAT
        at a bare `return` before the lease — the scoped shape of B1's
        silent gates (B1-2's heal at the loop guard only ever sees the
        UNSCOPED shape, because a bound job never reaches it). Under B2-3
        the seat IS the scope: the note names the seat, and a legacy row's
        stored conversation id is provenance that never appears here. The
        note is deliberately NOT a pause: a bound job's owner identity is
        not a loop's ``next_run_at``, and pausing on a sibling's guess is
        exactly what the guard's invariant forbids. One line per stale
        EPISODE per seat, two-phase like the heal: the first stale sighting
        only records, the line waits out ``STALE_LOOP_GRACE``, so a machine
        that was off relaunching cannot false-note a live owner (it fires
        within a tick). A row that stops being stale clears the entry; the
        next stale episode speaks again.
        """
        now = datetime.now()  # noqa: DTZ005 - the scheduler reads local wall time throughout
        if not getattr(job, "owner_agent_id", ""):
            # Gate 1 can only fail on a truthy owner_agent_id (an empty one
            # short-circuits the match true), so this is belt-and-braces:
            # an unscoped row's shape belongs to the loop guard, not here.
            return
        age = sched_mod.bound_job_stale_age(job, now)
        seen = getattr(self, "_stale_bound_seen", None)
        if seen is None:
            seen = self._stale_bound_seen = {}
        if age is None:
            # Owner alive (or no proof of staleness): forget any pending note
            # so a returned owner is never announced as dead.
            seen.pop(job.id, None)
            return
        first = seen.get(job.id)
        if first is None:
            seen[job.id] = [now, False]  # first sighting: start the grace window
            return
        first_seen, announced = first
        if announced or now - first_seen < sched_mod.STALE_LOOP_GRACE:
            return
        first[1] = True
        LiteTUI._say_withheld(self, job,
                              f"bound to seat {job.owner_agent_id[:8]}, which "
                              f"has not fired it for {sched_mod.stale_span(age)}; "
                              "it will not run here")

    def _fire_job_owned(self, job, *, manual: bool = False) -> bool | None:
        """Deliver a job as a real user turn, holding if one is running.

        The slot is stamped and PERSISTED BEFORE delivery, not after. If the
        stamp came after, a crash mid-turn would leave the job looking unfired
        and it would run again on the next tick inside the same minute -- and
        the failure that produces duplicates is exactly the one you cannot see
        in a log that only records successes.
        """
        if restart_checkpoint.is_held(self):
            return
        if not LiteTUI._self_job_here(self, job):
            return False
        now = datetime.now()
        # Self jobs never enter the unscoped input queue. One persisted debt
        # survives refresh and coalesces all busy occurrences until next idle.
        if getattr(job, "owner_agent_id", "") and self._chat_running():
            if not job.deferred_slot:
                job.deferred_slot = sched_mod.slot_of(now)
                try:
                    sched_mod.save(self.jobs, paths.data_root())
                except OSError:
                    job.deferred_slot = None
                    self._system("Self schedule could not record its deferred fire.")
            return False
        # T1082: the level this job RECORDED at creation. Checked before
        # prepare_fire and the stamp, so a skipped job keeps its slot, run_count
        # and next_run_at for an instance that can run it (C5).
        level = sched_mod.level_of(job.tool_profile)
        why = seat_authority.withheld(self, level)
        if why:
            if manual:
                self._system(f"{job.label or job.id} not run: {why}")
                return False
            LiteTUI._say_withheld(self, job, why)
            return None
        blocked = sched_mod.prepare_fire(job, getattr(self, "convo_id", ""), now)
        if blocked:
            try:
                sched_mod.save(self.jobs, paths.data_root())
            except OSError:
                pass
            self._system(blocked)
            return
        prior_slot, prior_count = getattr(job, "last_fired_slot", None), job.run_count
        prior_deferred = getattr(job, "deferred_slot", None)
        job.deferred_slot = None
        job.last_fired_slot = sched_mod.slot_of(now)
        job.run_count += 1
        try:
            sched_mod.save(self.jobs, paths.data_root())
        except OSError:
            job.last_fired_slot, job.run_count = prior_slot, prior_count
            job.deferred_slot = prior_deferred
            self._system("Scheduled work was not delivered because its execution stamp could not be saved.")
            return False

        label = job.label or job.id
        text = job.prompt
        # 🔴 A SCHEDULED TURN RUNS AT THE LEVEL ITS JOB RECORDED WHEN IT WAS CREATED.
        # T1082, Owner: "we need new settings to set this at the time u create the
        # schedule ... it runs at the scheduled level". This supersedes T085 ("just
        # change it so schedule only runs auto mode"), which hardcoded AUTONOMOUS here.
        #
        # ⚠️ THIS LINE HAS NOW HELD FOUR VALUES: the job's own field, then
        # `settings.tool_policy_profile`, then T085's AUTONOMOUS, now the job's field
        # again. The conversation setting still does NOT reach here: changing how
        # autonomous the CHAT is must not silently change what a saved automation
        # may do.
        #
        # Nobody is at the keyboard when it fires, so the level decides WHICH actions
        # CONFIRM, and `_authorize_action`'s confirm_route decides WHO answers: in
        # Owner's own seat they are refused (tool_policy.UNATTENDED_SOURCES); in an
        # agent-spawned seat they go to the launching agent (T1049-B).
        #
        # 📌 Inbox mail is NOT a job -- it reads the chat's profile and only
        # its confirms are refused (tool_policy.UNATTENDED_SOURCES).
        profile = level
        source = "loop" if getattr(job, "kind", "cron") == "loop" else "cron"
        header = f"{source} {label} \u00b7 {job.schedule}"

        if job.new_conversation and not getattr(job, "owner_agent_id", "") and not self._chat_running():
            self._handle_command("/new")

        if self._chat_running():
            # QUEUED, never interrupting. A scheduled prompt is the LEAST
            # urgent kind of input there is -- nobody is waiting on it, so it
            # has no business cancelling something a human asked for.
            bubble = self._user_bubble(text, False, queued=True, header=header)
            self._pending_input.append(
                {"content": text, "text": text, "bubble": bubble,
                 "tool_profile": profile, "source": "scheduled"}
            )
            return True
        self._user_bubble(text, False, header=header)
        item = {"content": text, "tool_profile": profile, "source": "scheduled"}
        if getattr(job, "owner_agent_id", ""):
            item.update(owner_agent_id=job.owner_agent_id, owner_convo_id=job.owner_convo_id)
        hook_host.start_prompt(self, item)
        return True

    async def _contextualise_tool_result(self, name: str, raw: str) -> str:
        """What this tool result contributes to the CONVERSATION (tool_context).

        The tool bubble shows the raw result. Conversation output over the
        hard ceiling is excerpted with a pointer to the complete sidecar,
        regardless of the selected mode; smaller output keeps the mode's
        existing mask/summarise/verbatim behavior.
        """
        if len(raw) > tool_context.TOOL_RESULT_CAP:
            return tool_context.cap_tool_result(raw, self.convo_dir, paths.data_root(), name)
        plan = tool_context.plan_tool_result(
            self.settings.tool_context_mode,
            name,
            raw,
            self.settings.tool_context_threshold_chars,
        )
        if plan.route == tool_context.VERBATIM:
            return raw
        if self.convo_dir is None:
            # Nowhere durable to park the raw, so replacing it would be
            # destructive. Should not happen (a tool result implies a turn,
            # which implies a materialised conversation) — but "should not"
            # is not a guard.
            return raw
        sidecar = self.convo_dir / "tool-raw"
        path = sidecar / f"{len(self.conversation):05d}-{name}.txt"

        def _park() -> None:
            sidecar.mkdir(parents=True, exist_ok=True)
            path.write_text(raw, encoding="utf-8")

        try:
            await asyncio.to_thread(_park)
        except OSError:
            return raw  # could not store the raw -> do not replace it
        pointer = str(path)
        if plan.route == tool_context.ROUTE_MASK:
            return tool_context.render_mask(name, raw, pointer)

        # ROUTE_SUMMARISE: one throwaway side call. Its context is never
        # persisted anywhere — the main conversation never holds the raw.
        task = ""
        for m in reversed(self.conversation):
            if m.get("role") == "user":
                task = self._flatten(m.get("content"))
                break
        summary = ""
        # T640: the fold is a side call and now has its own model. A cold local
        # pick degrades to the main model rather than loading one, and says so
        # ONCE — per turn, not per fold, or a misconfiguration would narrate
        # itself into every tool result the turn produces.
        fold_model, fold_note = model_residency.resolve_side_call_model(
            self, getattr(self.settings, "tool_summary_model", None)
        )
        if fold_note and fold_note != getattr(self, "_last_fold_note", None):
            self._last_fold_note = fold_note
            self._system(f"[llm-tool-summ] {fold_note}")
        try:
            # T0408-I: a long tool run can outlast the server's idle unload. The fold
            # must not be the request that loads the model back; fall to the mask.
            refusal = await LiteTUI._spawned_worker_refusal(self, fold_model)
            if refusal:
                raise llm_backend.BackendError(refusal)
            from litetui.effort_scale import effort_body
            side_scale = (await asyncio.to_thread(getattr(self, "_effort_scale_now", lambda: None))
                          if fold_model == self.model_id else None)
            resp = await model_transport.for_app(self).create(
                purpose="tool-summary",
                model=fold_model,
                messages=[{
                    "role": "user",
                    "content": tool_context.summarise_prompt(task, name, raw),
                }],
                # Reuses the compact budget knob rather than minting a third
                # literal: it is already tuned for the local-model failure
                # where reasoning eats a small budget before any output.
                max_tokens=self.settings.compact_max_tokens,
                extra_body=effort_body(side_scale, "low") if side_scale is not None else {"reasoning_effort": side_call_reasoning_effort(
                    "low", self.backend.name, fold_model,
                    self.settings.lmstudio_graded_thinking_models,
                    self.backend.reasoning_levels(fold_model)
                    if hasattr(self.backend, "reasoning_levels") else (),
                )},
            )
            summary = (resp.choices[0].message.content or "").strip()
            why_no_summary = "side call returned an empty summary"
        except Exception as e:
            summary = ""
            why_no_summary = f"side call failed — {type(e).__name__}: {e}"
        if not summary:
            # Side call failed or produced nothing: fall back to the MASK.
            # Still non-lossy (the pointer survives), still cheap — and more
            # honest than a fabricated one-line "summary".
            #
            # The fallback is right; falling back SILENTLY is not. Without a
            # recorded reason, a backend that can never summarise degrades
            # every big result to a mask and nothing anywhere says why.
            line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {path.name}: {why_no_summary}\n"

            def _record() -> None:
                with (sidecar / "summarise-failures.log").open(
                        "a", encoding="utf-8") as f:
                    f.write(line)

            try:
                await asyncio.to_thread(_record)
            except OSError:
                pass  # the record must never take the fallback down with it
            return tool_context.render_mask(name, raw, pointer)
        return tool_context.render_summary(name, raw, pointer, summary)

    def _prefix_cache_backend(self) -> bool:
        """True on a backend whose server keeps a prefix cache that any change to the prompt's start throws away.

        The backends are the `prefix_cache_backends` setting (T1306-C; default NInfer, llama.cpp, Strata, Xolotl, LM Studio).
        It gates the compaction request and the rebuild that keeps message 0 byte-identical."""
        return getattr(self.backend, "name", "") in self.settings.prefix_cache_backends

    def _resident_builtins_backend(self) -> bool:
        """True where the built-in deferred tools ride from the first request (plugins/tool_search.py). NInfer only: widening
        it adds ~2,600 tokens of window to every request, and tool advertisement is P5's decision, not compaction's."""
        return getattr(self.backend, "name", "") == "ninfer"

    def _remember_chat_tools(self) -> list[dict]:
        """The tools a chat request advertises, kept so a compaction can send the SAME array (prefix cache)."""
        advert = getattr(self, "_tool_advert", None)
        self._last_chat_tools = advert.tools(self) if advert is not None else self._all_tools()
        if getattr(self, "_request_mode", None) == "small":
            self._last_chat_tools = [plain_start.trim(spec) for spec in self._last_chat_tools]
        return self._last_chat_tools

    def _all_tools(self) -> list[dict]:
        """Static tools + the `skill` tool + every MCP tool, as OpenAI specs."""
        return self.plugins.tool_specs()

    def _dispatch_for(self, name: str):
        """Resolve a tool name across all three sources, static first."""
        return self.plugins.dispatch_for(name)

    async def approve_for_child(self, event) -> bool:
        """T1049-B2: a supervised child's tool_approval_requested, answered by THIS
        parent's route (plan §5, gate Orchestrator d47235da). Owner's own parent asks
        him with NO deadline: his modal, or his GUI host. A locked parent asks its
        spawner by inbox, or its own host when it is itself supervised; a parent
        with no route refuses. Every outcome is logged (operation "child")."""
        name = str(event.get("tool") or "tool")
        args = event.get("input")
        decision = tool_policy.PolicyDecision(
            tool_policy.CONFIRM, str(event.get("profile") or ""), frozenset(),
            str(event.get("why") or "a supervised child asks"))
        route = seat_authority.confirm_route(self)
        if route == "spawner":
            return await approval_relay.ask_spawner(self, name, args, decision, "child") == "approved"
        if route == "refuse":
            approval_relay.record(self, "no_spawner", name, "child")
            return False
        wait_token = self._begin_wait("host" if self._rpc else "you", "approval")
        try:
            if self._rpc:
                # 0 = no deadline: Owner's keypress is never timed out (d47235da).
                answer = await tool_approval.approve_over_rpc(
                    self, name, args, decision, timeout=0 if route == "own" else None)
            elif getattr(getattr(self, "backend", None), "owns_native_turns", False):
                from litetui.claude_turn import approval_dialog
                answer = await approval_dialog(self, name, args, decision)
            else:
                answer = await show_dialog(
                    self, partial(ToolApprovalBody, name, args, decision),
                    modal_factory=partial(ToolApprovalScreen, name, args, decision))
        finally:
            self._end_wait(wait_token)
        approval_relay.record(self, "no_host" if answer is None else "approved" if answer else "denied",
                              name, "child")
        return bool(answer)

    def _policy_decision(self, name, args, policy, *, profile=None, workspace=None):
        """tool_policy.evaluate for this seat: the one decision _authorize_action acts on.

        Pure (no prompt, no side effect), so T1455-A's parallel batch can ask "would this run
        without a prompt?" with exactly the inputs the real call will meet."""
        return tool_policy.evaluate(
            # 🔴 THE FLOOR, NOT THE DEFAULT. If we cannot say what authority
            # this turn holds, the answer is the least authority -- never the
            # widest, and never a confirm profile that would prompt a room
            # with nobody in it. This read `INTERACTIVE` while INTERACTIVE was
            # also the settings default, so the two agreed by coincidence;
            # T084 moved the default to `autonomous` and that coincidence
            # became a contradiction pointing the permissive way.
            profile or getattr(self, "_active_tool_profile", None) or tool_policy.STRICT,
            policy,
            args,
            workspace or paths.ROOT,
            tool_name=name,
            shell=name.lower() if name.lower() in ("powershell", "bash") else None,
            active_conversation=getattr(self, 'convo_dir', None),
            # Opt-in only: launcher lifecycle binding is a separate stage.
            # AgentSession verifies ownership; never read this root from args.
            active_agent_memory_root=(self._agent_session.memory_root
                                      if getattr(self, '_agent_session', None) is not None else None),
            active_owner_memory_dir=getattr(self, '_owner_memory_dir', None),
            always_allow=(frozenset(self.settings.tool_always_allow or ())
                          | frozenset(getattr(self, '_session_allow', ()))),
            deny=frozenset(self.settings.tool_deny or ()),
            trusted_interpreters=getattr(self.settings, "tool_trusted_interpreters", ()),
            seat_name=getattr(getattr(self, "seat", None), "name", None),
        )

    async def _authorize_action(self, name, args, policy, *, profile=None, workspace=None, allow_prompt=True, stop_on_denial=True, hook_test=False):
        """Shared policy and approval door for tools and hook processes."""
        # T1085: FIRST, before evaluate, the floor, the relay and the modal. Only
        # Owner's own seat may directly write a data root's jobs.json; ownership is
        # not a profile cap or a spawner's to APPROVE (T1133 caps stay removed).
        shell = tool_policy.proven_shell(name, policy)
        if why := seat_authority.jobs_file_refusal(self, args, workspace or paths.ROOT, policy, shell=shell):
            return tool_denied("profile", app=self, name=name, reason=why), False
        if why := seat_authority.settings_file_refusal(self, args, workspace or paths.ROOT, policy, shell=shell):
            return tool_denied("profile", app=self, name=name, reason=why), False
        decision = self._policy_decision(name, args, policy, profile=profile, workspace=workspace)
        if decision.action == tool_policy.DENY:
            return tool_denied("profile", app=self, name=name, reason=decision.reason), False
        if decision.action == tool_policy.CONFIRM:
            if not allow_prompt:
                return tool_denied("profile", app=self, name=name, reason="approval unavailable during shutdown"), False
            # A non-owner seat routes any CONFIRM here independently of profile.
            # T1049-B routes by seat_authority.confirm_route. The ONE turn source read
            # here is `_hook_source` (Dijkstra D1).
            source = getattr(self, "_hook_source", None)
            route = seat_authority.confirm_route(self)
            # T0408-L, the ONE reserved insertion. Stage 1 only COUNTS and answers False.
            # No failure in it, an import error included, may alter the route below.
            try:
                from litetui import permission_judge
                stood_in = await permission_judge.stands_in(
                    self, name, args, decision, policy=policy, workspace=workspace,
                    route=route, source=source, hook_test=hook_test)
            except Exception:  # noqa: BLE001
                stood_in = False
            if stood_in:
                return None
            if route in ("spawner", "refuse"):
                status = ("no_spawner" if route == "refuse" else
                          await approval_relay.ask_spawner(self, name, args, decision, source))
                if route == "refuse":
                    approval_relay.record(self, status, name, source)
                if status == "approved":
                    return None
                # Only an APPROVE continues on a relay path (Marquee S1(b)): an
                # unattended turn that cannot get approval ends, rather than retry.
                # REGARDLESS of stop_on_denial (Dijkstra K1(a)): the Claude bridge
                # passes False and would otherwise let the turn go on. The ONE
                # exemption is the hook Test button, which runs no turn.
                reason = approval_relay.stop_line(self, name, status)
                if not hook_test:
                    self._stop_requested = True
                    self._stop_reason = reason
                    self._stop_cause = "approval"  # turn_end stopReason "approval" (B2)
                denial_kind = "approval-timeout" if status == "timeout" else "profile"
                return tool_denied(denial_kind, app=self, name=name, reason=reason), False
            # Nobody at the keyboard (inbox mail, a cron fire, a child's result):
            # refuse this ONE action in words, and let the rest of the turn go on.
            if route != "host" and source in tool_policy.UNATTENDED_SOURCES:
                if route == "hand":  # Marquee Q1: Owner's unmarked launch gains the log only
                    approval_relay.record(self, "no_spawner", name, source)
                # D4(b) (Ryan 2026-12-08: "Interactive seat asks"): presence is
                # a property of the SEAT, not of the message's origin. An
                # INTERACTIVE seat with a local (non-headless) UI FALLS THROUGH
                # to the dialog below on an unattended turn -- someone may be
                # watching the seat even though this turn was not typed.
                # Accepted trade-off: a 3 AM cron on such a seat waits on the
                # dialog. HEADLESS (_rpc -- T572's own marker) keeps the
                # in-words refusal: a keyboard dialog there waits on nobody.
                # Spawnerless seats never reach this branch (route refuse /
                # spawner answered above); any other profile level keeps the
                # refusal -- the fall-through is INTERACTIVE-only.
                if getattr(self, "_rpc", False) or decision.profile != tool_policy.INTERACTIVE:
                    # (c, 2026-12-08): the refusal names the signals that decided
                    # it -- source, route; the profile rides on `decision`.
                    return tool_denied("profile", app=self, name=name,
                                       reason=tool_policy.unattended_refusal(
                                           decision, source=source, route=route)), False
            # Sidebar or modal, decided by the setting. `show_dialog` — not
            # `open_dialog` — because this frame ALREADY awaits, and the whole
            # turn is blocked on the answer. It returns the body's value, or
            # None on cancel: the same falsy-on-cancel contract
            # `push_screen_wait` had, so `not answer` below is unchanged.
            #
            # T577: A HEADLESS CHILD HAS NO KEYBOARD, SO THE QUESTION GOES TO
            # ITS HOST. The branch is HERE, at the awaiting caller, and not
            # inside `show_dialog`: that door is generic and three other
            # callers use it with no approval semantics at all, so an rpc
            # branch in there would make every dialog rpc-aware to serve one.
            # the user, 2026-09-10: "i want the approvals to route threw frontier
            # chat GUI".
            if self._rpc:
                wait_token = self._begin_wait("host", "approval")
                try:
                    answer = await tool_approval.approve_over_rpc(
                        self, name, args, decision
                    )
                finally:
                    self._end_wait(wait_token)
                # None is NOT DENIED. See approve_over_rpc: one is a person
                # choosing, the other is a host that never spoke, and they
                # owe the model different sentences.
                unanswered = answer is None
                if route == "host":  # T1049-B: every relay outcome is logged
                    approval_relay.record(self, "no_host" if unanswered else
                                          "approved" if answer else "denied", name, source)
            else:
                wait_token = self._begin_wait("you", "approval")
                try:
                    if getattr(getattr(self, "backend", None), "owns_native_turns", False):
                        from litetui.claude_turn import approval_dialog
                        answer = await approval_dialog(self, name, args, decision)
                    else:
                        answer = await show_dialog(
                            self,
                            partial(ToolApprovalBody, name, args, decision),
                            modal_factory=partial(ToolApprovalScreen, name, args, decision),
                        )
                finally:
                    self._end_wait(wait_token)
                unanswered = False
            # `not answer` covers three cases on purpose: DENIED, and None from
            # a screen dismissed without a value, and any future falsy answer.
            # ToolApproval.__bool__ is what keeps this line correct now that the
            # modal returns a tri-state instead of a bool.
            # "Asks first": No means not this one. The model is told and goes on talking.
            if not answer and not unanswered and decision.profile == tool_policy.ASK:
                return tool_denied("by-user-go-on", app=self, name=name), False
            if not answer:
                if not stop_on_denial:
                    return tool_denied("no-host" if unanswered else "by-user", app=self, name=name), False
                # DENY STOPS THE TURN (the user, 2026-08-24 — asked whether this
                # should replace or supplement the existing verb, answered
                # REPLACE). The refusal is still returned and still recorded,
                # so the transcript says what happened; the loop just does not
                # get another round-trip to work around it with.
                #
                # The reason is set alongside the flag because the loop's tail
                # otherwise reports "reached N tool iterations" for ANY early
                # break — see _stop_reason.
                self._stop_requested = True
                if route == "host":  # a supervised child: its host reads the reason (B2)
                    self._stop_cause = "approval"
                if unanswered:
                    # SAY IT. A timeout that reads as "you denied" would tell
                    # the model a person refused, and a person who refused is
                    # a reason to stop asking -- so a broken host would look
                    # like a settled decision, forever.
                    self._stop_reason = (
                        f"[stopped — no host answered the approval for {name} "
                        f"within {tool_approval.APPROVAL_TIMEOUT_S:.0f}s; denied]"
                    )
                    return tool_denied("no-host", app=self, name=name), False
                self._stop_reason = f"[stopped — you denied {name}]"
                return tool_denied("by-user", app=self, name=name), False
            if answer.remember and decision.profile == tool_policy.ASK:
                # "Always for this session": never written down, gone when LiteTUI closes.
                if not hasattr(self, '_session_allow'):
                    self._session_allow = set()
                self._session_allow.add(tool_policy.rule_key(name, decision.capabilities))
            elif answer.remember:
                self._remember_tool_rule(name, decision.capabilities)
        return None

    # ── Loop breaker ─────────────────────────────────────────────────────
    #
    # Measured 2026-09-19 (convo b4c93292): a 4b model called `chrome shot`
    # 16+ times in one turn — same arguments, byte-identical result every
    # time — after the real blocker (a filter below the fold, no scroll
    # tool) stopped being reachable. Its reasoning even NAMED the loop
    # ("I keep taking screenshots") while the action stayed fixed, and it
    # confabulated a history it never had. Nothing between model and tool
    # noticed, so nothing stopped it.
    #
    # Deliberately conservative, because the same shape is also legitimate:
    # a poll (job status, relay wait, inbox check) repeats an identical
    # call until the world changes. The one thing a stuck loop has that a
    # live poll does not is an UNCHANGED answer — so the breaker only
    # escalates while the results are byte-identical, and a changed result
    # breaks the run.
    #
    # Escalation, then a wall: the 2nd-4th identical no-change call gets a
    # note appended to its result — which also breaks the attractor, since
    # the results stop being byte-identical for a model that was just
    # pattern-matching (call, result) pairs. The 5th and on are refused
    # before they run.

    @staticmethod
    def _loop_key(args: object) -> str:
        if isinstance(args, dict):
            try:
                return json.dumps(args, sort_keys=True, default=str)
            except (TypeError, ValueError):
                return repr(sorted((k, str(v)) for k, v in args.items()))
        return repr(args)

    def _loop_run(self, name: str, key: str) -> list[str]:
        """Trailing history results for this (tool, args) pair, newest first."""
        hist = getattr(self, "_loop_history", None) or []
        run = []
        for h_name, h_key, h_result in reversed(hist):
            if h_name == name and h_key == key:
                run.append(h_result)
            else:
                break
        return run

    def _loop_refusal(self, name: str, args: object) -> str | None:
        """Refuse a call that is deep in a no-change repetition, else None."""
        run = self._loop_run(name, self._loop_key(args))
        if len(run) >= 4 and len(set(run)) == 1:
            return (
                f"[loop-break] refused — this would be the {len(run) + 1}th call to "
                f"`{name}` with the same arguments, and every one of the previous "
                f"returned the SAME result. No state change is happening, so this "
                f"call would do nothing new. Use a different tool or different "
                f"arguments to move the state — or tell the user what is blocked, "
                f"instead of calling again. If you are legitimately WAITING on "
                f"this call, say so to the user and wait before checking again "
                f"(e.g. `bash sleep 15`); any different call in between resets "
                f"this guard."
            )
        return None

    def _loop_warn(self, name: str, args: object, result: str) -> str:
        """Escalating note appended after the call, so repeats read as NEW."""
        run = self._loop_run(name, self._loop_key(args))  # includes this call
        if not (2 <= len(run) <= 4 and len(set(run)) == 1):
            return result
        if len(run) == 2:
            note = (
                "\n[loop-watch] 2nd identical call to this tool with the same "
                "result. If a change was expected, check it landed — or try a "
                "different approach."
            )
        else:
            note = (
                f"\n[loop-watch] {len(run)}th identical call with the same result "
                "— the state is not moving. The next such call will be refused. "
                "Change the tool or the arguments, or report the blocker to the "
                "user."
            )
        return result + note

    def _loop_record(self, name: str, args: object, result: str) -> None:
        hist = getattr(self, "_loop_history", None)
        if hist is None:
            self._loop_history = hist = []
        hist.append((name, self._loop_key(args), result))
        if len(hist) > 12:
            del hist[: len(hist) - 12]

    async def _execute_tool(self, name: str, args: dict, *, hooks_enabled=True) -> tuple[str, bool]:
        """Honey-token tripwire around the door: a planted fake secret in the arguments refuses the
        call; one in the result replaces it, so the model never reads the value. No store = no-op."""
        from litetui import honeytoken
        try:
            args_text = json.dumps(args, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            args_text = str(args)
        if honeytoken.count_hits(args_text):
            honeytoken.alarm(f"{name} arguments")
            return honeytoken.BLOCK_MESSAGE, False
        # Called through the class so test doubles that borrow _execute_tool still reach the door.
        result, ok = await LiteTUI._execute_tool_door(self, name, args, hooks_enabled=hooks_enabled)
        if honeytoken.count_hits(result if isinstance(result, str) else str(result)):
            honeytoken.alarm(f"{name} result")
            return honeytoken.BLOCK_MESSAGE, False
        return result, ok

    async def _execute_tool_door(self, name: str, args: dict, *, hooks_enabled=True) -> tuple[str, bool]:
        """The one host authorization door before any tool side effect."""
        from litetui.tool_events import external_lifecycle
        if not external_lifecycle():
            self._rpc_emit({"type": "tool_call", "name": name, "args": args})
        # THE TOGGLE IS ENFORCED HERE, BEFORE RESOLUTION, so a disabled tool
        # cannot run even if another branch is added above the policy gate.
        # ok=False because nothing executed — callers use that flag to record
        # writes, and no write happened.
        # 🔴 DELIBERATELY NOT EXECUTABLE, AND THE TEXT FORM IS DELIBERATELY NOT
        # PARSED: detect-and-execute would defeat the one guarantee this
        # setting exists to make.
        if not self.tools_enabled:
            return tool_denied("tools-off", app=self), False
        # MCP maintenance is reconnecting servers off-loop; the dispatch map is
        # being rebuilt. Pause ALL tool dispatch (conservative — an MCP tool
        # could route to a server mid-reconnect, and classifying non-MCP dynamic
        # tools as safe here would be guesswork). Cleared the moment it ends.
        if getattr(self, "_mcp_maintenance", False):
            return "[denied] tool calls are paused during MCP maintenance; retry in a moment", False
        # A reconcile whose dispatch rebuild FAILED leaves the map stale; tools
        # stay blocked (not "retry in a moment") until a later reconcile rebuilds
        # it, so a call can never route through a map that no longer matches the
        # servers. Cleared only when a rebuild verifiably installs the map.
        if getattr(self, "_mcp_dispatch_blocked", None):
            return ("[denied] MCP tool dispatch is blocked: the tool map failed to rebuild. "
                    "Run /mcp reconcile to retry, or restart."), False
        # 🔴 THE SECOND MECHANISM, AND IT IS NOT REDUNDANT WITH WITHHOLDING THE
        # SCHEMA. `PluginRegistry.tool_specs` already hides a switched-off tool
        # from the model, but `dispatch_for` deliberately does not consult
        # gates — "dispatch has never been gated, only the offer is". So a name
        # the model REMEMBERS still arrives here.
        #
        # The case that makes this necessary rather than merely prudent is the
        # ordinary one: a tool used earlier in THIS conversation and switched
        # off mid-session. Its call and its result are already in the
        # transcript, so withholding the schema removes it from the inventory
        # while leaving a worked example of using it in the history — and a
        # model imitating its own transcript is exactly the T072 mechanism.
        # No amount of schema withholding reaches that; only this line does.
        #
        # Before resolution, for the same reason the global toggle is: a tool
        # the user switched off must not run even if a branch is added above.
        if name in (self.settings.tools_disabled or ()):
            return tool_denied("tool-disabled", app=self, name=name), False
        bench = getattr(self, "_bench", None)
        if bench is not None and name not in bench.tools_allow:
            # Not "the user switched it off": in a bench run the tool does not exist.
            return tool_denied("unknown-tool", app=self, name=name), False
        # LOOP-BREAK (tracker above): a call deep in a no-change repetition is
        # refused BEFORE it runs, so a stuck model spends its round reading the
        # refusal instead of performing another dead action.
        if loop_refusal := self._loop_refusal(name, args):
            return loop_refusal, False
        fn = self._dispatch_for(name)
        if fn is None:
            return tool_denied("unknown-tool", app=self, name=name), False
        policy = self.plugins.policy_for(name)
        if policy is None:
            return tool_denied("no-metadata", app=self, name=name), False
        # T1418: THE EGRESS SCAN. This is the one door every tool call passes (typed turns, inbox,
        # cron, Codex and Claude bridges, GUI RPC), so a network target in ANY string argument of a
        # network- or process-capable tool is refused here, in words, before the approval prompt
        # and before any side effect. Off the event loop: it may resolve names.
        if egress_guard.scan_applies(policy) and (
            egress_refusal := await asyncio.to_thread(egress_guard.scan_call, name, args, policy, app=self)
        ):
            return egress_refusal, False
        if name == "write" and isinstance(args.get("path"), str) and args["path"]:
            # Bind policy and execution to the same cwd-based target, even if cwd changes while approving.
            from litetui.tool_paths import resolve_tool_path as _resolve_path  # the one tool/guard resolver
            try:
                args = {**args, "path": str(_resolve_path(args["path"]))}
            except (OSError, RuntimeError, ValueError) as exc:
                return f"[error] write path cannot be resolved: {exc}", False
        if name in ("bash", "powershell") and args.get("cwd") not in (None, ""):
            # T1455-C: same binding for a shell's own cwd, so the policy (deny floor included)
            # judges the folder the command will actually run in.
            from litetui.tool_paths import resolve_tool_path as _resolve_path  # the one tool/guard resolver
            raw_cwd = args["cwd"]
            try:
                where = _resolve_path(raw_cwd) if isinstance(raw_cwd, str) else None
            except (OSError, RuntimeError, ValueError):
                where = None
            if where is None or not where.is_dir():
                return f"[error] cwd is not an existing directory: {raw_cwd!r}", False
            args = {**args, "cwd": str(where)}
        hook_profile = getattr(self, "_active_tool_profile", None) or tool_policy.STRICT
        authorize = getattr(self, "_authorize_action", partial(LiteTUI._authorize_action, self))
        refusal = await authorize(name, args, policy, profile=hook_profile)
        if refusal:
            return refusal
        hook_context = hook_host.context(self)
        run_hooks = (hooks_enabled and getattr(self, "hook_config", None) is not None
                     and not getattr(self, "_hooks_suppressed", False))
        if run_hooks:
            gate = await hook_host.dispatch(self, "tool_before", {"tool": name, "args": args},
                                            profile=hook_profile, captured=hook_context)
            if not gate.allowed or self._stop_requested:
                return f"[hook denied] {gate.reason}", False
        # A human approval or before-hook may have changed the native inventory.
        from litetui.codex_inventory import current_dispatch_denial
        if inventory_denial := current_dispatch_denial(self, name):
            return inventory_denial, False
        # BACKGROUND (T499): the model asked not to wait. Authorization above
        # is identical — the profile decision and any CONFIRM are taken HERE,
        # once, at fire time — and the door is still the one call below: the
        # awaitable is built once and either awaited now or handed to a
        # worker that awaits it. `tools/tool_door_gate.py` counts that call.
        # Only a tool whose schema declares `background` may leave the turn (T517,
        # the user: "not everything should be backgroundable"): the flag on any other
        # tool is dropped, and the auto-promotion below never applies to it.
        may_bg = tasks_mod.backgroundable(name)
        from litetui import parallel_tools
        # 🔴 A BACKGROUNDABLE TOOL'S HOME MUST EXIST BEFORE ANY SIDE EFFECT (T0132).
        # Auto-promotion hands over a call that is ALREADY RUNNING, and a
        # materialise failure at `_start_background` would then leave that work
        # untracked: no row, no wake, no `/tasks kill`. So the conversation is
        # born HERE, before the awaitable exists, and a failure comes back as an
        # ordinary tool failure with nothing started. Only tools whose schema
        # declares `background` pay this (a staged seat that runs a foreground
        # shell now gets its directory); reads, edits and MCP calls do not.
        # `_start_background` keeps its own call as the defence for a creator
        # reached some other way.
        if may_bg:
            try:
                self._materialise_convo()
            except Exception as e:
                return (f"[error] {name} not started: its conversation could not be created "
                        f"({type(e).__name__}: {e})"), False
        background = may_bg and isinstance(args, dict) and bool(args.pop("background", False))
        if isinstance(args, dict):
            args.pop("background", None)
        aw = asyncio.to_thread(fn, args)
        if run_hooks:
            aw = self._observe_tool_outcome(name, dict(args), aw, hook_profile, hook_context)
        parallel_tools.launched()  # authorized: the next call of this run may start
        if background:
            return self._start_background(name, args, aw), True
        process_slot = tasks_mod.ProcessSlot() if may_bg else None
        if process_slot is not None:
            aw = tasks_mod.run_in_process_slot(aw, process_slot)
        # AUTO-PROMOTION (T517, the user: "the calls are still blocked is it off by
        # default or something ?"): the model almost never asks for background,
        # so a call still running after the settings threshold becomes a
        # background task on its own — the same future, handed over, never a
        # second start. 0 turns it off.
        limit = int(getattr(self.settings, "tool_auto_background_s", 0) or 0) if may_bg else 0
        done, fut = await tasks_mod.wait_or_promote(aw, limit)
        if not done:
            return self._start_background(name, args, fut, promoted_after=limit,
                                          process_slot=process_slot), True
        await parallel_tools.in_call_order()  # the loop breaker records in call order
        try:
            result = str(fut.result())
        except Exception as e:
            # A repeated FAILURE is a loop too (identical error strings), so it
            # records as well.
            self._loop_record(name, args, f"[error] {type(e).__name__}: {e}")
            return f"[error] {type(e).__name__}: {e}", False
        # Record the RAW result — the loop check compares tool output, not the
        # notes we append below.
        self._loop_record(name, args, result)
        staged = self._maybe_stage_shot(name, args, result)
        return self._loop_warn(name, args, staged), True

    def _parallel_background_plan(self, calls) -> set:
        """The round's call indexes to start with background=true: two or more LOCAL subagent calls always
        (parallel_tools.LOCAL_FANOUT), and T1455-C's shells when parallel_tool_calls is on.

        Only the decision lives here; each call still goes through _execute_tool, and a planned
        one takes the existing T499 background path there (see parallel_tools)."""
        if len(calls) < 2:
            return set()
        from litetui import parallel_tools
        parsed = []
        for i, slot in calls:
            try:
                args = json.loads(slot["arguments"] or "{}")
            except Exception:
                args = None
            parsed.append((i, slot["name"], args))
        named = [(name, args) for _, name, args in parsed]
        # Local subagents fan out whatever parallel_tool_calls says (parallel_tools.LOCAL_FANOUT: why).
        plan = parallel_tools.local_fanout_plan(named, backgroundable=tasks_mod.backgroundable,
                                                local=self._subagent_child_is_local)
        if getattr(self.settings, "parallel_tool_calls", False):
            file_writes = {tool_policy.WORKSPACE_WRITE, tool_policy.EXTERNAL_WRITE,
                           tool_policy.DESTRUCTIVE_IRREVERSIBLE}

            def writes(name, args):
                policy = self.plugins.policy_for(name)
                # No policy = unknown effects: treat as a write, which only keeps a shell foreground.
                return policy is None or bool(set(policy.classify(args, paths.ROOT)) & file_writes)

            plan |= parallel_tools.background_plan(named, backgroundable=tasks_mod.backgroundable, writes=writes)
        if plan:
            self._rpc_emit({"type": "parallel_tools", "calls": len(calls), "backgrounded": len(plan)})
        return {parsed[k][0] for k in plan}

    def _overlap_waves(self, calls) -> dict[int, list]:
        """The round's runs of calls that may overlap (parallel_tools.overlap_waves), keyed by the
        first call's index: [(index, name, args), ...]. A run of one is left to the loop."""
        if len(calls) < 2:
            return {}
        from litetui import parallel_tools
        parsed = []
        for i, slot in calls:
            try:
                args = json.loads(slot["arguments"] or "{}")
            except Exception:  # noqa: BLE001 - unreadable arguments run alone; the loop reports them
                args = None
            parsed.append((i, slot["name"], args if isinstance(args, dict) else None))

        def describe(name, args):
            hints = self.mcp.hints(name) if name.startswith("mcp__") else None
            return parallel_tools.describe(name, args, hints=hints)

        waves = parallel_tools.overlap_waves([(name, args) for _, name, args in parsed], describe)
        return {parsed[wave[0]][0]: [parsed[k] for k in wave] for wave in waves if len(wave) > 1}

    def _subagent_child_is_local(self, args) -> bool:
        """Will this subagent call's child run on a local engine, and may it (the expert toggle)? The same route
        complete_child takes (subagent_routing.resolve_route, or the call's own backend + model); False when
        local children are off, so a refused child keeps today's foreground order."""
        from litetui.settings_runtime import service_for
        from litetui.subagent_routing import LOCAL_BACKENDS, resolve_route
        _, enabled = service_for(self).global_value("allow_local_subagents")
        if not enabled:
            return False
        explicit_model = str(args.get("model") or "").strip() or None
        explicit_backend = str(args.get("backend") or "").strip() or None
        backend = explicit_backend or resolve_route(self, explicit_model)["backend"]
        return backend in LOCAL_BACKENDS

    async def _observe_tool_outcome(self, name, args, aw, profile, captured):
        result, ok, cancelled = "", False, False
        try:
            result = await aw
            slot = tasks_mod.PROCESS_SLOT.get()
            task = tasks_mod.CURRENT.get() or (slot.task if slot is not None else None)
            cancelled = task.state == tasks_mod.KILLED if task else self._stop_requested
            ok = not cancelled
            return result
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:
            result = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            await hook_host.dispatch(self, "tool_after",
                {"tool": name, "args": args, "result": str(result), "ok": ok,
                 "cancelled": cancelled}, profile=profile, captured=captured)

    # ── background tasks (T499) ──────────────────────────────────────────
    #
    # A tool call the turn does not wait for. Input -> do work -> output,
    # with the output arriving as INPUT NOBODY TYPED — so it is delivered
    # down `_deliver_inbox`, the funnel mail and cron already use: held
    # mid-turn, flushed after, wakes the agent unattended. Why the result
    # cannot be a late role:"tool" message is in tasks.py's docstring.

    def _start_background(self, name: str, args: dict, aw, promoted_after: float | None = None,
                          process_slot=None) -> str:
        # 🔴 THE ROW'S HOME MUST EXIST BEFORE THE ROW DOES (T0132). Every turn
        # starter materialises the conversation first, but two routes reach a
        # tool with it still STAGED: `gui.tools.execute` (no turn at all) and
        # `/skill` (streams without materialising). A store save into a staged
        # conversation would mkdir a half-born `.convos/<id>/`, and skipping the
        # save would drop an accepted row. `_execute_tool` already materialised
        # BEFORE the call started (so a failure there starts nothing); this call
        # is the idempotent defence at the ONE creator for any route that does
        # not pass through it. Visible consequence: a conversation directory
        # appears when the first background-capable tool runs on a fresh seat.
        self._materialise_convo()
        task = tasks_mod.new_task(name, args, getattr(self, "convo_id", ""))
        task._pending_process_handoff = not promoted_after or process_slot is not None
        if promoted_after:
            # The call began in the FOREGROUND, so its child (a shell) sits in the
            # cancel slot, not on a task. It is the task's now — `/tasks kill` needs
            # the handle, and the cancel button must not reach a backgrounded child.
            if process_slot is not None:
                tasks_mod.promote_process(process_slot, task, ttyguard.CANCELLABLE)
            else:
                task.proc, ttyguard.CANCELLABLE["proc"] = ttyguard.CANCELLABLE.get("proc"), None
        self.bg_tasks[task.id] = task
        self._save_background()
        # 🔴 NO `label=` HERE. `tasks.label_of` returns the first 60 characters
        # of the call's `command` or `prompt` (tasks.py:96), so passing it wrote
        # the request itself into the ALWAYS-ON runtime log -- the exact thing
        # `PROHIBITED` in tests/test_runtime_log_producers.py names, and `label`
        # is in that set by name. The chat line and the Background panel still
        # show it; the log gets the id and the tool, which is what a log needs to
        # correlate a failure without carrying what the user typed.
        runtime_log.record("task.started", task_id=task.id, tool=name)
        # Its own group, NOT "chat": `_stream` is exclusive in "chat", and a
        # worker started there would cancel the turn that started it.
        self.run_worker(
            self._run_background(task, aw),
            name=task.id, group="tasks", exclusive=False, exit_on_error=False,
        )
        return tasks_mod.start_text(task, paths.data_root(), promoted_after=promoted_after)

    async def _run_background(self, task, aw) -> None:
        # Set in THIS task's context before the door runs: asyncio.to_thread
        # copies the context when it executes, so `_run_shell` sees the task
        # and parks the child on it instead of the foreground cancel slot.
        tasks_mod.CURRENT.set(task)
        try:
            result, ok = str(await aw), True
        except Exception as e:
            result, ok = f"[error] {type(e).__name__}: {e}", False
        # The same cleaning a foreground result gets: this text goes to a log and, as mail, to the model.
        result = await asyncio.to_thread(sanitize.clean, tasks_mod.bound_output(result))
        text = tasks_mod.finish(task, result, ok, paths.data_root())
        self._save_background()
        runtime_log.record(
            "task." + task.state, task_id=task.id, tool=task.tool,
            seconds=round(task.seconds, 1),
        )
        self._deliver_inbox({"from": "task", "priority": "normal", "body": text})

    def _save_background(self) -> None:
        """The task set MOVED: persist it, and repaint the footer.

        🔴 THE REPAINT IS HERE BECAUSE THIS IS THE ONE PLACE EVERY TRANSITION
        ALREADY PASSES THROUGH — start, finish and kill. `ctx_label_text` is a
        PROPERTY: it recomputes correctly on every call, so the chip was never
        wrong, it was never ASKED. `_start_background` and `_run_background`
        both move `bg_tasks` and neither had any reason to touch the footer, so
        the label kept whatever it was painted with the last time something
        unrelated refreshed it — which is why the user's screenshot (2026-09-10
        20:5x) showed `bg:1` beside a Background panel reading 0 after a 300s
        timeout finished. The panel was right: its `sync()` rebuilds on the
        membership change. The chip had simply not been repainted since.

        ⚠️ THE PANEL AND THE CHIP WERE ALREADY ONE SOURCE (`tasks.split_live`),
        so this is not a second reader being reconciled — adding one would have
        been the wrong fix. What was missing is that a background task finishing
        is the only state change in this app with NO user action attached to
        hang a repaint on.

        ⬜ A FINISHING TASK CANNOT WAIT FOR THE NEXT UNRELATED REFRESH, which is
        what made this look intermittent: a seat that keeps typing repaints the
        footer constantly and never sees it; a seat that fires a long task and
        waits sees a stale chip for as long as it waits.
        """
        try:
            tasks_mod.save_by_convo(self.bg_tasks.values(), agent_session=getattr(self, '_agent_session', None))
        except (tasks_mod.StoreNotBorn, OSError) as e:
            # The task must keep running, so this does not raise - but it is
            # never silent: an accepted row that cannot be kept is the failure
            # T0132 exists to make loud. `_start_background` materialises first,
            # so StoreNotBorn here means a creator stopped doing that.
            self._report_task_store_error(e)
        # AFTER the save, and deliberately not inside the try: a store that
        # cannot be written is a reason to keep going, not a reason to leave the
        # footer lying about what is running.
        self._refresh_ctx_label()

    def _report_task_store_error(self, e: Exception) -> None:
        """Say once per distinct failure that task rows are not being kept.

        Once, because a store that has gone away fails on every transition and a
        repeat would bury the conversation - the same rule as
        `ConversationRepository.note_error`. The runtime log keeps every word.
        """
        key = (type(e).__name__, str(e))
        if key in self._task_store_reported:
            return
        self._task_store_reported.add(key)
        runtime_log.record_error("task_store_unwritable", detail=f"{type(e).__name__}: {e}", exc=e)
        try:
            self._system(
                f"[task store] background task rows are not being saved: {type(e).__name__}: {e}. "
                "The task keeps running, but its row may not survive a restart."
            )
        except Exception:
            pass  # not mounted yet; the runtime log has it

    def _bind_task_store(self) -> None:
        """Load the bound conversation's task rows (T0132). Called by `_resume`.

        A STAGED conversation has no directory, hence no rows and nothing to
        migrate: it is bound by `_materialise_convo` creating an empty store on
        the first save. A resumed one tops up from the legacy shared file
        (copy-only, every time - see `tasks.topup`) and merges its rows into
        `bg_tasks`, leaving tasks this process runs for other conversations alone.
        """
        d = self.convo_dir
        if d is None or not d.is_dir():
            return
        try:
            tasks_mod.bind(self.bg_tasks, d, paths.data_root(), agent_session=getattr(self, '_agent_session', None))
        except OSError as e:
            self._report_task_store_error(e)

    def _kill_background(self, task_id: str) -> str | None:
        """Kill one background task. Returns None when it was killed, otherwise
        the reason it was not — same text the chat line carries.

        🔴 THE RETURN EXISTS FOR THE RPC CALLER (T571), and the refusals are the
        point of it. `--rpc` must answer ok/error, and the two conditions below
        are the whole difference between a kill and a no-op. A second copy of
        them on the rpc side would be a kill that reports success and takes
        nothing down — the process outlives the confirmation. `/tasks kill`
        ignores the return and behaves exactly as before.
        """
        task = self.bg_tasks.get(task_id)
        if task is None or task.convo_id != self.convo_id:
            reason = f"no task {task_id}"
            self._system(reason)
            return reason
        accepted, proc = tasks_mod.request_kill(task)
        if not accepted:
            reason = f"{task_id} is {task.state}; nothing to kill"
            self._system(reason)
            return reason
        # 🔴 THE THIRD TRANSITION, AND IT WAS NOT PERSISTED EITHER. A kill moved
        # the state in memory only: the store still said `running`, so
        # `tasks.load` marked it LOST at the next boot rather than KILLED — a
        # task reported as "gone with the app" when it was deliberately stopped.
        # The same call now also repaints the footer, which is what takes the
        # chip down; see `_save_background`.
        self._save_background()
        self.notify(f"Killing {task_id}…", timeout=2)
        if proc is not None:
            self._kill_background_tree(task)
        # Otherwise the local runner observes KILLED before spawn, or claims
        # the kill when a spawn already in flight attaches its handle.
        return None

    @work(thread=True, group="cancel")
    def _kill_background_tree(self, task) -> None:
        """Off the UI thread, like `_cancel_tool_tree`: kill_tree can block for seconds."""
        proc = task.proc
        killed = ttyguard.kill_tree(proc.pid, proc)
        msg = (
            f"{task.id} killed" if killed
            else f"{task.id}: kill could not be confirmed — the process may still be running"
        )
        self.call_from_thread(
            self.notify, msg, timeout=4, severity="information" if killed else "warning",
        )

    def _remember_tool_rule(self, name: str, capabilities: frozenset[str]) -> None:
        """Record "always allow" so the same question is not asked twice.

        Keyed by tool AND the capabilities that triggered THIS prompt, so the
        rule grants exactly the authority the human was shown and nothing
        wider.  The same tool asking for more prompts again.

        A failed write costs one repeated prompt next session; raising here
        would fail the tool call the human just approved, which is the worse of
        the two.  The in-memory rule still holds for the rest of this session,
        and the message says so rather than leaving a silent half-success.
        """
        key = tool_policy.rule_key(name, capabilities)
        if key in self.settings.tool_always_allow:
            return
        self.settings.tool_always_allow.append(key)
        try:
            settings_runtime.persist_or_raise(self, self.settings)
        except OSError:
            self._system(
                f"could not save the always-allow rule for {key} "
                "— it holds for this session only"
            )

    def _ordinary_prompt_text(self, name: str, *, fresh: bool = False) -> str:
        from litetui import prompt_overrides
        from litetui.seat_prompts import authored_text
        return authored_text(prompt_overrides.text_for(self, name + ".md", fresh=fresh))

    def _with_ordinary_instructions(self, floor: str) -> str:
        # BASE already preserves the original floor + ordinary byte order.
        seat = self._ordinary_prompt_text("seat-instructions")
        return floor + ("\n\n[LiteTUI seat instructions]\n" + seat if seat else "")

    def _system_prompt_text(self) -> str:
        """The base prompt: the registry's fold of its PROMPT_ORDER slots.

        Single builder so the tools toggle, plan mode and /new cannot disagree
        about the base. It carries NO store or index body: those are appended
        to message 0 by `_inject_store_once` / `_inject_index_once` on the next
        request. The store receipt is reset here, so a rewrite of message 0
        from this builder is followed by a fresh snapshot. Host sections are
        registered in __init__, the skills index by the skills plugin.
        """
        from litetui.store_identity import capture
        self._prompt_store_identity = capture(self)
        self._store_injected = False
        if getattr(self, "_tool_advert", None) is not None:
            self._tool_advert.reset(self.plugins)  # a rebuilt message 0 takes a fresh tool snapshot (T1306-D)
        return self._compose_system_text()

    def _compose_system_text(self, *, replace=None) -> str:
        if getattr(self, "_bench", None) is not None:
            return self._bench.system_prompt
        from litetui import seat_prompts
        launch = seat_prompts.launch_text(self)
        base = self._with_ordinary_instructions(self.plugins.compose_prompt(replace=replace))
        if getattr(self, "tools_enabled", False):
            from litetui.parallel_tools import OVERLAP_NOTE, PROMPT_NOTE  # T1455
            base += "\n\n" + (PROMPT_NOTE if getattr(self.settings, "parallel_tool_calls", False)
                               else OVERLAP_NOTE)
        from litetui.language_dialog import language_line
        # Ryan 2026-12-04: the preferred language goes in the system prompt for all thinking and answers. A first
        # run with no one to ask uses English for that session only (`_language_fallback`, never saved).
        lang = language_line(getattr(self.settings, "preferred_language", "")
                             or getattr(self, "_language_fallback", ""))
        if lang:
            base += "\n\n" + lang
        return ((launch + "\n\n" if launch else "") + base
                + "\n\nEnd each FINAL answer with <recap>two short lines: what you did and result, about 40 tokens</recap>. Do not put this tag in interim tool calls.")

    def _host_prompt_message(self) -> dict:
        base = self._system_prompt_text()
        floor = prompt_compiler.compile_prompt_file(
            paths.SYSTEM_PROMPT_FILE, root=paths.ROOT, user_name=self.settings.user_name).strip()
        # Fleet text is a suffix: request-time base recomposition must preserve it.
        content = base
        if getattr(getattr(self, "seat", None), "registered", False):
            content = appsvc.extend_system_text(
                base, self._fleet_identity_sentence() + load_prompt("harness-capabilities", app=self))
        return {"role": "system", "content": content, "litetui_prompt_owner": 1, "litetui_prompt_version": 2,
                "litetui_prompt_base": base, "litetui_prompt_ordinary_start": len(floor) + 2,
                "litetui_ordinary_text": self._ordinary_prompt_text("ordinary-instructions").strip(),
                "litetui_seat_text": self._ordinary_prompt_text("seat-instructions")}

    def _load_system_prompt(self) -> None:
        message = self._host_prompt_message()
        if message["content"]:
            self._append(message)

    # ── Store injection ──────────────────────────────────────────
    #
    # memory.md / soul.md / handoff.md are read from disk and appended to
    # message 0 as a SNAPSHOT when its recorded injection receipt is false, and
    # persisted together with that receipt in an `edit` record. They are not re-read per turn (see
    # appsvc.store_block): a turn after the snapshot sees the files as they
    # were when it was taken, and the agent reads the file for anything
    # newer. A new snapshot comes only after the host rebuild resets the receipt:
    # Ctrl+T, plan mode, /new and local compaction all do that.

    def _read_store_file(self, name: str, cap: int) -> str:
        # New conversations borrow existing agent memory before first turn.
        # Legacy staged conversations have no memory yet. Reads never materialise.
        session = getattr(self, "_agent_session", None)
        owner_dir = getattr(self, "_owner_memory_dir", None)
        if owner_dir is None and session is None and (self.convo_dir is None or getattr(self, "_convo_pending", False)):
            return ""
        # Owner mode reads the owner folder, not the agent home.
        root = owner_dir if owner_dir is not None else session.memory_root if session is not None else self.convo_dir
        p = root / name
        try:
            # errors="replace" ON PURPOSE: a store file that carries a stray
            # non-UTF-8 byte (e.g. a cp1252 em dash, 0x97, written by an
            # editor that never declared its encoding) must not be able to
            # raise UnicodeDecodeError out of the worker and kill _compact.
            # A bad byte degrades to U+FFFD instead of crashing the app.
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        if len(text) > cap:
            where = (f"Read {p} with the read tool for the rest." if owner_dir is not None
                     else f"Move detail into {paths.MEMORIES_DIR}/ and leave pointers here.")
            # Keep the head AND the tail: these files grow by appending, so the
            # newest entries (a handoff's last rows, NOW.md's latest state) sit
            # at the END. Cutting the tail dropped exactly what a resuming seat
            # needs most (harness review A1, 2026-12-07). The head keeps the
            # title and standing rules; the cut comes out of the middle.
            head = cap // 4
            tail = cap - head
            text = (
                text[:head]
                + f"\n\n[... truncated at {cap} chars: {len(text) - cap} chars cut from the "
                f"middle of {name}, which is too long to inject in full; the start and the "
                f"newest end are kept. {where}]\n\n"
                + text[-tail:]
            )
        return text


    def _inject_store_once(self) -> None:
        """Append only when this host-composed prompt has a false receipt.

        A rebuild resets the receipt; resume restores it beside the saved prompt.
        Unknown legacy state preserves the prompt rather than guessing from text.
        """
        if getattr(self, "_store_injected", None) is not False:
            return
        if not self.conversation or self.conversation[0].get("role") != "system":
            return  # no system message yet; try again next turn
        current = self.conversation[0].get("content", "")
        if not isinstance(current, str):
            return
        block = appsvc.store_block(self, )
        if not block:
            return  # empty store: nothing appended, so the receipt remains false
        self.conversation[0] = {**self.conversation[0], "content": current + block}
        self._store_injected = True
        if not self._convo_loading:
            self._edit(0, "store injected")

    def _inject_index_once(self) -> None:
        """Merge the cwd repo's AGENT_INDEX.md into the system message, once.

        Detected by INDEX_HEADER in message 0, not by a flag, so a resumed convo
        keeps the snapshot it was given (never refreshed) and /clear's fresh
        system message gets its own. Independent of the store latch on purpose:
        an empty store must not stop the index, and the index must not stop a
        later memory write from being picked up.
        """
        if not self.conversation or self.conversation[0].get("role") != "system":
            return
        current = self.conversation[0].get("content", "")
        if not isinstance(current, str) or appsvc.INDEX_HEADER in current:
            return
        block = appsvc.index_block(self)
        if not block:
            return
        self.conversation[0] = {**self.conversation[0], "content": current + block}
        if not self._convo_loading:
            self._edit(0, "project index injected once")

    def _inject_lore_once(self) -> None:
        """Merge the lore file into the system message, once, after the index.

        Detected by LORE_HEADER in message 0, like the index. Message 0 survives a
        local compaction (only the store block is cut), so the lore does too; /new,
        Ctrl+T and plan mode rebuild message 0 and this puts it back.
        """
        if not self.conversation or self.conversation[0].get("role") != "system":
            return
        current = self.conversation[0].get("content", "")
        if not isinstance(current, str) or appsvc.LORE_HEADER in current:
            return
        block = appsvc.lore_block(self)
        if not block:
            return
        self.conversation[0] = {**self.conversation[0], "content": current + block}
        if not self._convo_loading:
            self._edit(0, "lore injected once")

    def _request_messages(self) -> list[dict]:
        """The conversation as sent. The index and store ride in message 0, injected once."""
        if getattr(self, "_bench", None) is not None:
            return litebench_mode.request_messages(self._bench, self.conversation)
        if getattr(self, "_store_injected", None) is not None:
            self._inject_index_once()
            self._inject_lore_once()
        self._inject_store_once()
        self._ensure_legacy_store_notice()
        from litetui import prompt_overrides
        if getattr(self, "_prompt_snapshot", None) is None:
            prompt_overrides.refresh(self)
        systems = [i for i, m in enumerate(self.conversation) if m.get("role") == "system"]
        if systems and (systems != [0] or not isinstance(self.conversation[0].get("content"), str)):
            raise prompt_overrides.PromptError("Scoped guidance requires one initial string system message; input held unsent")
        messages = list(self.conversation)
        for index, message in enumerate(messages):
            if message.get("litetui_prompt_owner") != 1:
                continue
            original = message.get("litetui_prompt_base")
            old_ordinary = message.get("litetui_ordinary_text")
            old_seat = message.get("litetui_seat_text")
            content = message["content"]
            if not isinstance(original, str) or not content.startswith(original):
                raise prompt_overrides.PromptError("Host prompt was replaced; cannot safely rewrite ordinary guidance")
            if message.get("litetui_prompt_version") == 2:
                # Prefix is host-owned; its frozen index/lore/store suffix is opaque.
                # Recomposition does not reset or reread the store receipt.
                advert = getattr(self, "_tool_advert", None)
                with advert.capturing() if advert is not None else contextlib.nullcontext():
                    prefix = self._compose_system_text()
                messages[index] = {**message, "content": prefix + content[len(original):]}
                continue
            start = message.get("litetui_prompt_ordinary_start")
            if start is None and old_ordinary:
                needle = "\n\n" + old_ordinary
                if original.count(needle) == 1:
                    start = original.index(needle) + 2
            if (not isinstance(start, int) or not isinstance(old_ordinary, str)
                    or original[start:start + len(old_ordinary)] != old_ordinary):
                raise prompt_overrides.PromptError("Ambiguous host ordinary instruction boundary")
            ordinary = self._ordinary_prompt_text("ordinary-instructions").strip()
            replaced = (original[:start] + ordinary + ("\n\n" if not old_ordinary and ordinary else "")
                        + original[start + len(old_ordinary):])
            if old_seat:
                recap = "\n\nEnd each FINAL answer with <recap>two short lines: what you did and result, about 40 tokens</recap>. Do not put this tag in interim tool calls."
                ending = "\n\n[LiteTUI seat instructions]\n" + old_seat + recap
                if not replaced.endswith(ending):
                    raise prompt_overrides.PromptError("Ambiguous host seat instruction boundary")
                replaced = replaced[:-len(ending)] + recap
            seat = self._ordinary_prompt_text("seat-instructions")
            if seat:
                replaced += "\n\n[LiteTUI seat instructions]\n" + seat
            messages[index] = {**message, "content": replaced + content[len(original):]}
        if not any(m.get("litetui_prompt_owner") == 1 for m in messages):
            # Old/custom transcripts have no trustworthy replacement boundary.
            # Preserve them bytewise; explicit scoped ordinary configuration gets
            # host-authored guidance appended to a first system request copy, including reset.
            names = {"ordinary-instructions.md", "seat-instructions.md"}
            snapshot = self._prompt_snapshot
            configured = (
                snapshot.directory is not None and any(
                    prompt_overrides.metadata(snapshot.directory, name) is not None for name in names))
            baseline = getattr(self, "_prompt_baseline_texts", {})
            configured = configured or any(name in baseline and snapshot.texts[name] != baseline[name] for name in names)
            if configured:
                systems = [i for i, m in enumerate(messages) if m.get("role") == "system"]
                guidance = prompt_overrides.native_context(self)
                if systems:
                    if systems != [0] or not isinstance(messages[0].get("content"), str):
                        raise prompt_overrides.PromptError("Scoped guidance requires one initial string system message; input held unsent")
                    messages[0] = {**messages[0], "content": messages[0]["content"] + "\n\n" + guidance}
                else:
                    messages.insert(0, {"role": "system", "content": guidance})
        # Host bookkeeping must never reach OpenAI-compatible wire messages. Only rows that
        # carry it are copied: Codex finds its accepted user row by identity (`original is m`
        # in codex_app_server), so copying every row silently disabled mid-turn steering.
        def private(key):
            return key.startswith("litetui_prompt_") or key in {"litetui_ordinary_text", "litetui_seat_text"}
        # T1355: a tool call cut off at the output limit is stored as the model wrote it and sent as `{}`.
        messages = plain_start.apply(self, messages)
        return with_valid_tool_arguments([
            {k: v for k, v in message.items() if not private(k)} if any(map(private, message)) else message
            for message in messages])
    def _ensure_legacy_store_notice(self, *, native_unknown: bool = False) -> None:
        if getattr(self, "_store_notice_text", None):
            return
        if getattr(self, "_store_injected", None) is not None and not native_unknown:
            return
        from litetui.store_identity import capture
        identity = capture(self)
        names = (("SOUL.md", "NOW.md", "DOMAIN.md") if identity["mode"] == "owner"
                 else ("memory.md", "soul.md", "handoff.md"))
        files = ", ".join(str(Path(identity["folder"]) / name) for name in names)
        text = ("Legacy store snapshot: the store may not have loaded because this saved prompt "
                "has no injection receipt. Its bytes are preserved; no second snapshot was injected. "
                f"Read these files explicitly: {files}. To rebuild with a fresh snapshot, "
                "run /new, then send your next message in the new conversation.")
        message = {"role": "user", "content": text}
        self.conversation.append(message)
        self.store.record_store_notice(message)
        self._store_notice_text = text
        self._system(text)

    # \u2500\u2500 Persistence (.convos/<uuid>/convo.jsonl) \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
    #
    # Append-only JSONL. NEVER rewritten, never backed up and replaced: a torn
    # append costs one line (which the reader tolerates), whereas a failed
    # rewrite costs the whole conversation. The raw history stays on disk
    # behind every compaction, because the transcript is the archive and the
    # context is not.
    #
    # Record types, applied in file order:
    #   meta      once, first line: id / created / model
    #   msg       one appended message, verbatim
    #   edit      replace ONE message in place (index + new message)
    #   truncate  drop msgs[:keep_from], optionally keep msg 0 if it is the
    #             system prompt, then splice `prepend` in front. This is how
    #             /compact is recorded: it stores the two summary messages
    #             rather than a fresh copy of the whole conversation.
    #   snapshot  the entire message list. Still read for older files, but no
    #             longer written \u2014 it was the reason a long conversation grew
    #             by a full copy on every compaction and every Ctrl+T.

    def _new_convo(self) -> None:
        """STAGE a conversation: pick its id and paths, touch no disk.

        Nothing is created until the user actually says something. The id and
        paths are assigned here anyway, so the footer can name the conversation
        and /clear can report where it will live.
        """
        previous = getattr(self, "_backend", None)
        if getattr(previous, "owns_native_turns", False):
            bridge = getattr(previous, "_claude_tools", None)
            if bridge:
                bridge.stop()
            from litetui.claude_backend import close_native
            close_native(self, previous)
        hook_host.leave_conversation(self)
        session = getattr(self, '_agent_session', None)
        initial = getattr(session, 'initial_conversation_id', None)
        self.store.stage(initial or str(uuid.uuid4()))
        self._store_notice_text = None
        if initial:
            session.initial_conversation_id = None
        self._resumed_seat_name = None
        self._refresh_ctx_label()   # the footer names the conversation
        self._sync_seat_identity()

    @work(exclusive=True, group="seat-name")
    async def _claim_resumed_seat_name(self, name: str, convo_id: str) -> None:
        """Claim the saved conversation name without blocking the UI thread."""
        if not self._seat_started or not self.seat.registered:
            return  # initial registration will pick up the pending resume
        if self.seat.name == name:
            return  # already holds the registry name
        async with self._seat_claim_lock:
            if self.convo_id != convo_id or self._resumed_seat_name != name:
                return
            claimed = await asyncio.to_thread(self.seat.claim_name, name)
            if self.convo_id != convo_id or self._resumed_seat_name != name:
                return
            if claimed:
                self._sync_fleet_identity()
                self._refresh_ctx_label()
            else:
                self._system(f"Could not claim resumed seat name {name}: {self.seat.error or 'registration failed'}")

    def _sync_seat_identity(self) -> None:
        """T507-T5: no-op — the seat id is now process-stable (process_agent_id).
        Conversation changes no longer rebind; one id per process, no ghosts."""
        pass

    def _materialise_convo(self) -> None:
        """Create the staged conversation on disk. Idempotent.

        Writes meta, then a SNAPSHOT of whatever is already in memory — the
        system prompt is appended at boot, long before this runs, and the
        snapshot is what carries it into the file. ConversationRepository.read
        already handles `type: "snapshot"` by replacing the message list, so a
        conversation born here reads back identically to one written record by
        record.
        """
        if not self.store.pending:
            return
        if self.store.convo_dir is None or self.store.convo_path is None:
            return
        self.store.acquire()
        self.store.pending = False   # cleared FIRST: write_record below would
                                     # otherwise see pending and skip its writes
        self.store.seed()
        seat = getattr(self, "seat", None)
        self.store.record_meta(
            self.model_id,
            seat_name=seat.name if seat is not None else None,
            seat_id=seat.agent_id if seat is not None else None,
        )
        # T691: born here, from the global defaults, so the file exists from the
        # first turn and a later change has something to merge into.
        self._adopt_convo_settings(born=True)
        # Everything said before the first user message (the system prompt) was
        # held in memory only. This is where it reaches disk.
        if self.conversation:
            self._snapshot("materialised on first message")
        hook_host.enter_conversation(self, "conversation_start")

    def _report_persist_error(self, msg: str) -> None:
        """How the store speaks. It owns no widgets, so the app lends it one.

        Called at most once per conversation — ConversationRepository.note_error
        returns the text only for the FIRST failure. A store that has gone away
        fails on every subsequent write, and repeating it would bury the
        conversation the user is still trying to have.
        """
        try:
            self._system(
                f"[save failed — this conversation is memory-only]\n{msg}"
            )
        except Exception:
            pass  # not mounted yet; /convos re-surfaces it

    def _note_persist_error(self, e: Exception) -> None:
        # Same route the store's own writers take — one path, so a failure
        # reads identically whoever noticed it first.
        self.store._raise_to_app(e)

    def _append(self, msg: dict, *, usage: dict | None = None) -> None:
        """Append to the live conversation AND to disk. Single choke point."""
        if msg.get("role") == "tool":
            msg = {**msg, "content": tool_context.cap_tool_result(
                str(msg.get("content") or ""), getattr(self, "convo_dir", None), paths.data_root(), msg.get("name") or "tool"
            )}
        self.conversation.append(msg)
        if usage is not None:
            self.store.record_msg(msg, usage=usage, model=self.model_id)
        else:
            self.store.record_msg(msg)
        if msg.get("role") != "assistant":
            LiteTUI._count_since_frame(self)  # a reply's own size arrives with its usage frame

    def _append_to_system(self, text: str) -> None:
        """Extend the FIRST system message rather than adding another one.

        Multiple role:"system" turns are not portable. qwen/qwen3.8-27b's chat
        template raises "System message must be at the beginning" and the request
        fails with a 500; other builds of the same model accept it. Anything the
        model must know belongs in the one system turn it is guaranteed to read.

        🔴 RETURNED FROM `appsvc` (O2 `22a7834` lifted it; ruled back here). It
        WRITES `self.conversation[0]`, and `appsvc` holds helpers that take `app`
        and READ it. §5c had already withdrawn `_sync_fleet_identity` permanently
        for writing the SAME object through the SAME channel — two rulings on one
        object have to agree, and `conversation` is read at 48 sites in `src/`.
        """
        if not self.conversation or self.conversation[0].get("role") != "system":
            self.conversation.append({"role": "system", "content": text})
            self._store_injected = False
            if not getattr(self, "_convo_loading", False):
                self._snapshot("system prompt created")
            return
        current = self.conversation[0].get("content") or ""
        if text in current:
            return                      # idempotent across resume/re-register
        # Use the same trailing snapshot boundary as strip_store_block so late
        # text survives compaction, without treating user marker lines as blocks.
        cut = appsvc.store_block_start(current) if isinstance(current, str) else -1
        if cut >= 0:
            merged = appsvc.extend_system_text(current[:cut], text) + current[cut:]
        else:
            merged = appsvc.extend_system_text(current, text) if current else text
        self.conversation[0] = {**self.conversation[0], "content": merged}
        if not getattr(self, "_convo_loading", False):
            self._edit(0, "system prompt extended")

    def _snapshot(self, reason: str = "") -> None:
        self.store.record_snapshot(self.conversation, reason,
                                   store_identity=getattr(self, "_prompt_store_identity", None),
                                   store_injected=getattr(self, "_store_injected", None))

    def _edit(self, index: int, reason: str = "") -> None:
        if not (0 <= index < len(self.conversation)):
            return self._snapshot(reason)  # shouldn't happen; degrade safely
        self.store.record_edit(index, self.conversation[index], reason,
                               store_identity=getattr(self, "_prompt_store_identity", None) if index == 0 else None,
                               store_injected=getattr(self, "_store_injected", None) if index == 0 else None)

    def _truncate(self, keep_from: int, prepend: list[dict], reason: str = "",
                  *, measurements: dict | None = None) -> None:
        keeps_system = bool(
            self.conversation and self.conversation[0].get("role") == "system"
        )
        self.store.record_truncate(keep_from, prepend, keeps_system, reason,
                                   measurements=measurements)


    @property
    def store(self) -> ConversationRepository:
        """The conversation store, created on first use.

        LAZY ON PURPOSE, and this is not defensive programming. `convo_id` and
        friends used to be plain attributes, so they worked on ANY instance --
        including the `LiteTUI.__new__(LiteTUI)` construction the seat tests use
        to get an app with no Textual mount. Creating the store only in
        __init__ made the very first setter call explode there, which would
        have turned this refactor into a behaviour change for every caller that
        does not run the full constructor. (Found by tests/test_seat_rebind.py,
        deleted in T585 with Seat.rebind; the finding outlived the file.)
        8 failures, before this line existed.
        """
        st = self.__dict__.get("_store")
        if st is None:
            st = ConversationRepository(on_error=self._report_persist_error)
            self.__dict__["_store"] = st
        return st

    @store.setter
    def store(self, v: ConversationRepository) -> None:
        self.__dict__["_store"] = v

    # ── store state, surfaced under its original names ───────────────────
    # These read and write ConversationRepository. They exist so the ~40 call
    # sites that say `self.convo_dir` did not have to become `self.store.
    # convo_dir` in the same commit that moved the logic -- one change at a
    # time is what makes a behaviour-preserving refactor reviewable.
    @property
    def convo_id(self) -> str:
        return self.store.convo_id

    @convo_id.setter
    def convo_id(self, v: str) -> None:
        self.store.convo_id = v

    @property
    def convo_dir(self):
        return self.store.convo_dir

    @convo_dir.setter
    def convo_dir(self, v) -> None:
        self.store.convo_dir = v

    @property
    def convo_path(self):
        return self.store.convo_path

    @convo_path.setter
    def convo_path(self, v) -> None:
        self.store.convo_path = v

    @property
    def _convo_pending(self) -> bool:
        return self.store.pending

    @_convo_pending.setter
    def _convo_pending(self, v: bool) -> None:
        self.store.pending = v

    @property
    def _convo_loading(self) -> bool:
        return self.store.loading

    @_convo_loading.setter
    def _convo_loading(self, v: bool) -> None:
        self.store.loading = v

    # -- the supported plugin surface ------------------------------------
    #
    # Added by S4 as PURE ADDITIONS beside the then-private `_jobs` and
    # `_mcp_dispatch`, so the arrival commit was green standing alone: converting
    # this file's own uses in the same commit would have made it a rename wearing
    # a refactor's clothes (PLAN §2b).
    #
    # ⚠️ `_jobs` IS GONE as of O3 — `CronService` owns the list and `jobs`
    # delegates to it, so this is no longer a facade over a private field beside
    # it. `_mcp_dispatch` is unchanged and still private.

    @property
    def jobs(self) -> list:
        """The live scheduler job list -- SHARED MUTABLE STATE, not a copy.

        NOT READ-ONLY, despite what T070's plan called it. Callers mutate
        through it: `plugins/scheduler_ui._apply_job_edit` does
        `jobs.remove(job)` / `jobs.append(...)` and then saves. Returning a
        copy here would silently drop every edit made in the calendar UI.
        """
        return self._cron.jobs

    @property
    def cron(self) -> "cron_mod.CronService":
        """The scheduler service, which OWNS the job list.

        Public so `scheduler_plugin` reaches a supported surface instead of two
        app privates: `app.cron.command(...)` and `cron_mod.monitor(app)` replace
        `app._cron_command(...)` and `app._cron_monitor()`.
        """
        return self._cron

    @property
    def mcp_dispatch(self) -> dict:
        """The cached MCP tool-name -> handler map.

        Read-only in practice -- the only caller does `.get(name)`. Cached at
        init from `self.mcp.dispatch()`; a caller who rebuilds it per lookup
        pays for the whole map on every tool call.
        """
        return self._mcp_dispatch

    def rebuild_mcp_dispatch(self) -> None:
        """Re-cache the MCP dispatch map after a server starts or stops.

        🔴 THIS IS THE ONE STALE THING, AND ONLY THIS ONE. `mcp_plugin` registers
        MCP as a DYNAMIC provider whose specs callable is `lambda: app.mcp.tool_specs()`
        -- evaluated per turn, so a newly connected server's tools reach the model
        by themselves. Its dispatch callable is `lambda name: app.mcp_dispatch.get(name)`,
        which reads THIS cache, built once in __init__. So without this call a
        connect would advertise tools the loop cannot route: the model sees the
        schema, calls it, and gets "unknown tool" -- a failure that reads as a
        bad model rather than a stale map.

        Cheap and idempotent, so every lifecycle verb calls it unconditionally
        rather than trying to work out whether the set actually changed.
        """
        self._mcp_dispatch = self.mcp.dispatch()

    # ── conversation store ───────────────────────────────────────────
    # Implementations live in litetui.conversation.ConversationRepository.
    # The aliases that carried `read`, `fmt_size`, `label` and `list_all`
    # through the move are GONE -- their callers now name the repository.
    # These two are still aliased because their call sites were not in that
    # commit's scope, so they are the last of this set, not a pattern to
    # extend. Aliases, not wrappers -- one implementation, not two.
    _convo_title = staticmethod(ConversationRepository.title)
    _flatten = staticmethod(ConversationRepository.flatten)


    def _resume_cli_conversation(self) -> bool:
        """Restore startup ownership/settings before any backend connection."""
        requested = getattr(self, '_cli_convo_id', None)
        if not requested:
            return True
        try:
            if (not isinstance(requested, str) or requested in ('.', '..')
                    or any(c in requested for c in '/\\:')):
                raise ValueError('Expected a conversation ID, not a path')
            session = getattr(self, '_agent_session', None)
            root = (session.memory_root / 'conversations' if session is not None else paths.CONVO_DIR).resolve()
            target = (session.conversation_directory(requested) / 'convo.jsonl'
                      if session is not None else (root / requested / 'convo.jsonl').resolve())
            if target.parent.parent != root or not target.is_file():
                raise ValueError('Conversation does not exist in this data root')
            if not self._resume(target, startup=True):
                raise ValueError('Conversation could not be restored or is already owned')
        except (OSError, ValueError) as exc:
            self._cli_launch_error = f'Startup conversation blocked: {exc}'
            self._startup_resume_error = self._cli_launch_error
            self._connect_settled = True
            self._system(self._cli_launch_error)
            return False
        return True

    def _resume(self, path: Path, *, startup: bool = False) -> bool:
        if not startup and restart_checkpoint.is_held(self):
            self._system("Restart hold blocks conversation switching")
            return False
        if getattr(self, '_agent_session', None) is not None:
            try:
                expected = self._agent_session.conversation_directory(path.parent.name) / 'convo.jsonl'
                if path != expected:
                    raise ValueError('Resume target is outside the selected agent')
            except (ValueError, OSError) as exc:
                self._system(str(exc))
                return False
        try:
            meta, msgs = ConversationRepository.read(path)
        except OSError as e:
            # The file name stays (it IS the action); the raw OS error goes to
            # the sink, never into chat.
            runtime_log.record_error(
                "resume_read_failed",
                detail=f"{path}: {type(e).__name__}: {e}",
                exc=e,
            )
            self._system(f"Could not read {path.name} — the file seems locked or unreadable.")
            return False
        if not msgs:
            self._system(f"{path.name} holds no messages — not resuming.")
            return False

        if (getattr(self, '_agent_session', None) is not None
                and meta.get('id') not in (None, path.parent.name)):
            self._system('Transcript identity disagrees with its owned conversation folder')
            return False
        from litetui.claude_persistence import ClaudeLedger, LedgerError, path_for
        from litetui.owner_mode import OwnerModeError
        from litetui.store_identity import UNRECORDED, launch_message_matches, require_store_match, transcript_store_match
        try:
            saved_identity = transcript_store_match(
                self, meta.get('store_identity', UNRECORDED),
                messages=msgs, convo_id=path.parent.name)
            if path_for(path.parent).exists():
                segment = ClaudeLedger(path.parent).selected
                if segment and (segment.get('system_prompt') or segment.get('session_id')):
                    require_store_match(self, segment.get('store_identity', UNRECORDED),
                                        prompt=segment.get('system_prompt') or '',
                                        convo_id=path.parent.name, native=True)
        except (OwnerModeError, LedgerError) as exc:
            if startup:
                raise ValueError(str(exc)) from None
            self._system(str(exc))
            return False
        try:
            self.store.acquire(path.parent)
        except (ValueError, OSError) as exc:
            self._system(f"Conversation is read-only: {exc}")
            return False
        previous = getattr(self, "_backend", None)
        if getattr(previous, "owns_native_turns", False):
            bridge = getattr(previous, "_claude_tools", None)
            if bridge:
                bridge.stop()
            from litetui.claude_backend import close_native
            close_native(self, previous)
        hook_host.leave_conversation(self)
        self.conversation = msgs
        self._prompt_store_identity = saved_identity
        receipt = meta.get("store_injected")
        self._store_injected = receipt if isinstance(receipt, bool) else None
        self._store_notice_text = meta.get("store_notice")
        # The staged conversation is abandoned WITHOUT being written — that is
        # the whole point of staging. Clearing the flag before reassigning the
        # paths also stops a later write from materialising the RESUMED store as
        # if it were new.
        self._convo_pending = False
        self.convo_path = path
        self.convo_dir = path.parent
        self.convo_id = meta.get("id") or path.parent.name
        self._bind_task_store()
        saved_name = meta.get("agent_name")
        saved_name = saved_name.strip() if isinstance(saved_name, str) else ""
        owned = getattr(self, '_agent_session', None)
        registry_name = owned.authority.name if owned is not None else self.seat.registry_name()
        self._resumed_seat_name = (registry_name if owned is not None else
                                  self._launch_seat_name or registry_name or saved_name or None)
        if registry_name and not self._launch_seat_name and registry_name != self.seat.name:
            self.seat.name = registry_name  # footer reflects the existing claim immediately
        if self._resumed_seat_name and self._resumed_seat_name != registry_name:
            self._claim_resumed_seat_name(self._resumed_seat_name, self.convo_id)
        from litetui.codex_steering import restore_queue
        restore_queue(self)
        # Discovery belongs to the destination, even on a same-provider resume.
        self.available_models = []
        self.model_rows = {}
        self._model_thinking_levels = None
        hook_host.enter_conversation(self, "conversation_resume")
        # T691: AFTER convo_dir moves and BEFORE the seat sync — this
        # conversation's own model and think level are what /resume is
        # restoring, and reading them from the old directory would apply the
        # settings of the conversation being left.
        self._startup_adopting = startup
        try:
            self._adopt_convo_settings(born=False)
        finally:
            self._startup_adopting = False
        self._sync_seat_identity()
        self._refresh_ctx_label()   # resumed into a different conversation
        # The restored system message already names THIS store (it was written
        # with this uuid), so it is not rebuilt — rebuilding would overwrite
        # whatever the agent or /system had changed it to.
        #
        # ⚠️ EXCEPT the fleet-identity sentence, which is machine-authored and
        # PROCESS-scoped: the agent id is minted per process, so the restored
        # copy names the seat that wrote it, not the one now serving. Replaying
        # it verbatim tells the model to answer mail as an id nothing can
        # deliver to. Rewrite that one sentence; leave the rest alone.
        self._sync_fleet_identity()
        from litetui.textfmt import refresh_store_address
        # Launch text is its own message; refresh the following host address,
        # never graft a new address into the frozen launch message.
        host_index = (1 if len(msgs) > 1 and msgs[1].get('role') == 'system'
                      and launch_message_matches(self, msgs[0].get('content', '')) else 0)
        if self.conversation and self.conversation[host_index].get('role') == 'system':
            host = self.conversation[host_index]
            current = host.get('content')
            base = host.get('litetui_prompt_base')
            # Explicit recorded provenance was validated above. A proved v2
            # host owns its entire prefix, including edited storage templates;
            # legacy address inference must not append after its frozen suffix.
            proved_v2 = (meta.get('store_identity', UNRECORDED) is not UNRECORDED
                         and type(host.get('litetui_prompt_owner')) is int and host['litetui_prompt_owner'] == 1
                         and type(host.get('litetui_prompt_version')) is int and host['litetui_prompt_version'] == 2
                         and isinstance(base, str) and bool(base)
                         and isinstance(current, str) and current.startswith(base))
            if isinstance(current, str) and not proved_v2:
                owner_dir = getattr(self, '_owner_memory_dir', None)
                refreshed = (refresh_store_address(current, self.convo_id, owner_dir, owner=True)
                             if owner_dir is not None
                             else refresh_store_address(current, self.convo_id, self._agent_session.memory_root))
                if refreshed != current:
                    self.conversation[host_index] = {**host, 'content': refreshed}
                    self._edit(host_index, 'owned store address refreshed')
        memory_root = (self._agent_session.memory_root
                       if getattr(self, '_agent_session', None) is not None else self.convo_dir)
        (memory_root / paths.MEMORIES_DIR).mkdir(parents=True, exist_ok=True)

        self._render_resumed(path)
        self._ensure_legacy_store_notice()
        self._native_history_worker = None
        self._startup_history_path = path
        self._resume_connection_error = "Resumed provider is connecting; retry when connected."
        self._resume_connect_worker = None
        if not startup and not self._resume_backend_error:
            # Reuse the connection lifecycle for EVERY provider. Native history
            # and queued input wait until the destination has connected.
            self._resume_connect_worker = self.connect()
        return True

    @work(exclusive=True, group="native-history")
    async def _refresh_native_history(self, path: Path) -> None:
        conversation = self.conversation
        backend = self.backend
        try:
            changed = await model_transport.for_app(self).refresh_history()
        except (model_transport.ProviderError, OSError, TimeoutError):
            if self.conversation is conversation and self.backend is backend:
                self._system("Native history could not be refreshed; saved activity is still available.")
            return
        if (changed and self.conversation is conversation and self.backend is backend
                and not self._chat_running()):
            self._render_resumed(path, preserve_view=True)

    def _render_resumed(self, path: Path, *, preserve_view: bool = False) -> None:
        from litetui.codex_trace import capture_view, restore_view

        view = capture_view(self) if preserve_view else None
        conversation = self.conversation
        log = self.query_one("#chat-log")
        log.remove_children()
        # 🔴 THE LOG IS NEW, SO THE ANCHOR IS MEANINGLESS (T706). `_scroll_down`
        # is gated on the follow check now, and the anchor it compares against
        # is a scroll_y from the conversation being replaced. A stale anchor of
        # 500 against a rebuilt log sitting at 0 reads as "the reader scrolled
        # up", so the scroll below would be REFUSED and the conversation would
        # open at the top. `None` is already defined as "nothing scrolled yet,
        # trivially following", which is the truth about a log just emptied.
        self._next_follow_generation()
        # Read HERE, not in `_resume`. On the branch this came from, resume and
        # render were one method, so the lookup sat beside the `read()` call;
        # main has since split rendering into its own method, and carrying the
        # local across the split would have been a NameError on every resume —
        # invisible to a symbol check, and only found by reading the result.
        restored_summaries = ConversationRepository.card_summaries(path)
        users = assistants = tools = 0
        native_tools = 0
        native_seen = set()
        for m in self.conversation:
            role = m.get("role")
            text = self._flatten(m.get("content"))
            if role == "user":
                self._user_bubble(text, False)
                users += 1
            elif role == "assistant":
                from litetui.codex_trace import records as codex_trace_records
                from litetui.claude_turn import split_card_texts
                native_text = any(r.get("kind") == "agentMessage" and r.get("result")
                                  for r in codex_trace_records(m.get("provider_metadata")))
                # A Claude turn saved with card positions replays its own text,
                # interleaved with its tools (replay_activity below).
                native_text = native_text or split_card_texts(
                    m.get("claude_native") or {}, text) is not None
                if text and not native_text:
                    from litetui.recap import split_recap
                    shown, recap = split_recap(text, final=True)
                    w = self._assistant_bubble()
                    w.set_answer(shown)
                    if recap:
                        w.recap = recap
                        w.set_summary(recap)
                    # A restored turn is finished by definition, so it can fold
                    # like any other. Its summary comes from the store, and
                    # summary_done stops the reopen from re-asking the model for
                    # a line it already has - the user asked for exactly that.
                    w.settled = True
                    stored = restored_summaries.get(self._card_summary_key(text))
                    if stored and not recap:
                        w.set_summary(stored)
                        w.summary_done = True
                    assistants += 1
            elif role == "tool":
                tools += 1
            from litetui.codex_trace import replay as replay_codex_trace
            native_tools += replay_codex_trace(self, m.get("provider_metadata") or {}, native_seen)
            if m.get("claude_native"):
                from litetui.claude_turn import replay_activity
                for w in replay_activity(self, m["claude_native"], text):
                    stored = restored_summaries.get(self._card_summary_key(w.answer_text))
                    if stored and not getattr(w, "recap", None):
                        w.set_summary(stored)
                        w.summary_done = True
                    assistants += 1
        # Tool traffic is summarised rather than replayed — the widgets carry
        # streamed state that cannot be faithfully reconstructed from the log.
        # It IS still in self.conversation, so the model sees all of it.
        note = f", {tools} tool result(s) restored to context but not redrawn" if tools else ""
        if native_tools:
            note += f", {native_tools} Codex tool card(s) restored"
        memory_root = (self._agent_session.memory_root
                       if getattr(self, '_agent_session', None) is not None else self.convo_dir)
        mem_dir = memory_root / paths.MEMORIES_DIR
        n_mem = len(list(mem_dir.glob("*.md"))) if mem_dir.exists() else 0
        owner_dir = getattr(self, '_owner_memory_dir', None)
        if owner_dir is not None:
            from litetui.owner_mode import OWNER_FILES
            names, memories, memory_root = OWNER_FILES, f"owner folder {owner_dir}", owner_dir
        else:
            names, memories = CONVO_SEED_FILES, f"{n_mem} file(s) in {paths.MEMORIES_DIR}/"
        store = ", ".join(f for f in names if (memory_root / f).exists()) or "none"
        self._system(
            f"Resumed {self.convo_id}\n"
            f"  {users} user / {assistants} assistant message(s){note}\n"
            f"  store: {store} · {memories}\n"
            f"  appending to {self.convo_dir.name}/{path.name}"
        )
        self._scroll_down()

        if view is not None:
            def restore_reader():
                if self.conversation is conversation and not self._chat_running():
                    restore_view(self, view)
            self.call_after_refresh(restore_reader)


    def update_header(self) -> None:
        if last_used.unchosen(self):
            self.sub_title = "No model chosen"
            return
        if self.tools_enabled:
            # COUNTED, not quoted. "tools:4" was a literal from when there
            # were exactly four, and it stayed 4 while view_image, chrome,
            # pccontrol, ask_user_question, skill, harness and the MCP set
            # arrived — the header lied for weeks. The count is of what the
            # MODEL is offered, "6 of 20" when the request is short.
            mode = plain_start.title_tools(self)
        else:
            mode = "no tools"
        level = self.thinking_level or "default"
        model_levels = getattr(self, "_model_thinking_levels", None)
        if self.backend.name == "lmstudio" and level not in ("off", "default"):
            if model_levels and level in model_levels:
                think = f"think:{level}"
            elif model_levels and level not in model_levels:
                think = f"think:on ({level} kept for llama.cpp)"
            else:
                think = f"think:on ({level} on llama.cpp)"
        else:
            from litetui.effort_scale import think_chip
            think = think_chip(self)
        cwd = str(Path.cwd())
        home = str(Path.home())
        if cwd.startswith(home):
            cwd = "~" + cwd[len(home):]
        # 🔴 THE HEADER USED TO NAME THE WRONG BACKEND (T861). It was
        #   {"llamacpp": ..., "codex": ...}.get(self.backend.name, "LM Studio")
        # — a hand-listed map whose DEFAULT was the literal string "LM Studio".
        # `ninfer` was not a key, so the user's NInfer session was announced as LM
        # Studio in the title bar, and so would every backend added after that
        # line was written.
        #
        #     A FALLBACK THAT NAMES ONE PARTICULAR THING IS NOT A FALLBACK, IT
        #     IS A GUESS THAT CANNOT ADMIT IT IS GUESSING. `self.backend.name`
        #     can never be wrong about which backend it is, so the truthful
        #     default was always sitting in the argument.
        #
        # Each backend now carries its own `label`; anything without one reads
        # its own name rather than somebody else's.
        engine = getattr(self.backend, "label", None) or self.backend.name
        parts = [p for p in (engine, self._header_model_label(), mode, think, cwd) if p]
        self.sub_title = " \u00b7 ".join(parts)
        # The footer carries the thinking level too, and it only refreshed on a
        # context update -- so /think changed the header instantly and left the
        # footer lying until the next completion came back.
        self._refresh_ctx_label()

    def _header_model_label(self) -> str:
        """The model part of the header.

        On an engine backend (Basalt, Strata, Xolotl, NInfer: one model per process, chosen with /model
        before /engine start) `model_id` is the model the server SERVES, and /model only chose the next
        one, so the header kept naming the old model through the pick and the whole load. Ryan,
        2026-12-04: *"the header doesnt agree untill the model fully loads ... i want the header to change
        right away"*. Here it names the CHOSEN model the moment /model picks it, with the engine's state
        beside it, so a chosen-but-not-loaded model is never shown as the one answering.
        """
        model = self.model_id
        name = getattr(self.backend, "name", "")
        if name not in llm_backend.ENGINE_BACKENDS:
            return model
        pick = getattr(self, "_engine_pick", None)
        chosen = pick[1] if pick and pick[0] == name else None
        if not chosen and getattr(self, "_agent_session", None) is not None:
            try:
                chosen = self._agent_session.authority.model
            except (AttributeError, ValueError, OSError):
                chosen = None
        row = (getattr(self, "model_rows", None) or {}).get(model) if model else None
        served = model if row is not None and getattr(row, "loaded", True) else ""
        if getattr(self, "_engine_loading", False):
            return f"{chosen or model or 'model'} (loading)"
        # An engine that lists the model without its weights in is up but not ready (Strata's rule).
        up = "not loaded" if row is not None else "not started"
        if chosen and chosen != served:
            return f"{chosen} (not loaded; {served} serving)" if served else f"{chosen} ({up})"
        if served:
            return f"{served} (ready)"
        return f"{model} ({up})" if model else ""

    # ARRIVAL ALIAS (PLAN §2b). One implementation under two names, so this
    # commit is green STANDING ALONE: app.py's own private call sites keep
    # working untouched, and converting them here would make the arrival a
    # rename wearing a refactor's clothes. The alias goes when the consumers do.
    _update_header = update_header

    def action_toggle_tools(self) -> None:
        """THE one verb for the global tools switch. Ctrl+T, the `/tools`
        list's global toggle, and the settings screen all end up here or do
        exactly what it does.

        🔴 IT PERSISTS (the user, 2026-08-24, asked and ruled). It used to write
        only the RUNTIME flag, never `settings.tools_enabled` — so Ctrl+T was
        silently session-scoped while the settings switch was not, and the two
        disagreed the moment you used either:

          * open Settings after Ctrl+T and the switch showed the SAVED value,
            not the live one — a control lying about the state it governs;
          * save Settings after Ctrl+T and your toggle was silently REVERTED,
            by a screen you opened to change something else entirely.

        Nothing documented that split, and boot reads the persisted field, so
        it read as an oversight rather than a design. the user was offered keeping
        Ctrl+T as a deliberate temporary override and chose one behaviour
        everywhere: "make all three persist".
        """
        self.tools_enabled = not self.tools_enabled
        # Written through the SAME field the settings screen binds to, so
        # there is nothing to keep in sync — there is one value with three
        # surfaces onto it.
        self.settings.tools_enabled = self.tools_enabled
        try:
            settings_runtime.persist_or_raise(self, self.settings)
        except OSError:
            # A toggle that lasts one session beats a crash on Ctrl+T. Said
            # out loud rather than swallowed: a silent half-success here is
            # exactly the disagreement this change exists to remove.
            self._system("could not save the tools setting — this session only")
        if self.conversation and self.conversation[0].get("role") == "system":
            # Rebuilt through the single builder. Hand-rolling it here is how
            # the store block gets dropped on the first Ctrl+T.
            self.conversation[0] = self._host_prompt_message()
            self._edit(0, "tools toggled")  # one message, not the whole list
        state = "ON (bash, read, write, web_fetch)" if self.tools_enabled else "OFF"
        self._system(f"Tools {state} — Ctrl+T to toggle")
        # A live Claude session was handed its inventory when it opened, so the
        # two directions are NOT symmetric and saying "Tools ON" alone would
        # promise something the session cannot do. Enforcement is per call
        # (claude_tools.pre_tool reads tools_enabled every time), advertisement
        # is per session (sdk_options runs once at open).
        if (getattr(self.backend, "owns_native_turns", False)
                and getattr(self.backend, "session", None) is not None):
            self._system(
                "Claude's live session keeps the inventory it opened with; the new tools are "
                "advertised to it only after /claude new."
                if self.tools_enabled else
                "Claude's live session still lists these tools, but every call is now denied."
            )
        self._update_header()

    @classmethod
    def binding_key(cls, action: str) -> str:
        """The key currently bound to `action`, or "" if nothing is.

        One place asks the binding table what a chord is, so prose about a key
        cannot drift from the key. Returning "" rather than raising is
        deliberate: an action may legitimately have no chord, and a missing
        binding must not take down the message that mentions it.
        """
        for binding in cls.BINDINGS:
            if getattr(binding, "action", None) == action:
                return getattr(binding, "key", "") or ""
        return ""

    def set_paused(self, on: bool, *, announce: bool = True) -> bool:
        """/pause to an EXPLICIT value. True when it actually changed.

        The command and the on-screen button both land here, so ONE place
        knows what pausing involves: the flag the stream loop polls, the
        button label, and the line that says which way it went. No footer
        chip: it cost the footer a column at 100 wide and reordered the nav,
        and the button already shows the state. The loop itself never needs telling - it reads the flag
        before every model round."""
        on = bool(on)
        if on == self.paused:
            return False
        self.paused = on
        try:
            for btn in self.query(PauseButton):
                btn.set_paused(on)
        except Exception:
            pass                       # no footer yet (pre-compose) - the flag still holds
        if announce:
            self._system(
                "[paused — the loop holds before its next model round; "
                "/pause or the ▶ button resumes]"
                if on else "[resumed]"
            )
        return True

    def action_toggle_pause(self) -> None:
        """/pause and the ⏸ button: one body."""
        self.set_paused(not self.paused)

    #: The running ffmpeg recorder, or None when idle. Its stdin is the stop
    #: channel — see stt_backend.record_stop.
    _mic_proc = None

    def _refresh_prompt_controls(self):
        from litetui.input_controls import ScrollLockButton
        for button in self.query(ScrollLockButton):
            button.update(' 🔒 ' if self.settings.autoscroll else ' 🔓 ')
            button.tooltip = 'Pinned to newest output' if self.settings.autoscroll else 'Free scrolling'
    def action_toggle_scroll_lock(self):
        self.settings.autoscroll = not self.settings.autoscroll
        self._next_follow_generation()
        self._refresh_prompt_controls()
        if self.settings.autoscroll:
            self._scroll_down()


    def action_toggle_mic(self) -> None:
        """The footer mic button and the record hotkey: start recording, or
        stop-and-transcribe. The transcript APPENDS to the input box (the user
        2026-09-18). TTS speak on/off is settings-only and is not touched here."""
        import time
        now = time.monotonic()
        if now - getattr(self, "_mic_last_toggle", 0.0) < 0.4:
            return  # debounce: a double-bound key or key-repeat must not stack
        self._mic_last_toggle = now
        from litetui import stt_backend
        if self._mic_proc is None:
            missing = stt_backend.missing()
            if missing:
                self._system(f"[mic] voice-in needs {missing} — "
                             f"install it from Settings > Voice.")
                return
            if stt_backend.model_path(self.settings.stt_model) is None:
                self._system(f"[mic] {stt_backend.not_here(self.settings.stt_model)}")
                return
            self._mic_proc = stt_backend.record_start(self.settings.stt_mic or None)
            if self._mic_proc is None:
                self._system("[mic] no microphone found — pick one in Settings > Voice.")
                return
            for btn in self.query(MicButton):
                btn.set_recording(True)
            self._play_cue("rec-start.wav")
            self._system("[mic] recording — mic button or the hotkey again to stop.")
        else:
            proc, self._mic_proc = self._mic_proc, None
            for btn in self.query(MicButton):
                btn.set_recording(False)
            self._play_cue("rec-stop.wav")
            wav = stt_backend.record_stop(proc)
            if not wav:
                self._system("[mic] nothing captured.")
                return
            self._system("[mic] transcribing…")
            self.run_worker(lambda: self._transcribe_and_fill(wav), thread=True)

    def _play_cue(self, name: str) -> None:
        """Short recording start/stop blip (assets/rec-*.wav, written by tools/make_cues.py).
        Best-effort and non-blocking: winsound plays SYNC inside a daemon
        thread, which keeps importlib's as_file path alive through playback
        (so it works from a zip install too) without stalling the UI thread.
        Any failure — non-Windows, missing asset, no audio — is silent and
        never blocks the mic."""
        def go() -> None:
            try:
                import winsound, importlib.resources as ir
                res = ir.files("litetui").joinpath("assets", name)
                with ir.as_file(res) as p:
                    winsound.PlaySound(str(p), winsound.SND_FILENAME)
            except Exception:
                pass
        import threading
        threading.Thread(target=go, daemon=True).start()

    def _transcribe_and_fill(self, wav: str) -> None:
        from litetui import stt_backend
        try:
            text = stt_backend.transcribe(wav, self.settings.stt_model)
        except Exception as exc:
            self.call_from_thread(self._system,
                                  f"[mic] transcription failed: {type(exc).__name__}: {exc}")
            return
        self.call_from_thread(self._append_transcript, text)

    def _append_transcript(self, text: str) -> None:
        if not text:
            self._system("[mic] no speech recognised.")
            return
        box = self.query_one("#message-input", Input)
        box.value = box.value + ((" " + text) if box.value else text)
        box.focus()

    def _bind_mic_hotkey(self) -> None:
        """Bind the record toggle to `settings.stt_hotkey` (default ctrl+space)
        at runtime, so a change in the Voice tab takes effect without a restart.
        ⚠️ Textual has no unbind: a changed key leaves the old one also bound
        (both toggle recording, harmless). ctrl+space may not reach every
        terminal — the mic button always works and Capture lets the user pick
        another."""
        key = (self.settings.stt_hotkey or "ctrl+space").strip()
        if key == getattr(self, "_mic_bound_key", None):
            return
        # ctrl+space physically arrives as NUL = ctrl+@ on a terminal without
        # the kitty keyboard protocol (this box's Windows Terminal — measured
        # 2026-08-21, same reason ctrl+enter needs the ctrl+j alias). The event
        # key Textual delivers for it is "ctrl+@"; binding "ctrl+space" alone
        # never fires here. Bind the ONE spelling the terminal delivers — NOT
        # both: two bindings resolve to the same key and fire toggle_mic TWICE
        # per press (start+stop in one keystroke = the runaway record/transcribe
        # loop, 2026-09-18). action_toggle_mic also debounces as a backstop.
        bindkey = "ctrl+@" if key == "ctrl+space" else key
        try:
            self.bind(bindkey, "toggle_mic", description="Record voice")
        except Exception:
            pass  # a malformed key spelling must never break startup
        self._mic_bound_key = key

    def action_toggle_plan_mode(self) -> None:
        """ctrl+p: plan mode on or off (T558).

        The instruction is not appended to the conversation — it is a PROMPT
        SECTION gated on the mode, rebuilt here through the same single builder
        Ctrl+T uses. That is what makes leaving the mode actually leave it: a
        message appended on entry would still be sitting in context afterwards,
        telling the model to refuse to build long after the user asked it to.
        """
        self.set_plan_mode(not self._plan_mode)

    def set_plan_mode(self, on: bool, *, announce: bool = True) -> bool:
        """Plan mode to an EXPLICIT value. True when it actually changed.

        The key toggles; the wire sets (T558-B). Both land here so ONE place
        knows what entering and leaving the mode involves. The conversation
        rebuild is the part that is easy to write twice and get subtly
        different, and the second copy is the one that forgets it.
        """
        on = bool(on)
        if on == self._plan_mode:
            return False
        self._plan_mode = on
        if self.conversation and self.conversation[0].get("role") == "system":
            self.conversation[0] = self._host_prompt_message()
            self._edit(0, "plan mode toggled")  # one message, not the whole list
        if announce:
            # 🔴 THE KEY IS READ FROM THE BINDING, NEVER TYPED HERE (T573).
            # These two lines carried "Ctrl+P" as a literal while the binding
            # lived in BINDINGS, so moving the key would leave the app telling
            # the user to press something that no longer does anything -- in
            # the one message they are guaranteed to read. `key_label` returns
            # "" when the action has no binding at all, and the clause composes
            # out, so a keyless plan mode announces cleanly too.
            chord = key_label(self.binding_key("toggle_plan_mode"))
            leave = f" {chord} to leave." if chord else ""
            re_enter = f" — {chord} to re-enter" if chord else ""
            if self._plan_mode:
                self._system(
                    "Plan mode ON — ls-plan-w-quizmaster, questions through "
                    f"ask_user_question, no building.{leave}"
                )
            else:
                self._system(f"Plan mode OFF{re_enter}")
        self._update_header()
        return True

    def action_cycle_tool_profile(self, source: str = "shift+tab") -> None:
        """shift+tab: one step down the authority scale, wrapping.

        the user's order, from his own screenshots of Claude Code:
        autonomous -> interactive -> scheduled -> autonomous. The step itself
        lives in `tool_policy.cycle`, derived from the PROFILES order, so the
        direction is written once rather than here as a second list.

        PERSISTS, for the same reason Ctrl+T does (the user, this session, "make
        all three persist"): a key that changes a setting the settings screen
        also shows must not leave the two disagreeing. Written through the
        SAME field the screen binds to -- one value, several surfaces.

        ⚠️ IT ALSO RETARGETS THE TURN IN FLIGHT. `_active_tool_profile` is what
        `_execute_tool` actually reads, so without this line a press during a
        running turn would change the footer and the saved setting while the
        tools kept running under the old authority -- the footer would be
        lying at exactly the moment someone is using the key to stop something.
        Restricting takes effect on the next tool call, which is the direction
        that matters.
        """
        if side_panel.handle_reverse_tab(self):
            # A dialog owns the key while it is open. Returning here is what
            # keeps Tab from walking out of a pending approval -- the app
            # binding is priority, so nothing else would stop it.
            return
        nxt = tool_policy.cycle(self.settings.tool_policy_profile)
        self.set_tool_profile(nxt, source=source)

    def set_tool_profile(self, profile: str, *, announce: bool = True, source: str = "wire") -> bool:
        """Authority to an EXPLICIT profile. False when the name is unknown.

        shift+tab cycles; the wire sets (T558-B). One body, so the two cannot
        drift — and in particular so the wire cannot forget
        `_active_tool_profile`, which is the field `_execute_tool` actually
        reads. Setting only the SETTING would move the footer and the saved
        value while tools kept running under the old authority: the readout
        would be lying at exactly the moment someone is using it to restrict
        something.

        An unknown name is REFUSED, never coerced. Storing a profile that
        resolves to nothing leaves the app with no policy at all, which is a
        worse answer than the caller being told no.
        """
        if profile not in tool_policy.PROFILES:
            return False
        previous = self.settings.tool_policy_profile
        # Every change leaves a record and says where it came from: the user's
        # "it switched on its own" had none (the footer chip had eaten an Enter).
        # runtime_log accepts only its allow-listed keys and single-token values.
        runtime_log.record("authority_change", name=profile, status=previous,
                           operation=source.replace(" ", "-"))
        self.settings.tool_policy_profile = profile
        self._active_tool_profile = profile
        # T1027: a choice made after launch supersedes --tool-profile, the way
        # /model supersedes --model (retire_cli_model).
        self._cli_tool_profile = None
        # 🔴 THE ONE PLACE A PROFILE IS CHOSEN (T695), so the one place it is
        # remembered per conversation. The other eight writers of
        # `_active_tool_profile` are transient — see `chosen_tool_profile`.
        self._remember_for_this_convo("tool_policy_profile", profile)
        try:
            settings_runtime.persist_or_raise(self, self.settings)
        except OSError:
            # Same call as Ctrl+T: said out loud, never swallowed. A silent
            # half-success is the disagreement this persistence exists to end.
            self._system("could not save the authority level — this session only")
        self._refresh_ctx_label()
        if announce:
            self._system(
                f"{profile_text(profile)} — authority {previous} → {profile} ({source}). "
                f"{tool_policy.PROFILES[profile].summary}"
            )
        return True

    # ── per-conversation settings (T691) ─────────────────────────────────
    #
    # 🔴 PROPERTIES, BECAUSE THERE ARE 24 ASSIGNMENT SITES ACROSS SIX FILES.
    # `app.model_id = …` and `app.thinking_level = …` are written from app.py,
    # `plugins/misc.py`, `plugins/model_switch.py`, `rpc.py` and
    # `goal_loop.py` — measured, not estimated. Persisting from the callers
    # would mean a list of twenty-four places to remember, and T690 had just
    # finished proving what happens to a rule kept as a list: the one caller
    # nobody updated is the one the user meets. A write-through setter has no
    # list to fall off, and a plugin added next month is covered by assigning
    # the attribute it would assign anyway.
    #
    # ⚠️ A SETTER THAT WRITES A FILE MUST TOLERATE STARTUP. `__init__` assigns
    # both fields before any conversation exists; `_convo_settings` is None
    # until one is opened, and both setters return early on it. So the boot
    # sequence writes nothing, which is also why `_convo_settings` is set up
    # BEFORE the first assignment rather than beside the rest of the state.

    @property
    def model_id(self) -> str:
        return self._model_id

    @model_id.setter
    def model_id(self, value: str) -> None:
        self._remember_for_this_convo("model", value)
        if getattr(self, "_convo_settings", None) is not None and value:
            self.retire_cli_model(value)  # only after successful owned publication
        self._model_id = value
        self._resume_connection_error = None

    def retire_cli_model(self, selected: str | None = None) -> None:
        """A deliberate model choice supersedes this process's launch choice.

        Keep that newer choice across replacement reconnects, which clear
        ``_model_id`` before the new catalog arrives. Programmatic connect
        assignments intentionally bypass this user-choice seam.
        """
        self._cli_initial_model = None
        if selected:
            self._user_model_choice = selected

    @property
    def backend(self):
        # `getattr` because `__init__` reads other properties before this one is
        # assigned; a bare attribute read here fails the whole boot.
        return getattr(self, "_backend", None)

    @backend.setter
    def backend(self, value) -> None:
        """The engine this conversation runs on.

        🔴 A PROPERTY FOR THE SAME REASON THE OTHER TWO ARE. `app.backend =
        make_backend(...)` is assigned from four places — app.py once and
        `plugins/model_switch.py` three times (the `/backend` picker and two
        first-boot recovery paths). the user named backend FIRST in the ruling, and
        the first cut of this card declared the field and wired none of them.
        """
        # Stop the OUTGOING backend's session taking new loads BEFORE the swap, so a
        # stale holder cannot start a load into capacity we are about to stop
        # tracking. begin_close() only sets the closing flag — it retains every lease
        # and claim; the actual release/unload needs confirmed quiescence and is a
        # separate coordinated slice. Only on a real replacement (different object);
        # a same-object reassignment is a no-op.
        # Publish home authority before mutating runtime or closing old resources.
        self._remember_for_this_convo("backend", getattr(value, "name", None))
        if getattr(self, "_convo_settings", None) is not None:
            self._cli_initial_backend = None  # a persisted user choice retires launch defaults
        old = getattr(self, "_backend", None)
        if old is not None and old is not value:
            old_session = getattr(old, "_admission_session", None)
            if old_session is not None:
                old_session.begin_close()
        self._backend = value
        self._resume_backend_error = None
        # An explicitly injected WS3 admission bundle installs on the new
        # backend. Any old session keeps its leases until confirmed teardown.
        # WS3 admission has no production demand resolver yet. Installing its
        # placeholder rejects every local load, so keep it for explicitly
        # injected admission bundles until the resolver is ready.
        if getattr(self, "_admission_bundle", None) is not None:
            from litetui import resource_admission_install
            resource_admission_install.install_on(self, value)

    @property
    def thinking_level(self) -> str | None:
        # Claude forwards it as its effort level (claude_turn.effort_for, which
        # sends only a level the model takes). This returned None on Claude,
        # so /think's level never reached the session.
        return self._thinking_level

    @thinking_level.setter
    def thinking_level(self, value: str | None) -> None:
        self._remember_for_this_convo("thinking_level", value)
        self._cli_thinking_level = None
        self._cli_effective_thinking = None
        self._thinking_level = value
        # the user wrote "think level WHEN ON CODEX" as its own item, and it is a
        # different vocabulary from LM Studio's levels — `model_switch.py:906`
        # stores it under `model_infer_overrides[model]["reasoning_effort"]`.
        # Kept in its own field so a conversation carried between engines does
        # not hand a codex effort to a llama.cpp thinking level.
        if getattr(getattr(self, "_backend", None), "name", None) == "codex":
            self._remember_for_this_convo("reasoning_effort", value)

    @property
    def chosen_tool_profile(self) -> str:
        """The authority this CONVERSATION was set to, else the global default.

        🔴 NOT A PROPERTY OVER `_active_tool_profile`, AND THE DISTINCTION IS
        THE WHOLE CARD (T695). `_active_tool_profile` is what `_execute_tool`
        reads for the turn in flight, and most of what writes it is TRANSIENT:
        inbox mail carries the chosen profile, a cron or loop fire pins
        AUTONOMOUS, a goal loop restores its own, and the flush re-stamps
        whatever a queued item carried. Persisting any of those would record a
        temporary elevation as the conversation's standing choice — a
        scheduled job would quietly make the chat autonomous for good.

        Exactly one act is a CHOICE: `set_tool_profile` (shift+tab and the
        wire). So the choice is what gets remembered, and this is the source
        the two non-transient reads consult — `__init__` and the human-turn
        path. `_active_tool_profile` itself, and everything that reads it,
        are untouched by this card.

        ⚠️ `getattr` ON BOTH, because `__init__` reads this before
        `_convo_settings` exists and before `settings` is necessarily set on a
        test double. A property that participates in `__init__` cannot assume
        the rest of `__init__` has run — that cost 20 red arms in T691.
        """
        cs = getattr(self, "_convo_settings", None)
        settings = getattr(self, "settings", None)
        if cs is not None:
            return convo_settings_mod.resolved(cs, settings, "tool_policy_profile")
        return getattr(settings, "tool_policy_profile", tool_policy.INTERACTIVE)

    def _remember_for_this_convo(self, field: str, value) -> None:
        """Write one field through to `.convos/<id>/settings.json`.

        ⚠️ ONLY ON A REAL CHANGE, because these setters fire on every assignment
        including the ones that re-assign the same value (a `/model` to the
        model already selected, a reconnect re-applying the current level). A
        write per assignment would rewrite the file several times per turn for
        no change at all.

        Owned publication failure propagates before runtime changes. Only a
        historical snapshot failure remains diagnostic after publication.
        """
        # ⚠️ `getattr`, NOT A BARE READ (T695). This already tolerates
        # `_convo_settings is None`; tolerating it being ABSENT is the same
        # rule, and the new caller is what exposed the gap — `set_tool_profile`
        # is reachable from an app built without the full `__init__` (the
        # `ready` payload arms construct one that way), where the property
        # setters that used to be the only callers never ran.
        # Publish owned execution even before the first conversation snapshot.
        if field in ('thinking_level', 'reasoning_effort'):
            # T1398: a manual number travels as its TEXT through the string-typed layers below (the
            # owned authority refuses a float; the conversation file keeps strings only), and
            # effort_scale.as_level reads it back as the number.
            from litetui.effort_scale import is_number
            if is_number(value):
                value = repr(value)
        session = getattr(self, '_agent_session', None)
        if session is not None and field in ('backend', 'model', 'thinking_level', 'reasoning_effort'):
            authority = session.authority
            backend = value if field == 'backend' else authority.backend
            # A backend switch clears the model: the old id names nothing on the new
            # engine, and carrying it forward recorded it as "chosen" there.
            cleared = field == 'backend' and backend != authority.backend
            model = None if cleared else (value if field == 'model' else authority.model)
            level = (value or 'default') if field in ('thinking_level', 'reasoning_effort') else authority.thinking_level
            if model or field != 'model':  # an unchosen seat still persists backend/thinking changes
                try:
                    if (backend, model, level) != (authority.backend, authority.model, authority.thinking_level):
                        session.update_execution(backend=backend, model=model, thinking_level=level)
                except (ValueError, OSError) as exc:
                    self._owned_launch_error = f'Agent execution save failed: {exc}'
                    self._system(self._owned_launch_error)
                    raise
                # The app just published this authority itself, so the launch values it will be compared with
                # (validate_execution, at first materialise) follow it; a stale one crashed the first send.
                for attr, published in (('_cli_initial_backend', backend), ('_cli_initial_model', model)):
                    if getattr(self, attr, None) is not None:
                        setattr(self, attr, published)
                if cleared:  # picks made on the old backend must not come back on the new one
                    self._cli_initial_model = self._user_model_choice = None
                from litetui.agent_launch_context import apply_settings
                apply_settings(session, self.settings)
                if (self._owned_launch_error or '').startswith('Agent execution save failed:'):
                    self._owned_launch_error = None
        cs = getattr(self, "_convo_settings", None)
        if cs is None or getattr(self, "convo_dir", None) is None:
            return
        if getattr(cs, field, None) == value:
            return
        setattr(cs, field, value)
        try:
            convo_settings_mod.save(self.convo_dir, cs, agent_session=self._agent_session)
        except OSError as e:
            runtime_log.record_error(
                "convo_settings.save_failed",
                detail=f"{self.convo_dir} — {e}", site="app")

    def remember_load_settings(self, model: str, cfg: dict) -> None:
        """Mirror THIS conversation's load settings for its own model.

        🔴 CALLED BY THE BACKEND, NOT BY THE THREE WRITERS. `llama_load_settings
        [key] = …` happens in `llm_backend` twice and in
        `plugins/model_switch.py` once, and those are the sites that exist
        today. The backend hook is stamped by the same factory that stamps the
        T690 VRAM gate, so a new writer inside the backend is covered and a new
        caller cannot route around it.

        ⚠️ ONLY FOR THE MODEL THIS CONVERSATION IS ON. `/modelcfg` can edit the
        settings of a model the conversation is not using; recording that here
        would make the conversation claim a configuration it never ran.
        """
        if not model or model != self._model_id:
            return
        name = getattr(getattr(self, "_backend", None), "name", None)
        field = "llama_load" if name == "llamacpp" else "lmstudio_load" if name == "lmstudio" else None
        if field is None:
            return
        self._remember_for_this_convo(field, dict(cfg or {}))

    def _adopt_convo_settings(self, born: bool) -> None:
        """Apply this conversation's settings, or create them from the globals.

        `born=True` is a NEW conversation: it copies the global defaults once
        and writes them, so the file exists from the first turn and a later
        change has something to merge into. `born=False` is an open or a
        /resume: whatever the file says wins, and anything it does not say
        falls through to the globals.
        """
        if self.convo_dir is None:
            return
        session = getattr(self, '_agent_session', None)
        if session is not None:
            from litetui.agent_launch_context import validate_execution
            validate_execution(session, backend=getattr(self, '_cli_initial_backend', None),
                               model=getattr(self, '_cli_initial_model', None),
                               thinking_level=getattr(self, '_cli_thinking_level', None))
        if born:
            from litetui.settings_runtime import without_invocation
            cs = convo_settings_mod.born_from(without_invocation(self, self.settings))
            # T1027: the engine a flag launched is a FACT about this transcript,
            # not a grant, so the file records it — else a resume of a seat
            # launched `--backend claude` ran Codex (.convos/ec62c953, measured).
            # Authority stays T695: a flag's profile is born only when STRICTER
            # (a restriction is not a grant, Orchestrator 0118549d).
            identity = {
                "backend": getattr(self, "_cli_initial_backend", None),
                "default_model": getattr(self, "_cli_initial_model", None) and (
                    self._model_id or self._cli_initial_model),
                "thinking_level": getattr(self, "_cli_thinking_level", None),
            }
            flag = seat_authority.launch_flag(self)
            if flag:
                identity["tool_policy_profile"] = seat_authority.narrower(flag, cs.tool_policy_profile)
            for key, value in identity.items():
                if value:
                    cs.execution[key] = value
                    setattr(cs, "model" if key == "default_model" else key, value)
            cs.seat_name = getattr(self.seat, "name", None)
            cs.seat_id = getattr(self.seat, "agent_id", None)
            cs.seat_tier = getattr(self.seat, "tier", None)
            # T1043 S1: "spawned" is a fact of the conversation, born with it.
            # NOT seat_id: that is written for EVERY born convo (above), and an
            # unspawned one gets harness.process_agent_id.
            marker = getattr(self, "_spawned_marker", None)
            if marker is not None:
                cs.seat_spawned = marker
                self._spawned_seat = marker
            self._convo_settings = cs
            try:
                convo_settings_mod.save(self.convo_dir, cs, agent_session=self._agent_session)
            except OSError:
                pass
            return

        cs = convo_settings_mod.load(self.convo_dir)
        snapshot_model = cs.model or cs.execution.get('default_model')
        # What this conversation itself recorded, before the agent's authority
        # replaces it below; the T1027 notice compares against THIS, not cs.
        recorded_identity = {
            'backend': cs.backend or cs.execution.get('backend'),
            'model': snapshot_model,
            'thinking': cs.thinking_level or cs.execution.get('thinking_level'),
        }
        if getattr(self, '_agent_session', None) is not None:
            from litetui.agent_launch_context import apply_settings
            apply_settings(self._agent_session, self.settings)
            authority = self._agent_session.authority
            cs.backend, cs.model = authority.backend, authority.model
            cs.thinking_level = authority.thinking_level
            cs.reasoning_effort = authority.thinking_level if authority.backend == 'codex' else None
            cs.execution = {**cs.execution, 'backend': authority.backend,
                            'default_model': authority.model, 'thinking_level': authority.thinking_level}
        self._convo_settings = cs
        # T1043 S1: a conversation born in a spawned seat stays one when it is
        # relaunched without the marker. Owner resuming a fleet conversation
        # himself is therefore enforced too: it IS a fleet conversation.
        marker = getattr(self, "_spawned_marker", None)
        if marker is not None:
            self._spawned_seat = marker or getattr(cs, "seat_spawned", None) is True
        from copy import deepcopy
        from litetui.settings_scope import SETTING_SPECS, SettingScope
        self.settings = deepcopy(self.settings)
        for key, value in cs.execution.items():
            spec = SETTING_SPECS.get(key)
            if spec is not None and spec.scope == SettingScope.CONVERSATION:
                setattr(self.settings, key, settings_mod._coerce(key, deepcopy(value), getattr(self.settings, key)))
        import os
        for key, env in settings_mod.ENV_OVERRIDES.items():
            if os.environ.get(env):
                setattr(self.settings, key, settings_mod._coerce(key, os.environ[env], getattr(self.settings, key)))
        if getattr(self, '_agent_session', None) is not None:
            # Environment and legacy conversation snapshots cannot replace the
            # selected agent's backend/model/thinking authority.
            apply_settings(self._agent_session, self.settings)
        for diagnostic in getattr(cs, '_diagnostics', ()):
            self._system(f'Conversation settings warning: {diagnostic}')
        for key, value in getattr(self, '_launch_overrides', {}).items():
            if key in self._invocation_saved_values:
                self._invocation_saved_values[key] = deepcopy(getattr(self.settings, key))
                setattr(self.settings, key, deepcopy(value))
        if getattr(self, '_agent_session', None) is not None:
            apply_settings(self._agent_session, self.settings)
        current_backend = getattr(self, '_backend', None)
        if current_backend is not None and hasattr(current_backend, 'set_settings'):
            current_backend.set_settings(self.settings)
        # Apply through the BACKING fields, not the properties: applying a
        # stored value is not a new choice and must not write the file back.
        previous_backend = getattr(getattr(self, '_backend', None), 'name', None)
        effective_cs = deepcopy(cs)
        for own, key in convo_settings_mod.BORN_FROM.items():
            env = settings_mod.ENV_OVERRIDES.get(key)
            if env and os.environ.get(env):
                setattr(effective_cs, own, getattr(self.settings, key))
        if getattr(self, '_agent_session', None) is not None:
            effective_cs.backend, effective_cs.model = authority.backend, authority.model
            effective_cs.thinking_level = authority.thinking_level
            effective_cs.reasoning_effort = cs.reasoning_effort
        if getattr(self, '_cli_initial_backend', None):
            saved = getattr(self, '_invocation_saved_values', {})
            saved['backend'] = cs.backend or cs.execution.get('backend', saved.get('backend', self.settings.backend))
            self._invocation_saved_values = saved
            effective_cs.backend = self._cli_initial_backend
            self.settings.backend = self._cli_initial_backend
        # T1027: a resume never switches engine SILENTLY. An explicit launch
        # still wins; it just has to say what it overrode.
        # Ryan 2026-12-08 ("Agent wins, say so"): under owned storage the agent's
        # backend/model/thinking rule a resume, and any difference from what the
        # conversation recorded is said in one line, never applied silently.
        recorded = recorded_identity['backend']
        if getattr(self, '_cli_initial_backend', None) and recorded and effective_cs.backend \
                and recorded != effective_cs.backend:
            self._system(
                f"⚠ This conversation ran on {recorded}; this launch switches it to "
                f"{effective_cs.backend}. Resume without --backend (or LITETUI_BACKEND) to keep {recorded}.")
        else:
            running = {'backend': effective_cs.backend, 'model': effective_cs.model,
                       'thinking': effective_cs.thinking_level}
            def _set(value):  # "default" is the absence of a choice, not a level
                return value not in (None, '', 'default')
            changed = [key for key in running
                       if _set(recorded_identity[key]) and _set(running[key])
                       and recorded_identity[key] != running[key]]
            if changed:
                was = ' / '.join(str(recorded_identity[key]) for key in changed)
                now = ' / '.join(str(running[key]) for key in changed)
                self._system(f"⚠ This conversation was saved on {was}; this agent runs {now}. "
                             f"The agent's settings are used.")
        self._adopt_convo_backend(effective_cs)
        if getattr(getattr(self, '_backend', None), 'name', None) != previous_backend:
            # The previous engine's catalog says nothing about this engine.
            self.available_models = []
        # Explicit invocation wins before connect validates the backend catalog.
        # Keep the remembered choice untouched, and never fall back from a CLI
        # candidate: connect / _apply_cli_args must refuse that exact request.
        cli_model = (
            getattr(self, '_cli_initial_model', None)
            if getattr(self, '_startup_adopting', False)
            else None
        )
        model = cli_model or convo_settings_mod.resolved(effective_cs, self.settings, "model")
        recorded_model = cs.model or cs.execution.get("default_model")
        if recorded_model and model and model != recorded_model:
            self._system(
                f"⚠ This conversation ran on {recorded_model}; this launch switches it to {model}.")
        if (getattr(self, '_agent_session', None) is None and not cli_model
                and model and self.available_models and model not in self.available_models):
            # 🔴 SAID OUT LOUD, NOT SWALLOWED. A conversation can name a model
            # the server no longer has — it was uninstalled, or this is another
            # machine. Falling back silently would answer in a different model's
            # voice while the header still showed the old name, which is the one
            # outcome worse than an error.
            # ⚠️ Guarded on `available_models` being POPULATED: it is empty
            # until `connect()` has listed, and an empty list is "not known
            # yet", never "the server has nothing".
            self._system(
                f"{model} is not on this server any more — this conversation "
                f"falls back to {self.settings.default_model}."
            )
            model = self.settings.default_model
        if model:
            self._model_id = model
        level = convo_settings_mod.resolved(effective_cs, self.settings, "thinking_level")
        self._thinking_level = None if level in (None, "default") else level
        # 🔴 `--tool-profile` OUTRANKS THE REMEMBERED CHOICE AND NEVER BECOMES
        # IT (T695, Sentinel's ruling). An explicit invocation beats a stored
        # default — but a flag that wrote itself into the conversation file
        # would be the opposite of explicit: it would outlive the invocation
        # that asked for it and keep applying to runs that did not. So the flag
        # wins in MEMORY and the file is left saying whatever the human chose.
        if not getattr(self, "_cli_tool_profile", None):
            self._active_tool_profile = self.chosen_tool_profile
        # The backend-specific load settings this conversation last used. They
        # go back into the GLOBAL per-model map because that is what the
        # backends read at load time; the conversation owns the VALUE, the map
        # is just where a backend looks it up.
        compatible_load = session is None or snapshot_model == self._model_id
        if not compatible_load and (cs.llama_load or cs.lmstudio_load):
            self._system(f'Historical load settings for {snapshot_model!r} not applied to owned model {self._model_id!r}.')
        if compatible_load and cs.llama_load and self._model_id:
            self.settings.llama_load_settings = {
                **self.settings.llama_load_settings, self._model_id: dict(cs.llama_load)}
        if compatible_load and cs.lmstudio_load and self._model_id:
            self.settings.lmstudio_load_settings = {
                **self.settings.lmstudio_load_settings, self._model_id: dict(cs.lmstudio_load)}
        effort = cs.reasoning_effort
        is_codex = getattr(getattr(self, "_backend", None), "name", None) == "codex"
        if is_codex and not effort:
            # Older conversation files predate the separate Codex effort field.
            # Their explicit level must replace the previous conversation's override.
            effort = cs.thinking_level
        if effort and self._model_id:
            overrides = dict(self.settings.model_infer_overrides)
            entry = dict(overrides.get(self._model_id, {}))
            if effort == "default":
                entry.pop("reasoning_effort", None)
            else:
                entry["reasoning_effort"] = effort
            overrides[self._model_id] = entry
            self.settings.model_infer_overrides = overrides
            if is_codex:
                self._thinking_level = None if effort == "default" else effort

        # A replacement factory may copy settings; rebind after restoring the
        # model's effort/load overrides, not just before switching providers.
        adopted_backend = getattr(self, '_backend', None)
        if adopted_backend is not None and hasattr(adopted_backend, 'set_settings'):
            adopted_backend.set_settings(self.settings)
        # Restoring is not editing: later command saves diff only new intent.
        from dataclasses import asdict
        object.__setattr__(self.settings, '_baseline', asdict(self.settings))

    def _adopt_convo_backend(self, cs) -> None:
        """Put this conversation back on the engine it was using.

        ⚠️ REBUILT THROUGH THE FACTORY, so the T690 VRAM gate is stamped on the
        new backend. Assigning a hand-made backend here would hand the app an
        ungated one, and the modal would stop appearing for exactly the people
        who switch engines.

        ⬜ AND AN ENGINE THE BOX NO LONGER HAS FALLS BACK OUT LOUD, like the
        stale model above: silently answering on a different engine while the
        header names the old one is the failure this card exists to prevent,
        one field over.
        """
        want = cs.backend
        self._resume_backend_error = None
        if not want:
            return
        self.settings.backend = want
        previous = getattr(self, "_backend", None)
        same_engine = want == getattr(previous, "name", None)
        if want == "codex":
            same_engine = same_engine and (
                hasattr(previous, "app_server") == self.settings.codex_native_engine)
        if same_engine:
            return
        probe = replace(self.settings, backend=want) if is_dataclass(self.settings) else None
        try:
            new_backend = llm_backend.make_backend(probe if probe is not None else self.settings)
        except llm_backend.BackendError as e:
            if getattr(self, "_startup_adopting", False):
                raise ValueError(f"Saved backend {want!r} is unavailable: {e}") from e
            self._resume_backend_error = (
                f"Saved backend {want!r} is unavailable: {e}. "
                "Sending is blocked; choose a backend explicitly with /backend."
            )
            self._system(self._resume_backend_error)
            return
        from litetui.claude_backend import close_native
        if previous is not None and hasattr(previous, "app_server"):
            previous.shutdown()
        else:
            close_native(self, previous)
        self._backend = new_backend
        if getattr(self, "_admission_bundle", None) is not None:
            from litetui import resource_admission_install
            resource_admission_install.install_on(self, new_backend)

    async def _vram_gate_allows(self, model: str) -> bool:
        """May this load proceed? Asks the human when it would add weights.

        🔴 INSTALLED ON THE BACKEND, NOT CALLED AT A CALL SITE. The first cut of
        this card called it from the pre-turn ensure-loaded path only, and the
        most common swap in the app went past it: `plugins/model_switch.py`
        calls `backend.load()` directly for `/model <name>`, the picker and the
        rpc `set_model`, and `apply_load_settings` is a reload that nobody had
        counted as a load. the user asked for the modal *"in any way ... EVERY TIME
        a model would be swapped or loaded"*, and a gate at one call site covers
        exactly the callers that existed when it was written. It is
        `backend.vram_gate` now — see `_VramGate` in llm_backend.py.

        🔴 SHARING A LOADED MODEL IS THE DESIGN AND NEVER PROMPTS. the user's ruling
        (a-62edbbe0): two instances run against one server in parallel. The
        hazard he named is the other one — *"LOADING different models in
        different instances WILL CAUSE MULTIPLE MODELS IN VRAM"* — so the gate
        fires only when this load would put a SECOND set of weights on the card.

        ⚠️ THE `model_info` PROBE IS BEHIND THE SIBLING CHECK, DELIBERATELY.
        `apply_context_length`'s own docblock records that reading state before
        a load we were going to do anyway is "a pure cost — and it cost a real
        failure": the extra round-trip pushed a load past the window a test
        waits in. When nobody else is running there is nothing to ask about, so
        that path keeps exactly the shape it had.

        ⬜ A HEADLESS CHILD REFUSES RATHER THAN ASSUMING YES. It has no keyboard,
        and approving on the human's behalf reaches the very outcome the modal
        exists to prevent, by the one path that cannot show it. LiteSuite
        renders refusals loudly already.
        """
        # Explicit CLI --load-model / --start-server is launch-scoped consent.
        # Other loads retain the ordinary second-instance confirmation policy.
        if getattr(self, '_explicit_launch_load', False):
            return True
        try:
            sibling = harness_mod.other_live_litetui(getattr(self.seat, "agent_id", None))
        except Exception:  # noqa: BLE001 - a registry read must not block a load
            return True
        if sibling is None:
            return True
        try:
            info = await self.backend.model_info(model)
            already_loaded = bool(info and info[2])
        except Exception:  # noqa: BLE001 - unknown state is treated as NOT loaded,
            # which asks rather than assumes. The cost of a needless question is
            # one click; the cost of a skipped one is somebody's OOM.
            already_loaded = False
        need = free = None
        if not already_loaded:
            size = getattr(self.backend, "load_size_mib", None)
            need = await asyncio.to_thread(size, model) if size else None
            if need:
                from litetui import strata_engine
                card = await asyncio.to_thread(strata_engine.gpu_memory_mib)
                free = card[0] if card else None
        if not second_instance.needs_vram_confirmation(
            sibling=sibling, already_loaded=already_loaded, need_mib=need, free_mib=free
        ):
            return True
        words = second_instance.warning_text(sibling, model, need_mib=need, free_mib=free)

        if self._rpc and getattr(self, "_gui_rpc_enabled", False):
            request_id = uuid.uuid4().hex
            pending = getattr(self, "_gui_model_pending", None)
            if pending is None:
                self._gui_model_pending = pending = {}
            future = asyncio.get_running_loop().create_future()
            details = {"model": model, "sibling": sibling, "message": words}
            pending[request_id] = {"future": future, "details": details}
            self._rpc_emit({"type": "model_load_requested", "request_id": request_id, **details})
            try:
                return await asyncio.wait_for(future, timeout=300)
            except (TimeoutError, asyncio.CancelledError):
                return False
            finally:
                pending.pop(request_id, None)

        if self._rpc:
            note = second_instance.refusal_text(sibling, model, need, free)
            self._system(note)
            self._rpc_emit({"type": "error", "error": note})
            return False

        answer = await show_dialog(
            self,
            partial(vram_dialog.VramWarningBody, words),
            modal_factory=partial(vram_dialog.VramWarningScreen, words),
        )
        if answer != vram_dialog.LOAD:
            self._system(f"Load cancelled — {model} was not loaded ({sibling} is running).")
            return False
        return True

    def _llama_takeover_note(self) -> str | None:
        """We became the owner of the llama.cpp router because the previous one
        left, or None when there was nothing to take over.

        🔴 CALLED ONCE PER FAILURE, NOT ONCE PER MESSAGE. The bubble and the rpc
        `turn_end` both render the same failure, and `recover_owner_exit` is
        idempotent — the second call would answer None and the two surfaces
        would disagree about what happened. So the note is taken once and both
        read it.

        ⚠️ NEVER RAISES INTO A FAILURE PATH. This runs while something has
        already gone wrong; a probe that threw here would replace a recoverable
        error with an unhandled one.
        """
        if getattr(self.backend, "name", None) != "llamacpp":
            return None
        try:
            note = self.backend.recover_owner_exit()
        except Exception:  # noqa: BLE001 - see the docstring
            return None
        if not note:
            return None
        self._system(f"llama.cpp: {note}")
        return f"{note} Send that again."

    # ── Connection ───────────────────────────────────────────────

    def _offer_unchosen_model(self, missing: bool = False) -> None:
        """Do not race onboarding/other modal composition with a second picker."""
        if (getattr(self, '_owned_storage_released', False) or not self.is_running
                or self._rpc or getattr(self, '_unchosen_picker_offered', False)):
            return
        from litetui.agent_ownership import OwnershipError
        from litetui.agent_store import StoreError
        if missing:  # kept for the retry after onboarding
            self._unchosen_picker_missing = True
        try:
            if self._agent_session.authority.model is not None and not getattr(self, '_unchosen_picker_missing', False):
                return
        except (OwnershipError, StoreError):
            return  # deferred callbacks cannot revive a released/stale capability
        if not self.available_models:
            return  # nothing selectable; explicit /model remains available
        if len(self.screen_stack) > 1:
            self._unchosen_picker_pending = True
            return  # onboarding callback retries; other dialogs leave manual /model
        self._unchosen_picker_pending = False
        self._unchosen_picker_offered = True
        self._handle_command('/model')

    @work(exclusive=True, group="init")
    async def connect(self) -> None:
        self._gui_connection_success = False
        self._connect_settled = False
        if hasattr(self, '_connect_done'):
            self._connect_done.clear()
        resume_path = getattr(self, "_startup_history_path", None)
        backend = self.backend
        conversation = self.conversation
        if last_used.unchosen(self):
            self._connect_settled = True
            if hasattr(self, '_connect_done'):
                self._connect_done.set()
            self.sub_title = "No model chosen"
            return
        try:
            # The llama backend may spawn its own server here (never loading
            # a model) or attach to LiteSuite's — either way, say which.
            from litetui.launch_options import prepare
            if getattr(self, "_claude_closing", None):
                from litetui.claude_backend import settle_close
                for cleanup_failure in await settle_close(self):
                    self._system(f"Claude cleanup: {cleanup_failure}")
            timeout = getattr(getattr(self, '_launch_options', None), 'timeout', 600)
            async with asyncio.timeout(timeout):
                status = await prepare(self)
            if self.backend is not backend or self.conversation is not conversation:
                return
            if status != "ok":
                self._system(f"{self.backend.label}: {status}")
            # Rebuild the chat client ONLY when the base_url moved (attaching
            # can move it): a client built earlier would stream at a server
            # the control plane is no longer talking to. When it has NOT
            # moved, the existing client object survives — anything attached
            # to it (a test's stubbed create, a keep-alive pool) stays valid.
            new_base = self.backend.base_url().rstrip("/")
            # A backend whose key expires (ClinePass OAuth) hands over a
            # provider that the client awaits before every request.
            api_key = (getattr(self.backend, 'api_key_provider', None)
                       or getattr(self.backend, 'api_key', lambda: 'litetui')())
            if (str(self.client.base_url).rstrip("/") != new_base or callable(api_key)
                    or self.client.api_key != api_key):
                # A backend may also supply the HTTP client (the Free tier's
                # guard refuses a paid model id before it leaves the process).
                http_client = getattr(self.backend, 'http_client', lambda: None)()
                self.client = AsyncOpenAI(base_url=new_base, api_key=api_key, http_client=http_client)
            # Re-bind (re-authorize) the current client for the rebuilt backend: a
            # same-endpoint reconnect keeps the client, and this revalidates it
            # against the new backend's type and endpoint.
            self._client_binding = model_transport.bind_client(self.client, self.backend)
            rows = await backend.list_models()
            if self.backend is not backend or self.conversation is not conversation:
                return
            self._gui_connection_success = True
            SKIP = {"embed", "embedding"}
            rows = [
                r for r in rows
                if not any(s in r.key.lower() for s in SKIP)
            ]
            self.model_rows = {r.key: r for r in rows}
            self.available_models = [r.key for r in rows]
            if resume_path is not None and self.model_id and self.model_id not in self.available_models:
                selection = "Requested" if getattr(self, '_cli_initial_model', None) == self.model_id else "Saved"
                raise llm_backend.BackendError(
                    f"{selection} model {self.model_id!r} is unavailable on {self.backend.name}. "
                    "Sending is blocked; choose a model with /model or retry /reconnect."
                )
            if self.available_models:
                self._resume_connection_error = None
                # An explicit invocation model is the active selection for this
                # process, including reconnects and backend/engine rebuilds. Use
                # the backing field: invocation-only state must not overwrite the
                # conversation's remembered model.
                selected = (getattr(self, "_user_model_choice", None)
                            or getattr(self, "_cli_initial_model", None))
                saved = self._agent_session.authority.model
                # Never a silent swap (Ryan 2026-12-30): the chosen model, or none.
                if saved is None:
                    loaded = [r.key for r in self.model_rows.values() if r.loaded]
                    # An engine's served model is the choice; every other backend asks (Ryan 2026-10-24).
                    if self.backend.name in llm_backend.ENGINE_BACKENDS and len(loaded) == 1:
                        self.model_id = loaded[0]
                    else:
                        self._model_id = ''
                        self._system(f'No model chosen for {self.backend.name}. Use /model to choose one.')
                        if not self._rpc:
                            self.call_after_refresh(self._offer_unchosen_model)
                else:
                    target = selected or self.model_id or saved
                    if target in self.available_models:
                        self._model_id = target
                    else:
                        self._model_id = ''
                        label = getattr(self.backend, "label", None) or self.backend.name
                        self._system(f"{target} is not in {label}'s list. Choose a model with /model.")
                        if not self._rpc:
                            self.call_after_refresh(self._offer_unchosen_model, True)
                self._update_header()
                self._fetch_ctx_window()
                # 🔴 DO NOT auto-apply the context length here. This used to call
                # _apply_context_length() on EVERY connect, which shells out to
                # `lms load <model> --context-length N`. Every app boot — including
                # every test that constructs LiteTUI — therefore LOADED A MODEL.
                # Concurrent boots loaded several at once and can OOM the machine.
                # Loading weights is expensive and destructive to whatever is
                # already resident; it must be an explicit act, never a side
                # effect of connecting.
                if self.model_id:
                    self._system(f"Connected — model: {self.model_id}")
                # T1043: a reconnect can land on the pin below the fleet floor.
                # Launch flags are judged once they are applied (_apply_cli_args).
                done = getattr(self, "_cli_args_done", None)
                if done is None or done.is_set():
                    seat_authority.warn_if_below_floor(self)
                if resume_path is not None and hasattr(self.backend, "app_server"):
                    self._native_history_worker = self._refresh_native_history(resume_path)
                self._startup_history_path = None
                if self._pending_input and (resume_path is not None or hasattr(self.backend, "app_server")):
                    self.call_after_refresh(self._flush_pending_input)
                if self.tools_enabled:
                    from litetui.codex_settings import loop_description
                    self._system(loop_description(self.backend, self.settings.tool_iterations))
                # The full model listing used to print HERE, on every launch.
                # It is a catalogue, not a greeting: it pushed the splash and the
                # first prompt off-screen to answer a question nobody asked at
                # boot. `/models` renders the same list on demand (plugins/
                # model_switch.py), so nothing is lost by staying quiet.
                if len(self.available_models) > 1:
                    self._system(f"{len(self.available_models)} models available — /models to list, /model <n> to switch")
                if self.backend.name == "lmstudio" and self._cli_thinking_level is None:
                    self._probe_thinking()
                if callable(getattr(self.backend, "effort_scale", None)):
                    self._discover_effort_scale()
                self._rpc_emit_model_state()
            else:
                self.sub_title = "No model loaded"
                # No URL here: a bare address tells a human nothing to DO. Name
                # the action instead; which host was tried is in the log if it
                # ever matters (no models means none on that server).
                # 🔴 FOUND BY THE T861 SWEEP, and it is the same defect as the
                # header: the `else` named llama.cpp, so on NInfer this told
                # the user to add a folder of GGUF files — for an engine that does
                # not read GGUF at all. Two branches that between them claimed
                # to cover four backends.
                if self.backend.name == "lmstudio":
                    self._system(
                        "No chat model available from LM Studio — download one "
                        "in LM Studio's Model Manager."
                    )
                elif self.backend.name == "llamacpp":
                    self._system(
                        "No chat model available from llama.cpp — add a folder "
                        "of GGUF files in /settings, or download one in "
                        "LiteSuite's Model Hub."
                    )
                else:
                    # Anything else names ITSELF and asks IT what to do — the
                    # remedy channel T860 built, rather than a third literal
                    # that the next backend would also outgrow. The answer
                    # lives in the backend layer (llm_backend.backend_hint),
                    # which app.py already imports — no plugin module crosses
                    # the re-accretion boundary (T889).
                    label = getattr(self.backend, "label", None) or self.backend.name
                    self._system(
                        f"No chat model available from {label} — "
                        f"{llm_backend.backend_hint(self.backend)}"
                    )
        except Exception as e:
            if self.backend is not backend or self.conversation is not conversation:
                return
            self._gui_connection_success = False
            if resume_path is not None:
                self._resume_connection_error = (
                    f"Resume connection failed: {e}. Retry /reconnect or choose a provider/model."
                )
            runtime_log.record(
                "backend_connect_failed",
                site="app.connect",
                component="backend",
                name=self.backend.name,
                operation="connect",
                error_type=type(e).__name__,
            )
            # Raw detail (the host we actually tried + the exception) lands in
            # the sink; chat gets plain words. The old line named the host so a
            # reader could blame it — T137 keeps that fact for debugging, out of
            # chat, where a URL tells nobody what to do.
            # 🔴 `host()` RAISES, AND THIS IS THE ERROR PATH (T858). the user opened
            # LiteTUI with the engine down and got a Textual WorkerFailed dump
            # instead of the sentence three lines below, which the code had
            # already written for exactly this case: `ensure_running` raised
            # "no NInfer engine is registered...", and then THIS line raised a
            # second BackendError out of the handler.
            #
            #     AN ERROR HANDLER RUNS ONLY WHEN SOMETHING IS ALREADY BROKEN,
            #     SO IT MUST NOT ASK FOR ANYTHING THAT THE BREAKAGE REMOVES. On
            #     this backend the most likely cause of the failure IS the thing
            #     that makes `host()` raise.
            #
            # `base_url()` carries the same lesson in capitals at
            # ninfer_backend.py:335 — it was fixed for the identical crash at
            # construction. It was applied to one method and not to its
            # neighbour. `host()` keeps raising: that contract is right for
            # callers who need an address and cannot proceed without one.
            try:
                where = self.backend.host()
            except Exception:  # noqa: BLE001 - a log line must never fail a turn
                where = "no host"
            runtime_log.record_error(
                "backend_connect_failed",
                detail=f"connect to {where}: {type(e).__name__}: {e}",
                exc=e,
            )
            self.sub_title = "Disconnected"
            self._system(str(e) if self.settings.error_message_style == "detail"
                         else _plain_backend_error(e, self.backend))
        finally:
            # 🔴 T869 — IN `finally`, NOT AT THE END OF THE `try`. The case that
            # pays the whole ten-second poll is the one where connect RAISED
            # (no engine registered), and a flag set on the success path alone
            # would leave exactly that case waiting for a list that can no
            # longer arrive.
            if self.backend is backend and self.conversation is conversation:
                self._connect_settled = True
                if hasattr(self, '_connect_done'):
                    self._connect_done.set()
                if not self.available_models and callable(getattr(self.backend, "effort_scale", None)):
                    # T1430: nothing is serving (Basalt before /engine start). The success branch
                    # reads the scale itself; here the chosen pack's template is all there is.
                    self._discover_effort_scale()

    _connect = connect          # arrival alias (PLAN §2b)

    def _rpc_emit(self, data: dict) -> None:
        """Emit one JSON event on stdout (no-op outside --rpc)."""
        if data.get("type") == "turn_start":
            # rpc._submit_slash_prompt: a slash command that started a real turn owns its turn_end.
            self._rpc_turn_starts = getattr(self, "_rpc_turn_starts", 0) + 1
            self._now_turn_active_at = self._active_turn_started_at
            self._paint_now()
        if getattr(self, "_bench_events", None) is not None:
            self._bench_events.write(json.dumps(data, default=str) + "\n")
        if not self._rpc:
            return
        from litetui.rpc import rpc_emit
        if data.get("type") == "usage":
            self._gui_usage = dict(data.get("usage", {}))
        if data.get("type") == "tool_approval_requested":
            if not hasattr(self, "_gui_approval_details"):
                self._gui_approval_details = {}
            self._gui_approval_details[data["id"]] = dict(data)
        rpc_emit(data)
        if getattr(self, "_gui_rpc_enabled", False):
            from litetui.gui_rpc import current_operation
            rpc_emit({"type": "gui.event", "session_id": self.convo_id,
                      "operation_id": current_operation(self), "event": data})

    def _rpc_model_state(self) -> dict:
        """The model/backend facts a headless host may display and switch.

        The backend owns the catalogue. ``model_rows`` is the filtered result
        of its real ``list_models()`` call, not a host-side table; OAuth rows
        borrow the provider's display name when its metadata has one, while
        local backends truthfully fall back to the request slug.
        """
        backend = getattr(self, "backend", None)
        metadata = getattr(backend, "models", {})
        if not isinstance(metadata, dict):
            metadata = {}

        model_rows = getattr(self, "model_rows", {})
        models = []
        for slug in getattr(self, "available_models", []):
            raw = metadata.get(slug)
            details = raw if isinstance(raw, dict) else {}
            name = next(
                (
                    value.strip()
                    for value in (
                        details.get("display_name"),
                        details.get("name"),
                        details.get("title"),
                    )
                    if isinstance(value, str) and value.strip()
                ),
                slug,
            )
            row = model_rows.get(slug)
            models.append({
                "slug": slug,
                "name": name,
                "current": slug == getattr(self, "model_id", ""),
                "loaded": getattr(row, "loaded", None),
            })

        from litetui.model_catalog import ENGINE_BACKENDS, engine_models
        backend_name = getattr(backend, "name", None)
        if backend_name in ENGINE_BACKENDS:
            # An engine serves one file, so its server lists at most that one. The files it CAN
            # serve are on disk; list them too, so a host picker shows what /model shows.
            pick = getattr(self, "_engine_pick", None)
            picked = pick[1] if isinstance(pick, tuple) and len(pick) == 2 and pick[0] == backend_name else None
            listed = {m["slug"] for m in models}
            try:
                files = engine_models(self.settings, backend_name)
            except Exception:
                files = []
            for entry in files:
                if entry["slug"] in listed:
                    continue
                current = entry["slug"] == picked if picked else (
                    entry["current"] and not getattr(self, "model_id", ""))
                models.append({"slug": entry["slug"], "name": entry["name"],
                               "current": bool(current), "loaded": False})

        return {
            "model": getattr(self, "model_id", "") or None,
            "backend": getattr(backend, "name", None),
            "models": models,
        }

    def _rpc_emit_model_state(self) -> None:
        """Tell a live host that a LiteTUI-side switch changed its picker."""
        if not getattr(self, "_rpc", False):
            return
        # Initial connect is followed by ``ready``, which carries the same
        # snapshot. Only later reconnects/switches need an extra event.
        if not getattr(self, "_rpc_ready_sent", False):
            return
        self._rpc_emit({"type": "model_state", **self._rpc_model_state()})

    @work(exclusive=True, group="cli-args-ready")
    async def _rpc_emit_ready(self) -> None:
        """Emit the ready event once the model list is available.

        ⭐ T869 — THE POLL EXITS ON THE ANSWER BEING DECIDED, NOT ONLY ON THE
        ANSWER BEING GOOD. Measured on 2026-09-17 with nothing loaded: a
        `--rpc` child announced `ready` at 11112ms, of which ~10s was this
        loop running its full twenty rounds for a list that connect had
        already finished not-finding. Every headless child anyone spawns paid
        that, and nothing in the output said a wait had happened.

        ⬜ THE ROUND COUNT IS UNCHANGED ON PURPOSE. Shortening it would trade
        one arbitrary number for another and break the case the wait exists
        for — a list that IS still arriving. What was missing is the exit for
        the case where it never will.
        """
        for _ in range(20):
            if self.available_models or getattr(self, "_connect_settled", False):
                break
            await asyncio.sleep(0.5)
        done = getattr(self, '_cli_args_done', None)
        if done is not None:
            try:
                await asyncio.wait_for(done.wait(), getattr(getattr(self, '_launch_options', None), 'timeout', 30) + 5)
            except TimeoutError:
                self._cli_launch_error = 'Launch configuration did not settle in time'
        if getattr(self, '_agent_session', None) is not None:
            await self._register_owned_startup()
        from litetui.version import __version__

        # T594: resolve BEFORE announcing, so `ready` names the model that
        # will actually answer rather than the one that was configured.
        note = ""
        if getattr(self, "_rpc", False):   # doubles predate this seam
            action, model, why = self._headless_model_decision()
            if action == "substitute" and model and getattr(self, '_agent_session', None) is None:
                self._model_id = model
                note = why
            elif action == "refuse" or (action == "substitute" and getattr(self, "_agent_session", None) is not None):
                note = why
                if getattr(self, "_agent_session", None) is not None:
                    self._cli_launch_error = "Selected agent model is not ready; no identity fallback is permitted"
        from litetui.task_supervisor import process_creation_identity
        from litetui.gui_rpc import OPERATIONS
        self._rpc_emit({
            'conversation_id': self.convo_id,
            'pid': os.getpid(),
            'process_created': process_creation_identity(os.getpid()),
            'thinking_level': getattr(self, '_cli_effective_thinking', None) or getattr(self, '_thinking_level', None),
            "type": "ready",
            'launch_status': 'blocked' if getattr(self, '_cli_launch_error', None) else 'ready',
            'launch_error': getattr(self, '_cli_launch_error', None),
            'base_url': (lambda url: url() if callable(url) else None)(getattr(self.backend, 'base_url', None)),
            'context_length': self.ctx_max,
            'context_requested': getattr(getattr(self, '_launch_options', None), 'context_length', None),
            'context_source': 'user_declared' if getattr(self.backend, 'name', None) == 'custom' else 'backend_reported',
            "protocol_version": 1,
            "management_protocols": [1],
            "capabilities": list(OPERATIONS),
            "version": __version__,
            **self._rpc_model_state(),
            # T631: the host cannot derive this. LiteSuite spawns us with --rpc,
            # --cwd, --tool-profile, --mode and --model and NO backend -- the
            # choice is ours, from our own settings -- so its Frontier Chat pill
            # had nothing to show but the placeholder it sent us.
            **({"model_note": note} if note else {}),
            "cwd": os.getcwd(),
            "tool_profile": str(getattr(self, "_active_tool_profile", None)),
            # T647 — WHAT WE WERE ASKED FOR, BESIDE WHAT WE ARE RUNNING AS.
            # `tool_profile` alone is ambiguous: a child reporting "autonomous"
            # means EITHER the host passed --tool-profile autonomous OR it passed
            # nothing and we fell back to our own settings default, which IS
            # autonomous. Those are a deliberate choice and a fail-open, and they
            # were indistinguishable on the wire — which is why T577's profile had
            # to be derived from reading defaults instead of read. null here means
            # NOBODY ASKED.
            "tool_profile_requested": getattr(self, "_cli_tool_profile", None) or None,
        })
        self._rpc_ready_sent = True
        if getattr(self, "_bench", None) is not None:
            litebench_mode.announce(self)

    def _resume_cli_convo(self) -> bool:
        """`--convo <id>`: resume that conversation instead of the fresh one.

        🔴 THE FLAG WAS WIRED EVERYWHERE EXCEPT INTO AN EFFECT. cli.py:62
        parses it and documents "resume a conversation by id", cli.py threads
        it to `LiteTUI(convo_id=...)`, and __init__ stores it on
        `self._cli_convo_id` — where nothing read it. Every launch that named a
        conversation got a NEW one, silently, which is the single outcome the
        flag exists to prevent. Wired rather than removed: the flag is
        documented and the behaviour it promises is the useful one.

        RESOLUTION stays with the command registry: `/resume` matches an exact
        or prefix conversation uuid (the `.convos/<uuid>/` folder name, not the
        transcript stem — every transcript is `convo.jsonl`) and owns the
        sentence printed when nothing matches, so this does not re-implement
        it. The id list read below is an AMBIGUITY CHECK, not a second
        resolver: it decides whether to dispatch at all, never which
        conversation is chosen.

        A blank id deliberately does nothing: `/resume` with no argument opens
        the conversation picker, and a launch flag that degraded into a modal
        on a headless start would be worse than the dead flag it replaces.

        🔴 THE RETURN VALUE IS LOAD BEARING. `--convo <unknown> --prompt "..."`
        reported "no conversation matches" and then sent the prompt into the
        fresh chat anyway — a silent fallback onto the exact target the user
        ruled out, which is worse than the dead flag because it looks like it
        worked. False blocks the launch prompt, the same way an unavailable
        `--model` does.
        """
        wanted = (getattr(self, "_cli_convo_id", None) or "").strip()
        if not wanted:
            return True
        current = self.convo_id or ""
        if current == wanted:
            # on_mount already resumed this launch target with startup=True.
            # Re-dispatching /resume would adopt it as a mid-session switch and
            # discard the explicit --model selected for this launch.
            return True
        # `/resume` takes a prefix and picks the FIRST row that matches. That
        # is fine for a human reading the list, who can see the choice and try
        # again; a launch flag would silently pick between conversations. An
        # exact id always wins; an ambiguous prefix is refused, not resolved.
        ids = [row[0].parent.name for row in ConversationRepository.list_all()]
        if wanted not in ids and len([i for i in ids if i.startswith(wanted)]) > 1:
            self._cli_launch_error = f"--convo {wanted!r} matches more than one conversation"
            self._system(
                f"[cli] --convo {wanted!r} matches more than one conversation — "
                "pass the full id. Launch prompt blocked; nothing was resumed."
            )
            return False
        self._handle_command(f"/resume {wanted}")
        current = self.convo_id or ""
        if current == wanted or current.startswith(wanted):
            return True
        self._cli_launch_error = f"--convo {wanted!r} did not match a saved conversation"
        self._system(
            f"[cli] --convo {wanted!r}: launch prompt blocked. Nothing was resumed "
            "and no conversation was created for it."
        )
        return False

    @work(exclusive=True, group="cli-args")
    async def _apply_cli_args(self) -> None:
        try:
            """T507-T1: apply --model, --system-prompt, --prompt after connect."""
            if getattr(self, "_cli_launch_error", None):
                return
            session = getattr(self, '_agent_session', None)
            if session is not None:
                from litetui.agent_launch_context import validate_execution
                try:
                    validate_execution(session, backend=getattr(self, '_cli_initial_backend', None),
                                       model=getattr(self, '_cli_initial_model', None),
                                       thinking_level=getattr(self, '_cli_thinking_level', None))
                except (ValueError, OSError) as exc:
                    self._cli_launch_error = str(exc)
                    self._system(str(exc) + '; launch prompt blocked.')
                    return
            # Wait for connect to populate available_models (up to 10s) — or for
            # connect to have finished without any, which is the same T869 tax on
            # a second waiter: --model has nothing to apply against an empty list.
            for _ in range(20):
                if self.available_models or getattr(self, "_connect_settled", False):
                    break
                await asyncio.sleep(0.5)
            if getattr(self, '_launch_options', None) is not None:
                await asyncio.wait_for(self._connect_done.wait(), self._launch_options.timeout + 5)
            self._cli_launch_error = getattr(self, '_owned_launch_error', None)
            if self._cli_launch_error:
                return
            if getattr(self, '_launch_options', None) is not None and not self._gui_connection_success:
                self._cli_launch_error = 'Backend connection/startup failed; launch prompt blocked'
                return
            # --convo BEFORE model/thinking/system-prompt/first-prompt, and
            # after the connect wait above so a resume cannot race the backend
            # coming up. Below the _cli_launch_error reset on purpose: a
            # refusal set here must survive to the caller.
            if not self._resume_cli_convo():
                return
            if getattr(self, '_resume_connect_worker', None) is not None:
                await self._resume_connect_worker.wait()
                if not self._gui_connection_success:
                    self._cli_launch_error = 'Resumed backend connection failed; launch prompt blocked'
                    return
            if self._cli_initial_model:
                want = self._cli_initial_model
                loaded = {r.key for r in self.model_rows.values() if r.loaded}
                if want in loaded:
                    # Invocation-only choice must not rewrite remembered selection.
                    self._model_id = want
                    self._update_header()
                    self._fetch_ctx_window()
                elif want in self.available_models and not getattr(self, '_launch_asked_model', True):
                    self._system(f"{want} is not loaded yet. /model to load it or pick another.")
                elif want in self.available_models:
                    self._cli_launch_error = f'Requested model {want!r} is not loaded'
                    self._system(
                        f"[cli] --model {want!r} is downloaded but NOT loaded — "
                        f"load it first in LM Studio or use /model. "
                        "Launch prompt blocked; no model fallback was used."
                    )
                elif getattr(self, '_launch_asked_model', True) and (  # else connect said it
                        self._rpc or self._first_prompt or not self.available_models):
                    self._cli_launch_error = f'Requested model {want!r} is unavailable'
                    self._system(
                        f"[cli] --model {want!r} not found — "
                        f"loaded: {', '.join(sorted(loaded)) or '(none)'}. "
                        "Launch prompt blocked; no model fallback was used."
                    )
            level = getattr(self, '_cli_thinking_level', None)
            asked_level = getattr(self, '_launch_asked_thinking', True)
            # A level nobody typed is the window's saved one: never probe a model that is not loaded
            # for it (LM Studio would load it), and say nothing where the model does not take it.
            if level is not None and not self._cli_launch_error and not last_used.unchosen(self) and (
                    asked_level or self.backend.name != 'lmstudio'
                    or any(r.loaded and r.key == self.model_id for r in self.model_rows.values())):
                if self.backend.name == 'lmstudio' and level != 'default':
                    # T0408-I: the probe below is a chat request naming the model, and the
                    # listing it was checked against above is from connect.
                    why = await LiteTUI._spawned_worker_refusal(self, self.model_id)
                    if why:
                        self._cli_launch_error = why
                        self._system(f'[cli] {why} Launch prompt blocked; nothing was sent.')
                        return
                    self._model_thinking_levels = await asyncio.to_thread(
                        thinking_probe.get_effective_levels, self.settings.lm_host, self.model_id,
                        self.settings.lmstudio_graded_thinking_models)
                from litetui.effort_scale import as_level, backend_label, is_number, number_refusal
                from litetui.thinking_capabilities import thinking_capabilities
                # T1430: the served template's levels, read now (connect's own read is a worker that may
                # not have finished), so a level the template takes is judged against the template.
                scale = (await asyncio.to_thread(LiteTUI._effort_scale_now, self)
                         if callable(getattr(self.backend, 'effort_scale', None)) else None)
                if is_number(as_level(level)):
                    # A number was judged against the NAME list and always refused: the /think rule.
                    why = number_refusal(as_level(level), scale, backend_label(self))
                else:
                    why = None if level in thinking_capabilities(self)['levels'] else ''
                if why is None:
                    self._cli_effective_thinking = level
                    self._thinking_level = None if level == 'default' else level
                elif asked_level:
                    self._cli_launch_error = 'Requested thinking level is unsupported by the selected model'
                    self._system(self._cli_launch_error + (f' ({level}: {why})' if why else '')
                                 + '; launch prompt blocked.')
            if self._cli_launch_error:
                return
            requested_ctx = getattr(getattr(self, '_launch_options', None), 'context_length', None)
            if requested_ctx:
                info = await self.backend.model_info(self.model_id)
                if not info or not info[2] or not info[0] or info[0] < requested_ctx:
                    raise llm_backend.BackendError(f'Requested {requested_ctx} context tokens, but the backend did not confirm that capacity')
                self.ctx_max, _model_type, self.ctx_loaded = info
            if (getattr(self, '_agent_session', None) is not None
                    and not await self._register_owned_startup()):
                return
            if getattr(self, '_cli_convo_id', None):
                from litetui.seat_prompts import rehydrate
                if not rehydrate(self):
                    self._cli_launch_error = "Launch text mismatch: exact supplied launch provenance could not be proved; resume with identical launch sources or start a new conversation (omit --convo). Nothing was sent"
                    self._system(self._cli_launch_error)
                    return
            if getattr(self, "_bench", None) is not None:
                await self._bench_tools_settled.wait()
                if missing := litebench_mode.missing_tools(self._bench, self._all_tools()):
                    self._cli_launch_error = f"Bench tools are missing: {', '.join(missing)}; nothing was sent"
                    self._system(self._cli_launch_error)
                    return
                if not self._rpc:  # a headless run announces itself after `ready`
                    litebench_mode.announce(self)
            # Launch role/method already belongs to the one host system message.
            if self._first_prompt:
                await self._ensure_chat_ready(timeout=15.0)
                self._submit_text(self._first_prompt, alt_chord=False)

        except asyncio.CancelledError:
            self._cli_launch_error = 'Launch configuration cancelled'
            raise
        except Exception as exc:
            self._cli_launch_error = f'Launch configuration failed: {exc}'
            raise
        finally:
            if getattr(self, "_bench", None) is not None and self._cli_launch_error and not self._rpc:
                litebench_mode.announce(self)  # the host must hear about a launch that failed
            done = getattr(self, '_cli_args_done', None)
            if done is not None:
                done.set()
            seat_authority.warn_if_below_floor(self)

    # ── Context window readout (footer) ───────────────────────

    def _stop_footer_sampler(self) -> None:
        timer = self._footer_sample_timer
        if timer is not None:
            timer.stop()
            self._footer_sample_timer = None
        self._footer_sampler = None
        self._footer_telemetry = None
        self._footer_history.clear()

    def _sync_footer_sampler(self) -> None:
        """Only an enabled footer has a timer; slow sensors run in a thread."""
        if not self.settings.footer_task_manager:
            self._stop_footer_sampler()
            self._refresh_ctx_label()
            return
        if self._footer_sample_timer is not None:
            return
        try:
            from litetui.footer_telemetry import Sampler
        except ImportError as exc:
            # psutil missing from a stale env: no meters, never a seat that can't mount.
            self._system(f"Task manager off: {exc}. Reinstall LiteTUI's dependencies to enable it.")
            return
        self._footer_sampler = Sampler()
        self._footer_sample_timer = self.set_interval(2.0, self._sample_footer)
        self._sample_footer()

    def _sample_footer(self) -> None:
        if self._footer_sample_pending or not self.settings.footer_task_manager:
            return
        self._footer_sample_pending = True
        sampler = self._footer_sampler

        async def run() -> None:
            import asyncio
            try:
                reading = await asyncio.to_thread(sampler.sample)
                if self.settings.footer_task_manager and sampler is self._footer_sampler:
                    self._footer_telemetry = reading
                    # Repeated measurements do not shift the graph or repaint.
                    if not self._footer_history or reading != self._footer_history[-1]:
                        self._footer_history.append(reading)
                        del self._footer_history[:-6]
                    self._refresh_ctx_label()
            except (OSError, ValueError, RuntimeError):
                # A failed sensor isn't a measured zero; try again next tick.
                pass
            finally:
                self._footer_sample_pending = False

        asyncio.create_task(run())

    def toggle_footer_task_manager(self) -> None:
        from dataclasses import replace
        self._on_settings_saved(replace(
            self.settings, footer_task_manager=not self.settings.footer_task_manager))

    def footer_display_order(self) -> list[str]:
        """The normalized left-to-right order used by every footer surface."""
        return settings_mod.normalize_footer_order(
            getattr(self.settings, "footer_order", None)
        )

    def footer_nav_items(self) -> list[str]:
        """The navigable chips, in the order the footer draws them.

        🔴 BUILT FROM WHAT IS ACTUALLY VISIBLE, not from a fixed list. `bg` and
        `agents` are absent at zero and either can be hidden in /settings, so a
        fixed list would let Left/Right land on a chip that is not on screen —
        movement with no feedback, and then an Enter that opens something the
        user cannot see they selected.

        One source for the renderer and the key handler, for the same reason the
        counts have one source: two lists that agree today disagree the first
        time one of them learns about a new chip.
        """
        s = self.settings
        subs, bg = tasks_mod.live_for_app(self)
        visible = {
            # These controls are deliberately never hidden; see the renderer's
            # authority and plan comments below.
            "authority": True,
            "plan": True,
            "think": bool(s.footer_show_thinking),
            "bg": bool(s.footer_show_bg and bg),
            "agents": bool(s.footer_show_subagents and subs),
        }
        return [
            key for key in self.footer_display_order()
            if visible.get(key, False)
        ]

    def footer_nav_move(self, delta: int) -> None:
        """Left/Right along the visible chips. Wraps, like the authority cycle."""
        items = self.footer_nav_items()
        if not items:
            self._footer_nav = None
            return
        if self._footer_nav not in items:
            # Selection was on a chip that has since gone (a task finished).
            # Land on an end rather than guessing where it "would have been".
            self._footer_nav = items[0] if delta > 0 else items[-1]
        else:
            i = items.index(self._footer_nav)
            self._footer_nav = items[(i + delta) % len(items)]
        self._refresh_ctx_label()

    def footer_nav_enter(self) -> None:
        """Down from the input: take the footer, on the first visible chip."""
        items = self.footer_nav_items()
        if not items:
            return
        self._footer_nav = items[0]
        self._refresh_ctx_label()

    def footer_nav_leave(self) -> None:
        self._footer_nav = None
        self._refresh_ctx_label()

    def footer_nav_activate(self) -> None:
        """Enter on the selected chip.

        Each arm CALLS the one body that already owns its behaviour rather than
        repeating it: the authority cycle is shift+tab's, the thinking picker is
        `/think` with no argument (T569), which carries its own no-screen-over-rpc
        guard. A second implementation here would be a second place for those to
        rot, and the picker's guard is the kind that fails by HANGING.
        """
        chip = self._footer_nav
        if chip == "authority":
            self.action_cycle_tool_profile(source="footer chip")
        elif chip == "plan":
            # The SAME body Ctrl+P runs, for the reason the note above gives:
            # `set_plan_mode` is where entering and leaving the mode is defined
            # (the conversation rebuild especially), and a second copy here is
            # the one that would forget it.
            self.action_toggle_plan_mode()
        elif chip == "think":
            # 🔴 THE REGISTRY, NOT AN IMPORT. `from litetui.plugins.misc import
            # _cmd_think` reached the right body and re-accreted the monolith:
            # app.py owns the substrate and nothing below it, and
            # test_plugin_dogfood.py gates exactly that spelling. It went red at
            # 6b25437 and I did not see it, because the guard for a change in
            # app.py lives in a file named after plugins. `_handle_command` is
            # the door the keyboard already uses, so this is the same one body
            # by a route that cannot invert the layering.
            self._handle_command("/think")
        elif chip == "bg":
            from litetui.task_screens import open_background

            open_background(self)
        elif chip == "agents":
            from litetui.task_screens import open_subagents

            open_subagents(self)

    @property
    def ctx_label_text(self) -> Text:
        """The footer: who I am, how hard I am thinking, which conversation,
        and how full the window is.

        Built as ONE Text on the ONE existing label. Do not mount a widget per
        field: Footer RECOMPOSES, and a fixed `id` on a recomposed child raises
        DuplicateIds the moment the removal has not landed before the mount --
        that crashed the whole app once. The label is addressed by CLASS for the
        same reason; duplicate classes degrade to a stale label, not a traceback.

        Every field is individually hideable from /settings. Fields are appended
        in order and there is ONE return: an early return for a missing value is
        what previously made tok/s unreachable whenever the context window had
        not resolved.

        This stays ONE Text rather than one widget per field because Footer
        recomposes (see above), but it is width-aware before Textual gets a chance
        to clip the tail. The tail contains the context percentage -- the field a
        visual monitor needs most -- so optional chunks are dropped by explicit
        priority while authority, plan, seat and percent are never sacrificed.
        """
        s = self.settings
        sep = "  \u00b7  "
        chunks_by_key: dict[str, Text] = {}

        # T570 — the selected chip, if the keyboard has taken the footer. Applied
        # by `add` so EVERY chip gets it for free: a per-chip opt-in is how one
        # of them ends up navigable but never highlighted, which reads as the
        # arrow key having done nothing.
        nav = getattr(self, "_footer_nav", None)

        def add(key: str, chunk: str, style: str, chip: str | None = None) -> None:
            chunks_by_key[key] = Text(
                chunk, "reverse bold" if (chip and chip == nav) else style
            )

        # THE AUTHORITY LEVEL, FIRST AND WITHOUT A TOGGLE. the user asked for it
        # ("ALSO show this in the footer") after being denied a write while
        # Settings showed autonomous -- the whole bug was that the authority
        # actually in force was invisible. Every other field here is hideable
        # from /settings; this one deliberately is not, because a readout that
        # can be switched off reproduces exactly the condition that hid T084.
        #
        # The RESOLVED profile for the turn, not the stored setting: an
        # unattended turn can be running under something narrower than what
        # Settings says (tool_policy.unattended), and the whole point is to
        # show which one is actually in force. Absence renders as absence --
        # profile_text returns "" before any turn has resolved one.
        level = profile_text(getattr(self, "_active_tool_profile", None))
        if level:
            add("authority", level, "#7d8799" if tool_policy.stops_you(
                self._active_tool_profile) else "#7aa2f7", chip="authority")

        # PLAN MODE, beside Authority and unhideable for the same reason (T558):
        # it changes what the model will agree to do, so a mode you cannot see
        # is a refusal you cannot explain.
        #
        # 🔴 IT USED TO BE ABSENT WHEN OFF, and this note used to say an "off"
        # chip "would occupy the footer permanently to say nothing". That is
        # reversed deliberately — the user, liteask a-5d6c1ca0: "make sure plan mode
        # is toggelable via the footer ... once the user navs to the footer with
        # the arrow keys pressing enter should toggle plan mode". A chip you can
        # only reach while the mode is already ON is a switch with no OFF
        # position: you could leave plan mode from the footer and never enter it
        # there. Drawing it off is what makes it a control rather than a readout.
        plan_on = bool(getattr(self, "_plan_mode", False))
        add("plan", "plan:on" if plan_on else "plan:off",
            "bold #bb9af7" if plan_on else "#5c6370", chip="plan")

        # Identity, but only when the seat actually holds it. An unregistered
        # seat displaying a name it does not own is worse than showing nothing:
        # it is a green light for a registration that never happened.
        if s.footer_show_seat:
            seat = getattr(self, "seat", None)
            if seat is not None and getattr(seat, "registered", False):
                add("seat", str(seat.name), "bold #7d8799")
            elif getattr(self, "_alone", False):
                pass  # no fleet on this PC, so nothing is wrong and nothing is shown
            elif seat is not None:
                add("seat", "unregistered", "#e5534b")
            else:
                add("seat", "no seat", "#5c6370")

        if getattr(self, "model_id", ""):
            add("model", str(self.model_id), "#7d8799")

        if s.footer_show_thinking:
            from litetui.effort_scale import think_chip
            add("think", think_chip(self), "#5c6370", chip="think")

        # T570 — WHAT IS RUNNING WITHOUT ME. the user: "sub agents and background
        # process should show in the footer".
        #
        # ABSENT AT ZERO, never "bg:0". An idle session is the common case and a
        # permanent pair of zeros costs width to say nothing; a chip appearing is
        # itself the signal that something started.
        # getattr, like `_active_tool_profile` and `_plan_mode` above: the footer
        # is built by things that are not a whole app (the FakeApp in
        # tests/test_footer.py is one), and a readout that CRASHES because a
        # registry has not been constructed is worse than one that shows nothing.
        subs, bg = tasks_mod.live_for_app(self)
        if s.footer_show_bg and bg:
            add("bg", f"bg:{len(bg)}", "#7aa2f7", chip="bg")
        if s.footer_show_subagents and subs:
            add("agents", f"agents:{len(subs)}", "#bb9af7", chip="agents")

        if s.footer_show_convo and self.convo_id:
            add("convo", self.convo_id[:8], "#5c6370")

        used, mx = self.ctx_used, self.ctx_max
        pct = (used / mx) if (used is not None and mx) else None
        # One scale for both the count and the percent, so they cannot disagree
        # about how alarming the same number is.
        ctx_style = (
            "bold #e5534b" if (pct is not None and pct >= 0.9)
            else ("#e8a33d" if (pct is not None and pct >= 0.7) else "#7d8799")
        )

        if s.footer_show_context:
            if used is None and mx is None:
                add("ctx", "ctx \u2014", "dim")
            else:
                u = f"{used:,}" if used is not None else "\u2014"
                m = f"{mx:,}" if mx is not None else "?"
                # A NOT-LOADED model's number is its CEILING, not its window.
                # Printing it unmarked is how "ctx / 262,144" can sit in the
                # footer while LM Studio is about to serve the model at 8k.
                if mx is not None and not getattr(self, "ctx_loaded", False):
                    add("ctx", f"ctx {u} / {m} max", "#5c6370")
                else:
                    add("ctx", f"ctx {u} / {m}", ctx_style)

        # The percent was ALREADY computed to pick the colour above and then
        # discarded, so the footer knew how full the window was and made you do
        # the division. Shown as its own field so it can be kept when the raw
        # counts are hidden — for most turns the ratio is the only part anyone
        # actually reads.
        if s.footer_show_context_pct and pct is not None:
            add("pct", f"{pct * 100:.0f}%", ctx_style)

        # T911: Claude's prompt cache, warm/cold plus the time left on it.
        # T992: Codex's hit rate for the last request, in the same field.
        cache = getattr(self, "_claude_cache", None)
        backend_name = getattr(getattr(self, "backend", None), "name", "")
        if getattr(s, "footer_show_cache", True):
            shown = None
            if backend_name == "claude" and cache is not None:
                shown = cache.label()
            elif backend_name == "codex":
                from litetui.claude_cache import codex_label
                shown = codex_label(getattr(self, "last_usage", None))
            if shown:
                add("cache", *shown)

        if s.footer_show_tps:
            stats = Text()
            appsvc.append_tps_into(self, stats, sep)
            if stats.plain:
                chunks_by_key["tps"] = stats

        # Build the actual chunks only after every field has been computed.
        # This keeps the switches and dynamic zero-state rules independent of
        # the user's ordering preference, while giving rendering and navigation
        # one exact sequence to share.
        chunks = [
            (key, chunks_by_key[key])
            for key in settings_mod.normalize_footer_order(
                getattr(s, "footer_order", None)
            )
            if key in chunks_by_key and key not in ("authority", "plan")
        ]
        # The footer owns the usable width. During its first compose it is
        # mounted but its children are not, so use the width from the footer's
        # resize event when available. The label's CSS padding takes one cell.
        # FakeApp unit tests have no query/size; unmounted width is unknown.
        available = getattr(self, "_footer_available_width", None)

        # Drop low-value fields until the protected visual-cron facts fit.
        # Display order never changes; only membership does. Seat identity,
        # thinking effort and context percent are protected on the status line;
        # authority and plan live on the second line. Calculate
        # against Rich cell widths (not len()) so wide glyphs cannot reintroduce
        # clipping.
        render_sep = sep
        if available is not None:
            def width() -> int:
                return (
                    sum(chunk.cell_len for _, chunk in chunks)
                    + Text(render_sep).cell_len * max(0, len(chunks) - 1)
                )

            # Compact spacing before sacrificing information. At intermediate
            # widths this alone is enough, so cache/context remain visible.
            if width() > available:
                render_sep = " · "

            for drop_key in ("tps", "bg", "agents", "cache", "model", "convo", "ctx"):
                if width() <= available:
                    break
                chunks = [(key, chunk) for key, chunk in chunks if key != drop_key]

            # A real harness name can still exceed the remaining room. Keep a
            # recognisable prefix (at least six cells plus the ellipsis), and let
            # Rich truncate by CELL width so a wide CJK glyph is never split.
            if width() > available:
                seat = next((chunk for key, chunk in chunks if key == "seat"), None)
                if seat is not None:
                    excess = width() - available
                    seat.truncate(max(7, seat.cell_len - excess), overflow="ellipsis")

            # If even the minimum useful seat prefix cannot coexist with every
            # protected fact, thinking is the first protected field conceded.
            if width() > available:
                chunks = [(key, chunk) for key, chunk in chunks if key != "think"]

        # Rich's explicit spans override CSS foreground, so a stylesheet-only
        # editor control would save successfully and leave the readout unchanged.
        # Only an EXPLICIT override recolours neutral text. Old themes keep
        # their palette; authority and warning/status colours retain meaning.
        theme = getattr(self, "current_theme", None)
        foreground = (getattr(theme, "variables", None) or {}).get("footer-foreground")

        def neutral_style(style: str) -> str:
            if foreground:
                return style.replace("#5c6370", foreground).replace("#7d8799", foreground)
            return style

        t = Text()
        for key, chunk in chunks:
            if foreground and key != "authority":
                chunk.style = neutral_style(str(chunk.style))
                chunk.spans = [
                    span._replace(style=neutral_style(str(span.style)))
                    for span in chunk.spans
                ]
            if t.plain:
                t.append(render_sep, foreground or "#5c6370")
            t.append(chunk)
        return t

    @property
    def permission_label_text(self) -> Text:
        """Resolved permission mode and plan state on the line below status."""
        profile = getattr(self, "_active_tool_profile", None)
        level = profile_text(profile)
        plan_on = bool(getattr(self, "_plan_mode", False))
        nav = getattr(self, "_footer_nav", None)
        chunks = {
            "plan": Text("plan:on" if plan_on else "plan:off",
                         "reverse bold" if nav == "plan" else
                         ("bold #bb9af7" if plan_on else "#5c6370")),
        }
        if level:
            chunks["authority"] = Text(
                level, "reverse bold" if nav == "authority" else
                ("#7d8799" if tool_policy.stops_you(profile) else "#7aa2f7")
            )
        text = Text()
        for key in self.footer_display_order():
            if key in chunks:
                if text.plain:
                    text.append("  ·  ", "#5c6370")
                text.append(chunks[key])
        return text

    @property
    def footer_meters_text(self) -> Text:
        """Measured meters on the lower row, after the independent on/off switch."""
        reading = getattr(self, "_footer_telemetry", None)
        if not self.settings.footer_task_manager or reading is None:
            return Text()
        from litetui.footer_telemetry import meter

        separator = "  ·  "
        # The second row owns its own width. Reserve permission text and its
        # one-cell padding, the clickable toggle and its two-cell padding, and
        # the separator and the version label (hidden before it is clipped, so
        # a reading yields first) before admitting any whole meter. The
        # status row never participates in this budget.
        available = getattr(self, "_footer_available_width", None)
        if available is not None:
            available -= (self.permission_label_text.cell_len + 1
                          + len("meters:on") + 2 + Text(separator).cell_len
                          + ContextFooter.version_width())
            if available <= 0:
                return Text()
        history = getattr(self, "_footer_history", [])
        candidates = meter(reading, 180, history)
        result = Text()
        for label, color in candidates:
            cost = Text(label).cell_len + (3 if result.plain else 0)
            if available is not None and cost > available:
                break  # Priority order: CPU, GPU, NET, RAM, VRAM, DISK.
            if result.plain:
                result.append(" · ", "#5c6370")
            result.append(label, color)
            if available is not None:
                available -= cost
        if result.plain:
            result = Text(separator, "#5c6370") + result
        return result

    def _rpc_emit_usage(self, used: int | None) -> None:
        """Tell the host how full the window is. No-op outside `--rpc`.

        🔴 THE NUMBERS EXISTED ALL ALONG AND NEVER LEFT THE PROCESS (T645). The
        host's meter reads a `thread.token-usage.updated` activity, the codex
        adapter emits one, and litetui emitted nothing — so every LiteTUI thread
        showed "Context usage not reported yet" while `ctx_used` sat right here.

        The key spellings are the host's, not ours: `findNumberDeep`
        (session-logic.ts:206-230) accepts `context_tokens` and
        `max_context_tokens`, so matching what it already reads costs one
        docstring instead of a new projection.

        🔴 `max_context_tokens` IS WITHHELD UNLESS `ctx_loaded`. `ctx_max` may be
        the model's advertised CEILING rather than the window LM Studio actually
        loaded — the qwen 262,144-vs-8k case — and the ring DIVIDES by it. A
        ceiling would draw a confident, wrong, near-empty meter; omitting it makes
        the host return null and the pane keeps saying "not reported yet", which
        is what it says today and is TRUE. An honest blank beats a wrong number.

        ⚠️ AND NOTHING IS SENT WITH NO `used`. Before the first turn that is None,
        and reporting 0 would claim an EMPTY window rather than an unmeasured one.
        """
        if used is None:
            return
        usage: dict = {"context_tokens": used}
        if self.ctx_max and getattr(self, "ctx_loaded", False):
            usage["max_context_tokens"] = self.ctx_max
        # The provider's own accounting rides along when a turn has produced any;
        # extra keys are harmless because the host looks for the ones it knows.
        for key, value in (getattr(self, "last_usage", None) or {}).items():
            if key in ("context_tokens", "max_context_tokens"):
                continue
            if isinstance(value, (int, float)):
                usage[key] = value
            elif key in ("latest_request_usage", "thread_usage", "turn_usage") and isinstance(value, dict):
                usage[key] = model_transport.numeric_usage(value)
        self._rpc_emit({"type": "usage", "usage": usage})

    def watch_ctx_used(self, value: int | None) -> None:
        self._refresh_ctx_label()
        # T645: the host's context meter, fed from the same reactive the TUI's
        # own label reads — so the two can never disagree about the number.
        self._rpc_emit_usage(value)
        self._owner_context_reminder(value)
        # THE AMBIENT CHANNEL — the brain's base luminance, so a filling window
        # literally brightens it. Silent without ctx_max: "used out of unknown"
        # is not a fraction, and reporting 0.0 would draw an EMPTY window rather
        # than an unknown one, which is a different and wrong claim.
        if value and self.ctx_max:
            self._glassbox(
                "window_fill", value / self.ctx_max,
                f"{value:,}/{self.ctx_max:,}", discrete=True,
            )

    def _publish_litesuite_footer(self, clear: bool = False) -> None:
        """Send the footer's two rows to LiteSuite's terminal footer (OSC 1337).

        Only inside LiteSuite (litesuite_footer.hosted), only when it changed, and
        an empty value on exit so LiteSuite's row stops showing a dead session.
        """
        if not litesuite_footer.hosted():
            return
        payload = None
        if not clear:
            meters_on = bool(self.settings.footer_task_manager)
            second = Text()
            second.append_text(self.permission_label_text)
            if second.plain:
                second.append("  ·  ", "#5c6370")
            second.append("meters:on" if meters_on else "meters:off", "#c0caf5")
            second.append_text(self.footer_meters_text)
            payload = {
                "v": 1,
                "lines": [
                    litesuite_footer.runs(self.ctx_label_text, self.console),
                    litesuite_footer.runs(second, self.console),
                ],
                "version": ContextFooter.VERSION_TEXT,
            }
        seq = litesuite_footer.sequence(payload)
        if seq == getattr(self, "_litesuite_footer_last", None):
            return
        driver = getattr(self, "_driver", None)
        if driver is None:
            return
        try:
            driver.write(seq)
            driver.flush()
        except Exception:
            return
        self._litesuite_footer_last = seq

    def _refresh_ctx_label(self) -> None:
        # query_one would raise TooManyMatches if a recompose ever left two
        # behind; update every match instead so a transient duplicate is
        # cosmetic rather than an exception on a hot reactive path.
        try:
            labels = list(self.query(".ctx-label, .permission-label, .footer-meters"))
        except Exception:
            # No screen on the stack yet. _update_header and the conversation
            # setup both run before mount, and self.query() RAISES in that
            # window rather than returning empty -- so the "not composed yet"
            # guard below could never be reached from those callers.
            return
        if not labels:
            return  # footer not composed yet; it reads the value when it composes
        self._publish_litesuite_footer()
        for label in labels:
            text = (self.permission_label_text if label.has_class("permission-label")
                    else self.footer_meters_text if label.has_class("footer-meters")
                    else self.ctx_label_text)
            # T1003: the setter repaints even when nothing changed, and idle
            # timers (cache ticker, Codex events, on_resize) call this constantly.
            if label.content != text:
                label.content = text
                # A wider or narrower field moves the room the version needs.
                for footer in self.query(ContextFooter):
                    footer.call_after_refresh(footer.sync_version)

    @work(exclusive=True, group="ctxload")
    async def apply_context_length(self, force: bool = False) -> bool | None:
        """Ask LM Studio to (re)load the active model at the configured window.

        False when the load failed and the reason has been said.

        A reload evicts the resident weights, so it must not happen when it
        would change nothing — and must not be SKIPPED when it would.

        `force` separates the two callers. A /settings save where the number
        changed is an explicit instruction and always applies, including
        LOWERING the window to free VRAM. A model switch only applies when the
        model is not already serving at least that much.

        🪤 THE OLD GUARD (`self.ctx_max == want`) COULD NEVER FIRE. LM Studio
        clamps: ask for 120,000 and it loads 120,064, so the readout never
        equals the request. Harmless with one caller on a changed value; a
        reload on every switch as soon as there are more. Compare against what
        was ASKED, and treat "at least as much" as satisfied.

        Reads the model's state FRESH rather than trusting self.ctx_max, which
        _fetch_ctx_window fills from a separate worker and may still be the
        PREVIOUS model's number at this moment.
        """
        if getattr(getattr(self, "backend", None), "remote", False):
            return
        want = self.settings.default_context_length
        if not want or not self.model_id:
            return

        # Only the non-forced path needs to know the current state. Reading
        # first when we are going to load regardless is a pure cost — and it
        # cost a real failure: the extra round-trip pushed the load past the
        # window a test waits in, so the explicit-change control went red.
        if not force:
            try:
                info = await self.backend.model_info(self.model_id)
            except Exception:
                info = None
            if info:
                cur, _typ, is_loaded = info
                if is_loaded and cur and cur >= want:
                    return

        # T688 G: the llama.cpp router's model ceiling is SHARED with whatever
        # else is talking to it, so say what this load is about to displace
        # BEFORE it happens — afterwards the other instance has already lost its
        # model and nobody told either side.
        notice = getattr(self.backend, "eviction_notice", None)
        if callable(notice):
            said = notice(self.model_id)
            if said:
                self._system(said)
        self._system(f"Loading {self.model_id} at {want:,} tokens…")
        try:
            # The backend owns the HOW: LM Studio via the SDK (replacing the
            # `lms load` shell-out), llama.cpp via its router.
            await self.backend.load(self.model_id, ctx=want)
        except llm_backend.BackendError as e:
            # Cleaned at source (T137): the message is already plain words —
            # report it, never a generic failure.
            self._system(str(e))
            self._fetch_ctx_window()
            return False
        except Exception as e:
            runtime_log.record_error(
                "context_length_failed",
                detail=f"load {self.model_id} ctx={want}: {type(e).__name__}: {e}",
                exc=e,
            )
            self._system("Could not set the context length — something went wrong while loading the model.")
            return False
        # Re-read rather than assume: the request is what we asked for, the
        # readout is what we got, and the server may clamp to what fits in VRAM.
        self._fetch_ctx_window()

    _apply_context_length = apply_context_length     # arrival alias (PLAN §2b)

    @work(exclusive=True, group="ctx")
    async def fetch_context_window(self) -> None:
        """Ask the backend for the active model's (window, type, loaded).

        The ceiling-vs-window contract (a model that is merely INSTALLED must
        never report its ceiling as a serving window — the 262,144-vs-8k
        footer lie) now lives in each backend's model_info; both preserve it.
        """
        if not self.model_id:
            return
        mid = self.model_id
        try:
            got = await self.backend.model_info(mid)
        except Exception:
            got = None  # server hiccup — footer just shows "?" for the window size
        if got:
            self.ctx_max, self.model_type, self.ctx_loaded = got
        else:
            self.ctx_max, self.model_type, self.ctx_loaded = None, None, False
        self._refresh_ctx_label()

        if got:
            self.update_header()  # the tool count in the title depends on the window

    # The public name spells out "context" to match `apply_context_length`;
    # the alias keeps the abbreviated private spelling its 4 in-file callers use.
    _fetch_ctx_window = fetch_context_window         # arrival alias (PLAN §2b)

    # ── Message display ──────────────────────────────────────────────────────────

    #: Matches the fleet-identity sentence so it can be REPLACED rather than
    #: duplicated. Anchored on both ends: a bare "id <uuid>" would also match
    #: ids quoted inside the conversation.
    _FLEET_LINE_RE = re.compile(
        r"You are registered in the LiteHarness fleet as [^(]*\("
        r"(?:id |your inbox/sender id \(use it for any from=/--from\): )"
        r"[0-9a-fA-F-]{36}, tier [a-z]+\)\. ",
    )

    def _fleet_identity_sentence(self) -> str:
        return (
            appsvc.FLEET_OPENING
            + f"{self.seat.name} (your inbox/sender id (use it for any from=/--from): "
            f"{self.seat.agent_id}, tier {self.seat.tier}). "
        )

    def _sync_fleet_identity(self) -> bool:
        """Make the system prompt name THIS process's seat.

        🔴 THE AGENT ID IS MINTED PER PROCESS, so the sentence is only true for
        the process that wrote it. A resumed conversation replays the one the
        PREVIOUS process wrote, and the model is then told to answer mail as an
        id nothing can deliver to — reported from inside the app, with its live
        seat and its prompt disagreeing.

        Rewrites only that sentence. `_resume` deliberately does not rebuild the
        system message (it would discard the agent's own /system edits) and that
        rule still holds for every other word of it.

        Returns True when it changed something.
        """
        if not self.conversation or self.conversation[0].get("role") != "system":
            return False
        body = self.conversation[0].get("content") or ""
        if not isinstance(body, str):
            return False
        want = self._fleet_identity_sentence()
        if want in body:
            return False
        fixed, n = self._FLEET_LINE_RE.subn(want, body, count=1)
        if not n:
            return False   # no line yet; the registration path appends it
        self.conversation[0]["content"] = fixed
        if not getattr(self, "_convo_loading", False):
            self._edit(0, "fleet identity corrected")
        return True


    def _clear_screen(self, *, note: str | None = None) -> None:
        """Wipe the RENDERED transcript. The conversation is untouched.

        Deliberately distinct from /clear, which resets the conversation and
        starts a new file. This is the display only — the model's context is
        exactly what it was a moment ago.

        Why it is needed at all: after a compaction the log still shows every
        message that was just REPLACED by the summary, and the compaction notice
        even said "Scrollback above is untouched." So the screen kept rendering
        context that no longer exists, and scrolling up read as history when it
        was a record of something the model can no longer see.
        """
        self.query_one("#chat-log").remove_children()
        self._next_follow_generation()
        if note:
            self._system(note)

    def _resync_ctx_if_stale(self) -> None:
        """Re-read the window once the model is genuinely resident.

        🔴 WITHOUT THIS, REFUSING TO GUESS BECOMES REFUSING TO EVER FIRE. At
        boot the selected model is often not loaded, so ctx_max is its ceiling
        and _maybe_autocompact correctly declines to divide by it. Then the
        first message makes LM Studio JIT-load the model — and nothing asks
        again, so ctx_loaded stays False for the whole session and auto-compact
        never runs at all.

        Turning a wrong number into no number is not a fix on its own; the
        reading has to be retaken once it can be right.
        """
        if not getattr(self, "ctx_loaded", False) and self.model_id:
            self._fetch_ctx_window()

    #: Characters per token for what came in since the last usage frame. Measured 2026-12-19 on the saved
    #: conversations (3,326 gaps of over 2,000 tokens between one frame and the next prompt): 4 was short
    #: in 2,749 of them and 19% short overall, 3 is 9% over. Over compacts a little early; short is how a
    #: window fills unseen. The next frame replaces the estimate either way.
    SINCE_FRAME_CHARS_PER_TOKEN = 3

    def _context_since_frame(self) -> int | None:
        """The last usage frame plus what the conversation gained since; None with no frame to add to.

        Counts what is resent: text, tool-call arguments, a reply's reasoning. Images are not counted."""
        conv = self.conversation
        base = getattr(self, "_guard_base", None)
        if not (base and base[0] == self.convo_id and 0 < base[1] <= len(conv) and conv[base[1] - 1] is base[3]):
            return None
        chars = sum(LiteTUI._msg_wire_chars(m) + len(m.get("reasoning_content") or "") for m in conv[base[1]:])
        per = LiteTUI.SINCE_FRAME_CHARS_PER_TOKEN
        return base[2] + (chars + per - 1) // per

    def _count_since_frame(self) -> None:
        """Move the meter with the conversation, not only with the engine's replies (T1476).

        The footer, the host's meter and the auto-compact threshold all read `ctx_used`, so one
        assignment keeps them on one number. The native loops count their own context."""
        backend = getattr(self, "backend", None)
        if hasattr(backend, "app_server") or getattr(backend, "owns_native_turns", False):
            return
        used = LiteTUI._context_since_frame(self)
        if used is not None:
            LiteTUI._show_estimate(self, used)

    def _show_estimate(self, used: int) -> None:
        # The number, not a flag: the native loops write `ctx_used` themselves, and a flag left
        # behind by a local turn would call their readings estimates.
        self._ctx_estimate = used
        self.ctx_used = used

    def _note_frame(self, total_tokens: int) -> None:
        """The engine's own count: it replaces whatever was estimated since the last one."""
        self._ctx_estimate = None
        self.ctx_used = int(total_tokens)

    def _ctx_exact(self) -> bool:
        return self.ctx_used is not None and self.ctx_used != getattr(self, "_ctx_estimate", None)

    def _guard_prompt_estimate(self, request_messages: list[dict], tools=None) -> int | None:
        """Tokens the next request's prompt carries, for the context guard.

        The meter's own number when this conversation has a usage frame (`_context_since_frame`).
        Otherwise chars/4 of all that is sent, and never less than the meter. Images are not
        counted, one reason the stream is watched as well as the request."""
        used = self._context_since_frame()
        if used is not None:
            return used
        tool_chars = len(json.dumps(tools, default=str)) if tools else 0
        estimate = (self._msg_chars(request_messages) + tool_chars + 3) // 4
        return max(int(getattr(self, "ctx_used", 0) or 0), estimate)

    def _guard_note_usage(self, usage: dict, *, kept: bool) -> None:
        """What a finished request left in the conversation: its whole total when its reply was
        appended, its prompt alone when nothing was (a reasoning-only reply is not resent)."""
        tokens = usage.get("total_tokens") if kept else usage.get("prompt_tokens")
        conv = self.conversation
        if isinstance(tokens, (int, float)) and tokens > 0 and conv:
            self._guard_base = (self.convo_id, len(conv), int(tokens), conv[-1])

    def _guard_stop(self, prompt_tokens: int | None, *, first: bool) -> bool:
        """A turn stopped at the context guard: say so, and answer whether to compact and resume.

        False when the last guard stop left this same prompt or a larger one: compacting made no
        room, so another round would stop the same way, and nothing more is sent."""
        pct = self.settings.autocompact_at_percent
        last = getattr(self, "_guard_last_exit", None)
        self._guard_last_exit = prompt_tokens
        if last is not None and prompt_tokens is not None and prompt_tokens >= last:
            self._guard_last_exit = None
            self._system(
                f"[stopped at the {pct}% context guard again: compacting made no room (the next "
                f"request still carries about {prompt_tokens:,} tokens). Nothing more was sent]")
            return False
        self._system(f"[{pct}% context guard: no room left for a reply, compacting first]" if first
                     else f"[stopped at the {pct}% context guard, compacting]")
        self._compact_forced = True
        self._guard_said = True
        if prompt_tokens is not None and prompt_tokens != self.ctx_used:
            self._show_estimate(prompt_tokens)  # the compaction that follows is announced at the size that caused it
        return True

    def _autocompact_due(self) -> int | None:
        """The window percent when a compaction is DUE, else None. A TEST — it
        never starts one.

        The policy itself is TurnEngine.autocompact_due, which is pure and can
        be exercised without a Textual mount; this reads the live values it
        needs off the app. See that function for why each refusal to answer is
        load bearing.
        """
        if hasattr(getattr(self, "backend", None), "app_server"):
            return None  # The Codex engine owns context and automatic compaction.
        # Claude does NOT: its autocompact is off (claude_backend.AUTOCOMPACT_ENV)
        # and LiteTUI's threshold decides, from the native usage frames.
        if getattr(self, "_compact_forced", False):
            # The engine itself refused the last request as longer than its window, below the threshold: believe it.
            return round(100 * self.ctx_used / self.ctx_max) if self.ctx_used and self.ctx_max else 100
        return TurnEngine.autocompact_due(
            enabled=self.settings.autocompact_enabled,
            at_percent=self.settings.autocompact_at_percent,
            ctx_max=self.ctx_max,
            ctx_used=self.ctx_used,
            ctx_loaded=bool(getattr(self, "ctx_loaded", False)),
            failed_at=getattr(self, "_autocompact_failed_at", None),
        )

    def _maybe_autocompact(self) -> None:
        """Start a compaction if one is due. SCHEDULE this — never call it from
        inside a chat-group worker. See _autocompact_due.

        Needs headroom by design. A threshold near 100 leaves no room for the
        compaction request itself to produce a summary, which is the failure it
        exists to prevent.
        """
        if restart_checkpoint.is_held(self):
            return
        pct = self._autocompact_due()
        if pct is None:
            return
        if self._chat_running():
            # A chat-group worker is live, and _compact is exclusive in that
            # same group, so starting one here would CANCEL it.
            #
            # This replaces a bool that could not have worked: it was set, then
            # cleared in a `finally` wrapped around the call that starts the
            # compaction. _compact is @work, so that call SCHEDULES and returns
            # immediately — the flag went false again microseconds later while
            # the compaction was still in flight. It guarded the scheduling
            # call, never the compaction. Ask the worker manager, which knows,
            # rather than a flag that races the thing it guards.
            #
            # T825: SAY SO. A due compaction that is waiting for the turn to
            # finish is a state a host can show; silence here is
            # indistinguishable from 'not due'.
            #
            # ONLY THIS RETURN EMITS, NOT the `pct is None` one above it:
            # that fires after EVERY turn in the ordinary case, and an event
            # per turn saying nothing happened is noise a host would have to
            # filter back out.
            self._emit_compaction("deferred_busy",
                                  tokens_before=self.ctx_used,
                                  tokens_before_exact=LiteTUI._ctx_exact(self))
            return
        self._system(
            f"Auto-compacting - context at {pct}% of "
            f"{self.ctx_max:,} (threshold {self.settings.autocompact_at_percent}%)."
        )
        self._compact_forced = False
        self._compact_is_auto = True
        self._handle_command("/compact")

    # ── glass box: the turn, as signal ───────────────────────────────────
    #
    # Tier 1 of the thermal-brain wiring. Every channel below is an event
    # LiteTUI ALREADY produces — this adds no new signal, only a transport, so
    # nothing here may change behaviour or cost anything when unobserved.

    # 🔴 RETURNED FROM `appsvc` (O2 `22a7834` lifted all three; ruled back here).
    # `_glassbox` writes `self._gb_last`, and appsvc holds helpers that take
    # `app` and READ it. The other two came back with it, not on their own
    # merits: each is a one-line wrapper, so leaving them there would have made
    # them call `app._glassbox(...)` — an app method that WRITES, which the
    # rephrased appsvc contract denies. Restored from the pre-O2 blob verbatim
    # rather than by un-transforming the moved copy.

    def _glassbox(self, channel: str, intensity: float = 1.0, label: str = "",
                  *, discrete: bool = False) -> None:
        """Fire one channel at whatever plugins are watching.

        THE EMPTY-OBSERVER SHORT CIRCUIT IS FIRST AND MUST STAY FIRST. The
        thinking and output branches call this once per token, so with no
        observers the whole feature has to cost one attribute read and a falsy
        list check — not a clock read, not a dict write. A user who has not
        installed the brain must not pay for it.

        `discrete` means "this is an event, not a level". A tool call, a store
        write, a ledger and a window-fill change are things that HAPPENED;
        throttling one loses it. thinking and output are levels sampled per
        token, where two consecutive samples say the same thing.

        Never raises: PluginRegistry.emit already swallows a failing observer
        and records it on that plugin's status row.
        """
        reg = getattr(self, "plugins", None)
        if reg is None or not reg.observers:
            return
        if not discrete:
            now = time.monotonic()
            if now - self._gb_last.get(channel, 0.0) < GLASSBOX_MIN_INTERVAL_S:
                return
            self._gb_last[channel] = now
        reg.emit({"channel": channel, "intensity": float(intensity), "label": label})

    def _glassbox_tool(self, name: str) -> None:
        """A dispatch fires ONE channel, never both.

        `write` is store_write rather than tool_call because the design treats
        the agent changing durable state as a different event from the agent
        calling something — and firing both would double-count every write in
        whatever the observer is drawing.
        """
        channel = "store_write" if name == "write" else "tool_call"
        self._glassbox(channel, 1.0, name, discrete=True)

    def _glassbox_rate(self, channel: str) -> None:
        """Continuous channel whose intensity is the live tok/s, normalised
        against a fast-but-reachable ceiling so the common case has headroom
        rather than sitting pinned at 1.0."""
        tps = self.tps or 0.0
        self._glassbox(channel, min(1.0, tps / 60.0), tps_text(tps) if tps else "")

    def _report_spawner_error(self, text: str, activity: str) -> None:
        seat = getattr(self, "seat", None)
        if seat is not None:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(asyncio.to_thread(
                    self._spawner_errors.send, seat, getattr(self, "convo_id", None),
                    text, activity,
                ))
            except Exception:
                pass  # a diagnostic must never break the UI or recursively report

    @staticmethod
    def _is_error_message(text: str) -> bool:
        return bool(re.search(
            r"\b(error|failed|failure|crash|could not|cannot|refused|unable to)\b", text, re.I
        ))

    def notify(self, message, *, severity="information", markup=False, **kwargs):
        if severity == "error":
            self._report_spawner_error(str(message), "notification")
        return super().notify(message, severity=severity, markup=markup, **kwargs)

    def system_message(self, text: str, _until: float | None = None) -> None:
        """Post a system line into the chat log — **the supported way for a
        plugin to say something to the user.**

        Public because `app._system(...)` was **49 of the 99** private
        reach-throughs from `plugins/`: half the coupling in the tree, every hit
        a call, zero reads, return value unused. A public, documented method
        *is* a supported API; the metric this moves is **private** reach-through.

        🔴 **WHY NOT `ctx.notify`, which was the approved plan.** It was
        unbuildable: **all 49 call sites have `app` in scope and NOT `ctx`.**
        Command handlers are module-level functions `(app, name, arg)`
        registered from inside `_register(ctx)` but **not closures over it**
        (`plugins/__init__.py:165`, `app.py:5187`), so a handler cannot reach
        `ctx` even in principle. `ctx.notify` would have typechecked, tested
        green, merged, and moved reach-through **99 → 99**.

        📌 The lesson that cost, generalised: counting *accesses* tells you a
        coupling exists; it does not tell you what a replacement would have
        **in scope** to replace it with. Ask "is X reachable from every call
        site?" before scheduling any "seal it behind X" step.
        """
        # A worker can speak before the first screen is attached: `_apply_cli_args` starts in
        # on_mount and, when it has nothing to wait for (a refused --model, an unsupported
        # thinking level), reports at once. Mounting into a log that is not attached raises
        # MountError, which fails the worker and takes the app down at launch. Measured
        # 2026-11-20: tests/test_approval_over_rpc.py::test_deny_and_remember_survive_the_wire
        # failed 2 runs in 12 on exactly that. So the line waits for the log, up to 10 s (an app
        # that is going down never attaches it again, and the wait must end).
        log = next(iter(self.query("#chat-log")), None)
        if log is None or not log.is_attached:
            until = time.monotonic() + 10.0 if _until is None else _until
            if time.monotonic() < until:
                # The class's own method, not `self.system_message`: an instance attribute put
                # there by a wrapper takes one argument.
                self.call_after_refresh(LiteTUI.system_message, self, text, until)
            return
        if self._is_error_message(text):
            activity = "compaction" if text.startswith("Compact failed") else "system message"
            self._report_spawner_error(text, activity)
        shown = present(text, self.settings.error_message_style)
        log.mount(ChatMessage(Text(shown), classes="system-msg"))
        self._scroll_down()

    # Compatibility alias. Keeps the 62 in-file call sites and every not-yet-
    # migrated plugin working while S1 lands in two commits (arrival here,
    # call-site rewrite in plugins/).
    # Dropped only once `grep -rn "\._system(" src/` is empty — VERIFIED BEFORE
    # DELETING, NOT AFTER.
    _system = system_message

    def _user_bubble(self, text: str, has_image: bool, queued: bool = False, *, header: str | None = None, image_path: str | None = None):
        log = self.query_one("#chat-log")
        parts: list[str] = []
        # Only this message's explicitly supplied image may be reopened.
        # Tool output and other non-submit bubbles must not inherit attachments.
        if not has_image:
            image_path = None
        if has_image:
            parts.append("[Image attached]")
        if text:
            parts.append(text)
        # Only the CLICKABLE AFFORDANCE knows the spill path — the path never
        # enters the body text (so it cannot leak into the transcript the model
        # re-reads); the body still shows the same "[Image attached]" label.
        w = UserMessage("\n".join(parts), queued=queued, image_path=image_path, header=header)
        log.mount(w)
        self._scroll_down()
        return w

    def on_user_message_cancel_queued(self, event: UserMessage.CancelQueued) -> None:
        event.stop()
        bubble = event.bubble
        for index, item in enumerate(self._pending_input):
            if item.get("bubble") is not bubble:
                continue
            # Only input still owned by our queue is cancellable. A native send
            # or admission already in flight must not be advertised as undone.
            codex = item.get("_codex_entry")
            claude = item.get("_claude_entry")
            if (codex and codex.get("state") not in ("queued", "next_turn")) or (
                claude and claude.get("state") != "prepared"
            ):
                self.notify("Already delivering — cannot cancel", timeout=3)
                return
            try:
                if codex:
                    item["_codex_ledger"].transition(
                        codex, "denied", admission={"reason": "Cancelled by user"}
                    )
                if claude:
                    from litetui.claude_turn import ledger_for
                    if item.get("_claude_conversation") != self.convo_id:
                        self.notify("Queued input belongs to another conversation", timeout=3)
                        return
                    ledger_for(self).update_delivery(
                        claude["id"], "terminal", stop_reason="user_cancelled_before_send"
                    )
            except (OSError, RuntimeError) as exc:
                self.notify(f"Could not cancel queued input: {exc}", severity="error")
                return
            self._pending_input.pop(index)
            bubble.remove()
            return

    def _spill_image_for_reclick(self, b64: str) -> str | None:
        """Persist a submitted image into the conversation so it can be re-opened.

        Writes the image into ``<convo_dir>/images/`` and returns the file path
        (a stable reference the widget can store); returns None when there is
        nowhere durable to write it. A failure here degrades to "no re-click" —
        the image is still attached to the model exactly as before, so a spill
        problem must never block a turn.
        """
        if self.convo_dir is None:
            return None
        try:
            import base64 as _b64

            raw = _b64.b64decode(b64)
            if raw[:8] != b"\x89PNG\r\n\x1a\n":
                # Re-encode as PNG (the `pending_image` channel is PNG; a
                # file-loaded image might not be) so the .png extension is true.
                from PIL import Image as PILImage

                img = PILImage.open(io.BytesIO(raw)).convert("RGB")
                out = io.BytesIO()
                img.save(out, format="PNG")
                raw = out.getvalue()
            images = self.convo_dir / "images"
            images.mkdir(parents=True, exist_ok=True)
            path = images / f"msg-{time.time_ns()}-{uuid.uuid4().hex[:6]}.png"
            path.write_bytes(raw)
            return str(path)
        except Exception:  # noqa: BLE001 — a spill must never break a submit
            return None

    def apply_backend_change(self, choice: str):
        """Move this app onto another engine. THE one place that does it. Returns the reconnect worker
        (None when refused), so /backend can wait for the model list before showing it.

        🔴 IT LIVES HERE BECAUSE app.py MAY NOT IMPORT A PLUGIN. The first cut
        of the settings fix called `plugins.model_switch._switch_backend`
        directly and turned `test_app_never_imports_a_plugin_module` red — the
        re-accretion guard, and it was right: the substrate does not reach down
        into a command module. So the SEQUENCE lives in the substrate and
        `/backend` calls down into it, which is the direction that was always
        allowed. Its user-facing guards (a turn in flight, already on this
        engine) stay in the command, where the user typed.

        Swapping `self.backend` alone is not enough and that is the subtle
        half: `self.client` is built from `backend.base_url()`, so a new object
        on the old endpoint keeps talking to the old server. The reconnect is
        part of the change, not a follow-up.
        """
        if choice == "ninfer":
            from litetui import gpu_gate

            if not gpu_gate.is_rtx_5090():
                # T893: typed by hand (/backend ninfer) or saved from /settings on
                # the wrong box. Refuse BEFORE the save, with the reason.
                self.system_message(gpu_gate.why_not())
                return None
        from dataclasses import replace
        if last_used.unchosen(self):  # choosing the placeholder's own name is still a choice
            self._agent_session.update_execution(backend=choice, model=None, backend_unchosen=False,
                                                 thinking_level=self._agent_session.authority.thinking_level)
        s = replace(self.settings, backend=choice)
        # Switching this seat is not choosing startup defaults. backend_chosen
        # belongs to globals; only /backend --default may publish that intent.
        # Before a conversation exists, keep the choice in memory instead of
        # letting the persistence adapter fall back to the global file.
        if getattr(self, 'convo_dir', None) is not None:
            settings_runtime.persist_or_raise(self, s, baseline=self.settings)
        self.settings = s
        # Deliberately NOT shutting the old engine down: a mid-session flip that
        # evicted the resident model would make flipping back cost a full reload.
        # VRAM is freed explicitly (/unload) or at app exit (atexit).
        if getattr(self.backend, "owns_native_turns", False):
            from litetui.claude_backend import close_native
            close_native(self, self.backend)
        elif hasattr(self.backend, "app_server"):
            self.backend.shutdown()
        self.backend = llm_backend.make_backend(s)
        # The conversation is NOT touched — history survives an engine switch;
        # only the endpoint and the model list change.
        self._cli_initial_model = self._user_model_choice = None  # picks belong to the old backend
        self.model_id = ""
        self.available_models = []
        self.model_rows = {}
        self.update_header()
        self.system_message(f"Backend → {choice}; reconnecting…")
        # Only an engine backend: for the others connect() says it once the list
        # is in, and saying it here too put the same line on screen twice.
        if (choice in llm_backend.ENGINE_BACKENDS and getattr(self, '_agent_session', None) is not None
                and self._agent_session.authority.model is None):
            self.system_message(_no_model_words(choice))
        return self.connect()

    def _assistant_bubble(self) -> AssistantMessage:
        log = self.query_one("#chat-log")
        # A CARD IS FINISHED WHEN THE NEXT ONE STARTS — settle the previous one
        # HERE, not only in `_settle_turn_stop_line`.
        #
        # `settled` had exactly one live writer, and it fires ONCE PER TURN:
        # `_settle_turn_stop_line` is guarded by `_turn_stop_line_settled`,
        # reset at turn start. An agentic turn mounts one card per model ROUND,
        # so every card but the last stayed unsettled forever - and both
        # features that gate on it were dead for the whole turn:
        # `_autocollapse_offscreen` skips `not card.settled`, `autocollapse()`
        # bails on it, and `_kick_card_summary` is only reached from the settle
        # path. Measured on the user's screen 2026-09-18: an 11m 17s autonomous
        # turn, a dozen expanded cards, no summary on any of them. It works in
        # single-round chat, which is the shape it was tested in on 09-16.
        #
        # Mounting the next bubble is the round boundary, and it needs no
        # knowledge of WHY the round ended (tool call, cap, or answer).
        #
        # ⚠️ SETTLED ONLY — NO SUMMARY HERE. The first cut also called
        # `_kick_card_summary`, which turned
        # `test_real_stream_rejected_completion_never_finalizes` red: it counts
        # card-summary requests by PURPOSE and saw 2 where 1 is right. That arm
        # pins one summary per TURN on purpose, and it is also the economics —
        # a summary is a model call, so one per tool ROUND would bill an
        # autonomous turn a dozen times and describe a draft a hook may reject.
        # Collapse needs `settled` and nothing else, and collapse is what was
        # reported missing.
        try:
            prior = list(log.query(AssistantMessage))
        except Exception:
            prior = []
        if prior and not prior[-1].settled:
            prior[-1].settled = True
        w = AssistantMessage()
        # THE MODEL NAME HAD NO WRITER. `set_model_name` existed, the header
        # test drove it through a fixture, and no production path ever
        # called it - so every real card read "AI", and the user's
        # "<summary> - <model>" title (2026-09-16) never showed the model.
        # Seen on his screen 2026-09-18 12:0x. Empty model_id keeps "AI".
        w.set_model_name(self.model_id)
        log.mount(w)
        self._scroll_down()
        return w

    # -- tok/s -----------------------------------------------------------
    #
    # Timed from the FIRST token, not from the request, so this is generation
    # speed and not generation-plus-prompt-processing. On a 262k-context model
    # prompt processing can dominate, and folding it in would report a number
    # that says more about the prompt than about the model.

    def watch_tps(self, value: float | None) -> None:
        self._refresh_ctx_label()

    def _record_recap(self, recap: str) -> None:
        """Publish latest final recap, preserving the registry's existing keys."""
        self.last_recap = recap
        card = self._now_card()
        if card is not None:
            card.last = recap
            self._paint_now()
        seat = getattr(self, "seat", None)
        if not getattr(seat, "registered", False) or not getattr(seat, "agent_id", None):
            return
        path = Path.home() / ".liteharness" / "agents" / f"{seat.agent_id}.json"
        try:
            if not harness_mod.merge_recap_presence(path, seat.agent_id, recap):
                self._system("Recap could not be saved to seat presence; the answer is intact.")
        except OSError as exc:
            self._system(f"Recap could not be saved to seat presence: {exc}")

    def _settle_turn_stop_line(
        self,
        widget: AssistantMessage | None,
        *,
        started_at: float,
        final_tps: float | None,
        stopped: bool,
    ) -> None:
        """Settle one terminal turn in the TUI, without touching its payload.

        ``None`` means the last model round was a pure tool call whose empty
        assistant bubble was removed. A tiny answer-less assistant bubble is
        created only when the line is enabled, keeping tool cards themselves
        unchanged while still giving interrupted/capped turns one terminus.
        """
        if self._rpc or getattr(self, "_turn_stop_line_settled", False):
            return
        # THE TURN IS OVER WHETHER OR NOT A STOP LINE IS DRAWN. `show_stop_line`
        # is a display preference and `format_turn_stop_line` returns None when
        # it is off, returning early a few lines down. Marking the card settled
        # after that point would leave auto-collapse permanently dead for anyone
        # who turned the line off - a display toggle silently disabling an
        # unrelated behaviour.
        if widget is not None:
            widget.settled = True
            if getattr(widget, "recap", None):
                widget.set_summary(widget.recap)
            else:
                self._kick_card_summary(widget)
        line = format_turn_stop_line(
            started_at=started_at,
            final_tps=final_tps,
            stopped=stopped,
            show_line=self.settings.show_stop_line,
            show_time=self.settings.show_stop_time,
        )
        if line is None:
            return
        self._turn_stop_line_settled = True
        if widget is None:
            widget = self._assistant_bubble()
            widget.body.styles.display = "none"
            widget.settled = True
        if getattr(widget, "recap", None):
            line += " · " + widget.recap
        widget.set_stop_line(line)
        self._scroll_down()

    # -- elapsed time while a turn is in flight -----------------------
    # the user's "..." read as nothing happening while LM Studio chewed the prompt.
    # While no answer token has arrived (and while tool calls run), the bubble
    # shows live ELAPSED TIME. The display string is a pure function
    # (render_progress); this is only the repaint glue. The repaint task runs
    # on the worker's own event loop, interleaving with the `async for` stream.

    def _tool_begin(self, tool) -> None:
        if tool not in self._inflight_tools:
            self._inflight_tools.append(tool)
            # Mount the cancel control immediately after THIS tool, so it sits
            # against the timer counting this call up.
            #
            # `tool.parent is None` is NOT an error case to swallow -- it is the
            # normal case when the caller announces the tool before mounting it,
            # which is exactly what _stream used to do. Skipping quietly meant
            # the control was never created at all: correctly placed by every
            # test, and invisible in the app. Defer instead, and the mount order
            # of the caller stops mattering.
            self._attach_cancel_button(tool)
            # Fired here rather than at dispatch because THIS is the point the
            # app itself treats as "a tool is now running" — same condition the
            # timer and the cancel control key off, so the brain cannot light
            # up for a call the app does not consider in flight.
            self._glassbox_tool(getattr(tool, "tool_name", "") or "tool")
        self._elapsed.ensure_running()
        self._paint_now()

    def _attach_cancel_button(self, tool, _retry: bool = False) -> None:
        """Put a cancel control directly after `tool`, whenever that becomes possible.

        Best-effort by design: failing to decorate a tool call must never take
        down the tool call. But "best-effort" previously covered an unmounted
        tool too, and that is a bug wearing a guard's clothes -- the one
        condition it silently tolerated was the one that always happened.
        """
        if tool not in self._inflight_tools or tool in self._cancel_buttons:
            return  # finished, or already decorated
        parent = tool.parent
        if parent is None:
            if not _retry:
                # Not mounted YET. Come back after the next refresh, by which
                # time the caller's own mount has landed.
                self.call_after_refresh(self._attach_cancel_button, tool, True)
            return
        try:
            btn = CancelToolButton()
            self._cancel_buttons[tool] = btn
            parent.mount(btn, after=tool)
        except Exception:
            self._cancel_buttons.pop(tool, None)

    def _tool_end(self, tool) -> None:
        card = self._now_card()
        if card is not None:
            card.last = tool._header_content("▸").plain
        if tool in self._inflight_tools:
            self._inflight_tools.remove(tool)
        self._paint_now()
        btn = self._cancel_buttons.pop(tool, None)
        if btn is not None:
            try:
                btn.remove()
            except Exception:
                pass

    def _thinking_done(self) -> None:
        """The trace stopped streaming: the first content token, the
        first tool call, or the turn's end. Idempotent - every exit path
        calls it, so it acts exactly once, and with _thinking_live back
        to None the _elapsed_repaint gate is False: the header can no
        longer count. That is the 'timer stops at the right moment'
        control."""
        t = self._thinking_live
        if t is None:
            return
        self._thinking_live = None
        t.finalize()
        # Freeze, don't reset — the readout (time · tokens · avg tok/s) stays
        # on the header for every turn instead of being wiped to a label.
        t.freeze_header()

    async def _elapsed_repaint(self) -> None:
        # Repaint the in-flight bubble and any running tool calls ~4x/sec.
        # Self-retires after ~1s with nothing active, so it never outlives the
        # turn by long; ElapsedState.start also cancels a lingering one.
        idle = 0.0
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            self._paint_now()
            card = self._compact_card
            card_live = card is not None and card._took is None
            active = (
                self._elapsed.body is not None
                or self._inflight_tools
                or self._thinking_live is not None
                or card_live
                or bool(getattr(self._now_card(), "wait", None))
                or self._now_turn_active_at is not None
            )
            # The cancel button tracks the SLOT, not the tool bubble — and not
            # child liveness: a populated slot means communicate() may still be
            # blocked, including with the direct child already dead and a
            # grandchild holding the pipes (the state action_cancel_tool's old
            # poll() guard refused to cancel). A button shown for a tool with
            # nothing in flight would be a control that does nothing.
            try:
                live = ttyguard.CANCELLABLE["proc"] is not None
                for btn in self.query(CancelToolButton):
                    btn.set_class(live, "visible")
            except Exception:
                pass
            if active:
                if self._elapsed.body is not None:
                    # ETA: project this turn's prompt-processing time from the
                    # previous turn's token count and the learned median rate.
                    # Before any reliable turn both are None and the pure fn
                    # yields elapsed-only (the honest state).
                    self._elapsed.body.content = render_progress(
                        self._elapsed.body_t0, now,
                        None if hasattr(self.backend, "app_server") else self._eta.estimate_tokens(),
                        None if hasattr(self.backend, "app_server") else self._eta.learned_rate(),
                        prefill=self._eta.prefill_detail())
                    reading = getattr(self, "_reading", None)
                    if reading and self._thinking_live is None and now - self._elapsed.body_t0 > 3:
                        self._elapsed.body.content = reading_text(
                            self._elapsed.body_t0, now, self._eta.prefill_readout(), reading)
                if self._thinking_live is not None:
                    # The app owns the tps reactive; the block only renders it.
                    # The reasoning half of TpsState's partition — not a
                    # separate tally, so it can never disagree with the
                    # footer's output count or with the rate.
                    self._thinking_live.repaint_header(
                        self.tps, self._tps.reasoning_estimate)
                for tool in self._inflight_tools:
                    tool._tick()
                if card_live:
                    # Feed the card the SAME measured prefill readout a normal
                    # turn renders, so compaction reports "prefill XX%" too.
                    # None for backends that never stream progress (Codex) —
                    # the title then shows just the elapsed clock.
                    card.tick(prefill=self._eta.prefill_detail())
                idle = 0.0
            else:
                idle += 0.25
                if idle >= 1.0:
                    return

    # -- ETA on prompt processing (commit 2) ---------------------------
    #
    # The KV-cache is the whole reason this exists: LM Studio reuses the
    # cached prefix, so a cache-hit turn reprocesses almost nothing in a few
    # ms while the first turn after a compaction reprocesses the whole context.
    # A rate learned from a cache-hit turn is a misleadingly LOW prompt-eval
    # speed (fixed overhead dominates when few tokens are reprocessed), and
    # applying it to a 100k-token turn predicts minutes for a turn that takes
    # seconds. So the rate is ONLY learned from turns whose first-token latency
    # reaches a floor (is_reliable_rate_sample) -- turns that demonstrably
    # reprocessed the prompt. A confidently wrong ETA is worse than an honest
    # elapsed counter, so until such a turn exists the body shows elapsed only.

    def _warn_reasoning_ignored(self) -> None:
        """The server sent a reasoning trace after we asked for none.

        That is proof the `reasoning_effort` field was skipped rather than
        honoured -- the request returned 200, so nothing else can tell us. Said
        once per session: it is a property of the loaded model, not of the turn.
        """
        if self._reasoning_ignored_warned:
            return
        self._reasoning_ignored_warned = True
        self._system(
            "Thinking is set to 'off', but the server sent a reasoning trace "
            "anyway.\n"
            "LM Studio SKIPPED reasoning_effort='none' for this model instead of "
            "refusing it -- a virtual model carries its own narrower set of "
            "levels, and a value outside it is dropped with a 200.\n"
            f"The model is now reasoning at the SERVER DEFAULT (xhigh), the most "
            f"expensive setting. Use /think {LEAST_THINKING_FALLBACK} for the "
            "least thinking this model actually supports."
        )

    def _effort_scale_key(self) -> tuple:
        backend = getattr(self, "backend", None)
        try:
            host = backend.host() if callable(getattr(backend, "host", None)) else ""
        except Exception:
            host = ""
        return (getattr(backend, "name", ""), host, getattr(self, "model_id", None))

    def _cached_effort_scale(self):
        """T1398: the current model's EffortScale if it has been read, else None. Never blocks
        (the header, /think and the settings screen read this)."""
        return (getattr(self, "_effort_scales", None) or {}).get(self._effort_scale_key())

    def _effort_scale_now(self, fresh: bool = False):
        """T1398: the current model's EffortScale, read on first use. BLOCKING (renders through
        the engine's /apply-template, never generates): call it in a thread. None for a backend
        that reads no template. A scale whose template could not be read is remembered for EFFORT_SCALE_MISS_TTL
        seconds only (Prefix 5c1db80f: no turn waits on the same failed probes again), so an
        engine that comes up later is still asked again. The key is (backend, host, model):
        changing any of them asks at once."""
        reader = getattr(getattr(self, "backend", None), "effort_scale", None)
        if not callable(reader):
            return None
        # T1430: no model_id is no reason to skip. Basalt with nothing serving has none, and its
        # effort_scale(None) reads the chosen pack's template; every other reader answers None for it.
        key = self._effort_scale_key()
        scales = getattr(self, "_effort_scales", None)
        if scales is None:
            scales = self._effort_scales = {}
        misses = getattr(self, "_effort_scale_misses", None)
        if misses is None:
            misses = self._effort_scale_misses = {}
        if fresh:                       # the choice behind this key changed (a new pack): read again
            scales.pop(key, None)
            misses.pop(key, None)
        if key in scales:
            return scales[key]
        miss = misses.get(key)
        if miss is not None and time.monotonic() - miss[0] < EFFORT_SCALE_MISS_TTL:
            return miss[1]
        try:
            scale = reader(self.model_id or None)
        except Exception:
            scale = None
        if scale is not None and scale.template_read:
            scales[key] = scale
            misses.pop(key, None)
        else:
            misses[key] = (time.monotonic(), scale)
        return scale

    @work(thread=True, group="effort-scale", exclusive=True)
    def _discover_effort_scale(self, fresh: bool = False) -> None:
        """T1398: read the model's scale after connect or a switch, so /think, the header and the
        settings screen show the number each level sends."""
        self._effort_scale_now(fresh)
        try:
            self.call_from_thread(self.update_header)
        except Exception:
            pass

    @work(thread=True, group="thinking-probe", exclusive=True)
    def _probe_thinking(self) -> None:
        """T540: discover the real thinking levels for the current model.

        🔴 T611 — THIS IS A CHAT REQUEST, AND IT FIRES WITHOUT A USER TURN.
        `connect()` calls it for every lmstudio connect, headless children
        included, and the probe POSTs to /api/v1/chat (or five times to
        /v1/chat/completions) naming `model_id` — through urllib, not through
        model_transport, so nothing `_ensure_chat_ready` does reaches it.
        `connect()` can set `model_id` from the PERSISTED `default_model`
        filtered against `available_models`, which is the DOWNLOADED listing
        and not the resident one, so the id can be cold with nobody present.
        Same three-branch answer as everywhere else, and READ-ONLY: the probe
        asks about the model that will answer, it does not choose one.
        """
        model = self.model_id
        if not model:
            return
        if getattr(self, "_rpc", False):   # doubles predate this seam
            action, resident, _why = self._headless_model_decision()
            if action == "refuse":
                return
            if action == "substitute" and resident:
                model = resident
        host = self.settings.lm_host
        seed = getattr(self.settings, "lmstudio_graded_thinking_models", ())
        levels = thinking_probe.get_effective_levels(host, model, seed)
        self._model_thinking_levels = levels
        self._update_header()

    def _next_follow_generation(self) -> int:
        """Invalidate earlier deferred scroll work and return the new token."""
        self._follow_generation += 1
        return self._follow_generation

    # ── one-line card title ───────────────────────────────────────────────
    #
    # T1433. Ryan 2026-11-26 (via Sentinel b5049a76): "ya so that summary thing was only ever really
    # meant to be in the system prompt to depend on the model to output the tags ... i deft never
    # wanted a extra call for it ... and espically one that clears the cache".
    #
    # This used to ask the SAME model for a one-line summary after every settled card and every tool
    # round (purpose "card-summary"): a ~160-180-token request that, on a one-slot engine (Basalt),
    # evicted the conversation's cached prefix, so the next turn re-read all of it (~330K tokens,
    # ~6 min). The title now comes from the model's own <recap>, which the system prompt asks for and
    # recap.py parses, or else from the card's own text. Nothing is sent.

    def _kick_card_summary(self, card) -> None:
        """Title a settled card that brought no <recap>, from its own text. Sends no request."""
        if card is None or getattr(card, "summary_done", False):
            return
        card.summary_done = True
        if card.summary:                      # restored from the store already
            return
        answer = (getattr(card, "answer_text", "") or "").strip()
        if answer:
            card.set_summary(_first_line(answer))
            return
        # A THINKING-ONLY CARD TITLES ITSELF FROM ITS TRACE. the user,
        # 2026-09-18: "we need to figure out the just thinking ones how
        # to display something for those also". The trace's first sentence
        # IS the model saying what it is about to do. A card with neither
        # stays on the model name (pure tool turn, or cancelled empty).
        thought = _first_sentence(getattr(card.thinking, "source", ""))
        if thought:
            card.set_summary(f"thinking: {thought}")

    @staticmethod
    def _card_summary_key(answer: str) -> str:
        """Stable id for a summary: a hash of the answer it describes.

        Not the message index - compaction renumbers the list, and
        an index would re-point a stored summary at a different reply.
        """
        return hashlib.sha1((answer or "").strip().encode("utf-8")).hexdigest()[:16]

    def _autocollapse_offscreen(self, log) -> None:
        """Fold settled cards that have scrolled above the viewport.

        THE USER, 2026-09-16: *"it should auto colapse in the same frame that the
        autoscroll would have naturally occured anyways to make it seemless."*
        That is why this is called from inside `_scroll_down`'s deferred action
        and not from a timer, a resize handler or a scroll event. The frame is
        already moving content; a height change folded into it is invisible.
        Collapsing on its own frame is what produces the jump.

        Two properties fall out of living here rather than anywhere else:

        * IT INHERITS THE FOLLOW LOCK. `_scroll_down` has already returned if
          autoscroll is off or the reader has scrolled up, so a reader reading
          history can never have a card fold out from under them. No separate
          permission check, and no second definition of "is the reader busy".
        * IT CANNOT OSCILLATE. Folding only ever REMOVES height above the
          viewport, `autocollapse()` latches per card, and nothing here reads a
          height that this pass just changed.

        THE FOLD LINE IS WHERE THE SCROLL IS ABOUT TO LAND, NOT WHERE IT IS.
        This runs before `scroll_end`, so `scroll_offset.y` is still the
        PRE-scroll position - on the first frame of a new turn that is usually
        still 0, nothing measures as off screen, and the fold silently slipped
        to the NEXT autoscroll. Measured: four cards, one scroll, nothing
        collapsed; three more scrolls and three collapsed. One frame late is
        exactly the seam the user asked to remove.

        `max_scroll_y` is a layout property, already correct before the move,
        and it IS the y this scroll will settle at. Comparing against it folds
        in the same frame with post-scroll geometry. When the conversation fits
        on screen `max_scroll_y` is 0, nothing is above it, and the check
        correctly folds nothing - the short-conversation case needs no special
        branch.
        """
        try:
            cards = list(log.query("AssistantMessage, UserMessage"))
        except Exception:
            return
        if len(cards) < 2:
            return
        # Where scroll_end will settle, not where we are right now.
        top = max(getattr(log, "max_scroll_y", 0), log.scroll_offset.y)
        # The newest card is never auto-folded: it is the one being read.
        for card in cards[:-1]:
            if card._autocollapsed or not card.settled:
                continue
            try:
                region = card.virtual_region
            except Exception:
                continue
            # Not laid out yet (height 0, y 0): a pass queued while a modal covered the chat
            # can run before the cards it just mounted are arranged, and 0 <= 0 would fold a
            # card that is on screen (the /skills load). The next pass measures it.
            if not region.height:
                continue
            if region.y + region.height <= top:
                card.autocollapse()

    def _scroll_down(self, *, reader_acted: bool = False) -> None:
        """Follow only the explicit lock; sending does not override an unlocked reader."""
        if not self.settings.autoscroll:
            return
        log = self.query_one("#chat-log")
        # Textual's public scroll_end is deferred even with animation disabled.
        # Own that first defer here so its ACTION can validate authorization;
        # validating only the completion is too late because the stale action
        # may already have yanked a reader who wheeled upward meanwhile.
        generation = self._follow_generation
        # ONE SCROLL PER FRAME. The stream and ChatLog.watch_virtual_size both
        # ask after every render; each queued action did its own scroll_end and
        # autocollapse pass. A scroll already queued for this generation lands
        # after the same refresh, so a second request adds nothing.
        if getattr(self, "_scroll_queued", None) == generation:
            return
        self._scroll_queued = generation

        def scroll_if_current() -> None:
            if self._scroll_queued == generation:
                self._scroll_queued = None
            if generation != self._follow_generation or not self.settings.autoscroll:
                return

            # Same frame as the scroll, before it: layout has settled, so the
            # regions are real, and the fold is absorbed by a move the reader
            # is already expecting.
            self._autocollapse_offscreen(log)

            log.scroll_end(animate=False, immediate=True)

        log.call_after_refresh(scroll_if_current)

    # ── Image handling ───────────────────────────────────────────

    def watch_pending_image(self, value: str | None) -> None:
        indicator = self.query_one("#image-indicator")
        if value:
            indicator.add_class("visible")
            self._maybe_auto_open_image_viewer(value)
        else:
            indicator.remove_class("visible")

    # Whether the in-sidebar image viewer is currently open, so a second paste
    # while it is up does not stack a second sidebar. Set by
    # `_maybe_auto_open_image_viewer`, cleared by its on_close callback.
    _image_viewer_open: bool = False

    def _maybe_auto_open_image_viewer(self, b64: str) -> None:
        """Auto-render a freshly pasted image in the sidebar, gated by setting.

        OFF leaves the paste attaching to the model exactly as before — this is
        the ONLY thing the `image_viewer_enabled` setting toggles; the manual
        view_image path is untouched either way.
        """
        if not getattr(self.settings, "image_viewer_enabled", True):
            return
        if self._image_viewer_open:
            return
        from litetui import image_viewer

        if image_viewer.open_image_viewer(
            self, b64,
            on_close=lambda _result: setattr(self, "_image_viewer_open", False),
        ):
            self._image_viewer_open = True

    _IMG_RE = r"(?:png|jpe?g|gif|webp|bmp)"

    #: What the FRONT of a message must look like for it to be a path attempt:
    #: a drive (`C:\`), a UNC (`\\`), a separator, `./`, `../` or `~/`.
    _PATHY = r"(?:[A-Za-z]:[\\/]|\\\\|[\\/]|\.{1,2}[\\/]|~[\\/])"

    #: 🔴 A URL IS NOT A FILESYSTEM PATH. `https://cdn.example.com/hero.png why
    #: is this 404ing?` is one `\S+` token ending in an image extension, so the
    #: "first token is the file" rule below matched it and the message was
    #: refused with "check the path exists" — for a file that was never on this
    #: disk. Measured on every scheme tried (http, https, ftp).
    #:
    #: ⚠️ THE DISCRIMINATOR IS THE SCHEME'S LENGTH, and `C:\` is why. A Windows
    #: drive is exactly ONE letter before the colon; RFC 3986 requires TWO or
    #: more for a scheme. Requiring `//` after it as well keeps `foo:bar` (an
    #: NTFS alternate data stream) on the path side, where it belongs.
    _URL = r"[A-Za-z][A-Za-z0-9+.\-]+://"

    @classmethod
    def _looks_like_image_path(cls, text: str) -> bool:
        """Did the user TRY to give us an image path? Not: does the text mention one.

        🔴 THIS WAS AN UNANCHORED `re.search` OVER THE WHOLE MESSAGE, AND IT
        SILENTLY REFUSED ANY MESSAGE CONTAINING AN IMAGE EXTENSION. The caller
        (`_submit_text`) prints "That looks like an image path but I could not
        open it" and RETURNS -- so the turn never happened, no worker started,
        and no rpc event was emitted:

            "why does my icon.png look blurry?"    -> never reached the model
            "convert foo.jpg to webp"              -> refused
            any pasted traceback naming a .png     -> refused

        Found by an 86,149-char prompt that contained `.png` at offset 4778 --
        inside THIS FILE's own `IMAGE_EXTS = {".png", ...}` line, which the test
        payload had been built from. Four measured runs stalled on it; py-spy
        showed the child fully idle with no chat worker, and the driver already
        holding an `ok: true` acceptance.

            A GREP MATCHES SYNTAX; THIS QUESTION IS ABOUT POSITION. "Is this
            message a path" and "does this message contain a path-shaped
            substring" are different questions, and only the first one should
            ever refuse to send.

        ⬜ WHY THE CALLER COULD NOT JUST ASK `_split_image_path`: it returns
        `(None, text)` for BOTH "a quoted path that does not exist" and "there
        is no path here", so the one answer cannot distinguish a failed ATTEMPT
        from ordinary prose. That collapse is what pushed the caller into using
        a substring grep. This predicate answers the attempt question directly,
        anchored at the start, and mirrors that function's three shapes WITHOUT
        its `.exists()` requirement -- because a path that does not exist is
        exactly the case worth warning about.
        """
        s = text.strip()
        ext = cls._IMG_RE
        url = cls._URL
        return bool(
            # a quoted span ending at an image extension
            re.match(rf"""^(["'])(?!{url})[^"']*?\.{ext}\1""", s, re.I)
            # the FIRST token is the file -- "shot.png what is this". The
            # lookahead is the URL guard: a remote image is a thing to talk
            # ABOUT, never a file to open.
            or re.match(rf"""^(?!["']?{url})\S+\.{ext}\b""", s, re.I)
            # a path with separators, which may contain spaces --
            # "C:\My Folder\shot.png what is this". Bounded to the first line
            # so a pasted document cannot match across it.
            or re.match(rf"^{cls._PATHY}[^\r\n]*?\.{ext}\b", s, re.I)
        )

    @classmethod
    def _split_image_path(cls, text: str) -> tuple[Path | None, str]:
        """Pull an image path off the front of the input; return (path, rest).

        The original accepted ONLY a bare path as the entire message, so the two
        most natural inputs both fell through to plain text with no warning:
        Windows "Copy as path" (Shift+Right-click) wraps the path in QUOTES, and
        typing a question after the path made Path(text) nonexistent. The model
        then received a filename as prose, correctly said it could not see an
        image, and started writing an OCR tool to work around its own blindness.
        """
        s = text.strip()

        # 1. quoted path, optionally followed by a prompt
        m = re.match(r"""^(["'])(.+?)\1\s*(.*)$""", s, re.S)
        if m:
            p = Path(m.group(2))
            if p.suffix.lower() in IMAGE_EXTS and p.exists():
                return p, m.group(3).strip()
            return None, text

        # 2. the whole input is a path (may contain spaces)
        p = Path(s)
        if p.suffix.lower() in IMAGE_EXTS and p.exists():
            return p, ""

        # 3. a path ending at an image extension, then a prompt. Non-greedy so
        #    "C:\My Folder\shot.png what is this" splits at the FIRST extension.
        m = re.match(rf"^(\S.*?\.{cls._IMG_RE})\s+(.*)$", s, re.I | re.S)
        if m:
            p = Path(m.group(1))
            if p.exists():
                return p, m.group(2).strip()

        return None, text

    def _clipboard_text(self) -> str | None:
        """OS clipboard as text, or None. Windows-first, then a portable path.

        tkinter is stdlib and in-process, so it is tried first; it raises when
        the clipboard holds no text (an image, or nothing), which is a MISS and
        not an error. PowerShell is the fallback because a hidden Tk root can
        fail outright in some hosts, and a paste that dies silently is the bug
        being fixed here.
        """
        try:
            import tkinter

            root = tkinter.Tk()
            root.withdraw()
            try:
                return root.clipboard_get()
            finally:
                root.destroy()
        except Exception:
            pass
        try:
            out = ttyguard.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                timeout=5,
            )
            if out.returncode == 0 and out.stdout:
                return out.stdout.rstrip("\r\n")
        except Exception:
            pass
        return None

    def _insert_into_input(self, text: str) -> int:
        """Splice text at the cursor. Returns the number of chars inserted."""
        # A multi-line paste would otherwise submit on the first newline and
        # drop the rest; join instead so nothing is lost.
        text = one_line(text)
        if not text:
            return 0
        inp = self.query_one("#message-input", Input)
        pos = inp.cursor_position
        inp.value = inp.value[:pos] + text + inp.value[pos:]
        inp.cursor_position = pos + len(text)
        inp.focus()
        return len(text)

    def on_paste(self, event: events.Paste) -> None:
        """Bracketed paste, when the terminal does send it."""
        if not event.text:
            return
        # Only take over while the Input is focused; a modal has its own.
        if isinstance(self.screen, ModalScreen):
            return
        if self._insert_into_input(event.text):
            event.stop()

    def action_paste_text(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        text = self._clipboard_text()
        if not text:
            self.notify(
                "No text in clipboard. Ctrl+O pastes an image.",
                severity="warning", timeout=3,
            )
            return
        n = self._insert_into_input(text)
        if n:
            self.notify(f"Pasted {n} chars", timeout=1)

    def action_paste_image(self) -> None:
        try:
            from PIL import ImageGrab, Image as PILImage

            img = ImageGrab.grabclipboard()
            if isinstance(img, list):
                # Copying a FILE in Explorer puts a path LIST on the clipboard,
                # not a bitmap. Previously this was not None, so it fell through
                # to img.size and died as "Paste failed: 'list' has no size".
                for entry in img:
                    p = Path(str(entry))
                    if p.suffix.lower() in IMAGE_EXTS and p.exists():
                        b64 = appsvc.load_image_file(self, p)
                        if b64:
                            self.pending_image = b64
                            self.notify(f"Image attached from file: {p.name}", timeout=2)
                            return
                self.notify(
                    "Clipboard holds file paths, but no readable image among them",
                    severity="warning", timeout=4,
                )
                return
            if img is None:
                self.notify(
                    "No image in clipboard. Copy an image, or paste its path into the box.",
                    severity="warning", timeout=4,
                )
                return
            if max(img.size) > MAX_IMAGE_DIM:
                img.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), PILImage.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            self.pending_image = base64.b64encode(buf.getvalue()).decode()
            w, h = img.size
            self.notify(f"Image attached ({w}x{h})", timeout=2)
        except ImportError:
            self.notify(
                "Pillow required: pip install Pillow", severity="error", timeout=5
            )
        except Exception as e:
            runtime_log.record_error(
                "image_paste_failed",
                detail=f"{type(e).__name__}: {e}",
                exc=e,
            )
            self.notify(present(f"Paste failed: {type(e).__name__}: {e}",
                                self.settings.error_message_style, surface="paste"),
                        severity="error", timeout=3)

    # ── Modal callbacks ──────────────────────────────────────────

    def on_model_picked(self, model_id: str | None) -> None:
        """The picker's choice, through the one switch path (T698).

        🔴 THIS WAS A SECOND COPY OF `switch_model` AND THE TWO HAD DRIFTED.
        `plugins/model_switch.switch_model` already serves `/model <n>`,
        `/model <name>` and the rpc host, and its docstring says outright that a
        host-side picker is "another entrance to LiteTUI's existing control, not
        a parallel assignment". This body was the parallel assignment: the same
        seven effects, written out again, where every future change to a switch
        had to be made twice and would look complete after the first.

        ⚠️ THE DRIFT I REPORTED WAS COSMETIC, AND SAYING SO MATTERS MORE THAN
        THE FOLD. I flagged that this copy guarded `_rpc_emit_model_state()`
        behind `getattr(self, "_rpc", False)` while the plugin called it
        unconditionally. That is a real textual difference and NOT a behavioural
        one: `_rpc_emit_model_state` opens with exactly that check (app.py:3247),
        so both spellings already did the same thing. The reason to fold is the
        duplication, not a bug I found in it.

        ⬜ ONE BEHAVIOUR DOES CHANGE, AND IT TIGHTENS. `switch_model` refuses a
        target that is not in `available_models`; this copy assigned whatever it
        was handed. The picker only ever offers `available_models`, so no live
        path loses anything — a stale pick is now declined instead of naming a
        model the server does not have.

        🔴 AND IT REACHES IT THROUGH THE REGISTRY, NOT AN IMPORT (T838).
        This used to be `from litetui.plugins.model_switch import switch_model`
        at call time, defended right here as "no import-time dependency" --
        but `test_plugin_dogfood` forbids the SPELLING, not the timing, and
        it was red for exactly this line. The rule is stated 1,400 lines
        above, at the `think` chip: "THE REGISTRY, NOT AN IMPORT ... app.py
        owns the substrate and nothing below it." A deferred import is still
        app.py reaching into a plugin.

        `_handle_command` is the door the keyboard already uses, and
        `/model <name>` resolves to the same `switch_model` body through
        `_cmd_model` -- one behaviour by a route that cannot invert the
        layering.

        ⚠️ ONE USER-VISIBLE CHANGE, AND IT IS THE POINT OF THE ROUTE.
        `switch_model` returns False for a target that is not in
        `available_models` and this body DISCARDED that, so a stale pick was
        declined in SILENCE. `/model <name>` says "Model not found: <name>".
        A control that accepts input and appears to do nothing is the shape
        `test_no_dead_controls` exists to forbid; this is the same shape at
        a different door. UNVERIFIED BY THE USER -- he will see a line where he
        saw nothing.
        """
        if not model_id:
            return
        self._handle_command(f"/model {model_id}")

    # ⚠️ `_on_` IS NOT A "HIDDEN FROM TEXTUAL" PREFIX. MessagePump dispatch does
    # `cls.__dict__.get(f"_{method_name}") or cls.__dict__.get(method_name)` —
    # the UNDERSCORED name is the one it looks for FIRST. So the private spelling
    # was never the framework-invisible one, and this rename moves the callback
    # to the SECOND lookup slot, not into the pump. Neither name collides: no
    # Message in this app or in Textual produces the handler name
    # `on_model_picked` (the only local Message subclass is `ticker.Changed`).
    _on_model_picked = on_model_picked               # arrival alias (PLAN §2b)

    def _on_convo_picked(self, path_str: str | None) -> None:
        if not path_str:
            return
        path = Path(path_str)
        if path == self.convo_path:
            self._system("Already in that conversation.")
            return
        self._resume(path)

    # ── Stopping a turn ──────────────────────────────────────────

    def _chat_running(self) -> bool:
        return any(
            w.group == "chat" and w.state is WorkerState.RUNNING for w in self.workers
        )

    def action_cancel_tool(self) -> None:
        """Kill the in-flight bash tree; the TURN carries on with an honest
        result the model can react to. Esc (action_stop_turn) stays what it
        is: stop the whole turn. Two different verbs, deliberately."""
        proc = ttyguard.CANCELLABLE["proc"]
        # 🔴 THE GUARD IS "A CALL IS IN FLIGHT", NEVER CHILD LIVENESS. This
        # used to also require `proc.poll() is None` — and that clause was the
        # bug, not a guard against it: with shell=True the direct child
        # (cmd.exe) can exit while a grandchild it spawned still holds the
        # stdout/stderr pipes. communicate() then stays blocked, the turn is
        # stuck, and cancel answered "No cancellable tool is running" about a
        # tool that WAS running — with the button above even visible for it,
        # because the ticker keys on the slot, not poll(). The slot IS the
        # in-flight signal: _run_shell populates it at spawn and clears it only
        # once the call has ended (including before its timeout result formats),
        # so a populated slot means communicate() may still be blocked and
        # there is something to kill.
        if proc is None:
            self.notify("No cancellable tool is running", timeout=2)
            return
        # Set on THIS thread, before the kill is dispatched: _run_shell reads
        # this the moment communicate() returns, which can be as soon as the
        # tree dies.
        ttyguard.CANCELLABLE["cancelled"] = True
        self.notify("Cancelling…", timeout=2)
        self._cancel_tool_tree(proc.pid, proc)
        for other in list(ttyguard.CANCELLABLE.get("beside") or ()):  # shells running side by side
            other.cancelled_by_user = True
            self._cancel_tool_tree(other.pid, other)

    @work(thread=True, group="cancel")
    def _cancel_tool_tree(self, pid: int, proc=None) -> None:
        """taskkill, OFF THE UI THREAD, then say what actually happened.

        🔴 THIS USED TO RUN INLINE IN action_cancel_tool. kill_tree blocks for
        up to KILL_TREE_TIMEOUT_S, and taskkill against this app's own
        cmd.exe -> python tree was measured at median 6.38s and max 43.06s —
        so pressing cancel froze the entire TUI for up to the full budget.
        Reporting honestly makes that WORSE, not better: an honest message has
        to wait for the answer it is being honest about, and a message the user
        cannot see because the app stopped responding has served them no better
        than the lie it replaced.

        thread=True rather than the async @work used elsewhere in this file:
        the call is BLOCKING, not awaitable. Wrapping it in asyncio.to_thread
        inside an async worker would work identically and would put a second
        `asyncio.to_thread(...)` in the package, which is the exact string the
        tool-authority gate looks for — a true reading with a misleading shape.
        Textual has a thread worker; this is what it is for.
        """
        killed = ttyguard.kill_tree(pid, proc)
        if proc is not None:
            proc.kill_confirmed = killed
        # Handed to the result formatter through the envelope, so the MODEL is
        # told the same thing the user is. Two audiences, one truth.
        #
        # ORDERING, which is benign in the direction that matters: if the kill
        # SUCCEEDS, communicate() may return before this line runs and the
        # formatter reads the default True — which is the correct answer. If
        # the kill FAILS, the tree is still holding the pipe open, so
        # communicate() is still blocked and cannot read anything until well
        # after this line. The failure case, the one that must not be
        # mis-reported, is the one that is ordered.
        if proc not in (ttyguard.CANCELLABLE.get("beside") or ()):
            ttyguard.CANCELLABLE["kill_confirmed"] = killed
        if killed:
            self.call_from_thread(
                self.notify,
                "Tool cancelled — the model sees what it wrote so far",
                timeout=3,
            )
        else:
            # Never a false confirmation. We do not claim it is still running;
            # we claim we could not confirm that it stopped, and the user is
            # the one who can check.
            self.call_from_thread(
                self.notify,
                "Cancel could not be confirmed — the process may still be running",
                severity="warning",
                timeout=6,
            )

    def _force_stop(self) -> None:
        """The hard kill, shared by the keyboard and the wire (T632).

        Extracted so `stop_turn_over_rpc` cannot drift from the second Escape.
        """
        self._settle_turn_stop_line(
            self._active_turn_widget,
            started_at=self._active_turn_started_at,
            final_tps=self._active_turn_tps,
            stopped=True,
        )
        self.workers.cancel_group(self, "chat")
        self._system("[force-stopped — no partial reply was recoverable]")
        self._stop_requested = False
        # Marked HERE as well as at _stream's stop branch: a cancelled
        # worker never reaches that branch, so without this the HARDER of
        # the two stops would be the one the wake ping ignored.
        self._turn_abandoned = True

    def action_stop_turn(self) -> None:
        if not self._chat_running():
            # Escape with nothing running should be inert, not a dialog.
            return
        if self._stop_requested:
            # Already asked nicely. A model that has not produced a chunk since
            # cannot see the flag, so the second escape is the hard kill.
            self._force_stop()
            return
        # Sidebar or modal, decided by the setting. With dialog_style at its
        # default this is still literally `push_screen(ConfirmStop(), cb)`.
        present_dialog(self, ConfirmStopBody, ConfirmStop, self._on_stop_answer)

    def stop_turn_over_rpc(self) -> bool:
        """Stop the turn for a headless host. True when there was one to stop.

        🔴 THE WIRE MUST NOT BORROW THE KEYBOARD'S VERB, AND IT WAS (T632).
        `abort` called `action_stop_turn`, whose first stop is a ConfirmStop
        dialog. T572's `refuse_over_rpc` correctly declines to open a keyboard
        dialog in a headless child — so the confirmation never happened,
        `_stop_requested` was never set, and nothing stopped. The SECOND abort
        could not help either: its hard-kill branch is gated on the very flag
        the first one failed to set, so `abort` had no path to stopping
        anything at all, with or without a question open.

        ⚠️ THE GUARD WAS NOT THE BUG. It turned a hang into a no-op, which is
        the better failure. What was missing is that no entrance was ever built
        for the caller that cannot answer a dialog — the confirmation is the
        keyboard's step, not the decision.
            A REFUSAL THAT PROTECTS THE CALLER STILL OWES IT ANOTHER DOOR.

        Escalates exactly as Escape does: first call asks, second forces.
        """
        if not self._chat_running():
            return False
        if self._stop_requested:
            self._force_stop()
        else:
            self._stop_requested = True
        return True

    def _on_stop_answer(self, stop: bool | None) -> None:
        if not stop:
            return
        self._stop_requested = True
        self.notify(
            "Stopping… (Esc again to force, if it is not responding)", timeout=4
        )

    def action_clear_image(self) -> None:
        if self.pending_image:
            self.pending_image = None
            self.notify("Image removed", timeout=2)


    def _stage_image_path(self, path: Path) -> str | None:
        """Encode an image file and stage it for the model's NEXT message — the
        same channel `view_image` drains. Returns an error string, or None on
        success. The caller checks the vlm precondition first."""
        if not path.exists():
            return f"[error] no such file: {path}"
        if not path.is_file():
            return f"[error] not a file: {path}"
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            return f"[error] {path.suffix or 'no extension'} is not a supported image type"
        b64 = appsvc.load_image_file(self, path)
        if b64 is None:
            return f"[error] could not decode {path.name} as an image"
        self._pending_tool_images.append((str(path), b64))
        return None

    def _maybe_stage_shot(self, name: str, args: dict, result: str) -> str:
        """`chrome action=shot` writes a PNG and returns its path. When the model
        can see images, attach that PNG to the next message automatically so the
        model sees it without a second `view_image` call (the user: the shot should
        return the picture). A text-only ('llm') model cannot receive an image at
        all, so it keeps the path text unchanged."""
        if name != "chrome" or str(args.get("action") or "").lower() != "shot":
            return result
        if result.startswith("[error]") or self.model_type == "llm":
            return result
        from litetui import chrome_tool
        # Measured 2026-09-19 (convo b4c93292): the stuck model re-shot the
        # same viewport 16+ times, and every identical PNG was re-attached,
        # costing tokens while saying nothing. An unchanged picture is not new
        # evidence — the tool result already explains why, so keep the text
        # and skip the attach.
        if getattr(chrome_tool, "last_shot_identical", False):
            return result
        err = self._stage_image_path(chrome_tool.SHOT_DIR / "chrome-shot.png")
        if err:
            return f"{result}\n{err.replace('[error] ', '[error] chrome shot attach: ')}"
        return "Screenshot attached — it is in the next message; look there, not here."

    def _tool_view_image(self, args: dict) -> str:
        """Stage an image for the model to actually see. Never raises.

        Returns a short CONFIRMATION, not the image. See plugins/view_image.py
        for why returning the bytes here would show the model nothing.
        """
        raw = str(args.get("path") or "").strip().strip('"').strip("'")
        if not raw:
            return "[error] view_image: `path` is required (absolute path to an image file)"

        # State the vision precondition rather than letting the server 400.
        # LM Studio accepts images only when the model loads as type "vlm"; a
        # GGUF shipped without an mmproj projector loads as "llm" and rejects
        # the request with an HTTP 400 that says nothing about projectors.
        if self.model_type == "llm":
            return (
                f"[error] view_image: the loaded model ({self.model_id}) is type 'llm', "
                "not 'vlm' -- it has no vision projector (mmproj), so images cannot be "
                "sent to it at all. Load a vision build of the model first."
            )

        path = Path(raw)
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if not path.exists():
            return f"[error] view_image: no such file: {path}"
        if not path.is_file():
            return f"[error] view_image: not a file: {path}"
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            return (
                f"[error] view_image: {path.suffix or 'no extension'} is not a supported "
                "image type (png, jpg, jpeg, gif, webp, bmp)"
            )

        b64 = appsvc.load_image_file(self, path)
        if b64 is None:
            return f"[error] view_image: could not decode {path.name} as an image"

        self._pending_tool_images.append((str(path), b64))
        kb = len(b64) * 3 // 4 // 1024
        return (
            f"Attached {path.name} ({kb} KB encoded). It is in the next message -- "
            "look there, not here."
        )

    # ── Chat logic ───────────────────────────────────────────────

    @on(Input.Changed, "#message-input")
    def _skill_ac_changed(self, event: Input.Changed) -> None:
        self.sync_skill_autocomplete(event.value)
        self.query_one("PromptBox").sync_compact()

    def sync_skill_autocomplete(self, value: str) -> None:
        """Show the picker only while a bare slash NAME is being typed.

        The trigger is deliberately narrow: `/` plus name characters and
        nothing else. Once a space is typed the user is writing arguments, and
        a list that keeps reopening under an argument is noise.
        """
        ac = getattr(self, "_skill_ac", None)
        if ac is None:
            return
        text = value or ""
        # 🔴 The guard asks about the TRIGGER, never about the library. It used
        # to read `not self.skills`, so an empty skills library switched off
        # completion for every COMMAND as well — the app's own surface made
        # unreachable by the absence of an optional add-on. refilter's own
        # return already handles "nothing matched".
        if not text.startswith("/") or " " in text:
            ac.dismiss_list()
            return
        ac.refilter(self._completion_candidates(), text[1:])

    def _completion_candidates(self) -> list[Completion]:
        """Every slash name the picker can complete to, commands first.

        Commands are folded to ONE row per CommandEntry on its primary token.
        `plugins.commands` is keyed by every ALIAS — 41 keys over 27 entries
        today — so reading it directly offers /model twice and /new three times.

        Ordering reuses `plugins.palette_sort_key` rather than minting a second
        table. A hand-authored copy of an order is the drift class the derived
        palette already replaced, and it would silently misplace any command
        nobody remembered to add.

        A skill whose name a command already claims is DROPPED, because
        `_handle_command` resolves a bare name to a skill ONLY when no command
        matches. Offering it would advertise something Enter will never do.

        Rebuilt per keystroke on purpose: /skills can refresh the library
        mid-session (see the reload path), and a cached list would go stale
        exactly when someone had just added the skill they are now typing.
        """
        out: list[Completion] = []
        taken: set[str] = set()
        # Keyed by `tokens`, which is unique per entry and hashable — the dict
        # is what collapses the aliases.
        for entry in {e.tokens: e for e in self.plugins.commands.values()}.values():
            name = entry.tokens[0].lstrip("/")
            if not name or name.lower() in taken:
                continue
            taken.add(name.lower())
            out.append(Completion(
                name, entry.help, "command",
                (0,) + plugins_mod.palette_sort_key(entry.group, entry.order, name),
            ))
        for s in self.skills:
            if s.name.lower() in taken:
                continue
            taken.add(s.name.lower())
            out.append(Completion(
                s.name, s.description or "", "skill", (1, 0, 0, s.name.lower()),
            ))
        out.sort(key=lambda c: c.sort)
        return out

    def accept_skill_completion(self) -> None:
        """Take the highlighted name. Trailing space, because a skill can take
        arguments and the next keystroke should be one."""
        ac = getattr(self, "_skill_ac", None)
        name = ac.current() if ac else None
        if not name:
            return
        box = self.query_one("#message-input", Input)
        box.value = f"/{name} "
        box.cursor_position = len(box.value)
        ac.dismiss_list()

    @on(OptionList.OptionSelected, "#skill-ac-list")
    def _skill_ac_selected(self, event) -> None:
        """Click or Enter inside the list. The click has already moved the
        highlight, so this is the same act Tab performs."""
        ac = getattr(self, "_skill_ac", None)
        if ac is not None and event.option_index is not None:
            ac.options.highlighted = event.option_index
        self.accept_skill_completion()
        self.query_one("#message-input", Input).focus()
        self._refresh_prompt_controls()

    @on(Input.Submitted, "#message-input")
    def handle_submit(self, event: Input.Submitted) -> None:
        if restart_checkpoint.is_held(self):
            self._refuse_submit("restart-held", "Restart hold retains the draft; reconcile or release it explicitly")
            return
        value = event.value
        event.input.value = ""
        self._submit_text(value, alt_chord=False)

    def action_submit_alt(self) -> None:
        """ctrl+shift+enter — the OTHER end of the mid-turn mapping."""
        if restart_checkpoint.is_held(self):
            self._refuse_submit("restart-held", "Restart hold retains the draft; reconcile or release it explicitly")
            return
        inp = self.query_one("#message-input", Input)
        value = inp.value
        inp.value = ""
        self._submit_text(value, alt_chord=True)

    def _oversize_refusal(self, content) -> str | None:
        """A sentence when this ONE message cannot fit, else None.

        COMPACTION CANNOT HELP HERE, AND THAT IS THE WHOLE POINT. It
        summarises OLD history and KEEPS the recent tail, so a window filled
        by the newest message is a window it is required to preserve.
        Measured (T806 item 6): one 85,384-char message put the context at
        86.0% of 32,768; `_safe_tail` kept all four messages of that
        conversation, `head` was empty, and the compaction declined with
        'Nothing to compact - everything is already recent.' The next
        request then carries the same oversized message and the engine
        answers 400 context_length_exceeded.

            SO THE USER GETS A REASSURING 'Auto-compacting...' LINE, THEN AN
            UNRELATED-SOUNDING FAILURE, AND NOTHING NAMES THE REAL PROBLEM:
            THIS ONE MESSAGE DOES NOT FIT.

        ONE MESSAGE, NOT THE TOTAL. A total over budget is the ORDINARY case
        that trimming and compaction exist to fix; refusing on that would
        break every long conversation. Only the newest message alone is
        unfixable.

        NO SECOND NOTION OF 'USABLE': the reserve is the same
        `max_tokens_tools`/`max_tokens_chat` pair `TurnEngine.chat_request`
        sends, chosen the same way, and the estimate is the chars/4 this
        file already uses for `tokens_*_estimate` in the truncate record.

        REFUSES ONLY ON NUMBERS IT HAS. An unknown window returns None:
        guessing one would refuse a message that might have been fine.
        """
        if getattr(getattr(self, "backend", None), "owns_native_turns", False):
            return None
        window = getattr(self, "ctx_max", None)
        if not window or not getattr(self, "ctx_loaded", False):
            return None
        reserve = (self.settings.max_tokens_tools if self.tools_enabled
                   else self.settings.max_tokens_chat)
        usable = window - (reserve or 0)
        if usable <= 0:
            return None
        message = {"role": "user", "content": content}
        estimate = (self._msg_chars([message]) + 3) // 4
        if estimate <= usable:
            return None
        return (
            f"That message is about {estimate:,} tokens. The window is "
            f"{window:,} with {reserve:,} reserved for the reply, so "
            f"{usable:,} is the most one message can use. Compaction only "
            "summarises OLDER messages, so it cannot make room for this "
            "one - shorten it, or attach it as a file."
        )

    def _refuse_submit(self, reason: str, detail: str = "") -> None:
        """A submit that will not become a turn must SAY SO ON THE WIRE.

        🔴 A SILENT `return` IS WHY FOUR MEASURED RUNS TOLD ME NOTHING.
        `gui.prompt.submit` answers `{"accepted": true}` the moment the text is
        handed to `_submit_text`, and every early return below then dropped it
        with only a chat message -- which a headless host (LiteSuite's
        LiteTuiAdapter, my measurement driver) cannot see. From outside, a
        refused prompt and a slow turn are the same observation: nothing.

            AN ACCEPTANCE FOLLOWED BY A SILENT DROP IS WORSE THAN A REFUSAL.
            The host waits for a `turn_end` that is never coming.

        ⬜ `reason` is a STABLE CODE for a host to branch on; `detail` is prose
        for a human. The chat line is unchanged -- this adds a channel, it does
        not move one.
        """
        self._rpc_emit({"type": "submit_refused", "reason": reason,
                        "detail": detail})

    def _submit_text(self, value: str, alt_chord: bool, *, source="typed") -> None:
        # Keep the re-clickable path local to this submission, including queued
        # and interrupted turns; unrelated bubbles never share attachment state.
        if restart_checkpoint.is_held(self):
            self._refuse_submit("restart-held", "Restart hold blocks new input")
            return
        image_path: str | None = None
        text = value.strip()
        if not text and not self.pending_image:
            self._refuse_submit("empty", "nothing to send")
            return

        try:
            self.query_one("#message-input", PromptInput).push_history(text)
        except Exception:
            pass

        if text.startswith("/"):
            # T1043: who issued this command (a /goal records it as its origin,
            # seat_authority.command_origin). Scoped to this dispatch only.
            self._command_source = source
            try:
                self._handle_command(text)
            finally:
                self._command_source = None
            return

        if last_used.unchosen(self):
            if source == "typed":
                self.query_one("#message-input", PromptInput).value = value
            self._system(last_used.blank_words(self))
            self._refuse_submit("no-model", last_used.blank_words(self))
            return

        # Check if input names an image file (optionally followed by a prompt)
        image_b64 = self.pending_image
        if text and not image_b64:
            path, rest = self._split_image_path(text)
            if path is not None:
                image_b64 = appsvc.load_image_file(self, path)
                if image_b64:
                    text = rest  # keep the question; do not discard it
                    self.notify(f"Image loaded: {path.name}", timeout=2)
                else:
                    self._system(f"Could not read image: {path}")
                    self._refuse_submit("image_unreadable", str(path))
                    return
            elif self._looks_like_image_path(text):
                # Loud, because the silent version is what sent a bare path to
                # the model as TEXT: it cannot see the file, says so, and the
                # user reads that as the model being unable to view images.
                # The path itself, not the whole message: this branch can be
                # reached by a long input and echoing all of it back buried the
                # sentence that says what to do.
                head = text.splitlines()[0][:200] if text else ""
                self._system(
                    f"That looks like an image path but I could not open it:\n  {head}\n"
                    "Check the path exists. Quotes are fine; a question after the path is fine."
                )
                self._refuse_submit("image_path_unopenable", head)
                return

        has_image = image_b64 is not None
        # Spill the image to the convo so its "[Image attached]" can be re-clicked
        # later. The spill path never enters the API `content` (built from
        # `image_b64` below) or the transcript text — it only feeds the widget's
        # clickable affordance. A spill failure just means no re-click; the turn
        # still sends the image exactly as before.
        if has_image:
            image_path = self._spill_image_for_reclick(image_b64)
        # This is the moment a conversation earns its directory. Everything
        # before it — boot, the system prompt, a /model switch, an abandoned
        # /resume — leaves nothing on disk.
        # Materialization follows prompt admission.

        # Build API message content
        if image_b64 and text:
            content: str | list = [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                },
                {"type": "text", "text": text},
            ]
        elif image_b64:
            content = [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                },
                {"type": "text", "text": "Describe this image."},
            ]
        else:
            content = text

        # T827: the LAST moment nothing has been committed. Before this the
        # message is still only a local; after it, it is queued or streamed
        # and a refusal would have to undo state instead of declining.
        oversize = self._oversize_refusal(content)
        if oversize is not None:
            self._system(oversize)
            self._refuse_submit("message_over_budget", oversize)
            return
        if source == "typed":
            last_used.record(self, sending=True)

        profile = seat_authority.seat_profile(self)
        claude_metadata = {}
        if getattr(self.backend, "owns_native_turns", False):
            from litetui.claude_turn import (
                UncertainDelivery,
                hold_input,
                inline_images,
                prepare_input,
            )
            try:
                content, saved = inline_images(self, content, image_path)
                if saved:
                    image_path = image_path or saved[0]
                    if not self.tools_enabled:
                        self._system("Claude sees an attached image only by opening its file, and tools are off; turn them on to let it look.")
                claude_metadata = prepare_input(self, content, profile, source,
                    getattr(self, "_gui_next_operation_id", None) if source == "rpc" else None)
            except UncertainDelivery as exc:
                hold_input(self, {"content": content, "text": text, "tool_profile": profile,
                    "source": source, "operation_id": getattr(self, "_gui_next_operation_id", None)
                    if source == "rpc" else None}, exc)
                self.pending_image = None
                self._refuse_submit("claude_admission", str(exc))
                return
            except (ValueError, TypeError, OSError, RuntimeError) as exc:
                self._system(str(exc))
                self._refuse_submit("claude_admission", str(exc))
                return
        self.pending_image = None
        correlation = {"operation_id": getattr(self, "_gui_next_operation_id", None)} if source == "rpc" else {}
        correlation.update(claude_metadata)
        from litetui import engine_autostart
        declined = engine_autostart.declined_words(self, source)
        if declined:
            # T1338: the last start failed for a reason these same settings will repeat.
            engine_autostart.decline(self, {"content": content, "text": text}, declined)
            return
        if engine_autostart.should_hold(self, source):
            # T1311 (Ryan: "Send auto-starts"): nothing is serving, so a person's send
            # starts the chosen engine and goes once it has loaded. Same queue as below.
            bubble = self._user_bubble(text, has_image, queued=True, image_path=image_path)
            engine_autostart.hold(self, {"content": content, "text": text, "bubble": bubble,
                                         "tool_profile": profile, "source": source, **correlation})
            return
        if getattr(self, "_mcp_maintenance", False):
            # Do not start a turn while MCP maintenance is reconnecting servers:
            # queue the input (never lose it) — _flush_pending_input resends it
            # once maintenance clears. Same queue path as a busy chat group.
            bubble = self._user_bubble(text, has_image, queued=True, image_path=image_path)
            self._pending_input.append(
                {"content": content, "text": text, "bubble": bubble,
                 "tool_profile": profile, "source": source, **correlation})
            self.notify("Queued — sends after MCP maintenance", timeout=3)
            return
        if self._chat_running():
            act = midturn_action(self.settings.enter_interrupts, alt_chord)
            if act == "queue":
                bubble = self._user_bubble(text, has_image, queued=True, image_path=image_path)
                self._pending_input.append(
                    {"content": content, "text": text, "bubble": bubble,
                     "tool_profile": profile, "source": "rpc" if source == "rpc" else "queued", **correlation}
                )
                self.notify("Queued for Codex" if hasattr(self.backend, "app_server") else "Queued — sends when this turn ends", timeout=3)
                return
            # Interrupt: soft stop — the existing stop path keeps the partial
            # reply and discards unanswered tool calls, which is what protects
            # the tool_call_id pairing. The message goes to the FRONT so the
            # flush sends it before anything queued behind it.
            self._user_bubble(text, has_image, image_path=image_path)
            # Also a prompt submit: the reader pressed send, their message is
            # queued to go next, and the bubble they just made is worth showing
            # them. Same clause as the normal path below (T706).
            self._scroll_down(reader_acted=True)
            self._pending_input.insert(
                0, {"content": content, "text": text, "tool_profile": profile, "source": "rpc" if source == "rpc" else "interrupted", **correlation}
            )
            self._stop_requested = True
            self.notify("Interrupting — your message sends next", timeout=3)
            return
        self._user_bubble(text, has_image, image_path=image_path)
        # The reader pressed send: their own action, at the bottom by their own
        # choice. The one call that bypasses the follow check, and it RE-ENGAGES
        # the lock for the turn that follows (T706).
        self._scroll_down(reader_acted=True)
        hook_host.start_prompt(self, {"content": content, "tool_profile": profile, "source": source, **correlation})

    def _effective_request_overrides(self):
        overrides = dict(self.backend.request_overrides(self.model_id))
        max_tokens = getattr(getattr(self, '_launch_options', None), 'max_tokens', None)
        if max_tokens is not None:
            overrides['max_tokens'] = max_tokens
        level = getattr(self, '_cli_effective_thinking', None)
        if level is not None:
            from litetui.thinking_capabilities import thinking_capabilities
            if level not in thinking_capabilities(self)['levels']:
                raise llm_backend.BackendError('Invocation thinking level is unsupported by the current model; choose a supported level before sending.')
        if level == 'default':
            overrides.pop('reasoning_effort', None)
        elif level is not None:
            overrides['reasoning_effort'] = level
        return overrides

    def _headless_model_decision(self) -> tuple[str, str | None, str]:
        """What a `--rpc` child may do about the model, without loading one.

        🔴 LM STUDIO JIT-LOADS WHATEVER A CHAT REQUEST NAMES, and that is a
        DELIBERATE convenience for a person at a keyboard — `_chat_ready_sync`
        says so and names D2/D11. Headless is the opposite case: a consult
        panel spawns these children, nobody is present, and a cold model id
        silently takes ~18 GB of a GPU someone else is using. Measured
        2026-09-10: six probe children put a second 27B beside the one the user
        was running, and nothing in the RPC output said a load had happened —
        `ready` looks identical either way.

        Returns (action, model, message):
          ("ok",        id,   "")   the selection is resident; proceed
          ("substitute", id,  why)  ANOTHER is resident; use it, say which
          ("refuse",    None, why)  NOTHING is resident; answer nothing

        🔴 T642 — "SEVERAL LOADED" IS A SUBSTITUTE, NOT A REFUSAL, AND THAT
        REVERSES WHAT THIS RETURNED. It used to refuse unless EXACTLY ONE other
        model was resident, reasoning that choosing among several is "picking one
        on the user's behalf". A tester's fresh thread then refused its first
        prompt with TWO models sitting in VRAM, which inverts the user's standing
        rule: "when a model is already loaded, USE THAT ONE." The hazard that
        reasoning named is real, so the choice is a STATED tie-break in
        `model_residency.substitute_main_model` plus a note saying what was used
        — not silence. Refuse now means one thing: nothing at all is loaded.

        ⚠️ READ-ONLY, like the seam it guards. A question about state must
        not change it — the same law `_ensure_chat_ready` is written under.
        """
        ask = getattr(self.backend, "loaded_models", None)
        if ask is None:
            # A backend with no opinion (llama.cpp will not JIT-load at all,
            # by law; doubles predate the seam). Never AttributeError mid-turn.
            return ("ok", self.model_id, "")
        try:
            resident = [m for m in ask() if m]
        except Exception as exc:  # noqa: BLE001 - ANY failure to read the
            # loaded set means we cannot prove a request is safe, so refuse.
            why = (
                f"cannot tell which models are loaded ({exc}); refusing rather "
                f"than sending a request that might load one"
            )
            return ("refuse", None, why)
        explicit = getattr(self, '_cli_initial_model', None)
        if explicit:
            if explicit not in resident:
                return ('refuse', None, f'Explicit model {explicit!r} is not loaded; no fallback is permitted.')
            if explicit != self.model_id:
                return ('substitute', explicit, 'Applying explicit launch model.')
        want = self.model_id
        if want and want in resident:
            return ("ok", want, "")

        settings = getattr(self, "settings", None)
        chosen = model_residency.substitute_main_model(
            set(resident),
            want=want,
            subagent_model=getattr(settings, "subagent_model", None),
            tool_summary_model=getattr(settings, "tool_summary_model", None),
            default_model=getattr(settings, "default_model", None),
        )
        names = ", ".join(sorted(resident)) or "(none)"
        if chosen is not None:
            why = (
                f"asked for {want!r}, not loaded; using {chosen!r}. "
                f"Loaded: {names}."
            )
            return ("substitute", chosen, why)
        why = (
            f"asked for {want!r}; loaded: {names}. A headless child does not "
            f"load models — load one in LM Studio, or pass --model naming one "
            f"that is loaded."
        )
        return ("refuse", None, why)


    def _validate_owned_execution(self, *, chat_effort: bool = True) -> None:
        if getattr(self, '_agent_session', None) is not None:
            authority = self._agent_session.authority
            if getattr(self.backend, 'name', None) != authority.backend:
                raise llm_backend.BackendError('Selected backend disagrees with owned agent authority')
            if authority.model is None:
                raise llm_backend.BackendError(_no_model_words(authority.backend))
            if not self.model_id:
                raise llm_backend.BackendError(
                    f'Nothing is serving on {authority.backend}: saved model {authority.model!r} is not loaded. '
                    f'Start its engine (/engine start) or choose a model with /model.')
            if not chat_effort:
                # Compaction requests carry compact_thinking_level, never the chat
                # override, so a chat effort that cannot be sent must not stop it.
                if self.model_id != authority.model:
                    raise llm_backend.BackendError(LiteTUI._model_disagrees_words(self, authority.model))
                return
            if authority.backend == 'claude':
                from litetui.claude_turn import effort_for
                from types import SimpleNamespace
                expected = SimpleNamespace(backend=self.backend, model_id=authority.model,
                    thinking_level=authority.thinking_level,
                    settings=SimpleNamespace(model_infer_overrides={}))
                expected_wire, actual_wire = effort_for(expected), effort_for(self)
            else:
                builder = getattr(self, '_effective_request_overrides', None)
                overrides = builder() if builder is not None else {}
                effective_level = overrides.get('reasoning_effort') or getattr(self, '_thinking_level', None)
                from litetui.turn_engine import TurnEngine
                graded = getattr(getattr(self, 'settings', None), 'lmstudio_graded_thinking_models', ())
                expected_wire = TurnEngine.resolve_reasoning_effort(authority.thinking_level,
                    authority.backend, authority.model, graded)
                actual_wire = TurnEngine.resolve_reasoning_effort(effective_level,
                    authority.backend, authority.model, graded)
            if actual_wire != expected_wire:
                raise llm_backend.BackendError('Effective request effort disagrees with owned agent authority')
            if self.model_id != authority.model:
                raise llm_backend.BackendError(LiteTUI._model_disagrees_words(self, authority.model))

    def _model_disagrees_words(self, chosen) -> str:
        """Why a send is refused when the model it would reach is not the agent's chosen one.

        On an engine backend this is the ordinary state between a /model pick and the load: /model
        chose (and published) the next model while the engine still serves the old one. Say that and
        the command that loads it; the request still never goes to a model that is not the chosen one.
        """
        if getattr(getattr(self, "backend", None), "name", "") in llm_backend.ENGINE_BACKENDS and getattr(self, "model_id", ""):
            return (f"{chosen} is chosen but not loaded: the engine still serves {self.model_id}. "
                    f"/engine restart loads {chosen}.")
        return 'Selected model disagrees with owned agent authority'

    async def _spawned_worker_refusal(self, model, timeout: float | None = None) -> str | None:
        """T0408-I: why a worker THIS launch spawned must not send a request naming
        `model` right now, or None. One read-only state question, never a load.

        Keyed on the launch marker, not on the conversation: a person who resumes
        a spawned seat's conversation by hand keeps the behaviour they had.
        """
        if not (getattr(self, '_spawned_marker', False)
                and getattr(getattr(self, 'seat', None), 'tier', None) == 'worker'):
            return None
        from litetui import subagent_local
        ask = asyncio.to_thread(subagent_local.seat_refusal, self.backend, model)
        try:
            return await (ask if timeout is None else asyncio.wait_for(ask, timeout))
        except asyncio.TimeoutError:
            return (f'{model!r} could not be confirmed loaded within {timeout:g}s. A spawned worker '
                    'never sends a request that could load a model: loading needs approval.')

    async def _ensure_chat_ready(self, *, timeout: float | None = None) -> None:
        """Ask, in plain words, whether model_id can serve a turn RIGHT NOW.

        D2/D11: the router answers `400 model is not loaded` for four different
        situations — unloaded but in the preset, absent from the preset, no
        model named at all, and still loading — and app.py rendered whichever
        one it got verbatim into the message. The backend seam tells them
        apart, and WAITS OUT a load already in flight rather than telling
        someone to /load a model that is loading.

        🔴 A PRE-FLIGHT QUERY, NOT A 400 HANDLER. It runs BEFORE create() and
        inspects no status code anywhere, which is why it cannot swallow the
        unload-400 that D3 depends on surfacing (llm_backend `_apply_sync`,
        guarded by test_the_unload_400_is_still_not_swallowed). Do not
        "simplify" this into an except clause around create() — that is the
        exact shape that guard was planted to catch.

        `timeout` bounds the wait for callers that are not a user's turn. See
        COMPACT_READY_TIMEOUT_S. Cancelling the wait does NOT kill the seam's
        worker thread — Python cannot — so it keeps polling to its own ceiling
        and its result is discarded. Harmless: the seam is read-only by law
        (a question about state must not change it) and starts no load.

        A backend without the method carries on. app.py takes whatever
        `make_backend` returns, and plugins and test doubles predate the seam;
        a missing capability must mean "no opinion", never AttributeError
        mid-turn.
        """
        if getattr(self, '_agent_session', None) is not None:
            if self._agent_session.authority.model is None:
                raise llm_backend.BackendError('Choose a model with /model before sending; agent model is not chosen')
            if not await self._register_owned_startup():
                raise llm_backend.BackendError(self._owned_launch_error)
        if getattr(self, "_startup_resume_error", None):
            raise llm_backend.BackendError(self._startup_resume_error)
        if getattr(self, "_resume_backend_error", None):
            raise llm_backend.BackendError(self._resume_backend_error)
        if getattr(self, "_resume_connection_error", None):
            raise llm_backend.BackendError(self._resume_connection_error)
        if getattr(self, '_agent_session', None) is not None:
            LiteTUI._validate_owned_execution(self)
            loaded = {r.key for r in getattr(self, 'model_rows', {}).values() if r.loaded}
            if loaded and self._agent_session.authority.model not in loaded:
                raise llm_backend.BackendError('Selected agent model is not loaded; no identity fallback is permitted')
            # T0408-I: `loaded` above is the listing from connect, so it cannot see a
            # model the server has unloaded since, and an empty listing passed. A
            # spawned worker asks the server again, read-only, before every request.
            # The question spends the caller's bound; it does not add to it.
            asked_at = time.monotonic()
            why = await LiteTUI._spawned_worker_refusal(self, self._agent_session.authority.model, timeout)
            if why:
                raise llm_backend.BackendError(why)
            if timeout is not None:
                timeout = max(0.0, timeout - (time.monotonic() - asked_at))
        # T594: the headless gate runs FIRST, because refusing has to happen
        # before anything that could name a cold id reaches LM Studio.
        if getattr(self, "_rpc", False):   # doubles predate this seam
            action, model, why = self._headless_model_decision()
            if (action == "substitute" and getattr(self, '_agent_session', None) is not None):
                action, model, why = 'refuse', None, 'Selected agent model is not loaded; no identity fallback is permitted'
            if action == "refuse":
                self._rpc_emit({"type": "error", "kind": "model_not_loaded",
                                "message": why})
                raise llm_backend.BackendError(f"model not loaded — {why}")
            if action == "substitute" and model:
                self.model_id = model
        ask = getattr(self.backend, "ensure_chat_ready", None)
        if ask is None:
            return
        if not self.model_id:
            # 🔴 NOTHING TO ASK ABOUT, AND A WORKING PATH TO PROTECT. With no
            # selection both _stream and _compact send the sentinel
            # `self.model_id or "local-model"` and let the server resolve it —
            # which is how a single-model LM Studio serves a user who never
            # picked anything. The seam answers "no model is selected" here,
            # correctly for a caller with no fallback and wrongly for this one:
            # obeying it would refuse turns that work today.
            #
            # This cost 12 existing tests to notice. Asking about a model the
            # request is not going to name is a question about the wrong thing.
            return

        async def _probe() -> None:
            try:
                await ask(self.model_id)
            except llm_backend.BackendError:
                # A DEFINITIVE no, in words written for a human. Refuse.
                raise
            except Exception:
                # 🔴 THE PROBE FAILED, NOT THE MODEL — carry on and let the
                # real request produce its own error.
                #
                # A DIAGNOSTIC MUST NOT BECOME A GATE. This is additive: it
                # exists to turn ONE confusing 400 into plain words. If it
                # cannot answer — server unreachable, a listing shape a newer
                # build changed, any bug in the probe itself — then we have no
                # information, and blocking a turn on no information converts a
                # working setup into a broken one and hides the real error
                # behind a new failure mode of our own making.
                #
                # Caught in the wild by 12 existing tests (compaction UI, wake
                # after compact) that stub the CLIENT and leave a real backend
                # with nothing listening: every one of them stopped compacting.
                # They were right, and this is why the blanket catch is correct
                # rather than convenient.
                return

        if timeout is None:
            await _probe()
            return
        try:
            await asyncio.wait_for(_probe(), timeout)
        except asyncio.TimeoutError:
            # Only reachable from wait_for: _probe swallows everything except
            # a BackendError, so a TimeoutError here is OUR bound expiring and
            # never a socket timeout inside the probe.
            raise llm_backend.BackendError(
                f"{self.model_id!r} is still loading — skipped rather than "
                f"holding the app for it. It will be retried."
            ) from None

    def _stub_refused_media(self) -> int:
        """Replace image parts in history with a text stub. Returns the count.

        THE SECOND HALF OF THE USER'S view_image REPORT (T824). The engine 400s,
        and the part STAYS in `self.conversation`, so `_request_messages`
        re-sends it on the next turn, and the next, and every one after.
        ONE refusal became a conversation that could never answer again.

            A FAILED REQUEST IS AN EVENT; A POISONED HISTORY IS A STATE.
            Reporting the first without clearing the second leaves the user
            reading an accurate message beside a thread that stays broken.

        A TEXT STUB, NOT A DELETION: the transcript still shows an image was
        offered. An attachment that silently vanishes is how someone concludes
        the app never received it.

        🔴 AND IT IS WRITTEN DOWN, WHICH THE FIRST VERSION OF THIS DID NOT DO.
        Mutating `self.conversation` fixes the process that is running and
        NOTHING ELSE: the store is append-only, so the image is still in
        `convo.jsonl` and `/resume` replays it straight back. Measured on this
        build -- in memory 1 -> 0, on disk 1 -> 1 -- so the thread came back
        poisoned and the next turn 400'd again, which is the bug this function
        exists to end.

            A FIX HELD ONLY IN MEMORY IS A FIX WITH A LIFETIME. `_append` is
            the choke point for that exact reason and this write had no
            equivalent; `_edit` is it, already used by `_append_to_system`,
            and it records ONE message rather than snapshotting the file.
        """
        stubbed = 0
        for index, message in enumerate(self.conversation):
            content = message.get("content")
            if not isinstance(content, list):
                continue
            parts = []
            found = False
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    found = True
                    stubbed += 1
                    parts.append({
                        "type": "text",
                        "text": "[image removed: this engine has no vision]",
                    })
                else:
                    parts.append(part)
            if found:
                message["content"] = parts
                self._edit(index, "media refused: vision disabled")
        return stubbed

    def _emit_compaction(self, reason: str, *, tokens_before=None,
                         tokens_after=None, tokens_before_exact=False,
                         tokens_after_exact=False, messages_dropped=0,
                         messages_summarised=0, kept_recent=0) -> None:
        """One door for the `compaction` rpc event (T825).

        THE COMPACTION WAS INVISIBLE TO EVERY HOST. `_compact` said what it
        did with `_system` lines and nothing else, so LiteSuite's Frontier
        Chat could not show the user a compaction, a decline, or a failure --
        which is his own question, 'why is it not compacting'.

        I MET THAT BLINDNESS AS A MEASURER BEFORE IT WAS A CARD: four runs
        watched for a `turn_end` the compaction never sends, and their
        silence read as 'it did not fire' when it is silence either way.
        AN INSTRUMENT SILENT ON BOTH OUTCOMES CANNOT REPORT EITHER.

        TWO EXACTNESS FLAGS, NOT ONE (ruling 0dcd7777). `tokens_before` is
        the engine's own count from the last usage payload; `tokens_after`
        cannot be -- the post-compaction total is not known until the NEXT
        request returns, so only a chars/4 estimate exists, and its own
        method string says it excludes request tools and the live store.
        One bool over two numbers of different provenance would either
        mislabel one or drop the qualifier from both; the renderer marks
        each figure on its own.

        `messages_summarised` IS NOT DERIVABLE FROM `messages_dropped`, and
        that is why it is sent. A failed compact produces no summary while
        dropping nothing, and deriving would dress that failure as a
        completed compaction. 0 is a real answer.
        """
        self._rpc_emit({
            "type": "compaction",
            "reason": reason,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "tokens_before_exact": bool(tokens_before_exact),
            "tokens_after_exact": bool(tokens_after_exact),
            "messages_dropped": messages_dropped,
            "messages_summarised": messages_summarised,
            "kept_recent": kept_recent,
        })

    def _emit_turn_end(self, stop_reason: str, tps: float | None,
                       tps_source: str | None = None, **extra) -> None:
        """One door for `turn_end`, so the event and the stop line agree.

        🔴 THE SETTLED tok/s REACHED THE TUI AND NOTHING ELSE (T806).
        `_settle_turn_stop_line` renders it into the terminal widget
        (`turnstats.py:73`, `" · {final_tps:.1f} tok/s"`), and every
        `turn_end` carried only a stopReason -- so a HEADLESS host could not
        read the one number the turn exists to produce. Item 6 asks for the
        engine's rate through LiteTUI; without this there is no wire to read
        it off.

            THE USER: *"66toks is less than lmstudio etc"* / *"whole point is a
            toks improvement"*. A figure only a human eye can reach cannot
            answer that question.

        ⬜ A HELPER RATHER THAN EIGHT EDITS, BECAUSE THE INVARIANT IS
        STRUCTURAL. `_stream` ends in eight places; a ninth added later must
        not be able to forget the rate. One door means the event and the line
        are two renderings of ONE value, which is this repo's own rule about
        two counts of one thing that must agree.

        ⬜ None IS PUBLISHED AS None, NOT DROPPED. A cancelled turn, a turn
        that produced no tokens, and a backend that publishes no rate are all
        "no figure" -- and a host that sees the key absent cannot tell those
        from a version that never sent it.
        """
        self._now_turn_active_at = None
        self._paint_now()
        self._rpc_emit({"type": "turn_end", "stopReason": stop_reason,
                        "tps": tps, "tpsSource": tps_source, **extra})

    async def _await_mcp_maintenance(self) -> None:
        """Block a turn while an MCP reconcile is in flight, then let it proceed.

        Awaits IN the calling worker (not a detached timer) so a parent wake
        that awaits _stream completes only when the turn ACTUALLY runs. Raises
        TurnDeferred — never returns silently — when the turn must be dropped,
        so a caller cannot read a deferral as a completed turn and finish a
        receipt for a turn that never ran.
        """
        from litetui.turn_deferral import TurnDeferred
        if getattr(self, "_mcp_dispatch_blocked", None):
            # A prior reconcile left the dispatch map stale (its rebuild failed).
            # Block every turn until a later reconcile rebuilds it successfully —
            # never run over a map that no longer matches the servers.
            raise TurnDeferred("mcp dispatch map is stale; blocked until rebuild succeeds")
        if not getattr(self, "_mcp_maintenance", False):
            return
        # Identity captured ONCE. The turn that resumes must be the SAME turn
        # (conversation + backend binding) that entered, and must not resume
        # into a stop/quit raised during the wait. Re-reading convo each pass —
        # the e942e60 bug — compared it against itself and never saw a switch.
        convo0 = self.convo_id
        backend0 = self.backend
        stop0 = self._stop_requested
        while getattr(self, "_mcp_maintenance", False):
            # The Event is re-read every pass: a second reconcile may have begun
            # with a fresh (cleared) Event after the first one completed.
            done = getattr(self, "_mcp_maintenance_done", None)
            if done is None or done.is_set():
                # Flag says maintaining but there is no fresh signal to await
                # (missing, or already fired and not replaced). Awaiting a set
                # Event busy-spins; proceeding runs the turn mid-maintenance
                # (fail-open, the e942e60 `break`). Defer instead of either.
                raise TurnDeferred(
                    "mcp maintenance active without a pending completion signal")
            await done.wait()
            if (getattr(self, "_gui_quitting", False)
                    or self.convo_id != convo0
                    or self.backend is not backend0
                    or self._stop_requested != stop0):
                # Quit / conversation switched / backend rebound / stopped
                # during the wait: the turn we were asked to run no longer
                # exists. Defer (typed) — never normal-return.
                raise TurnDeferred("turn context changed during mcp maintenance")
        if getattr(self, "_mcp_dispatch_blocked", None):
            # Woke because the reconcile settled, but its dispatch rebuild
            # failed: defer rather than run this turn over a stale map.
            raise TurnDeferred("mcp dispatch map is stale after reconcile; blocked until rebuild succeeds")

    @work(exclusive=True, group="chat")
    async def _stream(self, *, restart_maintenance=None) -> None:
        """Agent loop: stream a turn; if the model called tools, execute them,
        feed results back, and stream again until a plain answer arrives."""
        # 🔴 COMMON MCP-MAINTENANCE GATE. The one point EVERY turn passes through,
        # whatever launched it (typed, queued, RPC, inbox wake, a direct call).
        # The gate raises TurnDeferred (typed, testable without a live turn); we
        # catch it HERE and return the STREAM_DEFERRED sentinel rather than let
        # it escape the worker — @work is exit_on_error=True, so a raised
        # exception would crash the TUI. The sentinel ends the worker SUCCESS
        # (on_worker_state_changed then flushes/retries) and lets a parent wake
        # tell "deferred" from "ran" without finishing a turn that never began.
        # Preserve native authority refusal before consulting hold state, and
        # recheck below after the awaited maintenance boundary.
        if getattr(self, '_agent_session', None) is not None:
            try:
                LiteTUI._validate_owned_execution(self)
            except (ValueError, OSError, llm_backend.BackendError) as exc:
                self._system(str(exc))
                from litetui.turn_deferral import STREAM_REFUSED
                return STREAM_REFUSED  # T0483-A: refused, not run
        from litetui.turn_deferral import STREAM_DEFERRED, TurnDeferred
        try:
            if (restart_checkpoint.is_held(self)
                    and not restart_checkpoint.maintenance_permitted(self, restart_maintenance)):
                raise TurnDeferred("restart checkpoint hold")
            await self._await_mcp_maintenance()
            if (restart_checkpoint.is_held(self)
                    and not restart_checkpoint.maintenance_permitted(self, restart_maintenance)):
                raise TurnDeferred("restart checkpoint hold")
        except TurnDeferred:
            return STREAM_DEFERRED
        if getattr(self, '_agent_session', None) is not None:
            try:
                LiteTUI._validate_owned_execution(self)
            except (ValueError, OSError, llm_backend.BackendError) as exc:
                self._system(str(exc))
                from litetui.turn_deferral import STREAM_REFUSED
                return STREAM_REFUSED  # T0483-A: refused, not run
        if getattr(self.backend, "owns_native_turns", False):
            from litetui.claude_turn import stream_turn
            await stream_turn(self)
            return
        # Stamp before setup/probing: waiting for the turn's first request is
        # part of the turn, not free time before it.
        turn_started_at = time.monotonic()
        self._active_turn_started_at = turn_started_at
        self._active_turn_widget = None
        self._active_turn_tps = None
        self._turn_stop_line_settled = False
        self._stop_requested = False
        # Cleared with the flag it explains. A reason that outlived its turn
        # would attribute THIS turn's ending to the last turn's cause.
        self._stop_reason = None
        self._stop_cause = None
        # A turn is starting, so nothing is abandoned any more. Cleared HERE
        # rather than where the ping reads it: a mark that only ever latched
        # would kill loop mode for the rest of the session after one Esc.
        self._turn_abandoned = False
        self._interrupted_compact_resume = None
        self.self_compaction.pending = None
        if (self.conversation and self.conversation[-1].get("role") == "user"
                and self.conversation[-1].get("content") != self._ordinary_prompt_text("wake-after-compact")):
            self.self_compaction.progress()
        # 🔴 RE-READ THE WINDOW AT TURN START, NOT ONLY AT TURN END.
        #
        # The end-of-turn resync was wired into ONE of the loop's exits (the
        # plain-answer branch). A turn that ends by being stopped, or by hitting
        # the tool-iteration cap, skipped it — so a window read while the model
        # was unloaded stayed at the model's CEILING for the rest of the
        # session. The footer then shows "262,144 max" while the model is
        # serving 120,064, and _maybe_autocompact refuses to divide by a
        # ceiling, which means AUTO-COMPACT NEVER FIRES.
        #
        # Turn start has no such branches: every turn passes through here. It is
        # also the right moment — LM Studio JIT-loads on the previous turn's
        # first request, so by now the real window exists to be read.
        self._resync_ctx_if_stale()
        self._rpc_emit({"type": "turn_start", "model": self.model_id, "thinking_level": self.thinking_level})
        # One clock and one final generation rate span the WHOLE agent turn,
        # including all tool rounds. The footer intentionally retains its last
        # rate; this local starts empty so a no-rate turn cannot reuse it.
        final_turn_tps: float | None = None
        # 🔴 WHICH CLOCK PRODUCED THE FIGURE, PUBLISHED BESIDE IT (T806).
        # `TpsState.final` prefers the engine's `timings.predicted_per_second`
        # and otherwise divides the server's token count by the CLIENT's wall
        # clock -- and BOTH land in `final_turn_tps`, so the number alone cannot
        # say which. Measuring NInfer, that ambiguity had to be resolved by
        # arithmetic on two figures (implied elapsed vs. an observed stream
        # window) to argue the 155.0 could not be a client clock, because a
        # client clock would have had to prefill 6471 tokens in 0.097s.
        #
        #     A MEASUREMENT WHOSE INSTRUMENT IS UNKNOWN CANNOT BE COMPARED
        #     ACROSS ENGINES, and comparing across engines is the whole point
        #     of the number (the user: *"66toks is less than lmstudio etc"*).
        #
        # ⬜ "engine" | "client" | None. None means no figure at all, so there
        # was no clock to name.
        final_turn_tps_source: str | None = None
        terminal_widget: AssistantMessage | None = None
        compact_due = False
        # T1460 (Pi): ONE compact-and-retry recovery per turn — the overflow,
        # guard-clamped-length and early-length doors all share this latch, so a
        # turn that recovers twice ends through the ordinary error path instead
        # of ping-ponging with the window.
        overflow_recovered = False
        self_compact_request = None
        stopped_early = False
        native_loop = hasattr(self.backend, "app_server")
        if native_loop:
            self.tps = None
        # OAuth tools run only AFTER a whole stream succeeds. Native turns may
        # already have effects mid-stream, so never replay those. Typed turns
        # retain live RPC output; unattended panes stay live but RPC drafts wait.
        recover_request = (self.backend.name == "codex" and not native_loop
                           and getattr(self, "_hook_source", None) in tool_policy.UNATTENDED_SOURCES)
        retry_budget = model_transport.CodexRequestRetry() if recover_request else None
        retry_kwargs = None
        auto_continues = 0      # thinking-only rounds answered with a continue, in a row
        from litetui import repeat_guard
        watch_repeats = (not native_loop and self.backend.name in repeat_guard.BACKENDS
                         and getattr(self.settings, "retry_repeating_reply", True))
        repeat_dropped = False  # one retry; a second loop in a row runs on as it always did
        _iteration = 0
        while _iteration < self.settings.tool_iterations:
            # /pause: THE WHOLE LOOP HOLDS HERE. the user, 2026-09-18: "the entire
            # agent loop wrapped in a if not paused statement ... that i can
            # toggle with /pause". One gate covers every model round AND a
            # turn's first round, so a turn started while paused - typed,
            # mail, scheduled - waits before its first call; tools already
            # running finish, the next request does not go out. Esc still
            # ends it: the wait wakes on _stop_requested and the check below
            # takes it. Polled, not an Event: nothing to arm or forget.
            while self.paused and not self._stop_requested:
                await asyncio.sleep(0.25)
            if self._stop_requested:
                # NOT the iteration cap. Reaching the bottom of this function
                # prints "reached N tool iterations — raise it in /settings",
                # so an early break that falls through explains itself with a
                # limit that was never hit and sends the user to change a
                # setting that had nothing to do with it.
                stopped_early = True
                break
            if _iteration and retry_kwargs is None and self._autocompact_due() is not None:
                # THE BUDGET IS SPENT INSIDE A TURN, SO IT MUST BE CHECKED
                # INSIDE ONE. Both _maybe_autocompact calls below sit at
                # `return` statements, so a turn that keeps calling tools
                # never reaches either and the window sails past the
                # threshold — watched live going 80 -> 84 -> 87%. With
                # tool_iterations at 100 a single turn can eat the lot.
                #
                # We only TEST here. Starting the compaction from inside
                # this worker would cancel this worker: _compact is
                # exclusive in the same "chat" group as _stream. So break
                # and schedule it for after we exit; its one-shot
                # continuation then resumes this interrupted task.
                #
                # `_iteration and` skips iteration 0 deliberately: nothing
                # has been spent yet on this turn, and a turn STARTED by
                # the post-compact wake must be allowed to do real work
                # before it may compact again, or the two ping-pong.
                compact_due = True
                break
            # ETA learning is per model request; the visible elapsed clock is
            # per user turn. Keep both stamps so tool execution between rounds
            # cannot pollute the prompt-evaluation sample.
            request_started_at = time.monotonic()
            request_usage = None
            widget = self._assistant_bubble()
            terminal_widget = widget
            self._active_turn_widget = widget
            self._elapsed.start(widget.body, started_at=turn_started_at)
            # One render and one scroll per frame for this round's answer.
            from litetui.stream_sink import StreamSink
            sink = StreamSink(self, widget)
            from litetui.recap import RecapStream
            recap_stream = RecapStream()
            recap = None
            self._eta.clear_prefill()  # NInfer prefill %, this request only
            thinking: ThinkingBlock | None = None
            text_full = ""
            reasoning = ""
            tool_acc: dict[int, dict] = {}
            finish_reason = None    # why the reply ended; "length" = cut at the output limit
            provider_metadata = None
            tool_msgs: dict[int, ToolMessage] = {}

            request_messages = self._request_messages()
            # PROMPT ASSEMBLY IS THE EVENT. This is where the conversation and
            # the live store are folded into the thing the model actually
            # reads, and it is the last moment before the turn is committed.
            self._glassbox(
                "context", 1.0, f"{len(request_messages)} messages", discrete=True
            )
            effort_scale = await asyncio.to_thread(getattr(self, "_effort_scale_now", lambda: None))
            kwargs = TurnEngine.chat_request(
                model_id=self.model_id,
                messages=request_messages,
                tools_enabled=self.tools_enabled,
                max_tokens_tools=self.settings.max_tokens_tools,
                max_tokens_chat=self.settings.max_tokens_chat,
                request_overrides=self._effective_request_overrides(),
                thinking_level=self.thinking_level,
                tools=self._remember_chat_tools(),  # advertised even when OFF — see turn_engine
                backend_name=self.backend.name,
                graded_thinking_models=self.settings.lmstudio_graded_thinking_models,
                thinking_budget=TurnEngine.thinking_budget_for(self.settings, self.backend.name),
                # The floor is CHAT ONLY (a compaction with a 25000-token hold would crawl) — see compact_request.
                thinking_floor=TurnEngine.thinking_floor_for(self.settings, self.backend.name),
                effort_scale=effort_scale,
            )
            # The chat template prints the effort in the FIRST lines of the prompt ("Reasoning Effort: 50"), so a request with a
            # different effort re-reads the whole prompt. A compaction on NInfer must send this exact value.
            from litetui.turn_engine import chat_effort
            self._last_chat_effort, self._last_chat_effort_placement = chat_effort(kwargs.get("extra_body") or {})
            # Context guard (Ryan 2026-11-21): this request may not carry the context past the user's
            # auto-compact percent. Its reply gets what is left under that line; too little left
            # compacts first, through the same door as the pause between tool iterations.
            guard_ceiling = guard_prompt = None
            guard_clamped = guard_cut = False
            repeats = repeat_guard.RepeatGuard() if watch_repeats and not repeat_dropped else None
            repeat_cut = False
            # What a local model has to read before its first word: said while it reads.
            self._reading = (self._guard_prompt_estimate(request_messages, kwargs.get("tools"))
                             if self.backend.name in plain_start.LOCAL else None)
            if not native_loop and retry_kwargs is None:
                guard_ceiling = TurnEngine.context_guard_ceiling(
                    enabled=self.settings.autocompact_enabled,
                    at_percent=self.settings.autocompact_at_percent,
                    ctx_max=self.ctx_max, ctx_loaded=bool(getattr(self, "ctx_loaded", False)))
                if guard_ceiling is not None:
                    guard_prompt = self._guard_prompt_estimate(request_messages, kwargs.get("tools"))
                guard_allowed, guard_first = TurnEngine.guarded_max_tokens(
                    max_tokens=kwargs["max_tokens"], ceiling=guard_ceiling, prompt_tokens=guard_prompt)
                if plain_start.send_anyway(self, request_messages, kwargs.get("tools")) and guard_first:
                    # Their own rules, as they wrote them: a first message is never held back.
                    guard_ceiling, guard_first, guard_allowed = None, False, kwargs["max_tokens"]
                if guard_first:
                    self._elapsed.stop_body()
                    self._thinking_done()
                    try:
                        widget.remove()
                    except Exception:  # noqa: BLE001 - an empty bubble left behind is cosmetic
                        pass
                    if window_offer.first_message(self):
                        # Nothing to compact yet: the window itself is too small for this message.
                        self._emit_turn_end("error", final_turn_tps, final_turn_tps_source,
                                            error="the model's context window is too small for this message")
                        window_offer.offer(self, guard_prompt)
                        return
                    if self._guard_stop(guard_prompt, first=True):
                        compact_due = True
                        break
                    self._emit_turn_end("error", final_turn_tps, final_turn_tps_source,
                                        error="stopped at the context guard: compacting made no room")
                    return
                guard_clamped = guard_allowed < kwargs["max_tokens"]
                kwargs["max_tokens"] = guard_allowed

            if retry_kwargs is not None:
                kwargs = retry_kwargs
            elif recover_request:
                kwargs["retry_budget"] = retry_budget
                retry_kwargs = kwargs
            rpc_deltas = []

            def emit_delta(event):
                if recover_request:
                    rpc_deltas.append(event)
                else:
                    self._rpc_emit(event)

            async def retry_failed_request(error, failed_stream=None):
                if (retry_budget is None or self._stop_requested
                        or not isinstance(error, model_transport.UnattendedRetryableError)):
                    return False
                delay = retry_budget.take_delay()
                if delay is None:
                    return False
                # Nothing from this failed request was appended or executed.
                # Stop pending paints; retain only a visibly discarded pane card.
                sink.cancel()
                self._elapsed.stop_body()
                self._thinking_done()
                for msg in tool_msgs.values():
                    self._tool_end(msg)
                    msg.remove()
                widget.border_title = "Discarded attempt"
                widget.set_answer(
                    f"Attempt {retry_budget.used} failed: {_detail_sentence(error)} "
                    f"[discarded; retrying in {delay:g}s]")
                widget.body.styles.text_style = "dim"
                widget.settled = True
                if failed_stream is not None and hasattr(failed_stream, "close"):
                    await failed_stream.close()
                self._retry_notice(f"Retrying Codex request in {delay:g}s…")
                try:
                    await asyncio.sleep(delay)
                finally:
                    self._clear_retry_wait()
                return True

            self._tps.start()
            try:
                # ASK BEFORE OPENING THE STREAM. Inside this try on purpose:
                # the plain words then land in the same widget that used to
                # show the raw 400, with no second error path to keep in step.
                # No timeout here — the user is watching and asked for this
                # turn, so a model that is loading is worth waiting out.
                await self._ensure_chat_ready()
                # T1306-E: before the first main request after an owned engine start, put back
                # the saved prompt cache whose prompt is a prefix of this one (never a load).
                from litetui import prefix_persist
                await prefix_persist.restore_before_main(self, kwargs)
                # A closure, not the bound method: test fakes deepcopy their
                # kwargs, and deepcopying a bound method copies the whole app.
                stream = await model_transport.for_app(self).create(
                    retry_notice=self._retry_notice, **kwargs
                )
            except Exception as e:
                if await retry_failed_request(e):
                    continue
                if (_iteration and _context_exceeded(e) and not self._stop_requested
                        and not native_loop and not overflow_recovered):
                    # Mid-turn, the last round's tool results took the next request past the engine's window (seen
                    # 2026-11-08: 79% -> four 28k-char reads in one round -> "prompt exceeds Engine max_context", turn lost
                    # at 104k of 131k, below the 80% threshold). The engine's refusal is the evidence, nothing is estimated:
                    # leave through the same door as the in-turn pause, compact, and resume this turn.
                    # T1460: the recovery is ONE per turn — a second overflow in the same turn falls through to the
                    # error path below instead of compacting again.
                    self._clear_retry_wait()
                    self._elapsed.stop_body()
                    self._thinking_done()
                    try:
                        widget.remove()
                    except Exception:  # noqa: BLE001 - an empty bubble left behind is cosmetic
                        pass
                    self._compact_forced = True
                    overflow_recovered = True
                    compact_due = True
                    break
                runtime_log.record(
                    "turn_stream_failed",
                    site="app.stream.open",
                    component="backend",
                    operation="stream",
                    error_type=type(e).__name__,
                )
                runtime_log.record_error(
                    "turn_stream_failed",
                    detail=f"{type(e).__name__}: {e}",
                    exc=e,
                )
                self._clear_retry_wait()
                self._elapsed.stop_body()
                self._thinking_done()
                # T688 F: if the app that owned our attached llama.cpp router has
                # left, take it over HERE, before the words are chosen — "start it
                # or switch backends" is advice for a situation that is not the
                # user's, and by the time they read it we can already be serving.
                takeover = self._llama_takeover_note()
                # T824: clear the media the engine will never accept, and say
                # so on its own line -- what FAILED and what was DONE about it
                # are two facts, and one sentence carrying both is how the
                # second gets lost in the first.
                if _media_refused_for_good(e):
                    dropped = self._stub_refused_media()
                    if dropped:
                        self._system(
                            f"Removed {dropped} image(s) from this conversation "
                            "so the next message can go through."
                        )
                widget.body.content = Text(
                    present(takeover or (str(e) if self.settings.error_message_style == "detail"
                                         else _plain_backend_error(e, self.backend)),
                            self.settings.error_message_style, surface="backend"),
                    style="bold red"
                )
                widget.border_title = "Error"
                self._report_spawner_error(str(widget.body.content), "model response")
                self._settle_turn_stop_line(
                    widget,
                    started_at=turn_started_at,
                    final_tps=final_turn_tps,
                    stopped=True,
                )
                self._emit_turn_end("error", final_turn_tps, final_turn_tps_source,
                                     error=takeover or _plain_backend_error(e, self.backend))
                return

            try:
                async for chunk in stream:
                    self._clear_retry_wait()  # A retry has actually resumed output, not merely opened a socket.
                    provider_metadata = getattr(chunk, "provider_metadata", None) or provider_metadata
                    u = getattr(chunk, "usage", None)
                    # T806: llama.cpp-compatible engines publish their OWN
                    # decode rate on the final chunk. One read, both settle
                    # sites — see `_decode_rate`.
                    chunk_rate = _decode_rate(getattr(chunk, "timings", None))
                    if u is not None:
                        if native_loop:
                            self._record_native_usage(u)
                        else:
                            self._record_usage(u)
                        request_usage = dict(self.last_usage)
                    if not native_loop and u is not None and getattr(u, "total_tokens", None):
                        self._note_frame(u.total_tokens)
                        rate = self._tps.final(
                            int(getattr(u, "completion_tokens", 0) or 0),
                            reported_rate=chunk_rate)
                        if rate is not None:
                            self.tps = rate
                            final_turn_tps = rate
                            final_turn_tps_source = (
                                "engine" if chunk_rate else "client")
                            self._active_turn_tps = rate
                        if thinking is not None:
                            # The trace's readout counted deltas; the server
                            # has now said how many tokens the round really
                            # was. Its share, by characters.
                            thinking.settle(self._tps.split_reasoning(
                                int(getattr(u, "completion_tokens", 0) or 0)))
                        # ETA: this is the end of the turn -- the usage chunk
                        # carries prompt_tokens, so fold this turn into the
                        # learned rate (gated) and remember its count as the
                        # estimate for the next turn's ETA.
                        self._eta.learn(
                            getattr(u, "prompt_tokens", None),
                            request_started_at,
                            is_reliable_rate_sample,
                        )
                    elif native_loop and u is not None:
                        # The Codex backend published NO tok/s at all: its
                        # deltas skipped the clock, so t0 was never set and the
                        # settle above is unreachable behind `not native_loop`.
                        # ctx_used and the ETA stay where they are — this
                        # settles tok/s ONLY.
                        #
                        # completion_tokens is a genuine PER-TURN delta:
                        # codex_app_server.py:760 builds NativeUsage once per
                        # turn, baselined on the previous turn's cumulative
                        # total from provider metadata (:633). Several snapshots
                        # arrive per turn, each carrying the turn's RUNNING
                        # total, so re-settling on each one converges on the
                        # whole turn. It already INCLUDES reasoningOutputTokens
                        # (measured: max is in=34638 out=23 reasoning=16
                        # total=34661, and 34638+23 == 34661), so nothing is
                        # added on top. A rebased turn yields None -> 0 -> no
                        # rate, which is the honest outcome after a compaction.
                        rate = self._tps.final(
                            int(getattr(u, "completion_tokens", 0) or 0),
                            reported_rate=chunk_rate)
                        if rate is not None:
                            self.tps = rate
                            final_turn_tps = rate
                            final_turn_tps_source = (
                                "engine" if chunk_rate else "client")
                            self._active_turn_tps = rate
                    # NInfer publishes prompt-processing progress as its own
                    # chunks (return_progress=True) BEFORE the first output
                    # delta and with no choices — read them here, ahead of the
                    # no-choices skip that would otherwise drop them.
                    pp = getattr(chunk, "prompt_progress", None)
                    if pp is None:
                        _extra = getattr(chunk, "model_extra", None)
                        if _extra:
                            pp = _extra.get("prompt_progress")
                    if pp is not None:
                        self._eta.note_prefill(pp)
                        if guard_ceiling is not None:
                            try:
                                guard_prompt = int(pp["total"])  # the engine's own count of this prompt
                            except (KeyError, TypeError, ValueError):
                                pass
                        # NInfer sends progress on a chunk that DOES carry a
                        # choice with an EMPTY delta (not an empty choices list),
                        # so it would fall through to record_first_delta below and
                        # clear the prefill we just set. It is not an output token
                        # — skip the rest of the loop for it.
                        continue
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    finish_reason = getattr(chunk.choices[0], "finish_reason", None) or finish_reason
                    if any(getattr(delta, key, None) for key in ("content", "reasoning_content", "reasoning", "tool_calls")):
                        self._reading = None
                    if not native_loop:
                        self._eta.record_first_delta()
                    # LM Studio streams the thinking trace as `reasoning_content`
                    # (some other OpenAI-compatible servers use `reasoning`).
                    token = getattr(delta, "reasoning_content", None) or getattr(
                        delta, "reasoning", None
                    )
                    if token:
                        # TAGGED as reasoning, so TpsState's partition can tell
                        # the thinking header's number from the footer's. Both
                        # branches call the same tick; only the tag differs.
                        # Tick on BOTH paths so the clock starts. The native
                        # loop's LIVE estimate is still withheld — its deltas
                        # are not tokens — but without a t0 `final` could never
                        # settle the server's own figure either, which is why
                        # the Codex backend showed no tok/s at all.
                        live = self._tps.tick(reasoning=True, chars=len(token))
                        rate = None if native_loop else live
                        if rate is not None:
                            self.tps = rate
                        self._glassbox_rate("thinking")
                        reasoning += token
                        emit_delta({"type": "reasoning_delta", "text": token})
                        if thinking is None and self.settings.show_thinking:
                            thinking = ThinkingBlock()
                            self._thinking_live = thinking
                            # The card declares `thinking` and nothing set it,
                            # so a thinking-only card could not title itself.
                            # set_thinking also survives a card that has not
                            # composed yet (T1031).
                            widget.set_thinking(thinking)
                            # Discrete event -> unconditional. See _scroll_down.
                            # AFTER the refresh, not during it: mount() has not
                            # been measured yet, so scrolling in this frame targets
                            # the PRE-mount extent and parks the viewport just above
                            # the block that appeared. The policy in _scroll_down was
                            # already right; it was being asked at the wrong moment.
                            # Identical reasoning to ThinkingBlock.append's own
                            # call_after_refresh: "the scroll extent does not grow
                            # until the new content has been re-measured".
                            self.call_after_refresh(self._scroll_down)
                        if self.thinking_level == "off":
                            self._warn_reasoning_ignored()
                        # None when show_thinking is off. The trace still arrives and is
                        # still echoed back to the model — this hides the VIEW, it does
                        # not make the request cheaper.
                        if thinking is not None:
                            thinking.append(token)
                        # The stream had NO autoscroll AT ALL: neither this
                        # branch nor the answer branch below called it, so the
                        # log only moved at the final render -- which is why it
                        # read as "only scrolls when the message comes through".
                        self._scroll_down()
                    if delta.content:
                        live = self._tps.tick(chars=len(delta.content))
                        rate = None if native_loop else live
                        if rate is not None:
                            self.tps = rate
                        self._glassbox_rate("output")
                        self._thinking_done()
                        self._elapsed.stop_body()
                        text_full += delta.content
                        visible_delta = recap_stream.feed(delta.content)
                        if visible_delta:
                            emit_delta({"type": "text_delta", "text": visible_delta})
                        sink.show(recap_stream.visible)
                    # Not once a tool call has begun: repetitive arguments are a file being written.
                    if (repeats is not None and not tool_acc and not getattr(delta, "tool_calls", None)
                            and (repeats.stuck("thinking", token) or repeats.stuck("answer", delta.content))):
                        repeat_cut = True
                        break  # the finally below closes the stream, which stops the engine
                    if TurnEngine.context_guard_hit(ceiling=guard_ceiling, prompt_tokens=guard_prompt,
                                                    streamed_tokens=self._tps.tokens_estimate):
                        # The reply reached the guard anyway (an engine that ignores max_tokens, or a
                        # prompt larger than its estimate): end the stream as Esc does, keep what it wrote.
                        guard_cut = True
                        try:
                            await stream.close()
                        except Exception:
                            pass
                        break
                    if self._stop_requested:
                        # Checked AFTER this chunk is rendered, not before: the
                        # chunk is already in hand, and the dialog promises that
                        # whatever it has written is kept. Breaking here runs the
                        # SAME finalisation path as a natural finish, so the
                        # partial text is recorded to the conversation.
                        try:
                            await stream.close()
                        except Exception:
                            pass
                        break
                    tool_calls = getattr(delta, "tool_calls", None) or []
                    if tool_calls:
                        # Completion usage includes generated tool names and
                        # arguments. Count each NEW fragment, not accumulated
                        # arguments, or the thinking share absorbs code output
                        # and divides it by the much shorter thinking interval.
                        tool_chars = sum(
                            len(tc.function.name or "") + len(tc.function.arguments or "")
                            for tc in tool_calls if tc.function is not None
                        )
                        if tool_chars:
                            live = self._tps.tick(chars=tool_chars)
                            if not native_loop and live is not None:
                                self.tps = live
                        # A tool call is the trace's end too (the model
                        # thinks, then decides), so the header timer stops here.
                        self._thinking_done()
                    for tc in tool_calls:
                        idx, named_now, argued_now = TurnEngine.accumulate_tool_call(
                            tool_acc, tc
                        )
                        if named_now:
                            if idx not in tool_msgs:
                                msg = ToolMessage(tool_acc[idx]["name"])
                                tool_msgs[idx] = msg
                                # Mount FIRST. _tool_begin attaches the cancel
                                # control beside this widget, which it cannot
                                # do while the widget has no parent. The old
                                # order skipped it silently.
                                self.query_one("#chat-log").mount(msg)
                                self._tool_begin(msg)
                            # Every name fragment, not only the first: the
                            # original scrolled here at the `if fn.name` level.
                            self._scroll_down()
                        if argued_now and idx in tool_msgs:
                            tool_msgs[idx].set_args(tool_acc[idx]["arguments"])
                            self._scroll_down()
            except Exception as e:
                if await retry_failed_request(e, stream):
                    continue
                runtime_log.record(
                    "turn_stream_failed",
                    site="app.stream.iterate",
                    component="backend",
                    operation="stream",
                    error_type=type(e).__name__,
                )
                # Mid-turn close is the common case here: LM Studio dies while
                # streaming. Sink gets the raw exception, bubble gets plain words.
                runtime_log.record_error(
                    "turn_stream_failed",
                    detail=f"{type(e).__name__}: {e}",
                    exc=e,
                )
                self._elapsed.stop_body()
                self._thinking_done()
                sink.cancel()   # a late render must not draw over the error
                # T688 F: if the app that owned our attached llama.cpp router has
                # left, take it over HERE, before the words are chosen — "start it
                # or switch backends" is advice for a situation that is not the
                # user's, and by the time they read it we can already be serving.
                takeover = self._llama_takeover_note()
                # T824: clear the media the engine will never accept, and say
                # so on its own line -- what FAILED and what was DONE about it
                # are two facts, and one sentence carrying both is how the
                # second gets lost in the first.
                if _media_refused_for_good(e):
                    dropped = self._stub_refused_media()
                    if dropped:
                        self._system(
                            f"Removed {dropped} image(s) from this conversation "
                            "so the next message can go through."
                        )
                widget.body.content = Text(
                    present(takeover or (str(e) if self.settings.error_message_style == "detail"
                                         else _plain_backend_error(e, self.backend)),
                            self.settings.error_message_style, surface="backend"),
                    style="bold red"
                )
                widget.border_title = "Error"
                self._report_spawner_error(str(widget.body.content), "model response")
                self._settle_turn_stop_line(
                    widget,
                    started_at=turn_started_at,
                    final_tps=final_turn_tps,
                    stopped=True,
                )
                # T526: the open-failure branch above emits this; this branch
                # did not, so an rpc client (LiteSuite's LiteTuiAdapter) that
                # saw turn_start waited forever on a mid-stream 400.
                self._emit_turn_end("error", final_turn_tps, final_turn_tps_source,
                                     error=takeover or _plain_backend_error(e, self.backend))
                return
            finally:
                self._clear_retry_wait()  # Cancellation, exhausted retries, and empty streams clear the banner.
                if hasattr(stream, "close"):
                    await stream.close()

            if repeat_cut and not self._stop_requested:
                repeat_dropped = True
                sink.cancel()
                self._elapsed.stop_body()
                self._thinking_done()
                widget.set_summary("Dropped: it repeated itself")
                widget.set_answer("[this reply repeated the same text and was dropped; asking once more]")
                widget.body.styles.text_style = "dim"
                widget.settled = True
                self._system("The model got stuck repeating the same text. That reply was dropped and the "
                             "model is asked once more (Settings > Agent loop > Retry a reply that repeats itself).")
                self._append({"role": "user", "content": repeat_guard.RETRY})
                continue
            if guard_clamped and finish_reason == "length" and not self._stop_requested:
                guard_cut = True  # the clamp is what ended this reply
            elif (finish_reason == "length" and not self._stop_requested and not native_loop
                    and not overflow_recovered and not tool_acc
                    and self.ctx_used and self.ctx_max
                    and self.ctx_used * 100 >= self.ctx_max * self.settings.autocompact_at_percent):
                # T1460 (Pi): an EARLY length stop under context pressure is a
                # compact-and-retry recovery — the window squeezed the reply, so
                # compact once and let the wake ping resume. ONE per turn, the
                # same latch as the overflow and guard doors. Length WITH tool
                # calls is not recovery (Pi: those follow the ordinary tool
                # scheduler); no pressure evidence is not recovery either (a
                # plain max_tokens cut on a half-empty window would compact for
                # nothing).
                self._system("[context pressure: the reply was cut at the length "
                             "limit — compacting once, then resuming]")
                self._clear_retry_wait()
                self._elapsed.stop_body()
                self._thinking_done()
                try:
                    widget.remove()
                except Exception:  # noqa: BLE001 - an empty bubble left behind is cosmetic
                    pass
                self._compact_forced = True
                overflow_recovered = True
                compact_due = True
                break
            if guard_cut:
                for msg in tool_msgs.values():
                    self._tool_end(msg)
                    msg.remove()
                tool_acc, tool_msgs = {}, {}
            self._elapsed.stop_body()
            # Final render of this turn's bubble. _thinking_done
            # finalizes the trace (idempotent if a content or tool token
            # already ended it) and stops the header timer with the stream.
            self._thinking_done()
            if text_full:
                # set_answer also KEEPS the source, which is what the one-line
                # card summary is made from. Summarising the rendered widget
                # instead would summarise a Markdown object; summarising the
                # reasoning would describe work the card never shows.
                final_delta = recap_stream.finish()
                if final_delta:
                    emit_delta({"type": "text_delta", "text": final_delta})
                sink.finish(recap_stream.visible)
                # The completion hook may reject this draft or this may be a
                # tool round. Keep recap pending until the terminal acceptance gate.
                recap = recap_stream.recap
            else:
                sink.cancel()
                # Pure tool turn (or empty): don't leave a "..." bubble behind.
                if thinking is None:
                    widget.remove()
                    terminal_widget = None
                    self._active_turn_widget = None
                else:
                    widget.body.styles.display = "none"
            self._scroll_down()

            for event in rpc_deltas:
                self._rpc_emit(event)
            _iteration += 1  # failed requests do not spend the tool-round budget
            if request_usage is not None:
                # T1306-E: the request a clean-stop save must cover, and the one a replay re-sends.
                from litetui import prefix_persist
                prefix_persist.note_main(self.backend, kwargs, request_usage)
            retry_kwargs = None
            retry_budget = model_transport.CodexRequestRetry() if recover_request else None

            # Record the assistant turn (content and/or tool_calls) so the
            # model keeps full context across the loop.
            if text_full or tool_acc:
                message: dict = {"role": "assistant", "content": text_full or None}
                if provider_metadata:
                    message["provider_metadata"] = provider_metadata
                if reasoning:
                    # Echo the trace back so the model keeps reasoning context.
                    message["reasoning_content"] = reasoning
                if tool_acc:
                    message["tool_calls"] = [
                        {
                            "id": slot.get("id") or f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": slot["name"],
                                "arguments": slot["arguments"] or "{}",
                            },
                        }
                        for i, slot in sorted(tool_acc.items())
                    ]
                self._append(message, usage=request_usage)
            if request_usage is not None and not native_loop:
                self._guard_note_usage(request_usage, kept=bool(text_full or tool_acc))

            if tool_acc and terminal_widget is not None and not self._stop_requested:
                # A TOOL ROUND ENDS THIS CARD - SETTLE AND SUMMARISE IT HERE.
                # the user, 2026-09-18: "not all responses are getting a summary
                # ... even ones that produce both thinking and a response".
                # The settle path ran once per TURN, so every card that ended
                # in a tool call kept its model-name header for good. This
                # round's card is finished: its text is on screen and in the
                # conversation, and its title costs no request (T1433) while the tool
                # runs. Not in `_assistant_bubble`: the round boundary there
                # cannot tell a finished card from a draft the completion
                # hook just rejected, and a rejected draft never gets a line.
                terminal_widget.settled = True
                if getattr(terminal_widget, "recap", None):
                    terminal_widget.set_summary(terminal_widget.recap)
                else:
                    self._kick_card_summary(terminal_widget)

            if self._stop_requested:
                self._system(
                    '[stopped by you — partial reply kept'
                    + (', pending tool calls discarded]' if tool_acc else ']')
                )
                # This exit is one of the ways a compaction gets STARTED (the
                # scheduled _maybe_autocompact below). Record that the turn was
                # KILLED rather than finished, so the post-compaction wake ping
                # does not tell the model to resume what the user just stopped.
                self._turn_abandoned = True
                self._settle_turn_stop_line(
                    terminal_widget,
                    started_at=turn_started_at,
                    final_tps=final_turn_tps,
                    stopped=True,
                )
                self._emit_turn_end("cancelled", final_turn_tps, final_turn_tps_source)
                self.call_after_refresh(self._maybe_autocompact)
                return

            if guard_cut:
                self._settle_turn_stop_line(
                    terminal_widget,
                    started_at=turn_started_at,
                    final_tps=final_turn_tps,
                    stopped=True,
                )
                carried = self._guard_prompt_estimate(self._request_messages(), kwargs.get("tools"))
                # T1460: the shared once-per-turn recovery latch — a guard stop
                # after this turn already recovered ends the turn here.
                if not overflow_recovered and self._guard_stop(carried, first=False):
                    overflow_recovered = True
                    compact_due = True
                    break
                self._emit_turn_end("error", final_turn_tps, final_turn_tps_source,
                                    error="stopped at the context guard: compacting made no room")
                return
            if not native_loop:
                self._guard_last_exit = None  # a request finished under the guard
            if text_full or tool_acc:
                auto_continues = 0
                repeat_dropped = False
            elif (reasoning.strip() and not native_loop and auto_continues < AUTO_CONTINUE_MAX
                  and getattr(self.settings, "auto_continue_after_thinking", True)):
                # A THINKING-ONLY ROUND IS NOT AN ANSWER. Nothing above recorded it (no text, no tool call),
                # and falling through would run the completion gate on "" and end the turn: the seat sat idle
                # with its trace on screen. Say it, nudge, and take another round. `length` is the output
                # limit cutting the thinking; any other finish is the model stopping on its own.
                auto_continues += 1
                cut = finish_reason == "length"
                self._system(f"auto-continue ({auto_continues}/{AUTO_CONTINUE_MAX}): the model "
                             + ("hit the output limit while thinking" if cut else "stopped after thinking")
                             + ", with no answer and no tool call")
                self._append({"role": "user", "content": AUTO_CONTINUE_LENGTH if cut else AUTO_CONTINUE_STOPPED})
                continue
            if not tool_acc:
                verdict = await hook_host.completion(self, text_full or "")
                if verdict == "retry":
                    continue
                if verdict == "pause":
                    self._emit_turn_end("hook_denied", final_turn_tps, final_turn_tps_source)
                    return
                # Only an answer accepted by the completion gate is terminal.
                # Retried and paused drafts deliberately never receive a line.
                # Turn is over. Check the window AFTER this worker exits:
                # _compact shares group="chat" and would cancel us mid-frame.
                await self.plugins.finalize_turn()
                if not getattr(self, "_hooks_suppressed", False):
                    await hook_host.dispatch(self, "completion_after", {"answer": text_full or ""})
                if recap and terminal_widget is not None:
                    terminal_widget.recap = recap
                    self._record_recap(recap)
                self._settle_turn_stop_line(
                    terminal_widget,
                    started_at=turn_started_at,
                    final_tps=final_turn_tps,
                    stopped=False,
                )
                self._emit_turn_end("stop", final_turn_tps, final_turn_tps_source)
                self.call_after_refresh(self._resync_ctx_if_stale)
                self.call_after_refresh(self._maybe_autocompact)
                return  # plain answer — agent loop done

            # T1455-C: with parallel_tool_calls on, all but the last of a round's shell calls
            # start in the background (the existing T499 path), so they run side by side.
            bg_plan = self._parallel_background_plan(sorted(tool_acc.items()))
            # Independent calls start together and are collected below in call order (parallel_tools).
            runs = self._overlap_waves(sorted(tool_acc.items()))
            running: dict = {}
            # Execute each tool call, display the result, feed it back.
            for i, slot in sorted(tool_acc.items()):
                if i in runs and not self._stop_requested:
                    from litetui import parallel_tools
                    previous = None
                    try:
                        for j, run_name, run_args in runs[i]:
                            if self._stop_requested:  # denied or stopped: the rest never start
                                break
                            if j in bg_plan:
                                run_args["background"] = True
                            previous = running[j] = await parallel_tools.start(
                                self._execute_tool(run_name, run_args), previous)
                    except asyncio.CancelledError:
                        for task in running.values():
                            task.cancel()
                        raise
                name = slot["name"]
                args_json = slot["arguments"] or "{}"
                tc_id = slot.get("id") or f"call_{i}"
                msg = tool_msgs.get(i)
                if self._stop_requested and i not in running:
                    result, ok = "[cancelled] not executed — turn stopped", False
                else:
                    try:
                        args = json.loads(args_json) if args_json else {}
                        if not isinstance(args, dict):
                            raise ValueError("arguments must be a JSON object")
                    except Exception as e:
                        result, ok = unusable_tool_call_result(
                            name, str(e), finish_reason=finish_reason, size=len(args_json),
                            completion_tokens=(request_usage or {}).get("completion_tokens")), False
                    else:
                        if i in bg_plan:
                            args["background"] = True  # T1455-C: _execute_tool's T499 path
                        if i in running:
                            try:
                                result, ok = await running.pop(i)
                            except BaseException:  # a force-stop or a crash takes the run with it
                                for task in running.values():
                                    task.cancel()
                                raise
                        else:
                            result, ok = await self._execute_tool(name, args)
                        if ok and name not in {"self_compact", "tool_search"}:
                            self.self_compaction.progress()
                # ── one hygiene point for every tool result ──────────
                # bash, read, web_fetch, harness, skill and every MCP tool
                # pass through here and nowhere else, so this is where they
                # get cleaned — not per tool: a new tool would forget it, and
                # per-tool is where the bypass would hide. Strip BEFORE the
                # display AND before the model: the same string serves both,
                # and the escape bytes are what shred the terminal and burn
                # context on noise the model cannot use. Then re-assert the
                # terminal modes a child may have changed (sanitize.py: why).
                whole = result
                # T219. The same argument the block above makes about escape
                # bytes applies to SECRETS, and this is the point that already
                # sees every tool result: on 2026-09-03 an env listing through
                # `bash` put LITESUITE_JWT_SECRET and OPENAI_API_KEY verbatim
                # into the transcript, the model's context and a screenshot.
                # AFTER the strip, so a value wearing escape bytes is matched as
                # the text it actually is. Before the display AND before the
                # model — the same string serves both, and a secret on screen is
                # a secret in the screenshot.
                #
                # A result over the hard cap is bounded HERE, for the bubble too: 20 MB in one widget freezes it.
                result = await tool_context.admit_tool_result(result, self.convo_dir, paths.data_root(), name)
                oversized = len(whole) > tool_context.TOOL_RESULT_CAP
                if not self._stop_requested and (not ok or (whole if oversized else result).startswith((
                    "[error]", "[denied]", "[hook denied]", "[policy denied]",
                    "[policy denied by user]", "[refused]", "[tool reported an error]",
                    "[loop-break]",
                ))):
                    self._report_spawner_error(result, f"{name} tool")
                sanitize.reset_terminal_modes()
                if msg is not None:
                    msg.set_result(present(result, self.settings.error_message_style, surface="tool")
                                   if not ok else result, ok)
                    self._tool_end(msg)
                self._scroll_down()
                self._append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": name,
                        # What the MODEL sees from here on; the bubble above
                        # showed the raw. Verbatim unless tool_context_mode
                        # says otherwise (settings).
                        "content": result if oversized else await self._contextualise_tool_result(
                            name, result
                        ),
                    }
                )

            if self._stop_requested:
                # Pair every call before stopping, even on the last allowed round.
                self.self_compaction.pending = None
                stopped_early = True
                break

            # 🔴 THE ONLY DOOR AN IMAGE CAN COME THROUGH.
            #
            # A tool result is a role:"tool" message whose content is a STRING.
            # No amount of base64 in that string makes the model see a picture;
            # it would describe nothing, confidently, having spent a megabyte of
            # context to do it. Images are visible ONLY as an image_url block on
            # a role:"user" message -- exactly what the paste path builds.
            #
            # So view_image stages, and this drains: after the round's tool
            # results are appended (order matters -- every tool_call_id must be
            # answered before a non-tool turn appears) and before the next
            # request goes out.
            # Queued input joins the conversation HERE, at the round
            # boundary, so the model sees it on its very next request instead
            # of after the whole loop unwinds. Same slot and same reason as the
            # staged images below.
            await hook_host.queued_prompt(self)

            if self._pending_tool_images:
                staged = self._pending_tool_images
                self._pending_tool_images = []
                content: list = []
                for _path, b64 in staged:
                    content.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    })
                names = ", ".join(Path(p).name for p, _ in staged)
                content.append({
                    "type": "text",
                    "text": (
                        f"[view_image] {names} — attached for you to look at now."
                    ),
                })
                self._append({"role": "user", "content": content})
                self._user_bubble(f"[view_image] {names}", True)

            self_compact_request = self.self_compaction.take()
            if self_compact_request is not None:
                break

        if self_compact_request is not None:
            self._system(f"[agent requested compaction: {self_compact_request.reason}]")
            self._emit_turn_end("cancelled", final_turn_tps, final_turn_tps_source)
            self.call_after_refresh(self._run_self_compaction, self_compact_request)
            return

        if compact_due:
            pct = self._autocompact_due()
            if getattr(self, "_guard_said", False):
                self._guard_said = False  # the context guard already said why this turn stopped
            else:
                self._system(
                    f"[pausing at {pct}% of the window — compacting between tool"
                    " iterations, then resuming]"
                    if pct is not None
                    else "[pausing to compact between tool iterations]"
                )
            # `compacting`: a host must not take this for the end of the task. A `compaction` follows; after
            # "compacted" the turn goes on.
            self._emit_turn_end("cancelled", final_turn_tps, final_turn_tps_source, compacting=True)
            self._interrupted_compact_resume = (self.backend, self.convo_id, self._active_turn_started_at)
            self.call_after_refresh(self._maybe_autocompact)
            return

        if stopped_early:
            # The turn was STOPPED, not exhausted. _stop_reason names the
            # cause when there is one (denying a tool); a plain Esc during
            # tool execution has already notified the user, so the generic
            # line only has to avoid claiming a cap was reached.
            self._system(self._stop_reason or "[stopped by you]")
            self._turn_abandoned = True
            self._settle_turn_stop_line(
                terminal_widget,
                started_at=turn_started_at,
                final_tps=final_turn_tps,
                stopped=True,
            )
            # T1049-B2 (Dijkstra 79e113ce (3)): a stop caused by an approval outcome
            # (a relay or a supervising host said no, or nobody answered) is its own
            # stopReason carrying the reason, so a parent reports a FAILED child with
            # it, never a bare "cancelled". An Esc stays "cancelled".
            if getattr(self, "_stop_cause", None) == "approval":
                self._emit_turn_end("approval", final_turn_tps, final_turn_tps_source,
                                    error=self._stop_reason)
            else:
                self._emit_turn_end("cancelled", final_turn_tps, final_turn_tps_source)
            return

        self._settle_turn_stop_line(
            terminal_widget,
            started_at=turn_started_at,
            final_tps=final_turn_tps,
            stopped=True,
        )
        self._emit_turn_end("tools_cap", final_turn_tps, final_turn_tps_source)
        self._system(
            f"[stopped \u2014 reached {self.settings.tool_iterations} tool iterations in one turn — raise it in /settings]"
        )

    # ── Compaction ───────────────────────────────────────────────

    @staticmethod
    def _msg_chars(msgs: list[dict]) -> int:
        total = 0
        for m in msgs:
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(
                    p.get("text", "") for p in c if isinstance(p, dict) and p.get("text")
                )
            total += len(c or "")
        return total

    @staticmethod
    def _msg_wire_chars(m: dict) -> int:
        """T1460: _msg_chars PLUS the tool-call arguments — the wire carries
        them and _msg_chars counts content only. A write call holding a 50 KB
        file is 50 KB of prompt; leaving it out sized the verbatim tail ~6x too
        small on tool-heavy histories (measured on the 17:56 replay: content
        estimate 22K vs ~130K wire). The meter itself keeps _msg_chars; only
        the TAIL and CHUNK sizings need the wire figure."""
        total = LiteTUI._msg_chars([m])
        for tc in (m.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            args = tc.get("arguments")
            if args is None:
                args = fn.get("arguments")
            if isinstance(args, str):
                total += len(args)
            elif args is not None:
                total += len(json.dumps(args, ensure_ascii=False))
            total += len(str(tc.get("name") or fn.get("name") or ""))
        return total

    @staticmethod
    def _tail_boundary(msgs: list[dict], start: int, end: int) -> int | None:
        """The largest index <= start whose slice msgs[index:end] opens at a
        COMPLETE tool boundary: never at a tool result, never leaving a tool
        call inside the slice without its answers. None when none qualifies
        (a malformed/incomplete history cannot provide a safe verbatim suffix).

        T1460: extracted from _safe_tail's scan so the token-sized tail and the
        chunker share ONE boundary rule instead of drifting apart."""
        for index in range(min(start, end - 1), -1, -1):
            if msgs[index].get("role") == "tool":
                continue
            pending = set()
            valid = True
            for msg in msgs[index:end]:
                if msg.get("role") == "tool":
                    call_id = msg.get("tool_call_id")
                    if call_id not in pending:
                        valid = False
                        break
                    pending.remove(call_id)
                else:
                    if pending:
                        valid = False
                        break
                    pending.update(tc.get("id") for tc in msg.get("tool_calls", []))
            if valid and not pending:
                return index
        return None

    @staticmethod
    def _safe_tail(msgs: list[dict], want: int) -> list[dict]:
        """Keep at least want messages, backing up to a complete tool boundary."""
        if want <= 0:
            return []
        index = LiteTUI._tail_boundary(msgs, max(0, len(msgs) - want), len(msgs))
        return msgs[index:] if index is not None else []

    @staticmethod
    def _tail_token_start(msgs: list[dict], tokens: int) -> int:
        """T1460: where a ~tokens-sized verbatim tail begins, by the chars/4
        WIRE estimate — content plus tool-call arguments (Pi's keepRecentTokens
        walk). The result is a STARTING POINT: _tail_boundary still snaps it
        back to a complete tool boundary, so the cut never separates a tool
        call from its results and never lands on a tool result itself."""
        if tokens <= 0:
            return len(msgs)
        budget, start = 0, len(msgs)
        while start > 0 and budget < tokens:
            start -= 1
            budget += (LiteTUI._msg_wire_chars(msgs[start]) + 3) // 4
        return start

    @staticmethod
    def _safe_tail_tokens(msgs: list[dict], tokens: int, floor_messages: int = 0) -> list[dict]:
        """T1460: the newest ~tokens verbatim, cut only at complete tool
        boundaries; floor_messages is the old message-count floor — never keep
        fewer messages than that when the token budget would cut shallower.
        tokens <= 0 falls back to the message-count tail (old behaviour)."""
        if tokens <= 0:
            return LiteTUI._safe_tail(msgs, floor_messages)
        tail: list[dict] = []
        index = LiteTUI._tail_boundary(msgs, LiteTUI._tail_token_start(msgs, tokens), len(msgs))
        if index is not None:
            tail = msgs[index:]
        if floor_messages > 0 and len(tail) < floor_messages:
            fatter = LiteTUI._safe_tail(msgs, floor_messages)
            if len(fatter) > len(tail):
                tail = fatter
        return tail

    # ── T1460 compaction helpers ───────────────────────────────────────────
    # (module constants SUMMARY_MARKER / SLICE_PROMPT / CHUNK_CONTEXT_PREFIX
    #  live near _context_exceeded.)

    #: Tools whose file paths feed the cumulative <read-files> list.
    _FILE_TOOLS_READ = frozenset({"read", "view_image"})
    #: Tools whose file paths feed the cumulative <modified-files> list.
    _FILE_TOOLS_WRITE = frozenset({"write", "edit"})

    @staticmethod
    def _previous_summary_text(body: list[dict]) -> str | None:
        """T1460: the summary a previous compaction prepended, if the history
        still opens with it. The rebuilt shape is [system?] + pair + tail, so
        the pair is body[0..1]. Appended blocks are cut away: the live store is
        re-injected fresh by the prompt, but a pre-compaction handoff INSIDE
        the summary text is kept — it is resume instruction, and the carry
        label puts it in Next Steps."""
        if not body or body[0].get("role") != "user":
            return None
        content = body[0].get("content")
        if not isinstance(content, str) or not content.startswith(SUMMARY_MARKER):
            return None
        text = content[len(SUMMARY_MARKER):]
        at = text.find("\n\n[Your store as it is on disk now]")
        if at != -1:
            text = text[:at]
        return text.strip() or None

    @staticmethod
    def _strip_summary_pair(head: list[dict]) -> list[dict]:
        """The head without its leading summary pair: the previous summary is
        carried as explicit context, not re-fed as conversation (Pi passes
        previousSummary separately). The boilerplate acknowledgement reply
        goes with it; anything else assistant-shaped stays."""
        if not head or head[0].get("role") != "user":
            return head
        content = head[0].get("content")
        if not isinstance(content, str) or not content.startswith(SUMMARY_MARKER):
            return head
        rest = head[1:]
        if (rest and rest[0].get("role") == "assistant" and not rest[0].get("tool_calls")
                and isinstance(rest[0].get("content"), str)
                and rest[0]["content"].startswith("Understood")):
            return rest[1:]
        return rest

    @staticmethod
    def _file_lists_from_text(text: str) -> tuple[list[str], list[str]]:
        """Parse <read-files>/<modified-files> blocks out of a summary."""
        read: list[str] = []
        modified: list[str] = []
        for tag, bucket in (("read-files", read), ("modified-files", modified)):
            m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.DOTALL)
            if m:
                for line in m.group(1).splitlines():
                    line = line.strip()
                    if line and line not in bucket:
                        bucket.append(line)
        return read, modified

    @staticmethod
    def _file_ops_in(msgs: list[dict]) -> tuple[list[str], list[str]]:
        """File paths touched by the tool calls in a slice of history: reads go
        to <read-files>, writes/edits to <modified-files> (Pi's fileOps split).
        Handles both tool-call shapes the conversation holds (flat, and the
        nested OpenAI function shape)."""
        read: list[str] = []
        modified: list[str] = []
        for msg in msgs:
            for tc in (msg.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(tc.get("name") or fn.get("name") or "")
                args_raw = tc.get("arguments")
                if args_raw is None:
                    args_raw = fn.get("arguments")
                if isinstance(args_raw, str):
                    try:
                        args = json.loads(args_raw)
                    except Exception:  # noqa: BLE001 - an unparseable call is skipped, not fatal
                        args = {}
                elif isinstance(args_raw, dict):
                    args = args_raw
                else:
                    args = {}
                path = args.get("path") or args.get("file_path") or args.get("filename")
                if not isinstance(path, str) or not path.strip():
                    continue
                path = path.strip()
                if name in LiteTUI._FILE_TOOLS_READ:
                    bucket = read
                elif name in LiteTUI._FILE_TOOLS_WRITE:
                    bucket = modified
                else:
                    continue
                if path not in bucket:
                    bucket.append(path)
        return read, modified

    @staticmethod
    def _merge_paths(*lists: list[str]) -> list[str]:
        """Ordered union: carried paths first (oldest), then this pass's."""
        out: list[str] = []
        for lst in lists:
            for p in lst:
                if p not in out:
                    out.append(p)
        return out

    @staticmethod
    def _file_tag_block(read: list[str], modified: list[str]) -> str:
        blocks = []
        if read:
            blocks.append("<read-files>\n" + "\n".join(read) + "\n</read-files>")
        if modified:
            blocks.append("<modified-files>\n" + "\n".join(modified) + "\n</modified-files>")
        return "\n\n".join(blocks)

    @staticmethod
    def _with_file_blocks(summary: str, read: list[str], modified: list[str]) -> str:
        """T1460 guarantee: the summary ENDS WITH both file blocks, carrying
        every path computed this pass even if the model dropped some or all of
        the blocks. The model's own lines are kept and unioned (model first)."""
        m_read, m_modified = LiteTUI._file_lists_from_text(summary)
        full_read = LiteTUI._merge_paths(m_read, read)
        full_modified = LiteTUI._merge_paths(m_modified, modified)
        summary = re.sub(r"<read-files>.*?</read-files>", "", summary, flags=re.DOTALL)
        summary = re.sub(r"<modified-files>.*?</modified-files>", "", summary, flags=re.DOTALL)
        summary = summary.rstrip()
        block = LiteTUI._file_tag_block(full_read, full_modified)
        if block:
            summary = (summary + "\n\n" + block) if summary else block
        return summary

    @staticmethod
    def _serialize_slice(msgs: list[dict], result_cap: int = 2000,
                         args_cap: int = 300) -> str:
        """T1460: raw history -> text for a slice request (Pi's
        serializeConversation): [User]/[Assistant]/[Tool result] lines, tool
        results capped, tool-call arguments abbreviated, thinking OMITTED (Pi
        omits it for the same reason: replayed reasoning is often not what the
        model live-attended, and it can double the request size). Slices are
        TEXT for the summariser, not wire messages — the verbatim tail keeps
        the strict pairing rule where pairing actually matters."""
        out: list[str] = []
        for m in msgs:
            role = m.get("role")
            if role == "system":
                continue
            content = m.get("content")
            if isinstance(content, list):
                content = " ".join(p.get("text", "") for p in content
                                   if isinstance(p, dict) and p.get("text"))
            content = str(content or "")
            if role == "user":
                out.append(f"[User]: {content}")
            elif role == "assistant":
                if content.strip():
                    out.append(f"[Assistant]: {content}")
                for tc in (m.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    name = str(tc.get("name") or fn.get("name") or "?")
                    args_raw = tc.get("arguments")
                    if args_raw is None:
                        args_raw = fn.get("arguments")
                    if not isinstance(args_raw, str):
                        args_raw = json.dumps(args_raw, ensure_ascii=False) if args_raw else ""
                    if len(args_raw) > args_cap:
                        args_raw = args_raw[:args_cap] + " ...[arguments truncated]"
                    out.append(f"[Assistant tool calls]: {name}({args_raw})")
            elif role == "tool":
                if len(content) > result_cap:
                    # The end stays too: exit codes, error lines and test totals stand there.
                    end = result_cap // 4
                    content = (content[:result_cap - end]
                               + f" ...[tool result truncated, {len(content) - result_cap:,} chars]... "
                               + content[-end:])
                out.append(f"[Tool result]: {content}")
        return "\n".join(out)

    @staticmethod
    def _chunk_head(head: list[dict], budget: int) -> list[list[dict]]:
        """T1460: split the history to summarise into ~budget-token slices.
        Cuts are at MESSAGE boundaries and a message is never split; an
        oversized single message becomes its own slice. Slices are serialised
        to TEXT for the summariser (_serialize_slice), so the tail's strict
        tool-pair snapping is not needed here — a slice boundary between a
        tool call and its result reads fine as text."""
        chunks: list[list[dict]] = []
        lo, n = 0, len(head)
        while lo < n:
            hi, tok = lo, 0
            while hi < n:
                m_tok = (LiteTUI._msg_wire_chars(head[hi]) + 3) // 4
                if hi > lo and tok + m_tok > budget:
                    break
                tok += m_tok
                hi += 1
            chunks.append(head[lo:hi])
            lo = hi
        return chunks

    def _deliver_queued_input(self) -> bool:
        """Hand queued messages to the model at a ROUND boundary, mid-turn.

        the user: "if i queue a message the agent has to fully stop to get it ... it
        wont deliver between tool calls or agent thinking / output."

        Exactly so, and the reason was structural: the ONLY flush point was
        on_worker_state_changed, which fires when a chat-group worker ENDS --
        and _stream is a single worker that runs the entire agent loop. With
        tool_iterations at 100, a queued message could wait out a hundred rounds
        while the user watched the agent work on without it. The message was not
        lost, it was just unreachable until the turn died.

        Called from the same slot the staged-image drain uses, and for the same
        invariant, which that code already spells out: every tool_call_id must
        be answered before a non-tool turn appears. Delivering here is safe;
        delivering mid-round would break the pairing.

        Interrupts do not come through here. That path sets _stop_requested and
        returns out of the worker before this point, so it still ends the turn
        and sends next -- queue and interrupt stay two different verbs.
        """
        if restart_checkpoint.is_held(self):
            return False
        if not self._pending_input or self._stop_requested:
            return False
        if self._pending_input[0].get("_codex_entry"):
            return False  # Native delivery is reconciled by the idle queue path.
        from litetui.claude_turn import queue_ready
        if not queue_ready(self, self._pending_input[0]):
            return False
        # ONE per boundary, FIFO -- never the whole queue. Consecutive role:user
        # turns are a chat-template gamble and qwen's template 500s on some
        # shapes, which is exactly why _flush_pending_input has always sent one
        # per turn end (tests/test_message_queue.py names that case). Draining
        # the lot here would have rebuilt that hazard at a new site, against the
        # model this app is usually pointed at. The rest ride the next round,
        # and rounds are plentiful.
        item = self._pending_input.pop(0)
        # T1043: False when the fleet floor refused it (retained, not delivered).
        return hook_host.accept_prompt(self, {**item, "_gui_in_turn": True})

    def _flush_pending_input(self) -> None:
        """Send the oldest held message once the chat group is idle.

        Scheduled from on_worker_state_changed, so EVERY way a chat-group
        worker ends — plain answer, stop, compact break, iteration cap,
        cancellation, error — reaches this one flush point, and no future exit
        path can forget it. If the group is busy again (a compaction, a new
        turn), retry shortly rather than racing it: _stream and _compact are
        exclusive in that group, and a flush that streamed now would CANCEL
        whichever is running.
        """
        if restart_checkpoint.is_held(self):
            return
        if not self._pending_input:
            return
        if getattr(self, "_engine_autostart", False):
            return  # T1311: the engine start flushes the queue itself once it serves
        if self._chat_running() or getattr(self, "_mcp_maintenance", False):
            # Retry shortly — do not start a turn during MCP maintenance; the
            # queued input is preserved and resends once it clears.
            self.set_timer(0.7, self._flush_pending_input)
            return
        from litetui.claude_turn import queue_ready
        if not queue_ready(self, self._pending_input[0]):
            return
        entry = self._pending_input[0].get("_codex_entry")
        if entry and not hasattr(self.backend, "app_server"):
            self._system("Queued Codex input is retained for its Codex conversation.")
            return
        if entry and entry.get("conversationId") not in (None, self.convo_id):
            self._system("Queued Codex input belongs to another conversation and remains retained there.")
            return
        if entry and entry.get("state") not in ("queued", "admitted", "next_turn"):
            if getattr(self, "_codex_recovery_pending", False):
                return
            self._codex_recovery_pending = True
            conversation, conversation_id, backend = self.conversation, self.convo_id, self.backend

            async def recover():
                from litetui.codex_steering import recover_queue_head
                try:
                    if (self.conversation is not conversation or self.convo_id != conversation_id
                            or self.backend is not backend):
                        return
                    recovered = await recover_queue_head(self, backend.app_server)
                except (model_transport.ProviderError, OSError, TimeoutError):
                    recovered = False
                finally:
                    self._codex_recovery_pending = False
                if (self.conversation is conversation and self.convo_id == conversation_id
                        and self.backend is backend):
                    if recovered:
                        self.call_after_refresh(self._flush_pending_input)
                    else:
                        self._system("Queued Codex input is retained: delivery recovery is unconfirmed or could not be saved. Reconnect to reconcile it before retrying.")
            # A chat-worker completion automatically flushes the queue. Using
            # that group here would endlessly retry an unconfirmed delivery.
            self.run_worker(recover(), group="codex-recovery", exclusive=False, exit_on_error=False)
            return
        item = self._pending_input.pop(0)
        hook_host.start_prompt(self, item)


    def refresh_skills(self) -> tuple[list[str], list[str]]:
        """Re-scan every library and rewrite the cache. Returns (added, removed).

        The delta is the point: "refreshed" tells you nothing, while "+1
        find-claude-skills" tells you the thing you just wrote was picked up.
        """
        before = {s.name for s in self.skills}
        found = skills_mod.discover_all(paths.data_root(), self.settings.skill_roots)
        skills_mod.write_cache(paths.data_root(), found, self.settings.skill_roots)
        self.skills = found
        self.skills_cached_at = 0.0
        after = {s.name for s in found}
        return sorted(after - before), sorted(before - after)

    def get_css_variables(self) -> dict:
        """Every theme resolves $thinking-text / $thinking-box / $tool-text.

        These are theme VARIABLES rather than Textual Theme fields, and the
        themes we do not author carry none of them: textual-dark, dracula,
        nord, catppuccin-mocha and friends stay registered, and textual-dark is
        this app's hard fallback whenever a saved theme name will not resolve.

        An undefined CSS variable in Textual does not quietly skip one
        declaration -- it fails the stylesheet. So without this floor, adding a
        themeable colour would have broken the app outright for anyone sitting
        on a built-in theme, which is the single most likely place to be.

        Derived from whatever the ACTIVE theme does provide, so a built-in gets
        a thinking frame in its own warning colour rather than ours.
        """
        variables = super().get_css_variables()
        try:
            defaults = themes_mod.extra_defaults(
                primary=variables.get("primary") or "#a89a80",
                bone=variables.get("foreground") or "#c8c8ce",
            )
        except Exception:
            return variables
        for key, value in defaults.items():
            if not variables.get(key):
                variables[key] = value
        return variables

    def _register_custom_themes(self) -> None:
        """Register every custom theme from settings. Idempotent — an existing
        name is overwritten, which is what makes the creator an EDITOR too.
        A corrupt entry is skipped with a note rather than killing the boot:
        settings.json is hand-editable and a typo there must cost one theme,
        not the app."""
        for name, tokens in (self.settings.custom_themes or {}).items():
            try:
                self.register_theme(themes_mod.theme_from_tokens(name, tokens))
            except Exception as e:
                self.notify(present(f"custom theme {name!r} skipped: {e}",
                                    getattr(self.settings, "error_message_style", "plain"), surface="theme"),
                            severity="warning")

    def watch_theme(self, theme_name: str) -> None:
        """Persist a theme change, wherever it came from (palette, settings).

        Without this the palette's "Change theme" lasted exactly one session
        — the pick worked, nothing recorded it, and boot reset to the default.
        Guarded: at construction settings may not exist yet, and a no-op
        write (same name) is skipped so booting never rewrites the file.
        """
        # CSS repaints itself; the footer is a pre-styled Rich Text, so rebuild
        # it on a theme switch too (including the palette's Change theme route).
        refresh_footer = getattr(self, "_refresh_ctx_label", None)
        if refresh_footer is not None:
            refresh_footer()
        st = getattr(self, "settings", None)
        if st is None or st.theme_name == theme_name:
            return
        st.theme_name = theme_name
        try:
            settings_runtime.persist_or_raise(self, st)
        except OSError:
            pass  # a theme that lasts one session beats a crash on switch

    def on_worker_state_changed(self, event) -> None:
        """The single flush point for held input — fires on every chat-group
        worker ending, whatever the reason. One site instead of a call at each
        of _stream's exits, because exits multiply and each new one would have
        to remember the flush."""
        if getattr(event.worker, "group", None) != "chat":
            return
        if (getattr(event.worker, "name", None) == "_stream"
                and event.state == WorkerState.ERROR):
            # An unexpected error bypasses _stream's normal turn_end exits.
            # Do not leave the compact seat claiming a turn still responds.
            self._now_turn_active_at = None
            self._elapsed.stop_body()
            self._paint_now()
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self.call_after_refresh(self._flush_pending_input)

    def _continue_interrupted_compact(self, continuation: tuple | None) -> None:
        """One-shot maintenance continuation, scoped to the interrupted turn."""
        if continuation is None or self._interrupted_compact_resume is not continuation:
            return
        backend, convo, started = continuation
        self._interrupted_compact_resume = None
        if (self.backend is not backend or self.convo_id != convo
                or self._active_turn_started_at != started or self._stop_requested):
            return
        self._wake_after_compact()  # existing stop, queued-input, busy and authority guards

    def _wake_after_compact(self) -> None:
        """The post-compaction ping: one user message that says "resume the
        in-flight task, or say standing by", then a normal turn.

        Runs as a plain callback, SCHEDULED by _compact - never called from
        inside it. _stream is exclusive work in the same "chat" group as
        _compact, and a direct call from inside the compact worker would
        cancel the compaction that is still unwinding. The guard covers the
        window between scheduling and firing, in which a real user turn may
        have claimed the chat group first: that turn wins, and the ping is
        dropped rather than queued behind it.
        """
        if restart_checkpoint.is_held(self):
            return
        if self._chat_running():
            return
        if self._pending_input:
            # A REAL user message is waiting — it is a better wake than the
            # synthetic ping, and the flush is about to deliver it.
            return
        if self._turn_abandoned:
            # The last turn was KILLED by the user, not finished. "Resume the
            # in-flight task" is the wrong thing to say about a task they
            # deliberately stopped, and stopping is itself one of the ways a
            # compaction gets scheduled (see _stream's stop branch). ABANDONED
            # only — a turn that merely ENDED still wakes, which is the whole
            # feature. Cleared at the next turn's start, never here.
            return
        # T1043 (Dijkstra B2): this ping calls _stream itself, so it meets the
        # fleet floor itself. Said once; nothing appended, no turn started.
        why = seat_authority.floor_refusal(self, "compact-wake")
        if why is not None:
            self._system(why)
            return
        self._materialise_convo()
        wake = self._ordinary_prompt_text("wake-after-compact", fresh=True)
        self._user_bubble(wake, False)
        self._hooks_suppressed = True
        self._append({"role": "user", "content": wake})
        self._stream()

    def _record_native_usage(self, usage) -> None:
        """Publish native accounting even when context occupancy is unchanged."""
        self._record_usage(usage)
        previous = self.ctx_used
        window = getattr(usage, "max_context_tokens", None)
        if window is not None:
            self.ctx_max = window
            self.ctx_loaded = True
        self.ctx_used = getattr(usage, "context_tokens", None)
        # Changed values publish through watch_ctx_used. Equal occupancy can
        # still carry new cumulative/turn counters or a changed native window.
        if self.ctx_used == previous:
            self._rpc_emit_usage(self.ctx_used)

    def _record_usage(self, usage) -> None:
        """Last provider usage, numeric-only; cache hits do not reduce context."""
        self.last_usage = {
            key: model_transport.numeric_usage(getattr(usage, key, None))
            for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                        "cached_tokens", "cache_write_tokens", "input_tokens_details",
                        "usage_details", "context_tokens", "max_context_tokens",
                        "latest_request_usage", "thread_usage", "turn_usage")
        }

    def _run_self_compaction(self, request) -> None:
        # A newer user turn or a switched conversation wins the scheduling race.
        if (self._stop_requested or self._chat_running()
                or request.conversation_id != self.convo_id
                or not self.self_compaction.supported()):
            self._system("Self-compaction request cancelled because the conversation changed or a turn took priority.")
            return
        self._compact(
            f"Agent's reason for compaction: {request.reason}\n\n"
            f"Agent's continuity notes:\n{request.handoff}",
            handoff=request.handoff,
        )

    async def _owner_gate(self, before: owner_mode.NowSnapshot) -> tuple[bool, str]:
        """Owner mode: (ok, reason) for "NOW.md changed during compaction and owner-handoff committed it".

        The single gate every backend calls AFTER STEP 1 and BEFORE anything is truncated.
        """
        session = getattr(self, "_agent_session", None)
        agent_id = session.authority.agent_id if session is not None else None
        return await owner_mode.owner_gate(self._owner_memory_dir, before, agent_id)

    async def _owner_drive_turn(self, text: str, *, restart_maintenance=None) -> bool:
        """Owner mode: send `text` as ONE normal user turn through the engine and wait for it.

        Runs the real turn loop inline. It cannot start the `_stream` worker: `_compact` is
        in the same exclusive "chat" group, so starting it would cancel the compaction.
        False when the turn was not admitted or the user stopped it.
        """
        if (restart_checkpoint.is_held(self)
                and not restart_checkpoint.maintenance_permitted(self, restart_maintenance)):
            self._system("Restart hold refused the owner maintenance turn; context was not compacted.")
            return False
        item = {"content": text, "text": text, "source": "compact",
                "tool_profile": seat_authority.seat_profile(self)}
        admission = ({"restart_maintenance": restart_maintenance} if restart_maintenance is not None else {})
        if not hook_host.accept_prompt(self, item, **admission):
            self._system("The owner STEP 1 turn was not admitted; the context was not compacted.")
            return False
        from litetui.turn_deferral import STREAM_DEFERRED, STREAM_REFUSED
        result = await LiteTUI._stream.__wrapped__(self, restart_maintenance=restart_maintenance)
        if result is STREAM_DEFERRED:
            self._system("Owner maintenance was deferred; context was not compacted.")
            return False
        if result is STREAM_REFUSED:
            self._system("The owner STEP 1 turn was refused; the context was not compacted.")
            return False
        if self._stop_requested:
            self._system("Stopped; the context was not compacted.")
            return False
        return True

    async def _owner_codex_step_one(self, *, restart_maintenance=None) -> tuple[bool, str | None]:
        """Owner mode on Codex: STEP 1 as a driven turn, the gate, one retry. (proceed, why-not-committed).

        Codex's own auto-compaction cannot be intercepted (named limit); this runs on a
        manual /compact, which is why the 70% reminder exists.
        """
        owner_dir, before = self._owner_memory_dir, self._owner_compact_now
        if before is None:
            before = owner_mode.NowState.ABSENT
        text = owner_mode.compact_prompt(owner_dir, summary=False, app=self, fresh=True)
        why = None
        for attempt in (1, 2):
            if attempt == 1:
                self._system("Owner mode: asking the seat to write NOW.md before Codex compacts…")
            else:
                self._system(f"NOW.md was not saved ({why}); asking once more.")
            if not await self._owner_drive_turn(text, restart_maintenance=restart_maintenance):
                return False, None
            passed, why = await self._owner_gate(before)
            if passed:
                return True, None
            text = owner_mode.retry_text(why, owner_dir, summary=False)
        return True, why

    def _owner_context_reminder(self, value: int | None) -> None:
        """Owner mode, every backend: one system message each time the context rises through 70%."""
        if getattr(self, "_owner_memory_dir", None) is None:
            return
        # An unknown reading (None) or window is not "below 70%": it must not re-arm (T0483-C).
        if value is None or not self.ctx_max:
            return
        if value == getattr(self, "_ctx_estimate", None):
            return  # an estimate the next frame may take back would repeat the reminder
        crossed = value * 100 >= self.ctx_max * owner_mode.REMINDER_AT_PERCENT
        if crossed and not self._owner_reminded:
            self._owner_reminded = True
            self._system(owner_mode.context_reminder(value * 100 // self.ctx_max))
        elif not crossed:
            self._owner_reminded = False

    @work(exclusive=True, group="chat")
    async def _compact(self, extra: str = "", *, handoff: str | None = None) -> None:
        if getattr(self, '_agent_session', None) is not None:
            try:
                LiteTUI._validate_owned_execution(self, chat_effort=False)
            except (ValueError, OSError, llm_backend.BackendError) as exc:
                self._system(str(exc))
                return
        with restart_checkpoint.compaction_scope(self) as restart_maintenance:
            if restart_maintenance is False:
                self._emit_compaction("restart-held")
                return
            await LiteTUI._compact_body(self, extra, handoff=handoff, restart_maintenance=restart_maintenance)

    async def _compact_body(self, extra: str = "", *, handoff: str | None = None, restart_maintenance=None) -> None:
        # Snapshot before STEP 1: content, not filesystem clocks, proves a rewrite.
        self._owner_compact_now: owner_mode.NowSnapshot | None = None
        owner_dir = getattr(self, '_owner_memory_dir', None)
        if owner_dir is not None:
            # T0483-B: a cancelled compaction's handoff commit lands before this STEP 1 snapshots.
            await owner_mode.settle_inflight_handoff(owner_dir)
            try:
                self._owner_compact_now = (Path(owner_dir) / owner_mode.NOW).read_bytes()
            except OSError:
                self._owner_compact_now = owner_mode.NowState.ABSENT
        if getattr(self.backend, "owns_native_turns", False):
            # LiteTUI's own compaction, adapted in the Claude layer (the user
            # 2026-09-24: "I want to only change Claude"). Nothing below runs.
            from litetui.claude_compact import compact
            auto = getattr(self, "_compact_is_auto", False)
            self._compact_is_auto = False
            await compact(self, extra, auto=auto, handoff=handoff, owner_before=self._owner_compact_now)
            return
        if hasattr(getattr(self, "backend", None), "app_server"):
            self._stop_requested = False
            self._stop_reason = None
            self._stop_cause = None
            owner_failure = None
            if getattr(self, "_owner_memory_dir", None) is not None:
                # Codex compacts natively and has no STEP 1, so owner mode drives one
                # normal turn first (NOW.md and DOMAIN.md), gates it, THEN compacts.
                proceed, owner_failure = await self._owner_codex_step_one(restart_maintenance=restart_maintenance)
                if not proceed:
                    return
            if (restart_checkpoint.is_held(self)
                    and not restart_checkpoint.maintenance_permitted(self, restart_maintenance)):
                self._emit_compaction("restart-held")
                return
            self._system("Codex is compacting its context…")
            try:
                await model_transport.for_app(self).compact()
            except model_transport.ProviderError as error:
                self._system(str(error))
            else:
                self._system("Codex context compacted. The displayed transcript is preserved.")
            if owner_failure:
                self._system(owner_mode.not_committed_note(owner_failure))
            return
        # A new operation gets a fresh cancellation latch, not the prior turn's.
        # Keep _turn_abandoned: maintenance must not revive stopped user work.
        self._stop_requested = False
        self._stop_reason = None
        self._stop_cause = None
        continuation = getattr(self, "_interrupted_compact_resume", None)
        # Consume on failure/refusal; successful maintenance re-arms its callback.
        self._interrupted_compact_resume = None
        # Read-and-clear FIRST: the early returns below must also consume
        # the flag, or an aborted autocompact marks the next MANUAL one auto.
        auto = getattr(self, "_compact_is_auto", False)
        self._compact_is_auto = False
        system = (
            self.conversation[0]
            if self.conversation and self.conversation[0].get("role") == "system"
            else None
        )
        body = self.conversation[1:] if system else list(self.conversation)
        if len(body) < 3:
            self._emit_compaction("too_short", kept_recent=len(body))
            if auto and self.backend.name in window_offer.LOADABLE:  # the server refused a first message
                window_offer.offer(self, None)
                return
            self._system("Nothing to compact yet — have a conversation first.")
            return

        # T1460: a token-sized verbatim tail (Pi keepRecentTokens) — the newest
        # ~compact_keep_recent_tokens, cut only at complete tool boundaries. The
        # message count stays as the floor for degenerate histories. The getattr
        # default 0: a settings fake without the key keeps the old behaviour.
        tail = self._safe_tail_tokens(
            body,
            getattr(self.settings, "compact_keep_recent_tokens", 0),
            self.settings.compact_keep_recent)
        head = body[: len(body) - len(tail)] if tail else body
        if not head:
            self._system("Nothing to compact — everything is already recent.")
            # THE ONE THAT COST ME FOUR MEASUREMENT RUNS. A window filled by
            # the NEWEST message is a window compaction must PRESERVE, so it
            # can never shrink it -- and with no event, a host cannot tell
            # that from a compaction that never ran. See T827.
            self._emit_compaction("already_recent",
                                  tokens_before=self.ctx_used,
                                  tokens_before_exact=LiteTUI._ctx_exact(self),
                                  kept_recent=len(tail))
            return

        # T1460 rolling summary: the previous compaction's pair sits at the FRONT
        # of the body (the rebuilt shape is [system?] + pair + tail), so the head
        # is the NEWLY AGED slice only. The pair is pulled out and carried as
        # explicit previous-summary context (Pi passes previousSummary separately
        # instead of re-feeding it as conversation), so a pass never re-summarises
        # the original window.
        prev_summary = self._previous_summary_text(body)
        head_for_summary = self._strip_summary_pair(head) if prev_summary else head
        order_block = (first_order.block(body, prev_summary, self.convo_path)
                       if getattr(self.settings, "compact_keep_first_order", False) else "")
        # T1460 cumulative file lists: carried from the previous summary's tags
        # plus every read/write/edit path in the slice being summarised now.
        carried_read, carried_modified = (self._file_lists_from_text(prev_summary)
                                          if prev_summary else ([], []))
        pass_read, pass_modified = self._file_ops_in(head_for_summary)
        files_read = self._merge_paths(carried_read, pass_read)
        files_modified = self._merge_paths(carried_modified, pass_modified)
        # T1460: a near-full window is never summarised in one pass (Ryan
        # 2026-12-07). When the slice to summarise is estimated over the chunk
        # budget, the head is split into slices, each summarised by one short
        # request, and the round loop below merges them through STEP 1.
        head_tokens = (sum(self._msg_wire_chars(m) for m in head_for_summary) + 3) // 4
        chunk_budget = getattr(self.settings, "compact_chunk_tokens", 0)
        if chunk_budget > 0 and self.ctx_max:
            # A chunk must still leave room for its own request: half the window.
            chunk_budget = min(chunk_budget, max(8192, self.ctx_max // 2))
        chunked = chunk_budget > 0 and head_tokens > chunk_budget

        compact_prompt = self._ordinary_prompt_text("compact", fresh=True)
        bench = getattr(self, "_bench", None)
        if bench is not None:
            compact_prompt = litebench_mode.compact_prompt(compact_prompt)
        compact_started = time.perf_counter()
        trigger_tokens = self.ctx_used
        trigger_exact = LiteTUI._ctx_exact(self)
        before_chars = self._msg_chars(self.conversation)
        before_count = len(self.conversation)
        # Owner mode swaps STEP 1 (NOW.md rewrite + DOMAIN.md append in the owner folder).
        owner_dir = getattr(self, '_owner_memory_dir', None)
        compact_text = owner_mode.compact_prompt(owner_dir, app=self, fresh=True) if owner_dir is not None else compact_prompt
        owner_before = getattr(self, '_owner_compact_now', None) if owner_dir is not None else None
        owner_failure = None  # why NOW.md was not committed, once the one retry is spent
        owner_retried = False
        owner_first_summary = ""
        owner_retry_gated = False  # the gate has run on the retry's result
        tail_tokens = (self._msg_chars(tail) + 3) // 4
        card = CompactionCard(
            plan=(f"{len(head)} messages \u2192 summary \u00b7 keeping the "
                  f"last {len(tail)} (~{tail_tokens:,} tokens) verbatim"
                  + (" \u00b7 chunked map-reduce" if chunked else "")
                  + f" \u00b7 {before_chars:,} chars before"),
            prompt_text=compact_text + (f"\n\n{extra}" if extra else ""),
            auto=auto,
        )
        # AWAITED: mount() only schedules composition. The first stream
        # chunk can arrive before the card's children exist, and mounting a
        # thinking block `before=self.body` then dies with MountError —
        # body has no parent yet. Awaiting makes the card whole first.
        await self.query_one("#chat-log").mount(card)
        self._compact_card = card
        # The shared elapsed loop retires after ~1s idle, and a compaction can
        # begin with nothing else in flight -- without this the clock never ticks.
        self._elapsed.ensure_running()
        self._scroll_down()

        # T1460: the compaction prompt carries the rolling context — the
        # previous summary to merge (if any) and the carried file lists. In
        # chunk mode the raw head NEVER goes in a request: slice summaries
        # stand in for it (the chunk phase after the readiness check fills the
        # context message in).
        prompt_content = compact_text + (f"\n\n{extra}" if extra else "")
        if prev_summary:
            prompt_content += (
                "\n\n[Previous summary — carried from the last compaction (a "
                "pre-compaction handoff inside it belongs in Next Steps). Merge "
                "it into your structured summary: fold its Goal, decisions, "
                "paths, numbers and open items into the sections, dropping "
                "nothing.]\n" + prev_summary)
        if order_block:
            prompt_content += first_order.PROMPT_NOTE
        if files_read or files_modified:
            prompt_content += (
                "\n\n[Carried file lists — merge into your <read-files> / "
                "<modified-files> blocks and add anything new this pass "
                "touched.]\n" + self._file_tag_block(files_read, files_modified))
        if chunked:
            ask = [{"role": "user", "content": prompt_content}]
            if system:
                ask.insert(0, plain_start.compaction_system(self, system))
            # No cache-friendly prefix in chunk mode: the raw head is never sent.
            compact_tools = None
            head_only_ask = ask
        else:
            ask = list(head_for_summary) + [
                {"role": "user", "content": prompt_content}
            ]
            if system:
                # Merge the live store in, so it can see what memory.md already
                # holds and update rather than duplicate.
                ask.insert(0, plain_start.compaction_system(self, system))
            # NInfer prefix cache (Ryan 2026-11-08): the request above has a different system text (the live store appended),
            # no tail and a different tools array, so the server re-read the whole 83k-token prompt from zero (~6 min, 0 reused,
            # while turns that reuse the prefix take 3 s). Send the conversation EXACTLY as the last turn did, the same tools
            # array, and put everything compaction adds in ONE final user message; only that message is new to the server.
            compact_tools = None
            head_only_ask = ask  # the request without the cache-friendly full prefix: the fallback when the window is already full
            if self._prefix_cache_backend() and getattr(self, "_last_chat_tools", None) is not None:
                try:
                    prefix = self._request_messages()
                except Exception:
                    prefix = None  # scoped-guidance error and the like: keep the old request
                if prefix:
                    live_block = plain_start.compaction_store(self) if system else ""
                    ask = prefix + [{"role": "user", "content": (
                        prompt_content
                        + f"\n\nThe last {len(tail)} messages stay verbatim after your summary: summarize only what came before them."
                        + (f"\n\n{live_block}" if live_block else ""))}]
                    compact_tools = self._last_chat_tools

        # Tools are passed so STEP 1 of COMPACT_PROMPT can actually happen.
        # Without them the instruction to persist is theatre: the model narrates
        # writing files and nothing reaches disk.
        summary = ""
        slice_summaries: list[str] = []  # T1460 chunk mode: one entry per slice
        writes: list[str] = []
        rounds: list[dict] = []
        stream = None
        try:
            # ONCE, before the first round — the answer cannot change midway
            # through a compaction, and asking per round would multiply the
            # bound below by compact_max_tool_iters. Bounded because this is
            # maintenance, not a turn: see COMPACT_READY_TIMEOUT_S. Said on
            # the card first, so a wait that does happen is explained rather
            # than looking like a hang — the card exists to stop compaction
            # being a spinner and a prayer.
            card.set_status(f"checking {self.model_id} is ready")
            await self._ensure_chat_ready(timeout=COMPACT_READY_TIMEOUT_S)
            # A counter, not range(): the owner retry gets its OWN budget of rounds (below),
            # so STEP 1 spending all of compact_max_tool_iters cannot starve the retry.
            round_no, round_budget = 0, self.settings.compact_max_tool_iters
            compact_scale = await asyncio.to_thread(getattr(self, "_effort_scale_now", lambda: None))
            learned_cap = None  # the room a server once named; later rounds start from it
            # Messages of the conversation itself at the front of `ask`; what follows is compaction's own.
            sent_len = len(ask) - 1 if compact_tools is not None else 0
            tail_sent = compact_tools is not None and bool(tail)
            said_cut = False
            # T1460 chunked map-reduce: the head is too big for one safe pass,
            # so each slice gets ONE short request (tools off, serialized text,
            # tool results capped), and the round loop below merges the slice
            # summaries through STEP 1 like any other compaction. Every request
            # stays far from the window — that is the whole point (Ryan
            # 2026-12-07: never summarise a near-full window in one pass).
            if chunked:
                slices = self._chunk_head(head_for_summary, chunk_budget)
                slice_max = max(1024, self.settings.compact_max_tokens // 3)
                for si, slice_msgs in enumerate(slices, 1):
                    if self._stop_requested:
                        self._turn_abandoned = True
                        card.fail("stopped — conversation unchanged")
                        self._system(self._stop_reason or "[stopped by you]")
                        return
                    slice_text = self._serialize_slice(slice_msgs)
                    card.set_status(f"slice {si}/{len(slices)} · {len(slice_text):,} chars")
                    slice_started = time.perf_counter()
                    slice_kwargs = TurnEngine.compact_request(
                        model_id=self.model_id,
                        messages=[{"role": "user",
                                   "content": SLICE_PROMPT + "\n\n" + slice_text}],
                        max_tokens=slice_max,
                        thinking_level=self.settings.compact_thinking_level,
                        tools_enabled=False,
                        tools=None,
                        backend_name=self.backend.name,
                        graded_thinking_models=self.settings.lmstudio_graded_thinking_models,
                        thinking_budget=TurnEngine.thinking_budget_for(self.settings, self.backend.name),
                        effort_scale=compact_scale,
                        supported_reasoning_levels=(
                            self.backend.reasoning_levels(self.model_id)
                            if hasattr(self.backend, "reasoning_levels") else ()
                        ),
                        model_reasoning_effort=(
                            self.backend.request_overrides(self.model_id).get("reasoning_effort")
                            if hasattr(self.backend, "request_overrides") else None
                        ),
                    )
                    slice_kwargs["stream_options"] = {"include_usage": True}
                    self._eta.clear_prefill()
                    stream = await model_transport.for_app(self).create(
                        purpose="compaction", **slice_kwargs)
                    slice_out = ""
                    first_chunk_s = None
                    async for chunk in stream:
                        if not chunk.choices:
                            continue
                        delta = chunk.choices[0].delta
                        content = getattr(delta, "content", None)
                        if first_chunk_s is None and (
                            content
                            or getattr(delta, "reasoning", None)
                            or getattr(delta, "reasoning_content", None)
                            or getattr(delta, "tool_calls", None)
                        ):
                            first_chunk_s = time.perf_counter() - slice_started
                        if content:
                            slice_out += content
                    slice_out = slice_out.strip()
                    # record_round reads first_chunk_s and tools_s unconditionally
                    # (widgets.py); a slice timing missing them died here as a
                    # KeyError dressed up as server speech (2026-12-09, live).
                    timing = {"round": si, "model_s": time.perf_counter() - slice_started,
                              "first_chunk_s": first_chunk_s, "tools_s": 0.0,
                              "slice": si, "of": len(slices)}
                    rounds.append(timing)
                    card.record_round(timing)
                    if not slice_out:
                        # Same failure shape as "no summary produced": the
                        # reasoning trace may have eaten the slice budget.
                        self._autocompact_failed_at = self.ctx_used
                        card.fail("failed — slice produced no summary · conversation unchanged")
                        self._system(
                            f"Compact failed — slice {si}/{len(slices)} produced no "
                            "summary text (the reasoning trace may have eaten the "
                            "slice budget). Raise Compact max tokens, or lower "
                            "Compact thinking level, in /settings. Conversation "
                            "unchanged.")
                        self._emit_compaction("failed",
                                              tokens_before=self.ctx_used,
                                              tokens_before_exact=LiteTUI._ctx_exact(self),
                                              kept_recent=len(tail))
                        return
                    slice_summaries.append(slice_out)
                # The merge request's context: slice summaries stand in for the
                # raw head (which never goes in a request in chunk mode).
                context = CHUNK_CONTEXT_PREFIX + "\n\n" + "\n\n".join(
                    f"=== slice {i}/{len(slice_summaries)} ===\n{text}"
                    for i, text in enumerate(slice_summaries, 1))
                ask[-1]["content"] = context + "\n\n" + ask[-1]["content"]
            while round_no < round_budget:
                round_no += 1
                round_started = time.perf_counter()
                first_chunk_s = None
                round_usage = None
                kwargs = TurnEngine.compact_request(
                    model_id=self.model_id,
                    messages=ask,
                    max_tokens=self.settings.compact_max_tokens,
                    thinking_level=self.settings.compact_thinking_level,
                    tools_enabled=self.tools_enabled,
                    tools=compact_tools if compact_tools is not None else plain_start.tools_for(self, self._all_tools()),  # advertised even when OFF — see turn_engine
                    backend_name=self.backend.name,
                    graded_thinking_models=self.settings.lmstudio_graded_thinking_models,
                    thinking_budget=TurnEngine.thinking_budget_for(self.settings, self.backend.name),
                    effort_scale=compact_scale,
                    pinned_effort=(getattr(self, "_last_chat_effort", None) if compact_tools is not None
                                       else TurnEngine.UNPINNED),
                    supported_reasoning_levels=(
                        self.backend.reasoning_levels(self.model_id)
                        if hasattr(self.backend, "reasoning_levels") else ()
                    ),
                    model_reasoning_effort=(
                        self.backend.request_overrides(self.model_id).get("reasoning_effort")
                        if hasattr(self.backend, "request_overrides") else None
                    ),
                )

                if learned_cap:  # the room a server named is a TOTAL: clamp after the thinking room is added
                    kwargs["max_tokens"] = min(kwargs["max_tokens"], learned_cap)
                if compact_tools is not None:
                    from litetui.turn_engine import pin_effort
                    kwargs["extra_body"] = pin_effort(kwargs.get("extra_body") or {},
                                                      getattr(self, "_last_chat_effort", None),
                                                      getattr(self, "_last_chat_effort_placement", None))
                kwargs["stream_options"] = {"include_usage": True}
                # Fresh request: drop the previous round's prefill so a stale
                # 100% never shows while this prompt is still being sent
                # (same rule as _stream's clear at request start).
                self._eta.clear_prefill()
                try:
                    stream = await model_transport.for_app(self).create(purpose="compaction", **kwargs)
                except Exception as refused:
                    # The cache-friendly request carries the WHOLE conversation plus the compaction prompt,
                    # so a window that is already full (a turn of many large reads can take it from under the
                    # threshold to 100%) overflows it. Believe the engine's refusal and resend the head only
                    # (the tail stays verbatim), the way compaction worked before the prefix-cache request.
                    # A server that answers with a number instead of that code says the same thing when the number is
                    # too small to compact in. 2026-12-17: 2,561 tokens was taken for a summary and the next round
                    # was over the window; the kept tail alone was 29,000.
                    hint = TurnEngine.max_tokens_hint(str(refused))
                    if compact_tools is not None and (_context_exceeded(refused) or (
                            tail_sent and hint is not None and hint < TurnEngine.COMPACT_ROOM_MIN)):
                        self._system("The full-context compaction request did not fit this engine's window; "
                                     "retrying with only the older messages.")
                        # The head, rendered as the chat turns rendered it (message 0 untouched, the same tools array and
                        # effort), so the server can still restore its stored prefix: the first fallback sent a different
                        # system text and tools and re-read all 125,834 tokens from zero (request 13, TTFT 1m21s).
                        later = ask[sent_len + 1:]  # this compaction's finished rounds: their writes already landed
                        ask, compact_tools = head_only_ask, None
                        try:
                            chat_prefix = self._request_messages()
                            head_prefix = chat_prefix[:len(chat_prefix) - len(tail)] if tail else chat_prefix
                            if len(head_prefix) >= 2 and getattr(self, "_last_chat_tools", None) is not None:
                                live_block = plain_start.compaction_store(self) if system else ""
                                ask = head_prefix + [{"role": "user", "content": (
                                    prompt_content
                                    + f"\n\nThe last {len(tail)} messages stay verbatim after your summary: summarize only what came before them."
                                    + (f"\n\n{live_block}" if live_block else ""))}]
                                compact_tools = self._last_chat_tools
                        except Exception:
                            ask, compact_tools = head_only_ask, None  # scoped-guidance error and the like: the plain head
                        sent_len, tail_sent = len(ask) - 1, False
                        ask = ask + later
                        prior_max_tokens = kwargs["max_tokens"]  # the total this round already had; the raise below is on the base
                        kwargs = TurnEngine.compact_request(
                            model_id=self.model_id,
                            messages=ask,
                            max_tokens=self.settings.compact_max_tokens,
                            thinking_level=self.settings.compact_thinking_level,
                            tools_enabled=self.tools_enabled,
                            tools=compact_tools if compact_tools is not None else plain_start.tools_for(self, self._all_tools()),
                            backend_name=self.backend.name,
                            graded_thinking_models=self.settings.lmstudio_graded_thinking_models,
                            thinking_budget=TurnEngine.thinking_budget_for(self.settings, self.backend.name),
                            effort_scale=compact_scale,
                            pinned_effort=(getattr(self, "_last_chat_effort", None) if compact_tools is not None
                                               else TurnEngine.UNPINNED),
                            supported_reasoning_levels=(
                                self.backend.reasoning_levels(self.model_id)
                                if hasattr(self.backend, "reasoning_levels") else ()
                            ),
                            model_reasoning_effort=(
                                self.backend.request_overrides(self.model_id).get("reasoning_effort")
                                if hasattr(self.backend, "request_overrides") else None
                            ),
                        )
                        if tail:
                            learned_cap = None  # that number was the longer request's room
                        else:
                            kwargs["max_tokens"] = min(kwargs["max_tokens"], prior_max_tokens)
                        if compact_tools is not None:
                            from litetui.turn_engine import pin_effort
                            kwargs["extra_body"] = pin_effort(kwargs.get("extra_body") or {},
                                                              getattr(self, "_last_chat_effort", None),
                                                              getattr(self, "_last_chat_effort_placement", None))
                        kwargs["stream_options"] = {"include_usage": True}
                        self._eta.clear_prefill()
                        try:
                            stream = await model_transport.for_app(self).create(purpose="compaction", **kwargs)
                            refused = None
                        except Exception as again:  # noqa: BLE001 - read below, then raised if it names no room
                            refused = again  # the shorter request has a number of its own
                    if refused is not None:
                        # REACTIVE ONLY: no prompt size is estimated anywhere. When a server
                        # refuses max_tokens and names the room it has ("... at most 16300"),
                        # believe it and retry once at that number. Anything else is raised as is.
                        hint = TurnEngine.max_tokens_hint(str(refused))
                        if not (hint and TurnEngine.COMPACT_MIN_RETRY_TOKENS <= hint < kwargs["max_tokens"]):
                            raise refused  # noqa: TRY201 - may be the second refusal, not the one being handled
                        if not said_cut:
                            said_cut = True
                            self._system(
                                f"The server has room for {hint:,} tokens of summary, not "
                                f"{kwargs['max_tokens']:,}; retrying with {hint:,}."
                            )
                        learned_cap = hint
                        kwargs["max_tokens"] = hint
                        self._eta.clear_prefill()
                        stream = await model_transport.for_app(self).create(purpose="compaction", **kwargs)
                provider_metadata = None
                text_full = ""
                reasoning_full = ""
                tool_acc: dict = {}
                tool_msgs: dict = {}
                # Twin of the delta assembly in _stream, deliberately: the
                # compaction card speaks the same grammar as a normal turn
                # because it reuses the same chunk shapes and widgets.
                async for chunk in stream:
                    provider_metadata = getattr(chunk, "provider_metadata", None) or provider_metadata
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        round_usage = {
                            key: model_transport.numeric_usage(getattr(usage, key, None))
                            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        }
                    # NInfer publishes prompt-processing progress as its own
                    # chunks BEFORE the first output delta. Read them into the
                    # shared ETA state so the card shows the SAME measured
                    # "prefill XX%" a normal turn does — the twin of _stream's
                    # read, and why compaction previously had no prefill time.
                    pp = getattr(chunk, "prompt_progress", None)
                    if pp is None:
                        _extra = getattr(chunk, "model_extra", None)
                        if _extra:
                            pp = _extra.get("prompt_progress")
                    if pp is not None:
                        self._eta.note_prefill(pp)
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if first_chunk_s is None and (
                        getattr(delta, "content", None)
                        or getattr(delta, "reasoning", None)
                        or getattr(delta, "reasoning_content", None)
                        or getattr(delta, "tool_calls", None)
                    ):
                        first_chunk_s = time.perf_counter() - round_started
                    token = getattr(delta, "reasoning_content", None) or getattr(
                        delta, "reasoning", None
                    )
                    if token:
                        reasoning_full += token
                        card.think(token)
                        self._scroll_down()
                    if delta.content:
                        card.thinking_done()
                        text_full += delta.content
                        card.body.content = Text(text_full + " \u258c")
                        card.set_status(
                            f"round {round_no} \u00b7 summary "
                            f"{len(text_full):,} chars"
                        )
                        self._scroll_down()
                    for tc in (getattr(delta, "tool_calls", None) or []):
                        card.thinking_done()
                        idx, named_now, argued_now = TurnEngine.accumulate_tool_call(
                            tool_acc, tc
                        )
                        if named_now and idx not in tool_msgs:
                            msg = ToolMessage(tool_acc[idx]["name"])
                            tool_msgs[idx] = msg
                            card.add_tool(msg)
                            # Only on creation here, unlike _stream: the card
                            # scrolls when a tool APPEARS, not per fragment.
                            self._scroll_down()
                        if argued_now and idx in tool_msgs:
                            tool_msgs[idx].set_args(tool_acc[idx]["arguments"])

                # The model phase is over: stop showing prefill while tools run
                # (nothing is being prefilled then) and start the next round's
                # readout fresh.
                self._eta.clear_prefill()
                model_s = time.perf_counter() - round_started
                timing = {"round": round_no, "model_s": model_s,
                          "first_chunk_s": first_chunk_s, "tools_s": 0.0,
                          "usage": round_usage}
                rounds.append(timing)
                card.thinking_done()
                if not tool_acc:
                    card.record_round(timing)
                    summary = text_full.strip()
                    if owner_before is not None and summary:
                        # The model is done with STEP 1 and STEP 2. Before anything is
                        # truncated: did NOW.md change, and did owner-handoff commit it?
                        passed, why = await self._owner_gate(owner_before)
                        owner_failure = None if passed else why
                        owner_retry_gated = owner_retried
                        if not passed and not owner_retried:
                            owner_retried = True
                            owner_first_summary = summary
                            round_budget = round_no + self.settings.compact_max_tool_iters
                            self._system(f"NOW.md was not saved ({why}); asking once more.")
                            card.set_status("NOW.md was not committed; asking once more")
                            ask.append({"role": "assistant", "content": text_full,
                                        **({"reasoning_content": reasoning_full} if reasoning_full else {})})
                            ask.append({"role": "user", "content": owner_mode.retry_text(why, owner_dir)})
                            continue
                    break

                # The model called tools (persisting durable state before the
                # history is destroyed). Record its turn, run them VISIBLY,
                # feed the results back, go round again.
                ask.append({
                    "role": "assistant",
                    **({"provider_metadata": provider_metadata} if provider_metadata else {}),
                    "content": text_full or None,
                    # The reply as the engine holds it. A chat turn resends its reasoning (_stream); an engine that keeps
                    # reasoning in its state (NInfer --preserve-thinking) resumes a sequence only from an exact replay, so a
                    # round resent without it re-read the whole prompt (Ryan 2026-11-21: 123k tokens, 66 s, every round).
                    **({"reasoning_content": reasoning_full} if reasoning_full else {}),
                    "tool_calls": [
                        {
                            "id": slot["id"] or f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": slot["name"],
                                "arguments": slot["arguments"],
                            },
                        }
                        for i, slot in sorted(tool_acc.items())
                    ],
                })
                card.set_status(
                    f"round {round_no} \u00b7 running {len(tool_acc)} tool call(s)"
                )
                tools_started = time.perf_counter()
                for i, slot in sorted(tool_acc.items()):
                    fname = slot["name"]
                    ok = True
                    if self._stop_requested:
                        result, ok = "[cancelled] not executed — turn stopped", False
                    elif bench is not None:
                        result, ok = litebench_mode.NO_TOOL_NOW, False
                    else:
                        try:
                            fargs = json.loads(slot["arguments"] or "{}")
                            if not isinstance(fargs, dict):
                                raise ValueError("arguments must be a JSON object")
                            result, ok = await self._execute_tool(fname, fargs, hooks_enabled=False)
                            if ok and fname == "write":
                                writes.append(str(fargs.get("path", "?")))
                        except Exception as e:
                            result = f"[error] {type(e).__name__}: {e}"
                            ok = False
                    if i in tool_msgs:
                        tool_msgs[i].set_result(
                            present(str(result), self.settings.error_message_style, surface="tool")
                            if not ok else str(result), ok)
                    ask.append({
                        "role": "tool",
                        "tool_call_id": slot["id"] or f"call_{i}",
                        "name": fname,
                        "content": await tool_context.admit_tool_result(
                            str(result), self.convo_dir, paths.data_root(), fname),
                    })
                timing["tools_s"] = time.perf_counter() - tools_started
                card.record_round(timing)
                self._scroll_down()
                if self._stop_requested:
                    self._turn_abandoned = True
                    card.fail("stopped — conversation unchanged")
                    self._system(self._stop_reason or "[stopped by you]")
                    return
            if owner_before is not None and owner_retried and not owner_retry_gated:
                # The retry spent its whole budget on tool calls and never summarised, so no
                # gate has judged what it wrote. Judge it now, before anything is truncated.
                passed, why = await self._owner_gate(owner_before)
                owner_failure = None if passed else why
        except Exception as e:
            self._autocompact_failed_at = self.ctx_used
            # The repr goes to the sink; card and chat get plain words. A
            # BackendError's message IS already plain words (cleaned at source)
            # — that is the WHY ('m1' is not loaded — /load m1 first...), and a
            # compaction that refuses without saying why reads as a hang.
            runtime_log.record_error(
                "compact_failed",
                detail=f"{type(e).__name__}: {e}",
                exc=e,
            )
            card.fail("failed \u2014 conversation unchanged")
            said = _plain_backend_error(e, self.backend)
            if said.startswith("Something went wrong talking to the model server"):
                # The generic sentence hides what the server said; a compaction refusal
                # is exactly when the server's own words are the useful part. But only
                # when the words ARE the server's: provenance decides attribution. A
                # local KeyError used to be dressed up as server speech ("The server
                # said: 'first_chunk_s'", 2026-12-09 live), sending the seat after an
                # engine that was never involved.
                detail = _detail_sentence(e)
                if getattr(e, "status_code", None) is not None or getattr(e, "body", None) is not None:
                    said = f"{said} The server said: {detail}" if detail else said
                else:
                    said = (f"Compaction died locally, not at the server — "
                            f"{type(e).__name__}: {e}")
            self._system(
                f"Compact failed — conversation unchanged.\n"
                f"{said}"
            )
            self._emit_compaction("failed",
                                  tokens_before=self.ctx_used,
                                  tokens_before_exact=LiteTUI._ctx_exact(self),
                                  kept_recent=len(tail))
            return
        finally:
            self._eta.clear_prefill()
            if hasattr(stream, "close"):
                await stream.close()

        if not summary and owner_first_summary:
            # The retry turn produced nothing; the first summary still stands.
            summary = owner_first_summary
            owner_failure = owner_failure or "the retry turn produced no summary"
        if not summary:
            card.fail("failed \u2014 no summary produced \u00b7 conversation unchanged")
            self._system(
                "Compact failed — no summary produced "
                f"(gave up after {self.settings.compact_max_tool_iters} tool rounds). "
                "The usual cause is the reasoning trace consuming the whole token budget\n"
                "before any summary is written. Raise Compact max tokens, or lower Compact\n"
                "thinking level, in /settings.\n"
                "Conversation unchanged."
                + (f"\nStore writes that DID land: {', '.join(writes)}" if writes else "")
            )
            self._autocompact_failed_at = self.ctx_used
            self._emit_compaction("failed",
                                  tokens_before=self.ctx_used,
                                  tokens_before_exact=LiteTUI._ctx_exact(self),
                                  kept_recent=len(tail))
            return

        # T1460: the summary the pair carries ends with BOTH file blocks —
        # computed lists unioned with whatever the model wrote (guarantee).
        summary = self._with_file_blocks(summary, files_read, files_modified)
        pair = [
            {
                "role": "user",
                "content": SUMMARY_MARKER + "\n\n" + first_order.above(summary, order_block),
            },
            {"role": "assistant", "content": "Understood — I have that context."},
        ]
        if handoff is not None:
            pair[0]["content"] += "\n\n[Agent's pre-compaction handoff]\n" + handoff
        # NInfer (Ryan 2026-11-08): the server reuses a prefix only at a stored checkpoint of exact tokens. Re-snapshotting
        # the store rewrote the tail of message 0, so the system text and tools, about 11k of the 20k tokens after a
        # compaction, were prefilled again from zero (321 s). Keep message 0 byte-identical and carry the fresh store in the
        # summary message instead.
        keep_system_bytes = self._prefix_cache_backend()
        if system and isinstance(system.get("content"), str):
            if keep_system_bytes:
                fresh_store = appsvc.store_block(self, live=True)
                if fresh_store:
                    pair[0]["content"] += "\n\n[Your store as it is on disk now]" + fresh_store
            else:
                # The kept message 0 carries the pre-compaction snapshot. Cut it so
                # the next request injects the files as they are on disk now.
                system = {**system, "content": appsvc.strip_store_block(system["content"])}
        rebuilt: list[dict] = ([system] if system else []) + pair + tail

        # T832: ONE number for the size this conversation now is. It used to
        # be spelled out twice from the same expression and the METER was fed
        # by neither, so the chip kept the pre-compaction figure (measured on
        # the 35B: the event said 6,695 -> 2,955 and gui.state.usage still
        # read 6,695 afterwards). A local is what stops them disagreeing.
        tokens_after = (self._msg_chars(rebuilt) + 3) // 4

        # Record BEFORE swapping self.conversation: keep_from indexes the list
        # as it stands on disk, which is the pre-compaction one.
        self._truncate(len(self.conversation) - len(tail), pair, "compact", measurements={
            "model": self.model_id, "auto": auto,
            "trigger": "agent" if handoff is not None else ("automatic" if auto else "manual"),
            "before_chars": before_chars, "after_chars": self._msg_chars(rebuilt),
            "before_count": before_count, "after_count": len(rebuilt),
            "tokens_before": trigger_tokens, "tokens_after": None,
            "tokens_before_estimate": (before_chars + 3) // 4,
            "tokens_after_estimate": tokens_after,
            "token_estimate_method": "chars/4; excludes request tools and live store",
            "ctx_used": trigger_tokens, "ctx_max": self.ctx_max,
            "ctx_percent": (trigger_tokens * 100 / self.ctx_max
                            if trigger_tokens is not None and self.ctx_max else None),
            "duration_s": time.perf_counter() - compact_started,
            "summary_chars": len(summary), "store_files": writes, "rounds": rounds,
            # T1460: what the compaction kept and what the file lists carry.
            "tail_tokens": tail_tokens, "chunked": chunked,
            "slices": len(slice_summaries),
            "read_files": files_read, "modified_files": files_modified,
        })
        self.conversation = rebuilt
        if system and not keep_system_bytes:
            # Replay must equal memory now, not after the next request.
            self._store_injected = False
            self._edit(0, "store snapshot dropped at compaction")
        # AFTER the swap, so the counts describe what the conversation now IS.
        self._emit_compaction("compacted",
                              tokens_before=trigger_tokens,
                              tokens_after=tokens_after,
                              tokens_before_exact=trigger_exact,
                              tokens_after_exact=False,
                              messages_dropped=len(head),
                              messages_summarised=len(head),
                              kept_recent=len(tail))
        # 🔴 THE METER MOVES WITH THE CONVERSATION, FROM THE SAME NUMBER THE
        # EVENT PUBLISHED. Nothing here used to touch `ctx_used`, so the
        # footer chip (app.py `_footer_chunks`) kept the pre-compaction
        # figure -- and its red/amber threshold with it -- until the NEXT
        # turn's native usage arrived. the user's own words on this feature were
        # "why is it not compacting", and a chip still reading 86% straight
        # after a compaction is exactly that picture.
        #
        # ONE ASSIGNMENT REACHES ALL THREE READERS, because they are all
        # downstream of the reactive: `watch_ctx_used` repaints the label,
        # emits the host's `usage` (T645), and drives the glassbox
        # `window_fill`. A per-reader fix would have been three ways to
        # drift apart.
        #
        # ⚠️ IT IS AN ESTIMATE AND THE EVENT ALREADY SAYS SO
        # (`tokens_after_exact: False`). The exact total is not knowable
        # until the next request returns; the NEXT turn's native usage
        # overwrites this. An estimate that is close beats a figure that is
        # known to be wrong by 3.5x.
        #
        # ONLY THIS EXIT. `already_recent`, `too_short`, `failed` and
        # `deferred_busy` did not change the conversation, so the occupancy
        # they report is still the truth.
        self._show_estimate(tokens_after)
        self._guard_base = None  # the conversation was rewritten: the context guard counts again
        # Succeeded: forget any earlier failure so a later window that
        # happens to land on the same token count is not blocked by it.
        self._autocompact_failed_at = None
        after_chars = self._msg_chars(self.conversation)
        pct = (100 - after_chars * 100 // before_chars) if before_chars else 0
        try:
            card.body.set_markdown(summary)
        except Exception:
            card.body.content = Text(summary)
        # Signed properly, in ONE place: _compaction_delta (the system line
        # and the screen-clear note used to hardcode their own minus and print
        # a double minus when a toy conversation GROWS under compaction).
        delta = _compaction_delta(pct)
        # THE LEDGER CHANNEL carries the real numbers, not a placeholder \u2014 the
        # same before/after the card shows, so the brain and the card can never
        # disagree about what a compaction did.
        self._glassbox(
            "ledger", 1.0,
            f"{before_count} \u2192 {len(self.conversation)} messages ({delta})",
            discrete=True,
        )
        card.finish(
            f"done \u00b7 {before_count} \u2192 {len(self.conversation)} messages "
            f"\u00b7 {before_chars:,} \u2192 {after_chars:,} chars ({delta})"
            + (f" \u00b7 persisted: {', '.join(Path(w).name for w in dict.fromkeys(writes))}"
               if writes else "")
        )
        if writes:
            store_note = "\n  persisted: " + ", ".join(
                Path(w).name for w in dict.fromkeys(writes)
            )
        elif self.tools_enabled:
            store_note = "\n  persisted: nothing (model judged nothing durable)"
        else:
            store_note = "\n  persisted: nothing — TOOLS ARE OFF, so it could not write"
        self._system(
            f"Compacted: {before_count} messages → {len(self.conversation)} "
            f"({before_chars:,} → {after_chars:,} chars, {delta}). "
            f"Kept the last {len(tail)}."
            + ("" if self.settings.clear_screen_after_compact
               else " Scrollback above is untouched — it shows messages the model"
                    " can no longer see.")
            + store_note
        )
        if owner_failure:
            # Never a silent skip: the compaction went ahead, and the user is told
            # NOW.md did not reach git.
            self._system(owner_mode.not_committed_note(owner_failure))
        if self.settings.clear_screen_after_compact:
            # Everything above this point was just replaced by the summary.
            # Leaving it rendered means the screen and the context disagree.
            summary_note = (
                f"Compacted {before_count} messages into a summary "
                f"({before_chars:,} chars, {delta}). Screen cleared so what you can "
                f"scroll back to matches what the model can actually see. "
                f"The full transcript is still on disk in this conversation's file."
            )
            self._clear_screen(note=summary_note)

        if continuation is not None:
            self._interrupted_compact_resume = continuation
            self.call_after_refresh(self._continue_interrupted_compact, continuation)
        elif self.settings.wake_after_compact or handoff is not None:
            # SCHEDULED, never called: see _wake_after_compact for why a
            # direct self._stream() here would cancel this very compact.
            # Success path only - a failed compact produced no summary, and
            # waking on "nothing changed" is a ping with no answer.
            self.call_after_refresh(self._wake_after_compact)

    # ── Commands ─────────────────────────────────────────────────

    def _on_settings_saved(self, new: Settings | None) -> None:
        """Persist and apply. None = the user cancelled, so change nothing."""
        if new is None:
            return
        old = self.settings
        self._settings_persist_error = None
        self.settings = new
        if new.footer_show_key_hints != old.footer_show_key_hints:
            self.set_class(not new.footer_show_key_hints, "hide-key-hints")
            self.query_one(ContextFooter)._on_resize_for_compact()
        if new.footer_task_manager != old.footer_task_manager:
            self._sync_footer_sampler()
            for control in self.query(".task-manager-toggle"):
                control.sync()
        if not new.tts_enabled:
            from litetui import voice_backend
            voice_backend.stop()
        self._refresh_prompt_controls()
        self._next_follow_generation()
        self._scroll_down()
        # `new` is a DIFFERENT object than the one the backend captured at
        # construction (`_collect` did `replace()`), so re-point it here or a
        # saved backend setting — ninfer_max_context above all — stays on the
        # stale object and never reaches the engine. See `_VramGate.set_settings`.
        backend = getattr(self, "backend", None)
        if backend is not None and hasattr(backend, "set_settings"):
            backend.set_settings(new)
        # Voice-in: the tab may have changed the record hotkey — rebind without
        # a restart. (TTS enabled is read from settings at speak time.)
        try:
            self._bind_mic_hotkey()
        except Exception:
            pass
        # New/edited custom themes must exist in the registry BEFORE the
        # theme_name below tries to apply one of them.
        self._register_custom_themes()
        if new.theme_name != self.theme:
            try:
                self.theme = new.theme_name
            except Exception:
                self._system(f"Theme {new.theme_name!r} not found — keeping {self.theme}")
        elif old.custom_themes.get(new.theme_name) != new.custom_themes.get(new.theme_name):
            # Editing the active custom theme changes its variables, not its
            # name. Re-run Textual's CSS watcher or its background stays stale.
            self.mutate_reactive(App.theme)
        try:
            save_result = settings_runtime.persist_settings(self, new, baseline=old)
            failures = [item.error for item in save_result.persistence if not item.saved]
            if failures:
                raise OSError('; '.join(failures))
            path = Path(save_result.persistence[0].destination) if save_result.persistence else None
        except OSError as e:
            self._settings_persist_error = str(e)
            # The raw OS error (WinError + path) goes to the sink; chat gets
            # what happened, in plain words.
            runtime_log.record_error(
                "settings_save_failed",
                detail=f"{type(e).__name__}: {e}",
                exc=e,
            )
            self._system("Settings applied for this session but NOT saved — the settings file could not be written.")
            path = None

        # Loading weights is EXPLICIT and only on an actual change. This is the
        # only caller: it used to run on every connect, so every app boot (and
        # every test that constructed the app) loaded a model, several at once
        # under a parallel suite. A context length you did not just ask for must
        # never move resident weights.
        if (
            new.default_context_length
            and new.default_context_length != old.default_context_length
        ):
            # force=True: the user just typed this number. It applies even when
            # the model already serves MORE than that — lowering the window to
            # free VRAM is a legitimate instruction, and a "≥ is fine" guard
            # would silently ignore it.
            self._apply_context_length(force=True)

        # Apply the ones with immediate effect.
        self.tools_enabled = new.tools_enabled
        if getattr(new, "preferred_language", "") != getattr(old, "preferred_language", ""):
            self._refresh_language_line()       # the next request carries the new language line
        if new.thinking_level != old.thinking_level:
            self.thinking_level = new.thinking_level
            self._reasoning_ignored_warned = False  # re-arm: it is per-config
        # 🔴 THE BACKEND CONTROL IN SETTINGS WAS SILENTLY INERT.
        #
        # A saved engine choice must switch the engine, or say what is still needed. Saving once
        # wrote `backend` to settings.json and stopped there: `self.backend` is
        # built by `make_backend` at boot and rebuilt ONLY by `/backend` — the
        # factory's own docstring says so. `backend` was not in the `deferred`
        # list below either, so the save did not even say a /reconnect was
        # needed. The control reported success and changed nothing.
        #
        # `_adopt_convo_backend` already names this exact failure one field
        # over: *"silently answering on a different engine while the header
        # names the old one is the failure this card exists to prevent"*.
        #
        # ROUTED THROUGH `/backend`'s OWN PATH, NOT A SECOND SWITCH. Swapping
        # the object alone is the same bug one layer down: `self.client` is an
        # AsyncOpenAI built from `backend.base_url()`, so the app would keep
        # talking to the old endpoint through a new object. `_switch_backend`
        # stops the old app_server, rebuilds through the factory (so the T690
        # VRAM gate is stamped), clears the stale model id and rows, re-headers
        # and reconnects — and it carries the mid-turn guard for free.
        if new.backend != old.backend:
            try:
                self.apply_backend_change(new.backend)
            except llm_backend.BackendError as e:
                self._system(
                    f"Cannot switch to {new.backend}: {e} — staying on "
                    f"{getattr(self.backend, 'name', old.backend)}."
                )
        self._update_header()
        self._refresh_ctx_label()

        changed = [
            f.name for f in fields_of(Settings)
            if getattr(old, f.name) != getattr(new, f.name)
        ]
        if not changed:
            self._system("Settings unchanged.")
            return

        note = f"Settings saved ({len(changed)} changed): {', '.join(changed[:8])}"
        if len(changed) > 8:
            note += f", +{len(changed) - 8} more"
        if path:
            note += f"\n  {path.name}"
        # Say plainly which ones do NOT take effect now, rather than letting a
        # user conclude the control is broken when nothing appears to happen.
        deferred = [c for c in changed if c in ("lm_host", "default_model",
                                                "default_context_length",
                                                "mcp_enabled", "mcp_disabled_servers",
                                                "skills_enabled")]
        if deferred:
            note += ("\n  Applies on next /reconnect: " + ", ".join(deferred))
        # NInfer's spawn-time knobs are read by `ninfer_engine.start`, not on
        # /reconnect — a RUNNING engine keeps its current --max-context until it
        # is restarted. Say that, or the control reads as broken.
        spawn = [c for c in changed if c in ("ninfer_max_context", "ninfer_max_concurrency",
                                            "ninfer_kv_dtype", "ninfer_kv_capacity", "ninfer_host_kv_mib", "ninfer_speed_preset",
                                            "ninfer_auto_long_anchors", "ninfer_derive_session_keys",
                                            "ninfer_artifact", "ninfer_executable")]
        if spawn:
            note += ("\n  " + ", ".join(spawn) + " apply on the next NInfer engine start "
                     "— /engine restart applies them to the running engine, or it keeps "
                     "its current flags.")
        # Engine settings read only when the engine starts (Strata/Xolotl context, roots, models ...): the
        # running one keeps its flags, so say how to apply them rather than leave the control looking inert.
        from litetui.settings_scope import SETTING_SPECS
        restart = [c for c in changed if c not in spawn and c in SETTING_SPECS
                   and SETTING_SPECS[c].apply_timing == 'restart']
        if restart:
            note += ("\n  " + ", ".join(restart) + " apply on the next start — for an engine: "
                     "/engine restart.")
        self._system(note)

    @staticmethod
    def _mark_message(data: dict) -> str:
        """The text half of a mark turn. Pure, so the shape is testable."""
        return (
            f"[mark] I marked the screen at ({data['x']},{data['y']}) — "
            f"monitor {data['mon']}, monitor-local ({data['mon_x']},{data['mon_y']}). "
            "The screenshot attached is that monitor, and the ring drawn on it is "
            "my marker: respond to what I am pointing at."
        )

    @work(exclusive=True, group="mark")
    async def _mark_wait(self, handoff: Path, proc) -> None:
        """Poll for the overlay's handoff. Group "mark", NOT "chat" — waiting
        for a human to drag a ring must never cancel a running turn, and a
        turn must never cancel the wait."""
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            await asyncio.sleep(0.3)
            if handoff.exists():
                break
        else:
            try:
                proc.terminate()   # take the unanswered ring down
            except OSError:
                pass
            self._system("/mark: timed out — marker dismissed.")
            return
        try:
            # utf-8-sig: Windows PowerShell's Set-Content -Encoding UTF8
            # writes a BOM, and json.loads chokes on it — caught in the live
            # drill, not by inspection.
            data = json.loads(handoff.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as e:
            runtime_log.record_error(
                "mark_handoff_unreadable",
                detail=f"{handoff}: {type(e).__name__}: {e}",
                exc=e,
            )
            self._system("/mark: the handoff file could not be read.")
            return
        if data.get("cancelled"):
            self._system("/mark: cancelled.")
            return
        b64 = appsvc.load_image_file(self, Path(data["png"]))
        if not b64:
            self._system(f"/mark: could not read the screenshot at {data.get('png')}")
            return
        text = self._mark_message(data)
        content: list = [
            {"type": "image_url",
             "image_url": {"url": f"data:image/png;base64,{b64}"}},
            {"type": "text", "text": text},
        ]
        # Same held-vs-idle contract as inbox mail: mid-turn it queues
        # visibly and flushes as a real turn; idle it sends now.
        if self._chat_running():
            bubble = self._user_bubble(text, True, queued=True)
            self._pending_input.append({"content": content, "text": text, "bubble": bubble, "source": "typed",
                                        "tool_profile": seat_authority.seat_profile(self)})
            return
        self._materialise_convo()
        self._user_bubble(text, True)
        hook_host.start_prompt(self, {"content": content, "source": "typed", "tool_profile": seat_authority.seat_profile(self)})

    def _handle_command(self, cmd: str) -> None:
        if restart_checkpoint.is_held(self) and not (cmd.split(maxsplit=1)[0].lower() == "/compact"
                and restart_checkpoint.compaction_permitted(self)):
            self._system("Restart hold blocks commands; use checkpoint status/release or authorized compaction")
            return
        parts = cmd.split(maxsplit=1)
        name = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        # Every command lives in the registry; plugins own the handlers.
        entry = self.plugins.commands.get(name)
        if entry is not None:
            entry.handler(self, name, arg)
            return

        # A slash name that is not a command may be a SKILL. the user typed
        # /ls-mark expecting exactly that and got "Unknown" printed beside a
        # list containing ls-mark -- and an autocomplete that completes to a
        # dead command would be a control that does nothing, which is this
        # repo's most-repeated defect.
        #
        # EXACT matches only. A mistyped command must still report itself
        # rather than quietly loading something that merely resembles it.
        bare = name.lstrip("/").lower()
        if any(s.name.lower() == bare for s in self.skills):
            # ARG RIDES ALONG. This rebuilt the command WITHOUT it, so
            # `/ls-youtube-transcript <url>` loaded the skill and threw the url
            # away — the user: "i couldnt send him the link and invoke it at once".
            # The autocomplete completes to "/name " with a trailing space,
            # which invites exactly the argument this line was discarding.
            self._handle_command(f"/skills {bare} {arg}".rstrip())
            return
        self._system(f"Unknown: {name} — try /help")

    def action_clear_chat(self) -> None:
        self._handle_command("/clear")


def wants_ansi_fallback() -> bool:
    """True on a legacy Windows console (plain conhost) that cannot take
    truecolor VT output — there the theme's darks quantize into bright 16-color
    bands around the composer and header. ``ansi_color=True`` makes Textual
    emit the console's own ANSI palette instead, which renders coherently.

    Windows Terminal, ConPTY panes, and any console where VT+truecolor probing
    succeeds return False, so nothing changes on a modern terminal. Measured
    2026-09-01: a directly spawned conhost on Win11 26200 reports vt=False
    truecolor=False (rich get_windows_console_features), and litetui 0.22.1
    rendered the broken scheme there (sandbox 0057 guest cmd, the user's sighting).
    """
    if sys.platform != "win32" or os.environ.get("WT_SESSION"):
        return False
    try:
        from rich._windows import get_windows_console_features

        features = get_windows_console_features()
        return not (features.vt and features.truecolor)
    except Exception:
        return False


def main():
    """Compatibility entry point uses the CLI ownership lifecycle."""
    from litetui.cli import main as cli_main
    cli_main()


if __name__ == "__main__":
    main()
