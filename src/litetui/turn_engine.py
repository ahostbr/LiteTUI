"""The decisions a turn makes, with no opinion about how the turn looks.

Extracted from `app.LiteTUI` (finding 4, second half). The split is not
"the big methods leave" -- it is **decisions leave, rendering stays**.

WHY `_stream` ITSELF DID NOT MOVE, MEASURED RATHER THAN ASSUMED
    `_stream` makes 58 UI attribute accesses across its 375 lines (AST count:
    widget mounts, `_scroll_down`, `call_after_refresh`, the `ctx_used`
    reactive, per-token `body.content` writes). It IS the view. Relocating it
    behind a host reference would replace 58 direct calls with 58 indirect
    ones, add a hop to the hottest loop in the app, and improve nothing --
    an extraction in name that makes the code worse to read.

    What was actually tangled up inside that loop was pure data work: how a
    request dict is assembled, and how streamed tool-call deltas are folded
    together. Those had no business being unreachable without a Textual mount.
    They are here, and they are testable with no app at all.

THE TOOL-AUTHORITY DOOR IS NOT HERE, DELIBERATELY
    `_execute_tool` stays on the host. It needs `push_screen_wait` for the
    CONFIRM dialog and the host's active tool profile, so authorization lives
    where the UI lives. Nothing in this module invokes a tool. The invariant
    -- exactly one `asyncio.to_thread(fn, ...)` in the package, inside
    `_execute_tool` -- is checked by `tools/tool_door_gate.py`, which walks the
    AST rather than grepping, because the package-wide grep matches a
    docstring in `ask_user_question.py` that merely describes the door.

THE TWO REQUEST BUILDERS ARE SEPARATE ON PURPOSE
    A chat turn and a compaction turn look similar and are not the same
    request: the compaction sends no sampling overrides, no `stream_options`,
    a different `max_tokens`, and reads its thinking level from a different
    setting. Merging them into one builder with flags would be a redesign,
    and this is a behaviour-preserving refactor. Each is its own function and
    each produces byte-identical output to the inline code it replaced.
"""

from __future__ import annotations

import json
import re

from litetui import llm_backend


_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def is_deepseek_model(model_id: str | None) -> bool:
    """True when a served model id names a DeepSeek model.

    Case-insensitive substring on the id, which is the one name NInfer serves
    (`deepseek-v4.1-flash-coder-ninfer`). Shared by the NInfer thinking levels
    and the NInfer effort fold so the two cannot disagree about which vocabulary applies.
    """
    return "deepseek" in (model_id or "").lower()


#: compact_request's `pinned_effort` default: "the effort the request itself resolved" (None is a real value: no effort sent).
_UNPINNED = object()


def tool_arguments_error(arguments) -> str | None:
    """Why a tool call's `arguments` text cannot be run, or None when it is a JSON object."""
    try:
        parsed = json.loads(arguments) if arguments else {}
    except ValueError as exc:
        return str(exc)
    return None if isinstance(parsed, dict) else "arguments must be a JSON object"


def unusable_tool_call_result(name: str, error: str, *, finish_reason: str | None, completion_tokens: int | None,
                              size: int) -> str:
    """What the model is told when a call's arguments cannot be run. A reply that ended at its output limit
    (`finish_reason` "length") is named as that, with what to do next: "Unterminated string" alone sent the
    model round the same oversized call again (T1355, Ryan's Basalt test: a whole file in one `write`)."""
    if finish_reason == "length":
        used = f" ({completion_tokens:,} tokens)" if completion_tokens else ""
        return (f"[error] the {name} call was cut off: the reply reached its output limit{used} before the "
                f"call's arguments were complete ({size:,} characters arrived). Nothing was run and nothing was "
                "written. Make the call again with less in it: for a large file, write a first part, then add "
                "the rest with further calls.")
    return f"[error] invalid tool arguments: {error}"


def with_valid_tool_arguments(messages: list[dict]) -> list[dict]:
    """`messages` for the wire: an assistant tool call whose stored arguments are not a JSON object goes out as
    `{}`. The conversation keeps what the model wrote; a server that parses the history (Basalt, llama.cpp's
    template) answers a cut-off call with HTTP 400 on EVERY later request, so the conversation was dead from
    there. Only a row that needs it is copied (Codex finds its rows by identity)."""
    out = messages
    for index, message in enumerate(messages):
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not calls or not any(tool_arguments_error((c.get("function") or {}).get("arguments")) for c in calls):
            continue
        if out is messages:
            out = list(messages)
        out[index] = {**message, "tool_calls": [
            {**c, "function": {**c["function"], "arguments": "{}"}}
            if tool_arguments_error((c.get("function") or {}).get("arguments")) else c for c in calls]}
    return out


def request_thinks(extra: dict, effort=_UNPINNED) -> bool:
    """False only when the request turns thinking OFF: reasoning_effort "none" or enable_thinking false.

    An omitted effort is thinking ON (NInfer's default; the DeepSeek note in _resolve_reasoning_effort). `effort`
    overrides extra's own value, for the compaction that is re-pinned to the chat turn's effort afterwards."""
    kwargs = extra.get("chat_template_kwargs") or {}
    # T1398: an effort can ride the template kwargs (a manual number, or `none` for a template that maps it).
    level = (extra.get("reasoning_effort", kwargs.get("reasoning_effort"))
             if effort is _UNPINNED else effort)
    if level == "none":
        return False
    return kwargs.get("enable_thinking") is not False


def chat_effort(extra: dict) -> tuple[object, str | None]:
    """(value, placement) of the effort a chat request carries: top-level, in the template kwargs
    (T1398: a manual number, or "none" for a template that maps it), or (None, None)."""
    if extra.get("reasoning_effort") is not None:
        return extra["reasoning_effort"], "top"
    kwargs = extra.get("chat_template_kwargs") or {}
    if kwargs.get("reasoning_effort") is not None:
        return kwargs["reasoning_effort"], "kwargs"
    return None, None


def pin_effort(extra: dict, value, placement: str | None) -> dict:
    """`extra` with its effort replaced by the chat turn's, IN THE SAME PLACE. The template prints the
    effort in the first lines of the prompt, so a compaction must render it byte-identically or the
    engine's prefix cache is thrown away (the measured cost: memory prefix-cache-audit-side-calls).
    A value with no placement (an older caller) goes top-level, as it always did."""
    out = dict(extra)
    out.pop("reasoning_effort", None)
    kwargs = dict(out.get("chat_template_kwargs") or {})
    kwargs.pop("reasoning_effort", None)
    if kwargs:
        out["chat_template_kwargs"] = kwargs
    else:
        out.pop("chat_template_kwargs", None)
    if value is not None:
        if placement == "kwargs":
            out["chat_template_kwargs"] = {**kwargs, "reasoning_effort": value}
        else:
            out["reasoning_effort"] = value
    return out


#: Backend -> the request key that caps thinking, and the setting that holds N (T1312 NInfer, T1318 Strata).
#: Xolotl serves through Strata's `serve/server.py`, so it takes Strata's key and Strata's one setting.
THINKING_BUDGET_KEY = {"ninfer": "thinking_budget", "strata": "reasoning_budget_tokens",
                       "xolotl": "reasoning_budget_tokens", "basalt": "reasoning_budget_tokens"}
_THINKING_BUDGET_SETTING = {"ninfer": "ninfer_thinking_budget", "strata": "strata_reasoning_budget_tokens",
                            "xolotl": "strata_reasoning_budget_tokens",
                            # T1355 (Ryan: "same as Strata"): the same model, one Settings number.
                            "basalt": "strata_reasoning_budget_tokens"}

#: Backend -> the request key that FLOORS thinking (the xCreate fix: a reply closing before it has thought),
#: and the switch that holds it. Basalt's 0.7.1 serve grew --reasoning-floor-tokens / the request's
#: reasoning_floor_tokens for it; the other backends' servers do not know the key, so none get it.
THINKING_FLOOR_KEY = {"basalt": "reasoning_floor_tokens"}
_THINKING_FLOOR_SETTING = {"basalt": "strata_thinking_floor"}
#: The floor xCreate fixed on: hold the end token until this many thinking tokens are in.
XCREATE_THINKING_FLOOR_TOKENS = 25000


#: Backends that get the thinking ROOM in max_tokens but not the budget key (T1355). Basalt 0.4.1's server
#: (serve/service.py `run`, text-prompt path) caps the first pass at the request's budget and then takes that
#: pass's cap as the whole reply's cap, so a request for max_tokens 32,768 with a 16,384 budget ended at 16,384
#: tokens in all: Ryan's `write` of a whole file was cut mid-arguments (his server log: every request
#: "thinking budget 12288 tokens, output cap 16384", the failing one "tg=16384 ... end=length"; mine at think:low
#: "thinking budget 3072 tokens, output cap 4096" for a request of 20,480). With no budget in the request the
#: server keeps max_tokens and splits it itself (thinking gets at most three quarters). The think level is still
#: sent. Remove "basalt" here once its server keeps the request's cap.
_ROOM_WITHOUT_BUDGET_KEY = frozenset({"basalt"})


def thinking_budget_for(settings, backend_name: str) -> int | None:
    """The per-request thinking cap N for this backend's setting, or None (no budget for the backend, or unset)."""
    name = _THINKING_BUDGET_SETTING.get(backend_name)
    value = getattr(settings, name, None) if name else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def thinking_floor_for(settings, backend_name: str) -> int | None:
    """The per-request thinking floor for this backend's switch, or None when the switch is As configured.
    "on" -> the xCreate floor; "off" -> 0, an explicit none that overrides a server default. The floor does
    not follow the think level: it is the fix against closing early, whatever level asked for."""
    name = _THINKING_FLOOR_SETTING.get(backend_name)
    value = getattr(settings, name, None) if name else None
    if value == "on":
        return XCREATE_THINKING_FLOOR_TOKENS
    if value == "off":
        return 0
    return None


#: Strata and Xolotl follow the think level (T1318: Flash-Next overthinks on xhigh): the setting is the TOP budget
#: N and a lower level gets a share of it. Level as the user set it, BEFORE the backend's fold (Strata folds
#: xhigh -> high on the wire, which would give both the same budget). An omitted level thinks at the default: N.
_LEVEL_BUDGET_SHARE = {"xhigh": (1, 1), "max": (1, 1), "ultra": (1, 1), "high": (3, 4), "medium": (1, 2),
                       "low": (1, 4), "minimal": (1, 4)}
#: Backends whose budget follows the level; NInfer keeps the one budget T1312 gave it.
_LEVEL_BUDGET_BACKENDS = frozenset({"strata", "xolotl", "basalt"})


def level_budget(backend_name: str, budget: int | None, level: str | None) -> int | None:
    """`budget` (the top N) scaled to the think `level` for Strata/Xolotl; NInfer and others get it unchanged."""
    if not budget or backend_name not in _LEVEL_BUDGET_BACKENDS:
        return budget
    num, den = _LEVEL_BUDGET_SHARE.get(level or "", (1, 1))
    return max(1, int(budget) * num // den)


def with_thinking_room(max_tokens, budget: int | None) -> int:
    """`max_tokens` plus the thinking budget. NInfer and Strata count thinking INSIDE max_tokens and its capacity is
    min(requested, context left) (ninfer-all src/runtime/engine/effective_thinking_budget.h:26-42), so a budget
    equal to max_tokens lets thinking eat the whole output and the reply ends with no answer (Ryan's Edge0
    request #2: out = 16,384 = max_tokens). The answer keeps the room the caller asked for."""
    return int(max_tokens) + int(budget)


def side_call_reasoning_effort(
    level: str | None,
    backend_name: str,
    model_id: str | None = None,
    graded_models: tuple[str, ...] | list[str] = (),
    supported_levels: tuple[str, ...] | list[str] = (),
) -> str | None:
    """Choose the cheapest supported wire effort, never an unsupported 'none'."""
    wire = _resolve_reasoning_effort(level, backend_name, model_id, graded_models)
    levels = list(supported_levels)
    if not wire or not levels or wire in levels:
        return wire
    known = [item for item in levels if item in _EFFORT_ORDER]
    return min(known, key=_EFFORT_ORDER.index) if known else levels[0]


def _resolve_reasoning_effort(
    level: str | None,
    backend_name: str,
    model_id: str | None = None,
    graded_models: tuple[str, ...] | list[str] = (),
) -> str | None:
    """Wire value for reasoning_effort given the user's level, backend and model.

    ninfer: verbatim (T1398). This is the path for a model whose template LiteTUI could not read;
    one it could read goes through `effort_scale.EffortScale.resolve` instead. The fold that used
    to live here sent Inkling `xhigh` (0.99) for every `high` (0.9) turn; NInfer itself renders a
    name its template rejects as the nearest one it accepts (chat_template.cpp:91-103).
    llamacpp: verbatim ("none" for off, the graded level otherwise).
    lmstudio: binary — "none" for off, OMIT (None) for any graded level —
    EXCEPT for a model named in `graded_models`, which gets the level verbatim.

    Why the exception exists, measured 2026-09-08 on this box (one prompt,
    temperature 0, two runs, identical both times):

      qwen3.8-27b-nvfp4-mtp (esatapedico)   minimal/low/medium/high/xhigh all
        BYTE-IDENTICAL to sending no field at all -> every graded level dropped.
      qwen/qwen3.8-27b (lmstudio-community) none 0 reasoning chars / minimal 247
        / low 247 / medium 303 / high 221 / xhigh 221 -> FOUR distinct behaviours.
        LM Studio snaps the two values this model does not carry onto the ones it
        does (minimal->low, high->xhigh) instead of dropping them; its Custom
        Fields > Reasoning Effort offers exactly Low / Medium / Extra High.

    So the collapse is right for LM Studio in general and WRONG for the official
    build, where it would destroy graded control that demonstrably works. The set
    is a SETTING (`lmstudio_graded_thinking_models`) rather than a constant
    because which models are official is the user's knowledge, not a field the API
    exposes: /api/v0/models was enumerated over all 16 local models and the
    `capabilities` array only ever contains "tool_use" — nothing anywhere
    advertises a reasoning capability, so this cannot be derived at runtime
    without probing.

    Match is EXACT (case-insensitive), never substring: "qwen3.8-27b-nvfp4-mtp"
    contains "qwen3.8-27b", so a substring rule would allowlist the very model
    that drops every level.
    """
    if level is None or level == "":
        return None
    from litetui.effort_scale import as_level

    if not isinstance(as_level(level), str):
        # A manual number (T1398), or its text from the owned authority, reaches the wire only
        # through a model's EffortScale; a backend with no scale cannot carry one: nothing is sent.
        return None
    if level == "off":
        return "none"
    if backend_name == "ninfer":
        # T1398: verbatim. `ultra` is a codex/claude name NInfer's parser answers 400 to; it was
        # never sent here (the old fold had no entry for it) and still is not.
        return None if level == "ultra" else level
    if backend_name == "strata":
        # Strata's server accepts none/low/medium/high and answers 400 to anything else, so a
        # level saved under another backend is folded onto the nearest one it has.
        return {"minimal": "low", "xhigh": "high", "max": "high", "ultra": "high"}.get(level, level)
    if backend_name == "basalt":
        # Basalt's server takes none/low/medium/high/xhigh/max (serve/config.py); the two names it
        # does not have are folded onto the nearest it does.
        return {"minimal": "low", "ultra": "max"}.get(level, level)
    if backend_name == "xolotl":
        # serve_ds41.py takes none/low/medium/high/xhigh/max (and 1-100); "minimal" it reads as
        # low already, "ultra" it would answer 400 to.
        return {"ultra": "max"}.get(level, level)
    if backend_name != "lmstudio":
        return level
    want = (model_id or "").strip().lower()
    if want and any(want == m.strip().lower() for m in graded_models):
        return level
    return None


class TurnEngine:
    """Pure turn decisions. No widgets, no Textual, no network, no disk."""

    # ── compaction policy ────────────────────────────────────────────────

    @staticmethod
    def autocompact_due(
        *,
        enabled: bool,
        at_percent: int,
        ctx_max: int | None,
        ctx_used: int | None,
        ctx_loaded: bool,
        failed_at: int | None,
    ) -> int | None:
        """The window percent when a compaction is DUE, else None.

        A TEST — it never starts one. Split out so the agent loop can ASK
        between tool iterations without acting: `_stream` and `_compact` are
        both `@work(exclusive=True, group="chat")`, so starting a compaction
        from inside the loop would cancel the loop that started it, possibly
        between an assistant message carrying tool_calls and its results.

        Every `None` below is a refusal to guess, and each refusal is load
        bearing:

        - no window size -> never guess a threshold.
        - model NOT LOADED -> `ctx_max` is the model's CEILING, not its window.
          80% of 262,144 is 209,715 tokens, which an 8k window can never reach,
          so this would silently never fire and the model would blow its real
          context instead.
        - the window has not moved since the last FAILED compaction -> the
          inputs are identical, so the next attempt fails identically, and each
          attempt is a full request. This is the retry loop watched in the
          wild: "Compacting 126 messages / Compact failed / Compacting 126
          messages", with no backoff.
        """
        if not enabled:
            return None
        if not ctx_max or not ctx_used:
            return None
        if not ctx_loaded:
            return None
        if ctx_used == failed_at:
            return None
        pct = ctx_used * 100 // ctx_max
        if pct < at_percent:
            return None
        return pct

    # ── the context guard: one request never carries the window past the user's percent ──
    #
    # Ryan, 2026-11-21, after one reasoning block ran to the whole 32,768-token output cap inside a
    # single turn: "it can never bypass the 80% limit", then "its not exactly 80% thats what i have
    # it set to in user settings ... user pick the %". The percent is `autocompact_at_percent`, read
    # live. `autocompact_due` above only looks BETWEEN requests; these three look at one request.
    #
    # No reserve is added: the window above the percent IS the room the compaction request writes
    # its summary into (`_maybe_autocompact`: "Needs headroom by design"), and the user sizes it
    # with that same setting.

    @staticmethod
    def context_guard_ceiling(*, enabled: bool, at_percent: int, ctx_max: int | None,
                              ctx_loaded: bool) -> int | None:
        """The most context tokens a turn may reach, or None when there is no guard. The refusals
        are `autocompact_due`'s: auto-compact off, no window, or a window that is only the model's
        ceiling because it is not loaded."""
        if not enabled or not ctx_max or not ctx_loaded:
            return None
        return int(ctx_max) * int(at_percent) // 100

    @staticmethod
    def guarded_max_tokens(*, max_tokens: int, ceiling: int | None,
                           prompt_tokens: int | None) -> tuple[int, bool]:
        """(the max_tokens to send, compact first?). The reply gets what is left under the ceiling
        after the prompt, never more than it asked for. Less than COMPACT_MIN_RETRY_TOKENS left is
        not a reply worth sending: compact first."""
        if ceiling is None or prompt_tokens is None:
            return int(max_tokens), False
        room = int(ceiling) - int(prompt_tokens)
        if room < TurnEngine.COMPACT_MIN_RETRY_TOKENS:
            return int(max_tokens), True
        return min(int(max_tokens), room), False

    @staticmethod
    def context_guard_hit(*, ceiling: int | None, prompt_tokens: int | None,
                          streamed_tokens: int) -> bool:
        """Mid-stream: has the prompt plus what has streamed so far reached the ceiling? For an
        engine that ignores max_tokens, or a prompt that was larger than its estimate."""
        if ceiling is None or prompt_tokens is None:
            return False
        return int(prompt_tokens) + int(streamed_tokens) >= int(ceiling)

    # ── request assembly ─────────────────────────────────────────────────

    @staticmethod
    def resolve_reasoning_effort(
        level: str | None,
        backend_name: str,
        model_id: str | None = None,
        graded_models: tuple[str, ...] | list[str] = (),
    ) -> str | None:
        """Public alias for tests."""
        return _resolve_reasoning_effort(level, backend_name, model_id, graded_models)

    @staticmethod
    def chat_request(
        *,
        model_id: str | None,
        messages: list[dict],
        tools_enabled: bool,
        max_tokens_tools: int,
        max_tokens_chat: int,
        request_overrides: dict,
        thinking_level: str | None,
        tools: list[dict] | None = None,
        backend_name: str = "",
        graded_thinking_models: tuple[str, ...] | list[str] = (),
        thinking_budget: int | None = None,
        thinking_floor: int | None = None,
        effort_scale=None,
    ) -> dict:
        """The request a normal streamed turn sends. `effort_scale`: the served model's
        `effort_scale.EffortScale`, or None for a backend whose template LiteTUI does not read."""
        kwargs: dict = {
            "model": model_id or "local-model",
            # The live store is merged into `messages` by the caller, not held
            # on the conversation itself.
            "messages": messages,
            "stream": True,
            "max_tokens": max_tokens_tools if tools_enabled else max_tokens_chat,
            "stream_options": {"include_usage": True},
        }
        # Sampling: global /settings defaults with this model's Inference
        # overrides layered on top (only values actually SET are sent — an
        # unset knob must leave the server's own default in charge).
        # Split native-vs-extra_body: the OpenAI client's create() has typed
        # params and no **kwargs, so top_k/min_p/repeat_penalty as top-level
        # keys are a TypeError, not a passthrough.
        native, extra, response_format = llm_backend.split_request_kwargs(
            request_overrides
        )
        kwargs.update(native)
        if response_format is not None:
            kwargs["response_format"] = response_format
        # 🔴 ADVERTISED EVEN WHEN TOOLS ARE OFF (T073). Withholding the schemas
        # does not stop the model calling a tool — it stops it calling one
        # STRUCTURALLY. With tools off, qwen3.8 emitted literal tool_call markup
        # as PLAIN REPLY TEXT and the turn died there, because the only tool
        # handling anywhere is the structured delta.tool_calls path and nothing
        # parses the text form. The conversation history still carries earlier
        # tool_calls and role:"tool" results from when tools were ON, so the
        # model was imitating its own transcript.
        # With the schemas present it takes the structured path, _execute_tool
        # refuses before any side effect, and the turn continues.
        # `max_tokens` above still follows tools_enabled: that is a BUDGET, not
        # an advertisement.
        if tools is not None:
            kwargs["tools"] = tools
        if backend_name == "codex" and not tools_enabled:
            kwargs["tool_choice"] = "none"
        # reasoning_effort rides extra_body so the value lands in the JSON
        # verbatim: the client types it as a fixed Literal, and two of LM
        # Studio's six ("none", "xhigh") are not in it.
        # The per-model Thinking Level (/modelcfg Inference tab) arrives here
        # already merged into extra; blank there means inherit the global.
        # `is None`, not `or`: a manual 0 (Inkling's level 0) is a choice, not a blank (T1398).
        override = extra.pop("reasoning_effort", None)
        level = thinking_level if override is None or override == "" else override
        if effort_scale is not None:
            # The served template's own scale (effort_scale.py): presets verbatim, a manual number
            # as a number where the server carries one, `off` through the template when it maps it.
            effort_scale.resolve(level).apply(extra)
        else:
            wire = _resolve_reasoning_effort(
                level, backend_name, model_id, graded_thinking_models
            )
            if wire:
                extra["reasoning_effort"] = wire
        # NInfer streams real prompt-processing progress when asked; LiteTUI
        # reads the `prompt_progress` chunks and shows a measured prefill %
        # instead of the previous-turn projection. Only NInfer serves it, so it
        # is gated on the backend name (the same shape as the codex gate above).
        if backend_name in ("ninfer", "llamacpp"):
            extra["return_progress"] = True
        # Only a request that thinks: a non-thinking one gets no cap, no floor and no extra room.
        budget_key = THINKING_BUDGET_KEY.get(backend_name)
        floor_key = THINKING_FLOOR_KEY.get(backend_name)
        thinks = request_thinks(extra)
        # `level`: what the user chose, before the fold `_resolve_reasoning_effort` applied to the wire value.
        budget = (level_budget(backend_name, thinking_budget, level)
                  if budget_key and thinking_budget and thinking_budget > 0 and thinks else None)
        # The floor is a HOLD, not a cap, and 0 is a choice (none even where the server defaults one), so it
        # tests `is not None`, not `> 0`. It does not follow the think level: it is the fix against a reply
        # closing before it has thought, whatever level asked for.
        floor = (thinking_floor if floor_key and thinking_floor is not None and thinking_floor >= 0 and thinks
                 else None)
        if budget is not None or floor is not None:
            if budget is not None and backend_name not in _ROOM_WITHOUT_BUDGET_KEY:
                extra[budget_key] = int(budget)
            if floor is not None:
                extra[floor_key] = int(floor)
            # The room follows the BIGGER of the two: the serve side lifts a budget smaller than the floor up
            # to the floor, so thinking can reach max(budget, floor) and the answer keeps its requested room.
            # Adding both would over-book the context for a floor the budget already covers.
            kwargs["max_tokens"] = with_thinking_room(kwargs["max_tokens"], max(budget or 0, floor or 0))
        if extra:
            kwargs["extra_body"] = extra
        return kwargs

    #: A summary under this many tokens is not worth retrying for.
    COMPACT_MIN_RETRY_TOKENS = 1024
    #: Less room than this, by the server's own count, and the compaction leaves the kept tail out of its
    #: request. Half of 205 recorded compactions used more than 8,265 tokens from first round to last
    #: (measured 2026-12-19: the growth of the prompt over the rounds plus the final reply).
    COMPACT_ROOM_MIN = 8192
    #: compact_request(pinned_effort=...) default: use the effort the request itself resolved.
    UNPINNED = _UNPINNED
    thinking_budget_for = staticmethod(thinking_budget_for)
    thinking_floor_for = staticmethod(thinking_floor_for)

    @staticmethod
    def max_tokens_hint(message: str) -> int | None:
        """The ceiling a server names in its own refusal of max_tokens, or None.

        REACTIVE ONLY: nothing here estimates a prompt size. Strata says
        "... Send a smaller max_tokens (at most 16300 here)"; OpenAI says "max_tokens is too
        large ... supports at most 16384 completion tokens". A message that does not talk
        about max_tokens / completion tokens is not read, so an unrelated "at most" is ignored.
        """
        text = message or ""
        if not re.search(r"max[_ ]tokens|completion tokens", text, re.IGNORECASE):
            return None
        found = re.search(r"at most (\d[\d,]*)", text)
        return int(found.group(1).replace(",", "")) if found else None

    @staticmethod
    def compact_request(
        *,
        model_id: str | None,
        messages: list[dict],
        max_tokens: int,
        thinking_level: str | None,
        tools_enabled: bool,
        tools: list[dict] | None = None,
        backend_name: str = "",
        graded_thinking_models: tuple[str, ...] | list[str] = (),
        supported_reasoning_levels: tuple[str, ...] | list[str] = (),
        model_reasoning_effort: str | None = None,
        thinking_budget: int | None = None,
        pinned_effort=_UNPINNED,
        effort_scale=None,
    ) -> dict:
        """The request a compaction turn sends.

        STREAMED, so the card can show the summary being born — the old call
        was stream=False and the whole act was a black box between
        "Compacting..." and the ledger.

        The thinking level must be one the model actually accepts: a virtual
        model whose level set lacks "none" DROPS the field with a 200 and
        reasons at ITS OWN default anyway. See the host's
        `_warn_reasoning_ignored`, which detects that in band.
        """
        # Compaction owns its thinking budget. Chat/model overrides must not
        # replace the dedicated compact_thinking_level setting.
        extra_body: dict = {}
        if effort_scale is not None:
            # The served template's scale: a level it lacks lands on its nearest accepted one.
            effort_scale.resolve(thinking_level).apply(extra_body)
        else:
            wire = side_call_reasoning_effort(
                thinking_level, backend_name, model_id, graded_thinking_models,
                supported_reasoning_levels,
            )
            if wire:
                extra_body["reasoning_effort"] = wire
        # NInfer streams real prompt-processing progress when asked (the same
        # gate as a chat turn). Without it no `prompt_progress` chunk reaches
        # the compaction loop, so the card shows a wall clock but never the
        # "prefill XX%" every other turn shows.
        if backend_name == "ninfer":
            extra_body["return_progress"] = True
        # The xCreate floor is CHAT ONLY: compact_request takes no thinking_floor. A compaction is a short
        # summary turn, and a 25000-token hold on every compaction would make the card crawl.
        # The engine ends thinking at the cap and goes on to the answer; a compaction that thinks to
        # max_tokens would otherwise die with no summary. Never 0: NInfer answers 400 to a value < 1.
        # `pinned_effort`: the cache-friendly compaction is re-pinned to the chat turn's effort by the caller,
        # so whether it thinks is decided by that effort, not by compact_thinking_level.
        budget_key = THINKING_BUDGET_KEY.get(backend_name)
        if budget_key and thinking_budget and thinking_budget > 0 and request_thinks(extra_body, pinned_effort):
            # Pinned: only the chat turn's wire effort is known here, so Strata's fold applies (xhigh reads as high).
            budget = level_budget(backend_name, thinking_budget,
                                  thinking_level if pinned_effort is _UNPINNED else pinned_effort)
            if backend_name not in _ROOM_WITHOUT_BUDGET_KEY:
                extra_body[budget_key] = int(budget)
            max_tokens = with_thinking_room(max_tokens, budget)
        kwargs: dict = {
            "model": model_id or "local-model",
            "messages": messages,
            "stream": True,
            "max_tokens": max_tokens,
        }
        if extra_body:
            kwargs["extra_body"] = extra_body
        if tools is not None:
            # Passed so STEP 1 of COMPACT_PROMPT can actually happen. Without
            # them the instruction to persist is theatre.
            # Advertised even when tools are off, for the reason in
            # chat_request: the schemas are what keep the model on the
            # structured path. The call is then refused, not executed.
            kwargs["tools"] = tools
        return kwargs

    # ── streamed tool-call assembly ──────────────────────────────────────

    @staticmethod
    def accumulate_tool_call(tool_acc: dict, tc) -> tuple[int, bool, bool]:
        """Fold ONE streamed tool-call delta into the accumulator.

        A tool call arrives in pieces across chunks: the id in one, the name
        possibly split over several, the JSON arguments a character at a time.
        Concatenation -- not assignment -- is what makes that correct, and it
        is why `name` and `arguments` are `+=`.

        Returns (index, named_now, argued_now). The two flags are what the
        caller needs to decide whether a widget has a name to show yet; the
        caller owns that decision because this module owns no widgets.
        """
        idx = tc.index
        slot = tool_acc.setdefault(idx, {"id": None, "name": "", "arguments": ""})
        if tc.id:
            slot["id"] = tc.id
        named_now = False
        argued_now = False
        fn = tc.function
        if fn is not None:
            if fn.name:
                slot["name"] += fn.name
                named_now = True
            if fn.arguments:
                slot["arguments"] += fn.arguments
                argued_now = True
        return idx, named_now, argued_now
