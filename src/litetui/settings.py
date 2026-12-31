"""Settings — every knob in one typed, persisted place.

WHY THIS EXISTS
Before this file the knobs were scattered across three incompatible kinds of
place, and two of them could not be changed without editing source:

  1. `os.environ` at import time  — LM_TOOL_ITERS, LITETUI_LM_HOST
  2. module constants             — COMPACT_MAX_TOOL_ITERS, COMPACT_KEEP_RECENT
  3. literals inside the request  — max_tokens 16384/4096, compact's 2048

Class 3 is the dangerous one. A hardcoded number is not a default, it is a
WALL, and it announces itself only by the run it kills:

    [stopped — reached 48 tool iterations in one turn]
    Compact failed — no summary produced (gave up after 8 tool rounds).

Neither number was reachable from the UI. The first is at least env-overridable;
the second and the compact `max_tokens: 2048` behind it were not overridable at
all.

PRECEDENCE: env > settings file > default.
Env stays on top so the existing LM_TOOL_ITERS / LITETUI_LM_HOST knobs keep
working exactly as they did, and so a one-off override does not silently
rewrite a saved preference. A value that came from the environment is reported
as such by `source_of()` — the settings screen shows it as locked rather than
letting you "change" a value that the env will immediately win back. A control
that appears to work and does not is worse than one that is visibly disabled.

UNSET vs ZERO: `None` means "not configured, use the default". Several of these
(seed, top_k, stop) have meaningful zero/empty values, so absence is stored as
absence rather than as 0 or "".
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

from litetui import skills as skills_mod  # for DEFAULT_EXTRA_ROOTS only
from litetui.tool_policy import ASK, AUTONOMOUS

SETTINGS_FILENAME = "settings.json"

ThinkingLevel = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]

#: The fields that hold a reasoning level: a ThinkingLevel name, or (T1398) a manual number that a
#: model's own template maps (Inkling: 0.0-0.99; DeepSeek: whole numbers 1-100).
THINKING_FIELDS = ("thinking_level", "compact_thinking_level")


def coerce_thinking_level(name: str, raw: Any) -> Any:
    """A stored reasoning level -> the value to hold, or ValueError naming the field.

    A string is kept as it is (today's files load unchanged). A number must be finite and >= 0, and
    keeps its JSON type: DeepSeek's template takes an INTEGER, so 60 must not become 60.0. A bool is
    refused (isinstance(True, int) is True). Text that spells a number ("0.1", from the environment
    or a hand edit) is that number: no level name is numeric. Nothing is clamped or rounded.
    """
    import math

    if isinstance(raw, bool):
        raise ValueError(f"{name}: {raw!r} is not a reasoning level or number")
    if isinstance(raw, (int, float)):
        if not math.isfinite(raw) or raw < 0:
            raise ValueError(f"{name}: {raw!r} is not a finite number >= 0")
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        try:
            number = int(text) if text.lstrip("+").isdigit() else float(text)
        except ValueError:
            return raw
        return coerce_thinking_level(name, number)
    raise ValueError(f"{name}: {raw!r} is not a reasoning level or number")

# One vocabulary for the footer renderer, keyboard navigation, and settings
# editor. Authority and plan are intentionally included: they remain always
# visible, but their position is still part of the user's left-to-right layout.
FOOTER_ORDER_DEFAULT: tuple[str, ...] = (
    "pct", "ctx", "seat", "convo", "model", "think",
    "cache", "tps", "telemetry", "bg", "agents", "authority", "plan",
)


def normalize_footer_order(value: Any) -> list[str]:
    """Return a safe, complete footer order from user or disk input.

    Older settings files and hand-edited files may omit the new field, contain
    duplicate ids, or have an unknown id. Unknown/duplicate entries are
    ignored and omitted known entries are appended in the historical order, so
    a bad preference can never hide a footer field or break the app.
    """
    if not isinstance(value, (list, tuple)):
        value = ()
    # Older defaults were persisted and later fields were appended on load.
    # Migrate those untouched prefixes, including their auto-appended fields,
    # without changing a user's reordered preference.
    former_defaults = (
        ("authority", "plan", "seat", "think", "bg", "agents",
         "convo", "ctx", "pct", "tps"),
        ("authority", "plan", "seat", "think", "bg", "agents",
         "convo", "ctx", "pct", "cache", "tps"),
        # T1113's default, saved to the shared settings.json before "telemetry" (T1115).
        ("pct", "ctx", "seat", "convo", "model", "think",
         "cache", "tps", "bg", "agents", "authority", "plan"),
    )
    for former in former_defaults:
        suffix = value[len(former):]
        if (tuple(value[:len(former)]) == former
                and all(isinstance(item, str) and item in FOOTER_ORDER_DEFAULT
                        and item not in former for item in suffix)
                and len(suffix) == len(set(suffix))):
            value = FOOTER_ORDER_DEFAULT
            break
    known = set(FOOTER_ORDER_DEFAULT)
    seen: set[str] = set()
    result: list[str] = []
    for raw in value:
        item = str(raw).strip()
        if item in known and item not in seen:
            result.append(item)
            seen.add(item)
    result.extend(item for item in FOOTER_ORDER_DEFAULT if item not in seen)
    return result


@dataclass
class Settings:
    """Every user-facing knob. Field names are the JSON keys."""

    # ── Connection ───────────────────────────────────────────────────────────
    lm_host: str = "http://localhost:1234"
    #: T806 delta — an EXPLICIT NInfer address ("http://127.0.0.1:49260"). Empty
    #: means discover it from LiteSuite's config (extraEndpoints). Set this when
    #: ninfer-serve was started by hand and no LiteSuite is running: LiteTUI
    #: still only ATTACHES — this names an engine, it never starts one.
    ninfer_host: str = ""
    #: /engine start (the user a-35456da0 "LiteTUI may start it"): blank = LiteSuite's
    #: install (~/.litesuite/llm/ninfer/ninfer-serve.exe) and the ONE .ninfer it
    #: pulled. Set these for a standalone install. Context is the engine's
    #: --max-context (LiteSuite's ruling: 32k, fp8 KV).
    ninfer_executable: str = ""
    ninfer_artifact: str = ""
    ninfer_max_context: int = 32768
    #: The engine's --max-concurrency (1..8, serving.md:760): requests decoded in
    #: ONE batch — LM Studio's "Parallel" (the user 2026-09-18: "does are ninfer backend
    #: support parallel calls yet ? like lmstudio"). Lanes SHARE the --max-context KV
    #: pool and a request is admitted only when its whole reservation fits
    #: (serving.md:929-933, :949-955): no extra VRAM, less context each under load.
    #: A startup flag — applies on the next /engine start.
    ninfer_max_concurrency: int = 1
    #: --kv-dtype (serving.md:775): bf16 | int8 | fp8 | nvfp4 | k8v4. fp8 is what the
    #: VRAM envelope was measured at. Startup flag — next /engine start.
    ninfer_kv_dtype: str = "fp8"
    #: --kv-capacity (serving.md:759): blank = follow ninfer_max_context (unchanged
    #: behaviour), "auto" = fill the remaining GPU memory, or a token count.
    ninfer_kv_capacity: str = ""
    #: --host-kv-mib (serving.md:786): pinned host RAM for spilled KV. None = engine default 8192.
    ninfer_host_kv_mib: int | None = None
    #: Speed tier for DeepSeek's model defaults (ninfer_engine.SPEED_PRESETS): fastest | fast | standard | recipe (the stored value of
    #: "Model defaults as written"). It sets two of those flags, --expert-host-mib and --prefill-chunk. Startup flag: next /engine start.
    ninfer_speed_preset: str = "fastest"
    #: --auto-long-anchors (serving.md, context cache): the engine anchors message boundaries of every request, so a compacted or edited
    #: transcript resumes from the nearest anchor instead of from token 0. Costs one saved model state per anchor (VRAM/RAM). OFF by default.
    ninfer_auto_long_anchors: bool = False
    #: --derive-session-keys: a request with no session key (Chat Completions has none) gets one derived from its instruction messages and
    #: first user message, so the conversation keeps a session lineage and live-session retention. A compaction starts a new key. OFF by default.
    ninfer_derive_session_keys: bool = False
    #: --fast-prefill-kernel: ON by default, passed only when the engine's --help lists it (ninfer_engine.engine_flags) and only on a
    #: start without model defaults. Measured 2026-11-21 on a 27B: a cold 32,623-token prompt averaged 9,198 -> 8,506 ms (about 7%,
    #: four runs each, two builds), perplexity 5.8330 -> 5.8338; decode is not faster. That is the default fp8 cache on a build from
    #: 2026-11-21 or newer: older builds have the fast kernel only for int8, rk* and nvfp4 caches and change nothing at fp8.
    ninfer_fast_prefill_kernel: bool = True
    #: Per-request `thinking_budget` (ninfer-serve serving.md:1160-1203): at this many thinking tokens the engine commits the early-close
    #: guidance and </think>, and generation goes on to the answer or tool call. None or 0 = off (the engine rejects a value < 1, so 0 is
    #: never sent). A request field, not a launch flag: no engine restart.
    ninfer_thinking_budget: int | None = None
    #: Strata (https://github.com/Niko1221/Strata): Qwen3.8-Flash-Next on one GPU plus system
    #: RAM. Blank host = the chosen config's port on loopback (8080). Blank root = LiteSuite's
    #: install (~/.litesuite/llm/strata). Blank config = the ONE strata-<model>.json there;
    #: /model picks between several. Context None = what the config was set up with; a number
    #: is the engine's --max-context on the next /engine start.
    strata_host: str = ""
    strata_root: str = ""
    strata_config: str = ""
    strata_max_context: int | None = None
    #: Every Strata run option the install's config can carry (strata_options.py is the catalog and
    #: the only place that explains them). None/blank = leave the config as it is; a value replaces
    #: that flag or key in the copy LiteTUI launches. Device scope, applied at the next engine start.
    strata_vram_reserve_mib: int | None = None
    strata_expert_cache: str | None = None
    strata_expert_cache_per_layer: str | None = None
    strata_vram_elastic: str | None = None
    strata_vram_segment_mib: int | None = None
    strata_kv_resident: int | None = None
    strata_kv_grow: str | None = None
    strata_mmap_experts: str | None = None
    strata_resident_cpu_experts: str | None = None
    strata_resident_experts: str | None = None
    strata_resident_budget_gib: int | None = None
    strata_min_free_vram_mib: int | None = None
    strata_kv: str | None = None
    strata_rope_scaling: str | None = None
    strata_rope_scale: float | None = None
    strata_rope_freq_base: float | None = None
    strata_rope_freq_scale: float | None = None
    strata_yarn_orig_ctx: int | None = None
    strata_yarn_ext_factor: float | None = None
    strata_yarn_attn_factor: float | None = None
    strata_yarn_beta_fast: float | None = None
    strata_yarn_beta_slow: float | None = None
    strata_spec: int | None = None
    strata_spec_min_p: float | None = None
    strata_suffix_draft: int | None = None
    strata_mtp_max_t: int | None = None
    strata_lookup_chain: int | None = None
    strata_lookup_chain_min: int | None = None
    strata_mtp_hnorm: str | None = None
    strata_mtp_q4: str | None = None
    strata_coupled_draft: str | None = None
    strata_prefill: str | None = None
    strata_short_read: int | None = None
    strata_prompt_cache: int | None = None
    strata_prompt_cache_every: int | None = None
    strata_prompt_cache_tail: str | None = None
    #: On by default (T1306-A, prefix-cache audit P1): engine 0.1.41 parks a displaced conversation
    #: only with this budget ("default 0 = off"), so every card summary made the next turn re-read the
    #: whole prompt (224 times, 2,260 s of 2,955 s prefill in strata-uncensored_iq3_xxs.log). 8192 MiB
    #: is the 0.2.10 engine's own auto-size ceiling. Never sent to an engine without the flag
    #: (strata_engine.launch_plan). 0 = off, None = as the model's config.
    strata_conversation_cache_mib: int | None = 8192
    strata_conversation_cache_slots: int | None = None
    strata_conversation_cache_min_free_mib: int | None = None
    strata_session_min_free_mib: int | None = None
    strata_slot_save_path: str | None = None
    strata_expert_profile: str | None = None
    strata_expert_profile_save: str | None = None
    strata_expert_profile_save_every: int | None = None
    strata_pool_workers: int | None = None
    strata_pool_tasks: int | None = None
    strata_host_core: str | None = None
    strata_pool_affinity: str | None = None
    strata_no_pool: str | None = None
    strata_no_host_worker: str | None = None
    strata_adapt_async: int | None = None
    strata_gpu: str | None = None
    strata_parallel: int | None = None
    strata_batch_mtp: str | None = None
    strata_batch_groups: int | None = None
    strata_pipeline_windows: int | None = None
    strata_layer_split: str | None = None
    strata_trim_stage_weights: str | None = None
    strata_split_skip_if_fits: str | None = None
    strata_peer_device: int | None = None
    strata_peer_reserve_mib: int | None = None
    strata_peer_slots: int | None = None
    strata_peer_adapt_swaps: int | None = None
    strata_peer_prefill_rows: int | None = None
    strata_expert_cache_device1: str | None = None
    strata_expert_cache_device2: str | None = None
    strata_expert_cache_device3: str | None = None
    strata_vision: str | None = None
    strata_pack: str | None = None
    strata_native: str | None = None
    strata_ple_gguf: str | None = None
    strata_ple_io: str | None = None
    strata_ple_row_cache: int | None = None
    strata_ple_inflight: int | None = None
    strata_embd_gguf: str | None = None
    strata_native_head_gguf: str | None = None
    strata_mtp: str | None = None
    strata_idle_unload_s: float | None = None
    strata_lazy_load: str | None = None
    strata_engine_silence_s: float | None = None
    strata_api_monitor: str | None = None
    strata_open_browser: str | None = None
    strata_fit_max_tokens: str | None = None
    strata_aliases: str | None = None
    strata_anthropic_thinking: str | None = None
    #: "end" by default (T1306-A, audit P6): the template writes the effort sentence at the top of the
    #: system turn, so a change of effort re-read the whole prompt. The server checks the engine for
    #: --tail-role-token itself and keeps "start" on one without it. None = as the model's config.
    strata_effort_position: str | None = "end"
    strata_reasoning_budget_tokens: int | None = None
    #: xCreate fix (Ryan 2026-12-07 "Thinking floor first"): "on"/"off" switch. On carries the
    #: 25000-token thinking floor on every BASALT chat request (turn_engine.XCREATE_THINKING_FLOOR_TOKENS);
    #: off carries 0, an explicit none over the server's own default; blank leaves the server's default.
    #: Chat only — a compaction with a floor would crawl.
    strata_thinking_floor: str | None = None
    strata_reasoning_loop_recovery: str | None = None
    strata_reasoning_close_retry: str | None = None
    strata_repeat_stop_tokens: int | None = None
    strata_tool_call_recovery: str | None = None
    strata_codex_thread_titles: str | None = None
    strata_codex_compaction_cache: str | None = None
    strata_temperature: float | None = None
    strata_top_p: float | None = None
    strata_top_k: int | None = None
    strata_min_p: float | None = None
    #: Engine flags not in the catalog, written as on a command line.
    strata_extra_args: str | None = None
    #: Xolotl (https://github.com/Indras-Mirror/Xolotl): DeepSeek-V4.1-Flash on one GPU, a
    #: pinned RAM arena and NVMe, served by Strata's server. Blank host = the chosen config's
    #: port on loopback (8150). Blank root = LiteSuite's `xolotlRoot`, else ~/.litesuite/llm/xolotl.
    #: Blank config = the ONE strata-<model>.json in that checkout. Context None = the config's
    #: own --ctx; a number replaces it on the next /engine start.
    xolotl_host: str = ""
    xolotl_root: str = ""
    xolotl_config: str = ""
    xolotl_max_context: int | None = None
    #: Basalt (https://github.com/jesdga95/basalt): a Strata fork for RTX 50 cards, Qwen3.8-Flash-Next
    #: on one GPU plus system RAM. Blank host = loopback port 8091. Blank root = LiteSuite's
    #: `basaltRoot`, else ~/.litesuite/llm/basalt. Blank config = the ONE .basalt pack that install
    #: holds (the field keeps Strata's name; here it is a pack file). Context None = 131,072.
    basalt_host: str = ""
    basalt_root: str = ""
    basalt_config: str = ""
    #: A second folder of .basalt packs (another drive); /model lists it with the install's own.
    basalt_packs_dir: str = ""
    basalt_max_context: int | None = None
    #: The load options that matter (basalt_engine.run_config); blank leaves Basalt's default.
    basalt_kv: str | None = None
    basalt_vram_reserve_mib: int | None = None
    #: Basalt's vram-elastic: the expert cache in segments so `/engine vram N` lends VRAM to other
    #: programs (UE editor, an agent) without a restart. Costs the KV pool (basalt_engine.run_config).
    basalt_vram_elastic: bool = False
    basalt_expert_cache: str | None = None
    basalt_conversation_cache_mib: int | None = None
    basalt_spec: int | None = None
    #: Requests Basalt runs and keeps on the card at once (its max-running, 1..64); blank is 4 (basalt_engine.DEFAULT_MAX_RUNNING).
    basalt_max_running: int | None = None
    basalt_vision: str | None = None
    #: normal | mild | turbo for a pack whose .launch.json offers speeds; None is that file's own default.
    basalt_speed: str | None = None
    #: Any other Basalt setting, as a JSON object for the model's entry of its config.
    basalt_extra_settings: str | None = None

    # ── Model ────────────────────────────────────────────────────────────────
    #: Selected automatically on connect when present in the served list.
    #: None = use whatever LM Studio reports as loaded.
    default_model: str | None = None
    #: Ask LM Studio to load the model with this context length (tokens).
    #: None = leave the server's own configured length alone.
    default_context_length: int | None = None
    #: Re-apply default_model on every connect, not just the first.
    pin_default_model: bool = False

    # ── Backend (which engine serves the chat) ───────────────────────────────
    #: "lmstudio" (LM Studio desktop at lm_host), "llamacpp" (our own
    #: llama-server in router mode — the engine LiteSuite's Model Hub installs),
    #: "ninfer" (T806: the NVFP4 5090 engine, ATTACHED — LiteSuite starts it and
    #: LiteTUI never does) or "codex". The default preserves existing behavior
    #: exactly.
    backend: str = "lmstudio"
    #: Name included in the assistant's system prompt. Blank omits the clause.
    user_name: str = ""
    #: The one-time name question was answered, including deliberately blank.
    user_name_asked: bool = False
    #: Ryan 2026-12-04: "add a prefered language setting, that asks the model to output in said language if it can
    #: to its system prompt for all thinking and output responses ... leave all GUI english". A set language adds
    #: one system-prompt line asking for reasoning and answers in it (English included: that is the line that
    #: stops a model drifting into another language). Blank adds nothing. Asked once on a brand-new install.
    preferred_language: str = ""
    #: The first-boot picker ran (it shows once, and only when BOTH engines
    #: are detected). Esc leaves this False so the question returns.
    backend_chosen: bool = False
    #: Codex only. False (default) = LiteTUI's own agent loop drives Codex over
    #: the Responses API — our tools, our compaction, our conversations, with
    #: prompt_cache_key sent on every request. True = the official app-server
    #: owns the loop, tools, history and compaction (0.23.0 behaviour).
    #: Takes effect on /reconnect or the next launch.
    codex_native_engine: bool = False
    #: Claude uses its pinned SDK-bundled CLI unless explicitly overridden.
    claude_executable: str = ""
    #: Direct paid Messages API, independent from Claude Agent subscription auth.
    #: Saved credentials win over ANTHROPIC_API_KEY; blank uses the environment.
    anthropic_api_key: str = field(default="", repr=False)
    #: Optional for workspace-scoped keys; otherwise required by the API.
    anthropic_workspace_id: str = ""
    #: OUR router instance. 7470 sits in the ecosystem's 74xx block — the
    #: 8xxx range is crowded on dev machines (the user, 2026-08-21).
    custom_base_url: str = ""
    custom_api_key_env: str = ""
    custom_context_length: int = 0
    #: Free-tier source keys (the user 2026-09-24, liteask a-29b8bd60: "a key field
    #: per source in /settings + sidecar"). Each field is its env var's name
    #: lowercased; a saved key wins and the env var is the fallback
    #: (free_tier.source_key). The names end in API_KEY/TOKEN on purpose:
    #: sanitize.redact_secrets masks them in any tool output, and the sidecar
    #: never sends their values (sidecar_settings.SECRET_FIELDS).
    groq_api_key: str = ""
    cerebras_api_key: str = ""
    nvidia_api_key: str = ""
    mistral_api_key: str = ""
    github_models_token: str = ""
    openrouter_api_key: str = ""
    gemini_api_key: str = ""
    ollama_api_key: str = ""
    zai_api_key: str = ""
    #: "account_id:token" (the account id goes in the URL, the token is the bearer).
    cloudflare_api_key: str = ""
    longcat_api_key: str = ""
    sealion_api_key: str = ""
    llama_host: str = "http://localhost:7470"
    #: Explicit installed executable. Empty selects the ecosystem default.
    llama_executable: str = ""
    #: Probed IN ORDER before spawning; a healthy answer means attach, never
    #: spawn. Default is LiteSuite's own single-model server. An attached
    #: server belongs to whoever started it: we chat through it and refuse to
    #: manage its models.
    #:
    #: 8088 STAYS, and 7470 is deliberately NOT here. 8088 is where older
    #: LiteSuite installs still serve, so removing it would strand them. 7470
    #: is our own port, reached earlier in the attach order — a LiteSuite
    #: router there is recognised by `router.json`, not by this list, and
    #: adding it would shadow that check with a blind attach that could never
    #: tell a live owner from our own crashed orphan.
    llama_attach_hosts: list[str] = field(
        default_factory=lambda: ["http://localhost:8088"]
    )
    #: Discovery scan roots. Every GGUF on the box is one picker, not four.
    llama_scan_litesuite: bool = True   # ~/.litesuite/llm/models
    llama_scan_lmstudio: bool = True    # ~/.lmstudio/models (+ legacy cache dir)
    llama_scan_hf_cache: bool = True    # $HF_HOME or ~/.cache/huggingface/hub
    llama_models_dirs: list[str] = field(default_factory=list)
    #: --models-max for OUR router. 2, not upstream's 4: two large models
    #: already fill this class of GPU, and the OOM of 2026-08-21 is why
    #: memory ceilings are set here rather than discovered by crashing.
    llama_models_max: int = 2
    #: Prompt-cache defaults for every model OUR router serves, written to the
    #: preset ini's [*] section; a per-model Load value wins. They apply on the
    #: next router spawn. Measured cause (prefix-audit P2, T1306-B): after a
    #: ~200-token side call the b9360 router saved the idle conversation to an
    #: 8192 MiB RAM cache that a 74k-127k hybrid entry (9.5-12.7 GiB) cannot fit
    #: beside anything, and re-read it from token 0: 12 times, 595 s of 1,628 s.
    #: --cache-ram MiB. Never -1: that caps the cache at n_ctx tokens in total.
    llama_cache_ram_mib: int = 32768
    #: --slot-prompt-similarity. A side call shares ~40 tokens with the main
    #: prompt (~0.2) and took its slot at upstream's 0.10. Never 0.0, which
    #: turns similarity selection off.
    llama_slot_prompt_similarity: float = 0.5
    #: --cache-idle-slots. Off keeps an idle conversation in VRAM while another
    #: slot runs, instead of moving it to the RAM cache on every new task.
    llama_cache_idle_slots: bool = False
    #: T1341-A3. NInfer stores KV as fp8 and Strata as int8; llama.cpp's own default is f16.
    #: On: a model whose Load settings carry NONE of K cache, V cache or Flash Attention gets
    #: q8_0 K + q8_0 V with flash-attn on (llm_backend._default_kv_quant). A model with any of
    #: the three set keeps exactly what it has. Lossy (8-bit KV), roughly half the KV memory,
    #: so a model that must stay f16 either sets its own cache types or this goes off.
    llama_default_kv_quant: bool = True
    #: Per-model Load-tab overrides {model_key: {"ctx": …, "ngl": …, ...}} —
    #: key vocabulary is llm_backend.FLAG_FOR, edited via /modelcfg.
    llama_load_settings: dict = field(default_factory=dict)
    #: Per-model Inference-tab overrides, BOTH backends {model_key: {...}}.
    #: Unset field = inherit the global sampling settings below.
    model_infer_overrides: dict = field(default_factory=dict)
    #: Context length chosen for a model at /model time, keyed "<backend>:<model>" (the model a backend serves:
    #: its id, or an engine's artifact/config name). The backend's own context setting follows the last choice.
    model_context_overrides: dict = field(default_factory=dict)
    #: Named presets {name: {"load": {...}, "inference": {...}}} — saved and
    #: applied from /modelcfg.
    llama_presets: dict = field(default_factory=dict)
    #: lmstudio SDK sync-API timeout. Its default (60s) is shorter than a
    #: large model's load; a timeout mid-load reads as a failure that isn't.
    lms_load_timeout_s: int = 600
    #: T1306-E (prefix-cache audit P8): save the conversation's prompt cache when an engine LiteTUI
    #: started stops cleanly, and put it back before that conversation's next request after the
    #: next start (prefix_persist.py). Strata ON: its engine refuses a session from another model
    #: or engine configuration itself. llama.cpp OFF: b9360 refuses /slots with an mmproj loaded,
    #: saves no hybrid checkpoints (a Qwen3.5/3.8 restore re-reads anyway) and checks no identity.
    slot_persist_strata: bool = True
    slot_persist_llama: bool = False
    #: Blank = <data root>/.slot-saves (one folder per engine inside). Only LiteTUI's own lt-*
    #: save files are ever deleted, and partial ones only in a folder LiteTUI created (marker file).
    slot_persist_dir: str = ""
    #: Disk cap for all saves of one engine; the oldest go first. One 74k-token hybrid state
    #: with its checkpoints is ~9.5 GiB (REPORT.md section 2), so 32 holds about three.
    slot_persist_cap_gib: int = 32
    #: At a stop the engine usually holds the card summary, not the conversation; the last
    #: main request is then re-sent (max_tokens 1) to put it back, for at most this long
    #: (Prefix 431d0c21: 10 s, the user is quitting). Past it nothing is saved.
    slot_persist_replay_s: int = 10

    # ── Generation ───────────────────────────────────────────────────────────
    #: Response budget WITH tools enabled. The agent loop needs headroom for
    #: tool calls plus prose; 16384 was the hardcoded value.
    max_tokens_tools: int = 16384
    #: Response budget with tools off.
    max_tokens_chat: int = 4096
    #: A level name, or a manual number (T1398; see `coerce_thinking_level`).
    thinking_level: ThinkingLevel | float = "medium"
    #: LM Studio model ids whose GRADED thinking levels are real (T539-A).
    #:
    #: On the LM Studio backend a graded reasoning_effort is silently dropped
    #: for a model that carries no reasoning-level mapping -- the request
    #: returns 200 and the model reasons at the server default -- so the app
    #: collapses graded levels to on/off there (turn_engine._resolve_reasoning_
    #: effort). Measured 2026-09-08: on qwen3.8-27b-nvfp4-mtp all five graded
    #: values were BYTE-IDENTICAL to sending no field; on qwen/qwen3.8-27b they
    #: produced four distinct behaviours (none/low/medium/xhigh, with minimal
    #: snapped to low and high to xhigh by LM Studio itself).
    #:
    #: This list is the exception, and it is a SETTING because which build is
    #: official is the human's knowledge: /api/v0/models exposes no reasoning
    #: capability on ANY of the 16 local models, so it cannot be derived.
    #: Ids are matched EXACTLY (case-insensitive) -- never as substrings, since
    #: "qwen3.8-27b-nvfp4-mtp" contains "qwen3.8-27b" and would be allowlisted
    #: by a substring rule. That means an id here must be the id LM Studio
    #: serves the model under: `lms load <key>` with no --identifier uses the
    #: key itself, a custom --identifier replaces it.
    #: Irrelevant on the llamacpp backend, where every level is sent verbatim.
    lmstudio_graded_thinking_models: list[str] = field(
        default_factory=lambda: ["qwen/qwen3.8-27b"]
    )

    # LM Studio sampling flags. None = omit the field entirely and let the
    # server use its own default — NOT the same as sending a zero.
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    repeat_penalty: float | None = None
    presence_penalty: float | None = None
    frequency_penalty: float | None = None
    seed: int | None = None
    #: Stop strings. Empty list = omit.
    stop: list[str] = field(default_factory=list)

    # ── Agent loop ───────────────────────────────────────────────────────────
    #: Safety cap on tool round-trips in one turn. This is the number behind
    #: "[stopped — reached N tool iterations in one turn]".
    tool_iterations: int = 48
    #: T517 — a FOREGROUND tool call still running after this many seconds is moved
    #: to a background task on its own (the result arrives later as a message). 0 = never.
    tool_auto_background_s: int = 5
    #: T1455 (Ryan 2026-12-01: "test this with a flag on and off . get the results and decide if
    #: its perm"). On: the prompt asks the model to batch independent read-only calls, and a
    #: round's leading read-only calls run concurrently (results still land in call order).
    #: Off (default until Ryan decides): one call after another, exactly as before.
    parallel_tool_calls: bool = False
    #: Ryan 2026-12-04: "we need to add a thinking stop without a reponse automatic continue to litetui". On: a
    #: round that ends after thinking with no answer and no tool call is sent a short continue (at most twice in
    #: a row, said in the transcript). Off: such a round ends the turn, as before.
    auto_continue_after_thinking: bool = True
    #: A local model that writes the same text over and over is stopped, the reply dropped and the model asked
    #: once more, instead of running to the output limit (repeat_guard.py). A second loop in a row runs on.
    retry_repeating_reply: bool = True
    #: T1049-B: seconds a locked seat waits for its SPAWNING agent to answer an
    #: [APPROVAL] inbox message before the turn stops and is logged (Marquee
    #: f4d49382: 600 s, no answer = deny). Read by approval_relay.timeout_s.
    relay_approval_timeout_s: int = 600
    #: T0408-L, stage 1. None is off. The one word "count" makes the approval door LOG,
    #: for each approval it routes, whether the plain-read check would have covered it
    #: (permission_judge.py). It authorizes nothing, skips no approval, calls no model.
    permission_judge: str | None = None
    #: T538 — the model the subagent tool sends its child to when the call names
    #: none. None = the parent's own model. the user 2026-09-08 21:4x: "run it with
    #: the 27b using the 2B Q4 as its subagents" — a small model loaded beside
    #: the big one has its own LM Studio slots, so summaries and extractions run
    #: there without touching the parent's pool.
    subagent_model: str | None = None
    #: One route shared by all instances; null follows the parent backend/model.
    subagent_route: dict | None = None
    #: Opt-in ordinary named-worker dispatch. None is disabled; no model inheritance.
    #: Exact keys: backend, model, cognitive (bare profile), thinking_level.
    small_task_route: dict | None = None
    #: null inherits global, {} explicitly follows parent, route overrides global.
    subagent_route_override: dict | None = None
    #: Expert-only local dispatch; never permits loading a model for a child.
    allow_local_subagents: bool = False
    #: T640 — the model the `llm-tool-summ` fold's throwaway side call goes to.
    #: None = the model you are talking to, which is what it always did.
    #:
    #: 🔴 IT HAD NO SETTING AND THE DEFAULT WAS INVISIBLE. The fold sent
    #: `model=self.model_id or "local-model"` — the MAIN model — so on Codex
    #: every folded tool result was a Codex call nobody chose, and on a local
    #: backend it competed for the big model's own slots. the user 2026-09-11 15:1x:
    #: MiniCPM5-2B is resident and already the subagent default; the fold is the
    #: other side call and should be pointable at the same small model.
    #:
    #: ⚠️ A COLD PICK IS NEVER LOADED TO SATISFY THIS. It falls back to the main
    #: model with a note — see `model_residency.resolve_side_call_model`.
    tool_summary_model: str | None = None
    tools_enabled: bool = True
    #: Authority profile for EVERY turn -- typed, inbox-woken, cron and loop
    #: alike (the user: "cron and loops run at same set profile level my ruling").
    #: The host, never the model, applies this at each tool call. Cycled live
    #: with shift+tab; the footer always names the level in force.
    #:
    #: 🔴 THE DEFAULT IS `autonomous`, AND THAT IS A RULING, NOT AN OVERSIGHT.
    #: the user was asked as an explicit either/or -- degrade unattended turns to
    #: read-only, or default to auto -- and answered "b default to auto",
    #: modelled on Claude Code, whose own default mode is called `auto`. The
    #: permissiveness was stated in the option he chose from: a user who never
    #: opens Settings gets workspace_write on an unattended turn.
    #:
    #: ⚠️ `autonomous` IS SAFE TO RUN UNATTENDED FOR A REASON THAT IS EASY TO
    #: BREAK: its `confirm` set is EMPTY, so `evaluate` never constructs a
    #: modal for it. That is what keeps an unattended turn from blocking on a
    #: human who is not there -- not the profile's name. A profile that both
    #: ran unattended and could confirm would hang the turn forever.
    #:
    #: 📌 An explicitly chosen `interactive` still meets unattended turns: they
    #: keep its powers and only its confirms are refused
    #: (tool_policy.UNATTENDED_SOURCES), since nobody is there to answer.
    tool_policy_profile: str = AUTONOMOUS
    #: The human's standing answers to the approval modal, keyed by
    #: `tool_policy.rule_key` -- "<tool>:<sorted,capabilities>", NOT the tool
    #: name alone. Written by the modal's "Always allow" button.
    #: `list[str]` and not `frozenset` because `_coerce` handles list[str] and
    #: would silently drop a set; converted at the call site in app.py.
    tool_always_allow: list[str] = field(default_factory=list)
    #: Standing refusals, same key shape. Consulted BEFORE the profile and
    #: before any allow rule: a refusal the human wrote down wins over
    #: everything. No UI writes this yet -- settings.json only, by hand.
    tool_deny: list[str] = field(default_factory=list)
    #: Human-configured exact absolute interpreter paths; conversation-scoped.
    #: Empty by default. No basename/directory trust and no linked paths. Stored
    #: in the conversation execution settings; never inferred from venv metadata.
    tool_trusted_interpreters: list[str] = field(default_factory=list)
    #: Per-tool denylist by tool NAME — the boxes unticked in `/tools`.
    #: A DENYLIST and not an allowlist, mirroring `mcp_disabled_servers`: with
    #: an allowlist a newly registered tool is INVISIBLE until someone notices
    #: and adds it, and a capability that silently fails to appear is far worse
    #: than one that appears and gets unticked.
    #: Two mechanisms honour it — the schema is withheld from `tool_specs()`,
    #: AND the call is refused at the authorization door, because a name
    #: remembered from earlier in the same conversation still reaches the host.
    tools_disabled: list[str] = field(default_factory=list)

    # ── Network egress block for TOOL paths (egress_policy.py, T1418) ────────
    #: Refuse, in words and with a log line, any tool call whose network target is in China
    #: (APNIC country code CN), a Chinese cloud's range, or a listed domain. DEFAULT ON (the user,
    #: 2026-11-23: "make the entire range blocked in litetui"). Tool paths only: model
    #: backends are out of scope and never consult it. DEVICE scope: one machine, one policy.
    egress_block_enabled: bool = True
    #: Extra hosts, domains, IPs or CIDRs to refuse, comma separated.
    egress_extra_blocked: list[str] = field(default_factory=list)
    #: Exceptions, comma separated: `host`, `.domain` or CIDR, optionally `host # why`. An
    #: exception beats every block rule, and the note is shown wherever it applies.
    egress_allow: list[str] = field(default_factory=list)

    # ── Tool output context (tool_context.py) ────────────────────────────────
    #: What a tool's output contributes to the conversation: "off" puts the raw
    #: in verbatim (the baseline), "llm-tool-mask" replaces it with a pointer
    #: placeholder, "llm-tool-summ" replaces it with a side-call summary. Both
    #: processing modes park the raw in a sidecar file under the conversation's
    #: own directory — nothing is destroyed, the model can `read` it back. The
    #: literature disagrees about mask vs summarise (see tool_context.py), so
    #: this is a switch to be measured, not a decision.
    tool_context_mode: str = "off"
    #: Results under this size enter verbatim whatever the mode: the raw is
    #: smaller than the machinery around it, and a summary can be LONGER than
    #: what it replaces.
    tool_context_threshold_chars: int = 2000

    # ── Mid-turn input (message queue) ───────────────────────────────────────
    #: The Enter <-> ctrl+shift+enter mapping for a message sent WHILE the
    #: agent is mid-turn. The two BEHAVIOURS trade places (the user, 2026-08-21 —
    #: "swapping the default behavior between those two in the settings page"):
    #:   False (default): Enter QUEUES the message · ctrl+shift+enter INTERRUPTS
    #:   True  (swapped): Enter INTERRUPTS          · ctrl+shift+enter QUEUES
    #: Queue = hold until the turn ends, then send as a normal turn.
    #: Interrupt = stop the turn (partial kept), then send yours.
    #: A message sent while idle just sends, whatever this says.
    enter_interrupts: bool = False

    # ── Compaction ───────────────────────────────────────────────────────────
    compact_max_tool_iters: int = 8
    #: Owner mode (`--owner NAME --memory DIR`): the cap, in characters, on how much of
    #: DOMAIN.md is injected. DOMAIN.md is long and its newest rows are first, so the
    #: cut drops the tail. A small local window may need a lower value.
    owner_domain_cap: int = 30000
    #: 🔴 WAS HARDCODED AT 2048 AND THAT IS WHY /compact PRODUCED NO SUMMARY.
    #: Compact asks for reasoning_effort="none", but a virtual model whose own
    #: level set lacks "none" has the field DROPPED with a 200 (see app.py's
    #: _warn_reasoning_ignored) and reasons at the server default instead. The
    #: reasoning then eats the entire budget and the summary is never emitted —
    #: reported as "no summary produced", which reads like a retry problem and
    #: is not one. qwen3.8-27b was measured converging at ~7,212 tokens.
    compact_max_tokens: int = 12288
    compact_keep_recent: int = 4
    #: T1460: a token-sized verbatim tail (Pi's keepRecentTokens). While > 0,
    #: compaction keeps the newest ~this many TOKENS verbatim instead of a fixed
    #: message count: it walks back with the same chars/4 estimate the meter uses,
    #: cuts only at user/assistant boundaries, and never splits a tool call from
    #: its results. compact_keep_recent stays as the floor for degenerate
    #: histories. Measured motivation: 4 messages is thin after a long tool turn.
    #: SHIPS OPT-IN (0 = the message-count tail stays the behaviour every
    #: existing compaction test pins): flipping the default to Pi's 20000 is a
    #: one-line change after Ryan's before/after comparison — the ~17 files that
    #: pin the message-count contract cannot be verified in this worktree's
    #: test context (the owned_app fixture cluster fails on clean develop too).
    compact_keep_recent_tokens: int = 0
    #: Put the first order of the conversation above every summary, word for word and dated, instead of only
    #: in the model's retelling (first_order.py). Costs about 150 tokens for a usual order, at most about 2,000.
    compact_keep_first_order: bool = True
    #: T1460: chunk budget for a big FIRST compaction. When the history to be
    #: summarised is estimated over this many tokens, compaction splits it into
    #: ~this-sized chunks at safe boundaries, summarises each chunk with one
    #: short request, then merges through the normal STEP-1 round loop — a
    #: near-full window is never summarised in one pass (Ryan 2026-12-07).
    #: 0 disables chunking (single pass, as before). The effective chunk size is
    #: clamped to half the context window so each chunk request still fits.
    compact_chunk_tokens: int = 49152
    #: Effort used for the compaction call. "off" is the cheap ideal but is the
    #: value that gets silently dropped; see compact_max_tokens.
    compact_thinking_level: ThinkingLevel | float = "low"
    #: Backends whose server keeps a prompt prefix cache that any change near the
    #: start of the prompt throws away. On these, a compaction re-sends the last
    #: chat request unchanged (message 0, tools array, reasoning effort) plus ONE
    #: final user message, and the rebuild keeps message 0 byte-identical, so the
    #: server reuses the whole conversation instead of re-reading it (NInfer,
    #: measured: 128,138 of 129,122 tokens reused in 1.4 s, against 230-405 s).
    #: On these backends compact_thinking_level is NOT used: the chat turn's own
    #: effort is sent, because templates render it at token ~0.
    #: "custom" is left out: it is any OpenAI-compatible URL, often remote, where
    #: the bigger request is billed and nothing says a cache exists.
    prefix_cache_backends: list[str] = field(
        default_factory=lambda: ["ninfer", "llamacpp", "strata", "xolotl", "basalt", "lmstudio"]
    )

    # ── Auto-compaction ──────────────────────────────────────────────────────
    autocompact_enabled: bool = True
    #: Percent of the context window at which compaction fires by itself.
    #: Needs headroom: compaction is itself a request, and one that runs at 99%
    #: has no room to produce the summary that would have saved the session.
    autocompact_at_percent: int = 80


    #: After every SUCCESSFUL compaction, ping the model like a user message
    #: so an in-flight task resumes instead of the model sitting on the
    #: summary. This is loop mode: an auto-compact at 80% used to park a long
    #: agent run silently, because nothing asks for anything once the context
    #: has been replaced. The ping buys one cheap round-trip - resume the
    #: task, or say standing by and stop.
    #:
    #: Ships OFF: it changes what /compact does for every user and costs a
    #: model round-trip when there is nothing to resume. Turn it ON in
    #: settings.json (or /settings) for long agentic sessions.
    wake_after_compact: bool = False

    #: Clear the RENDERED transcript after a compaction.
    #:
    #: Not cosmetic. After compacting, the chat log still shows every message
    #: that was just REPLACED by the summary — so the screen displays history
    #: the model can no longer see, and the two silently disagree. Anyone
    #: scrolling up is reading context that is gone. Clearing makes the visible
    #: transcript mean what it appears to mean.
    clear_screen_after_compact: bool = True

    # ── Fleet ────────────────────────────────────────────────────────────────
    #: The name this seat asks the harness registry for.
    #:
    #: Was hardcoded "LiteTUI" in app.py, so every instance asked for the same
    #: literal and the roster could not tell two of them apart. It is a NAME,
    #: not an id: mail is addressed by agent_id, so a refused or taken name
    #: misleads humans reading `discover` without misdelivering anything.
    #: Blank falls back to "LiteTUI" rather than to a generated name — a seat
    #: whose name changes every launch is what this replaced.
    seat_name: str = "LiteTUI"

    # ── Capabilities ─────────────────────────────────────────────────────────
    skills_enabled: bool = True
    #: Extra skill libraries, scanned after the repo's own `skills/`.
    #:
    #: Directories of skills (each holding `<name>/SKILL.md`). `~` expands and
    #: `*` picks the NEWEST match, so a versioned plugin path follows the
    #: plugin instead of pinning one release — two literal paths in this repo
    #: rotted exactly that way on 2026-08-20.
    #:
    #: Only the INDEX LINE of each skill reaches the model (name + one-line
    #: description, ~4k tokens for 77 skills); bodies load on demand through
    #: the `skill` tool. Emptying this leaves only the repo's own skills.
    skill_roots: list[str] = field(
        default_factory=lambda: list(skills_mod.DEFAULT_EXTRA_ROOTS)
    )
    mcp_enabled: bool = True
    #: Server names from mcp.json to NOT start. Absent = start everything.
    mcp_disabled_servers: list[str] = field(default_factory=list)
    #: Plugin ids to NOT load at boot (applies at next start; the critical
    #: core-tools plugin ignores this — a harness that cannot read a file
    #: is a lying boot). Mirrors mcp_disabled_servers.
    plugins_disabled: list[str] = field(default_factory=list)

    # ── Interface ────────────────────────────────────────────────────────────
    #: The active Textual theme, PERSISTED. Chosen from the command palette
    #: (ctrl+p -> "Change theme") or /settings. Before this field the choice
    #: silently reset to textual-dark every boot. The 12 LiteSuite-ported
    #: themes (themes.py — matrix, lite-suite, ...) register alongside
    #: Textual's built-ins; an unknown name falls back to textual-dark.
    theme_name: str = "textual-dark"
    #: Custom themes made in the /settings creator: {name: {token: "#RRGGBB"}}
    #: with the 10 keys in themes.THEME_TOKENS. Registered at boot and on
    #: every settings save; a corrupt entry is skipped, never fatal.
    custom_themes: dict = field(default_factory=dict)
    show_thinking: bool = True
    #: Presentation-only terminal summary below the final assistant bubble.
    show_stop_line: bool = True
    #: Append the local wall-clock completion time to that summary.
    show_stop_time: bool = False
    autoscroll: bool = True
    #: Diagnostic copy in chat: plain by default, detail for original messages.
    error_message_style: str = "plain"
    #: How dialogs are presented. "modal" is the current behaviour and stays the
    #: default. "sidebar" mounts them in a `split: right` panel so the chat
    #: reflows narrower instead of being covered — see side_panel.py. This is a
    #: T075 SPIKE knob: only /test-sidebar honours it so far, and the existing
    #: dialogs are deliberately untouched until the user has looked at it.
    dialog_style: str = "modal"
    #: Which edge a sidebar dialog docks to: "right" (default, unchanged) or
    #: "left". Independent of dialog_style — this only matters when that is
    #: "sidebar", but it is a separate decision and gets a separate control
    #: rather than being folded into a four-state one.
    dialog_side: str = "right"
    #: Paste an image (Ctrl+O) and it auto-opens in the in-sidebar viewer,
    #: rendered as real pixels (default ON). OFF still ATTACHES the image to the
    #: model exactly as before and the manual view_image path is untouched — this
    #: toggles only the automatic preview, nothing else.
    image_viewer_enabled: bool = True

    # ── Footer ───────────────────────────────────────────────────────────────
    #: Each field of the status footer, individually. Defaults match what the
    #: footer showed before it was configurable, EXCEPT the percent — which was
    #: already being computed to choose the colour and then discarded.
    footer_show_seat: bool = True
    footer_show_thinking: bool = True
    #: Live background tasks and live subagents, as counts (T570). Hideable like
    #: every other footer field; ON by default because the user asked for them to be
    #: visible, and a count of zero renders as ABSENCE rather than "bg:0" so an
    #: idle session pays no width for them.
    footer_show_bg: bool = True
    footer_show_subagents: bool = True
    footer_show_convo: bool = True
    footer_show_context: bool = True
    footer_show_context_pct: bool = True
    footer_show_tps: bool = True
    #: Claude prompt-cache health and time left on it, e.g. "cache warm 97% 52m" (T911).
    footer_show_cache: bool = True
    #: Live machine meters on footer line 2. OFF by default (Owner 2026-09-27: "turn this off in
    #: light UI though. Uh, make a setting to toggle that"); /settings and the meters:on/off click
    #: turn it on.
    footer_task_manager: bool = False
    #: Keyboard-shortcut hints in the footer (^G view · ^B select · ^E open, and the
    #: binding row). OFF by default (Owner 2026-09-30: "stop showing these keyboard
    #: shortcuts by default make it a toggle and set it off for now").
    footer_show_key_hints: bool = False
    #: Footer item ids in left-to-right order. Visibility remains controlled by
    #: the switches above; omitted/unknown ids are repaired on load/save.
    footer_order: list[str] = field(
        default_factory=lambda: list(FOOTER_ORDER_DEFAULT)
    )

    # ── Voice (TTS out) ───────────────────────────────────────────────────────
    #: Show the "♫ Speak" button on each response (the user 2026-09-24: "tts_enabled
    #: should toggle displaying the speach button on responses"). Replies are never
    #: spoken automatically; off hides buttons and stops local playback only.
    tts_enabled: bool = True
    #: Prefer LiteSuite's selected voice; engine/voice below remain the fallback.
    tts_litesuite_first: bool = True
    #: Maximum duration of a local speech child, seconds.
    tts_timeout: int = 300
    #: "pyttsx3" (Windows SAPI direct, offline, no download — the default) or
    #: "edge" (Microsoft cloud neural voices; needs edge-tts).
    tts_engine: str = "pyttsx3"
    #: SAPI voice NAME for the pyttsx3 engine (e.g. "Microsoft Zira Desktop");
    #: blank = the system default voice.
    tts_voice: str = ""
    #: The voice id for the edge engine.
    tts_edge_voice: str = "en-GB-SoniaNeural"

    # ── Voice (STT in / dictation) ────────────────────────────────────────────
    #: faster-whisper model size: "tiny.en" | "base.en" | "small.en". Downloaded
    #: on first use (the opt-in). base.en is the ruling.
    stt_model: str = "base.en"
    #: Direct Show microphone NAME; blank = the first mic ffmpeg lists.
    stt_mic: str = ""
    #: The key that toggles voice recording (start/stop) from anywhere.
    #: Configurable in the Voice tab; bound at runtime (App.bind) so a change
    #: takes effect without a restart. Textual key spelling, e.g. "ctrl+space".
    stt_hotkey: str = "ctrl+space"

    #: Optional native sidecar is default-off; Textual screens remain fallback.
    sidecar_enabled: bool = False


#: field name → environment variable that overrides it.
#: Both pre-existing knobs are preserved by name so nothing that worked breaks.
ENV_OVERRIDES: dict[str, str] = {
    "lm_host": "LITETUI_LM_HOST",
    "ninfer_host": "LITETUI_NINFER_HOST",
    "ninfer_executable": "LITETUI_NINFER_EXE",
    "ninfer_artifact": "LITETUI_NINFER_ARTIFACT",
    "strata_host": "LITETUI_STRATA_HOST",
    "strata_root": "LITETUI_STRATA_ROOT",
    "strata_config": "LITETUI_STRATA_CONFIG",
    "xolotl_host": "LITETUI_XOLOTL_HOST",
    "xolotl_root": "LITETUI_XOLOTL_ROOT",
    "xolotl_config": "LITETUI_XOLOTL_CONFIG",
    "basalt_host": "LITETUI_BASALT_HOST",
    "basalt_root": "LITETUI_BASALT_ROOT",
    "basalt_config": "LITETUI_BASALT_CONFIG",
    "basalt_speed": "LITETUI_BASALT_SPEED",
    "backend": "LITETUI_BACKEND",
    "llama_host": "LITETUI_LLAMA_HOST",
    "tool_iterations": "LM_TOOL_ITERS",
    "default_model": "LITETUI_MODEL",
    "max_tokens_tools": "LITETUI_MAX_TOKENS",
    "thinking_level": "LITETUI_THINKING",
    "seat_name": "LITETUI_SEAT_NAME",
    "tts_engine": "LITETUI_TTS_ENGINE",
    "stt_model": "LITETUI_STT_MODEL",
    "stt_hotkey": "LITETUI_STT_HOTKEY",
}


def settings_path(root: Path | None = None) -> Path:
    from litetui.paths import data_root

    return (root if root is not None else data_root()) / SETTINGS_FILENAME


def _coerce(name: str, raw: Any, current: Any) -> Any:
    """Coerce a JSON/env value to the field's declared type.

    Returns `current` on anything unparseable rather than raising: one bad line
    in settings.json must not stop the app from starting. A knob that reverts
    to its default is recoverable; an app that will not launch is not.
    """
    ftype = {f.name: f.type for f in fields(Settings)}.get(name)
    if ftype is None:
        return current
    from litetui.secret_at_rest import from_disk
    raw = from_disk(name, raw)  # sealed credentials are plaintext in memory
    if name == "tool_policy_profile" and raw == "scheduled":
        return _selectable_profile(raw)  # removed 2026-09-24; migrates on every read
    if name == "tool_trusted_interpreters":
        # Unlike ordinary string lists, never coerce malformed input into trust.
        return raw.copy() if isinstance(raw, list) and all(isinstance(x, str) for x in raw) else []
    if name in THINKING_FIELDS:
        # Refused, never coerced: a bad value keeps the current one and the log names the field.
        if raw is None:
            return current
        try:
            return coerce_thinking_level(name, raw)
        except ValueError as refused:
            import logging
            logging.getLogger(__name__).warning("settings: %s refused; keeping %r", refused, current)
            return current
    t = str(ftype)
    try:
        if raw is None:
            return None if "None" in t else current
        if "bool" in t:
            if isinstance(raw, bool):
                return raw
            return str(raw).strip().lower() in ("1", "true", "yes", "on")
        if "list[str]" in t:
            if isinstance(raw, list):
                return [str(x) for x in raw]
            return [s for s in str(raw).split(",") if s]
        if "dict" in t:
            # str(raw) below would turn a loaded {} into the STRING '{}' -
            # the same type-roundtrip class as the known skill_roots bug.
            return raw if isinstance(raw, dict) else current
        if "int" in t:
            return int(str(raw).strip())
        if "float" in t:
            return float(str(raw).strip())
        return str(raw)
    except (TypeError, ValueError):
        return current


#: Present beside a saved `tool_auto_background_s` once the old default (30) has had its one step to 5,
#: so a 30 chosen afterwards stays. Every writer of that value adds it.
AUTO_BG_MARK = "tool_auto_background_5s"


def step_auto_background(raw: dict, values: dict | None = None) -> bool:
    """A saved 30 with no mark becomes 5. `values` is where the setting sits (a conversation's
    `execution`); the mark is on `raw`. True when the value changed."""
    values = raw if values is None else values
    if raw.get(AUTO_BG_MARK) or values.get("tool_auto_background_s") != 30:
        return False
    values["tool_auto_background_s"] = 5
    raw[AUTO_BG_MARK] = True
    return True


def _migrate_auto_background_file(path: Path) -> None:
    from litetui.settings_service import _read, _write
    from litetui.shared_state import coordinated_write

    if step_auto_background(_read(path)[0]):
        with coordinated_write(path):
            raw, _ = _read(path)
            if step_auto_background(raw):
                _write(path, raw)


def new_profile_level(path: Path) -> str | None:
    """`ask` for a profile nobody has used yet (no settings file), else None.

    Ryan 2026-12-30: a new customer is asked before LiteTUI runs or changes anything. A settings
    file that exists keeps what it has, and one without the key was written while autonomous was
    the default. (The test variable is the same one that says "not a first start".)
    """
    if path.exists() or os.environ.get("LITETUI_TEST_USER_NAME_ASKED"):
        return None
    return ASK


def plain_profile(root: Path | None = None) -> bool:
    """A new profile gets the short first request (litetui.plain_start), and so does an installed copy whose
    rule and memory files nobody changed. A checkout's existing profile never does."""
    from litetui import paths, plain_start

    p = settings_path(root)
    if not p.exists():
        return new_profile_level(p) is not None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if isinstance(data, dict) and data.get("plain_start") is True:
        return True
    return not paths.CHECKOUT and plain_start.untouched(p.parent)


def load(root: Path | None = None) -> Settings:
    """Defaults, then the settings file, then the environment."""
    s = Settings()
    p = settings_path(root)
    from litetui.subagent_routing import migrate_global_file
    try:
        migrate_global_file(p)
    except (OSError, ValueError):
        # Startup retains the existing tolerant-load contract. Child dispatch
        # uses SettingsService's strict live read and reports malformed routing.
        pass
    from litetui import secret_at_rest
    try:
        secret_at_rest.migrate_file(p)  # seal a key saved by an older build
    except (OSError, ValueError):
        pass  # tolerant load; the plaintext still reads, and the next save seals it
    try:
        _migrate_auto_background_file(p)
    except (OSError, ValueError):
        pass  # tolerant load; tried again at the next start
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data, dict):
            known = {f.name for f in fields(Settings)}
            for k, v in data.items():
                if k in known:
                    setattr(s, k, _coerce(k, v, getattr(s, k)))
    s.tool_policy_profile = new_profile_level(p) or s.tool_policy_profile
    object.__setattr__(s, '_saved_values', asdict(s))
    for name, env_key in ENV_OVERRIDES.items():
        raw = os.environ.get(env_key)
        if raw is not None and raw != "":
            setattr(s, name, _coerce(name, raw, getattr(s, name)))
    # A Basalt folder LiteTUI manages is found by itself: a saved path into it means "automatic",
    # so the control shows empty rather than a value nothing reads.
    if s.basalt_root and not os.environ.get("LITETUI_BASALT_ROOT"):
        from litetui.basalt_installs import managed
        if managed(s.basalt_root):
            s.basalt_root = ""
    s.tool_policy_profile = _selectable_profile(s.tool_policy_profile)
    if s.error_message_style not in ("plain", "detail"):
        s.error_message_style = "plain"
    s.footer_order = normalize_footer_order(s.footer_order)
    # The snapshot `save()` diffs against: everything this instance believes the
    # file said at load time. Not a field, so `asdict` never sees it.
    object.__setattr__(s, "_baseline", asdict(s))
    return s


def _selectable_profile(name: str) -> str:
    """T085 MIGRATION. A stored level that is no longer selectable lands on one.

    🔴 THIS IS NOT TIDINESS -- WITHOUT IT THE SETTINGS SCREEN CRASHES ON MOUNT.
    `scheduled` was an offered choice until T085 removed it from the cycle, so
    a settings.json written by yesterday's build can hold it. The screen builds
    its dropdown with `Select(choices, value=stored, allow_blank=False)`, and
    Textual raises `InvalidSelectValueError` from `Select._on_mount` when the
    stored value is not among the options. Measured, not assumed: mounting one
    with value="scheduled" against the T085 choices raises exactly that.

    That is the same defect class as a settings FIELD with no control -- which
    breaks Save from every tab -- arriving from the other side: a stored VALUE
    with no option. Both take out a screen the user opened to fix something
    else.

    ⚠️ THE LANDING IS THE NARROWEST SELECTABLE LEVEL, never the widest. Going
    `scheduled` -> `interactive` widens authority (read-only becomes
    ask-before-sensitive), which is unavoidable once the floor stops being
    selectable -- but every widened action now passes a human gate, and the
    alternative (`autonomous`) would silently grant everything to someone who
    had explicitly chosen read-only.
    """
    from litetui import tool_policy
    selectable = tool_policy.selectable_profile_names()
    if name in selectable:
        return name
    if name == "scheduled":
        # Removed 2026-09-24 (the user: "remove scheduled completely"); its users
        # land on interactive, which now asks only before dangerous actions.
        return tool_policy.INTERACTIVE
    return selectable[0]


def _baseline(s: Settings) -> dict[str, object] | None:
    """What this instance last agreed the file said, or None if it never read one."""
    return getattr(s, "_baseline", None)


def save(s: Settings, root: Path | None = None) -> Path:
    """Write settings.json: only THIS instance's changes, and atomically.

    🔴 IT USED TO WRITE THE WHOLE DATACLASS, AND THAT ERASED THE OTHER INSTANCE.
    the user runs two LiteTUI processes from one repo (2026-09-12), both resolving
    `data_root()` to the same directory and therefore to ONE settings.json with
    seventy keys in it. Writing every field meant the second instance to save
    wrote back the snapshot it had loaded minutes earlier, undoing every change
    the first had made in between.
        AND IT IS NOT A RACE. No interleaving is needed: the two saves can be
    hours apart and the later one still wins every field it never touched.
    Reproduced in `tests/test_two_instances_coexist.py` — A sets the think level
    to xhigh, B later sets a theme, the file reads `medium`.

    ⇒ So a save now READS the file, applies only the keys that differ from this
    instance's baseline, and leaves the rest of the file exactly as it found it.

    Environment overrides are effective-only: an unrelated save does not
    persist them. An explicitly changed field is still a persistence request.

    🔴 ATOMIC, BECAUSE THE TORN FILE IS WORSE THAN THE LOST FIELD. `write_text`
    truncates before it writes, and `load()` answers an unparseable file with
    SILENT DEFAULTS ("one bad line must not stop the app") — so a reader landing
    between the two syscalls does not see an error, it sees a settings reset
    nobody is told about. Temp file plus one `os.replace`, the same shape
    `tasks.py` and `scheduler.py` already use; the target is never opened for
    writing at all.
    """
    from litetui.shared_state import coordinated_write

    p = settings_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with coordinated_write(p):
        return _save_locked(s, root)


def _save_locked(s: Settings, root: Path | None = None) -> Path:
    p = settings_path(root)
    current = asdict(s)
    base = _baseline(s)

    merged: dict[str, object] = {}
    if p.exists():
        try:
            existing = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
        if isinstance(existing, dict):
            merged.update(existing)

    from litetui.secret_at_rest import to_disk

    saved_backend = merged.get("backend", Settings.backend)
    # Never loaded: this Settings IS the intent, so it authors every key.
    changed = current if base is None else {k: v for k, v in current.items() if base.get(k) != v}
    merged.update({k: to_disk(k, v) for k, v in changed.items()})
    # The file that makes a new profile an old one must say which level it was on.
    if not p.exists() and current["tool_policy_profile"] == ASK:
        merged["tool_policy_profile"] = ASK
    if new_profile_level(p):
        merged["plain_start"] = True
    # The old backend's model id names nothing on a new one.
    if changed.get("backend", saved_backend) != saved_backend and "default_model" not in changed:
        merged["default_model"] = None

    if "tool_auto_background_s" in merged:
        merged[AUTO_BG_MARK] = True

    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, p)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

    # The file and this instance now agree; a second save must not re-apply a
    # diff it has already written.
    object.__setattr__(s, "_baseline", dict(current))
    return p


def source_of(name: str) -> str | None:
    """The env var currently overriding `name`, or None.

    The settings screen renders these read-only. Offering an editable control
    for a value the environment will win back is a control that lies.
    """
    env_key = ENV_OVERRIDES.get(name)
    if env_key and os.environ.get(env_key):
        return env_key
    return None


def sampling_kwargs(s: Settings) -> dict[str, Any]:
    """The optional LM Studio sampling flags that are actually set.

    Only non-None values appear. Sending `temperature: null` or a zero the user
    never chose changes generation; omitting the key leaves the server's own
    default in charge, which is what "unset" has to mean.
    """
    out: dict[str, Any] = {}
    for name in (
        "temperature",
        "top_p",
        "top_k",
        "min_p",
        "repeat_penalty",
        "presence_penalty",
        "frequency_penalty",
        "seed",
    ):
        v = getattr(s, name)
        if v is not None:
            out[name] = v
    if s.stop:
        out["stop"] = list(s.stop)
    return out


# "off" is this app's name for the server's "none" so the wording matches
# the rest of the UI; everything else passes through unchanged. Lives here
# because two plugins (misc's /think, help's text) and the app's wire path
# all read it — and plugins must never import app (it runs as __main__).
THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh")
