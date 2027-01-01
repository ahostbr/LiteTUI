"""Textual-independent information architecture for the settings surface.

This module deliberately describes scope and discoverability, not persistence.
The conversation-owned mapping is a reviewable contract for the future
ConvoSettings adapter; it must not be interpreted as permission to write every
``Settings`` field globally.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from litetui import strata_options

SettingScope = Literal["conversation", "defaults", "device", "app", "mixed"]


@dataclass(frozen=True)
class SettingFieldSpec:
    name: str
    label: str
    scope: SettingScope
    keywords: tuple[str, ...] = ()
    description: str = ""
    #: "folder" or "file": the field holds a path and every screen offers the system's dialog beside it.
    path: str = ""


#: Every setting a person can type a path into.
PATH_FIELDS = {
    "claude_executable": "file", "llama_executable": "file", "llama_models_dirs": "folder",
    "slot_persist_dir": "folder", "ninfer_executable": "file", "ninfer_artifact": "file",
    "strata_root": "folder", "strata_config": "file", "xolotl_root": "folder", "xolotl_config": "file",
    "basalt_config": "file", "basalt_packs_dir": "folder", "basalt_root": "folder", "skill_roots": "folder",
    "strata_slot_save_path": "folder", "strata_pack": "folder", "strata_mtp": "folder",
    "strata_expert_profile": "file", "strata_native": "file", "strata_ple_gguf": "file",
    "strata_embd_gguf": "file", "strata_native_head_gguf": "file",
}


@dataclass(frozen=True)
class SettingsTabSpec:
    tab_id: str
    label: str
    section_ids: tuple[str, ...]


@dataclass(frozen=True)
class SettingsSectionSpec:
    tab_id: str
    tab_label: str
    section_id: str
    title: str
    summary: str
    fields: tuple[SettingFieldSpec, ...]
    keywords: tuple[str, ...] = ()
    default_expanded: bool = False


@dataclass(frozen=True)
class SettingSearchHit:
    tab_id: str
    tab_label: str
    section_id: str
    section_title: str
    field_names: tuple[str, ...]
    scopes: tuple[SettingScope, ...]


# Human-facing copy is owned here so Textual and the sidecar can use the same words.
# The technical name stays in SettingFieldSpec.name for search and support.
FIELD_LABELS = {
    "backend": "How to run your model", "default_model": "Your usual model",
    "pin_default_model": "New windows always start with your usual model", "default_context_length": "Conversation memory size",
    "backend_chosen": "Remember the engine choice", "codex_native_engine": "Use Codex's own agent loop",
    "thinking_level": "How deeply to think", "show_thinking": "Show thinking as it happens",
    "show_stop_line": "Show when a reply finishes", "show_stop_time": "Show when a reply finished",
    "autoscroll": "Follow new replies", "error_message_style": "How errors are explained",
    "theme_name": "Your color theme", "custom_themes": "Themes you made",
    "sidecar_enabled": "Open settings in this window", "dialog_style": "How dialogs open",
    "dialog_side": "Which side dialogs use", "image_viewer_enabled": "Preview images",
    "tts_enabled": "Read replies aloud", "tts_engine": "Fallback speech provider", "tts_voice": "Speaking voice",
    "tts_litesuite_first": "Prefer LiteSuite speech",
    "stt_model": "Transcription model", "stt_mic": "Microphone", "stt_hotkey": "Dictation shortcut",
    "tools_enabled": "Let the agent use tools", "tool_iterations": "Maximum tool steps",
    "tool_policy_profile": "Approval level", "tool_always_allow": "Actions always allowed",
    "tool_deny": "Actions never allowed", "tools_disabled": "Hidden tools",
    "tool_trusted_interpreters": "Trusted interpreter paths",
    "egress_block_enabled": "Block China from tools", "egress_extra_blocked": "Also block",
    "egress_allow": "Exceptions to the block",
    "autocompact_enabled": "Keep long conversations going", "autocompact_at_percent": "When to shorten context",
    "wake_after_compact": "Resume after shortening", "mcp_enabled": "Connect external tools",
    "skills_enabled": "Enable skills", "footer_order": "Footer item order",
    "max_tokens_tools": "Agent reply length", "max_tokens_chat": "Chat reply length",
    "temperature": "How varied replies feel", "seed": "Repeatable generation seed",
    "groq_api_key": "Groq key", "cerebras_api_key": "Cerebras key", "nvidia_api_key": "NVIDIA key",
    "mistral_api_key": "Mistral key", "github_models_token": "GitHub Models key",
    "openrouter_api_key": "OpenRouter key", "gemini_api_key": "Gemini key",
    "ollama_api_key": "Ollama key", "zai_api_key": "Z.ai key",
    "cloudflare_api_key": "Cloudflare key", "longcat_api_key": "LongCat key",
    "sealion_api_key": "SEA-LION key",
}


def _friendly_label(name: str) -> str:
    if name in FIELD_LABELS:
        return FIELD_LABELS[name]
    words = name.replace("_", " ").split()
    special = {"tts": "Speech", "stt": "Dictation", "mcp": "MCP", "lmstudio": "LM Studio",
               "lm": "Local model", "ninfer": "NInfer", "strata": "Strata", "xolotl": "Xolotl", "basalt": "Basalt", "llama": "llama.cpp", "api": "API",
               "hf": "Hugging Face", "kv": "KV", "tps": "tokens per second", "pct": "percentage",
               "s": "seconds", "mib": "MiB", "gguf": "GGUF"}
    return " ".join(special.get(word, word) for word in words).capitalize()


# The one-line effect of each control. Neither section copy nor a key-to-title
# transform can say what a numeric budget costs or what a permission changes.
FIELD_DESCRIPTIONS = {
    "anthropic_api_key": "Paid Anthropic Messages API credential, independent of Claude OAuth. Saved on this device encrypted (AES-256, Windows DPAPI) to your Windows account; blank uses ANTHROPIC_API_KEY.",
    "anthropic_workspace_id": "Optional workspace selection for the Anthropic API. Required when the key is not workspace-scoped; blank uses ANTHROPIC_WORKSPACE_ID.",
    "small_task_route": "Opt-in visible small-task worker: exact backend/model/cognitive/thinking JSON. Blank/null is off; never follows parent or falls back.",
    "subagent_route": "One child backend and exact model shared by all instances; conversation overrides win. Follow parent clears the global route.",
    "subagent_route_override": "Conversation child route: inherit the global route, follow the parent, or select a backend and model. Clear the legacy subagent model to inherit.",
    "allow_local_subagents": "Expert only: local children can exhaust GPU memory. Never loads models; requires the sole resident model and nothing loading. LM Studio remains unsupported until its usage/lease protocol lands.",
    "default_model": "Used when the switch beside it is on: new windows always start with this model.",
    "pin_default_model": "Off: a new window starts with what was used last.",
    "default_context_length": "Tokens loaded for the context window; a larger window can cost VRAM and speed.",
    "lm_host": "The address and port where LiteTUI reaches LM Studio.",
    "lmstudio_graded_thinking_models": "Exact LM Studio model IDs allowed graded reasoning levels instead of on/off.",
    "backend": "The engine responsible for generating replies in this conversation.",
    "codex_native_engine": "Let Codex manage the agent loop instead of using LiteTUI's loop.",
    "groq_api_key": "Save a Groq key for requests to its models; the key stays hidden here.",
    "cerebras_api_key": "Save a Cerebras key for requests to its models; the key stays hidden here.",
    "nvidia_api_key": "Save an NVIDIA key for requests to its models; the key stays hidden here.",
    "mistral_api_key": "Save a Mistral key for requests to its models; the key stays hidden here.",
    "github_models_token": "Save a GitHub Models token for model requests; the token stays hidden here.",
    "openrouter_api_key": "Save an OpenRouter key for model requests; the key stays hidden here.",
    "gemini_api_key": "Save a Gemini key for model requests; the key stays hidden here.",
    "ollama_api_key": "Save an Ollama key if that server requires authentication; the key stays hidden here.",
    "zai_api_key": "Save a Z.ai key for model requests; the key stays hidden here.",
    "cloudflare_api_key": "Save a Cloudflare key for model requests; the key stays hidden here.",
    "longcat_api_key": "Save a LongCat key for model requests; the key stays hidden here.",
    "sealion_api_key": "Save a SEA-LION key for model requests; the key stays hidden here.",
    "llama_executable": "The llama-server executable LiteTUI starts its llama.cpp router with.",
    "llama_host": "Address used to reach the llama.cpp router.",
    "llama_attach_hosts": "Existing llama.cpp server addresses tried in order before starting a router.",
    "llama_scan_litesuite": "Include LiteSuite's models when looking for local GGUF files.",
    "llama_scan_lmstudio": "Include LM Studio's models when looking for local GGUF files.",
    "llama_scan_hf_cache": "Include the Hugging Face cache when looking for local GGUF files.",
    "llama_models_dirs": "Extra folders to search for GGUF model files.",
    "llama_models_max": "Maximum llama.cpp models kept loaded at once; more models need more memory.",
    "llama_cache_ram_mib": "MiB of system RAM our llama.cpp router keeps for saved conversations; applies on its next start.",
    "llama_slot_prompt_similarity": "How much of a request must match a slot's conversation to reuse it; 0.5 keeps short side calls out.",
    "llama_cache_idle_slots": "Off keeps an idle conversation in GPU memory while another request runs; applies on the router's next start.",
    "llama_default_kv_quant": "On gives a model with no K cache, V cache or Flash Attention setting q8_0 K and V with flash attention on; applies on the router's next start.",
    "slot_persist_strata": "Save Strata's conversation cache when LiteTUI stops the engine it started, and restore it on the next start.",
    "slot_persist_llama": "The same for LiteTUI's llama.cpp router; off because b9360 cannot usefully restore vision or Qwen3.5/3.8 models.",
    "slot_persist_dir": "Folder for saved conversation caches; blank uses .slot-saves in LiteTUI's data folder.",
    "slot_persist_cap_gib": "Disk space all saves of one engine may use; the oldest are deleted first.",
    "slot_persist_replay_s": "Seconds a stop may spend re-reading the conversation before saving it; past this nothing is saved.",
    "lms_load_timeout_s": "Seconds to wait for an LM Studio load before giving up; large models may need longer.",
    "ninfer_host": "Address of an NInfer server started separately; blank discovers LiteSuite's engine.",
    "ninfer_executable": "NInfer server executable used by the next /engine start.",
    "ninfer_artifact": "Model artifact served at the next NInfer engine start.",
    "ninfer_speed_preset": "DeepSeek speed tier: how many experts stay in RAM and the prefill chunk; Fastest default, falls back when RAM is short.",
    "ninfer_auto_long_anchors": "Experimental, off: NInfer keeps checkpoints at message boundaries so a compacted conversation resumes from one; costs a saved state each.",
    "ninfer_derive_session_keys": "Experimental, off: NInfer derives a session key per conversation so its checkpoints stay retained.",
    "ninfer_fast_prefill_kernel": "On: about 7% faster long prompts on a 27B with the default fp8 cache on engines from 2026-11-21 on (older ones behave as before); decode is not faster and answers may word differently. Off uses the standard kernel.",
    "ninfer_max_context": "Context tokens requested at NInfer startup; larger windows use more GPU memory.",
    "ninfer_max_concurrency": "Requests decoded together by NInfer; parallel requests share its context pool.",
    "ninfer_kv_dtype": "NInfer cache format; higher precision needs more memory, smaller formats save it.",
    "ninfer_kv_capacity": "Shared NInfer cache capacity: blank follows context, auto fills remaining GPU memory.",
    "ninfer_host_kv_mib": "MiB of pinned system RAM for NInfer cache offloaded from the GPU.",
    "ninfer_thinking_budget": "Close the model's thinking at this many tokens and let it answer (0 or blank: off).",
    "strata_host": "Address of a Strata server started separately; blank uses the install's own port.",
    "strata_root": "Folder Strata's setup prepared; blank uses the one LiteSuite's Model Hub installs.",
    "strata_config": "Prepared model (strata-<model>.json) served at the next Strata engine start.",
    "strata_max_context": "Context tokens requested at Strata startup; blank keeps the model's set-up value.",
    "xolotl_host": "Address of a Xolotl server started separately; blank uses the chosen model's own port.",
    "xolotl_root": "The Xolotl checkout (built engine, serve venv, strata-<model>.json); blank uses LiteSuite's.",
    "xolotl_config": "Prepared model (strata-<model>.json in the checkout) served at the next Xolotl engine start.",
    "xolotl_max_context": "Context tokens (--ctx) requested at Xolotl startup; blank keeps the config's value.",
    "basalt_host": "Address of a Basalt server started separately; blank uses port 8091 on this PC.",
    "basalt_root": "Leave empty: LiteTUI finds it. Only for a Basalt you built yourself and keep somewhere else.",
    "basalt_config": "The .basalt pack served at the next Basalt engine start; /model picks it. Blank uses the one there is.",
    "basalt_packs_dir": "A second folder of .basalt packs, such as one on another drive; /model lists its packs with the install's own.",
    "basalt_max_context": "Context tokens Basalt is started with; blank is 131,072. A model with a smaller limit uses its own limit.",
    "basalt_kv": "How the KV cache is stored: fp16, int8, q4_0 or k8v4. Blank is int8 above 8,192 tokens of context (always int8 for Inkling 2, which also takes fp8).",
    "basalt_vram_reserve_mib": "VRAM Basalt leaves free for other programs; the expert cache gets the rest. Blank is Basalt's 700.",
    "basalt_vram_elastic": "On: /engine vram N lends N MiB to other programs without a restart; /engine vram full takes it back. One conversation at a time unless set.",
    "basalt_expert_cache": "Experts kept in VRAM: auto fills the card down to the VRAM reserve, a number fixes the count. Smaller = less VRAM, slower replies.",
    "basalt_max_running": "Conversations Basalt runs and keeps on the card at once (max-running, 1-64); blank is 4, as LM Studio. Fewer = less VRAM, no parallel requests past the number.",
    "basalt_conversation_cache_mib": "RAM for parked conversations, so a side request does not cost the main one its cache. Blank is 8,192.",
    "basalt_spec": "Longest draft window, in tokens (Basalt's spec). Blank is Basalt's 8; 0 or 1 turns drafting off (slower replies).",
    "basalt_vision": "Image input: off, dynamic (inside the engine, no VRAM at rest) or cpu (slow). Blank is dynamic when the pack has an image projector, else off.",
    "basalt_speed": "How fast a model with several speeds runs (Hy4.1-flash): normal is the most exact, mild and turbo are faster and change a little of what it writes. Blank is the model's own default.",
    "basalt_extra_settings": "Any other Basalt setting, as a JSON object. The lossy ones (route-tail-skip, route-prior, relaxed-drafting) are faster and change what the model writes.",
    "tts_enabled": "Show Speak on replies; turning it off stops LiteTUI-owned playback, not LiteSuite's queue.",
    "tts_litesuite_first": "Use LiteSuite's selected voice when reachable; off uses only the fallback engine. LiteSuite owns queued playback and stopping it.",
    "tts_engine": "Fallback when LiteSuite is unavailable, or the primary engine when LiteSuite preference is off.",
    "tts_voice": "Windows voice used for spoken replies with the local speech engine.",
    "tts_timeout": "Maximum lifetime in seconds of a LiteTUI speech child; does not control LiteSuite's queue.",
    "tts_edge_voice": "Neural voice used for spoken replies with the Edge speech engine.",
    "stt_model": "Transcription model that turns recorded speech into prompt text.",
    "stt_mic": "Microphone used to record dictation.",
    "stt_hotkey": "Shortcut that begins dictation from the keyboard.",
    "thinking_level": "Reasoning effort requested from models that support this level.",
    "max_tokens_tools": "Token budget for an agent turn, including reasoning; too little can leave no reply.",
    "max_tokens_chat": "Token budget for a plain chat reply without tool use.",
    "temperature": "Sampling randomness; higher values generally make replies more varied.",
    "top_p": "Keep only tokens inside this cumulative probability for sampling.",
    "top_k": "Sample from at most this many top-ranked next tokens.",
    "min_p": "Discard candidate tokens below this relative probability threshold.",
    "repeat_penalty": "Discourage the model from repeating tokens it has already generated.",
    "presence_penalty": "Discourage reusing tokens that have appeared at least once.",
    "frequency_penalty": "Discourage reused tokens more as their occurrence count rises.",
    "seed": "Fixed generation seed for repeatable runs; blank leaves each turn random.",
    "stop": "Text sequences that end generation when encountered.",
    "subagent_model": "Loaded model assigned to parallel subagent calls; nothing loads automatically.",
    "tool_summary_model": "Model used for tool-output summaries; an unloaded pick falls back to the main model.",
    "tools_enabled": "Permit tools in this conversation; off leaves the agent in plain chat.",
    "tool_iterations": "Maximum tool-use rounds in a turn before the agent is stopped.",
    "tool_auto_background_s": "Seconds before an eligible running shell call moves to background; zero disables it.",
    "parallel_tool_calls": "Independent tool calls already run at the same time. On: also start all but the last shell call of a round as a background task, whose output arrives later.",
    "retry_repeating_reply": "When a local model gets stuck writing the same text over and over, stop and drop that reply and ask once more.",
    "auto_continue_after_thinking": "When the model stops after thinking with no answer and no tool call, send a short continue (at most twice in a row).",
    "enter_interrupts": "Make Enter interrupt a running reply instead of queuing your message.",
    "tool_policy_profile": "Host-enforced tool permissions for typed turns, inbox work, and scheduled jobs.",
    "tool_always_allow": "Tool:authority approvals that skip future prompts at that authority; use sparingly.",
    "tool_deny": "Tool:authority refusals checked before any allow rule or profile.",
    "tool_trusted_interpreters": "One exact absolute path per line for this conversation. Empty adds no trust. Skips only foreign-program confirmation, not danger or deny rules; linked or invalid paths grant no trust.",
    "relay_approval_timeout_s": "Seconds an agent-launched seat waits for its spawner's approval before refusing.",
    "permission_judge": "Blank is off. The word count logs, for each routed approval, whether the plain-read check would have covered it. Every approval is still asked; nothing is authorized. Shared by every LiteTUI on this machine.",
    "tools_disabled": "Tool names withheld from the model and refused if called anyway.",
    "egress_block_enabled": "Refuse any tool call, shell command or fetch that reaches China (APNIC country code CN), a Chinese cloud's ranges or a listed domain. Model backends are not affected.",
    "egress_extra_blocked": "Extra hosts, domains, IP addresses or CIDRs to refuse, comma separated.",
    "egress_allow": "Exceptions, comma separated: a host, domain or CIDR, optionally 'host # why'. An exception beats every block rule.",
    "tool_context_mode": "Put raw, masked, or summarized tool output in context without deleting the original.",
    "tool_context_threshold_chars": "Results shorter than this character count enter context unchanged.",
    "autocompact_enabled": "Automatically summarize history as the context window fills.",
    "autocompact_at_percent": "Percent of context used before compaction starts; leave room to write its summary.",
    "wake_after_compact": "Resume an in-flight agent loop after its conversation is compacted.",
    "compact_max_tokens": "Token budget for the summary; too little may be spent entirely on reasoning.",
    "compact_thinking_level": "Reasoning effort used when generating a compaction summary.",
    "prefix_cache_backends": "Backends whose server keeps a prefix cache: compaction re-sends the last chat request plus one message, so the server reuses it.",
    "compact_max_tool_iters": "Maximum tool round-trips allowed while compaction writes its summary.",
    "owner_domain_cap": "Owner mode only: characters of DOMAIN.md injected at the start of a conversation; the oldest rows are cut first.",
    "clear_screen_after_compact": "Clear replaced transcript messages so the screen matches the model's context.",
    "compact_keep_recent": "Number of recent messages kept verbatim alongside the summary; a floor under the token-sized tail.",
    "compact_keep_first_order": "Keep the first message of the conversation word for word, with its date, above every summary. Newer orders beat it.",
    "compact_keep_recent_tokens": "Opt-in token budget for the verbatim tail (Pi keepRecentTokens; 20000 is Pi's value); cuts only at message boundaries, never inside a tool result. 0 (default) uses the message count.",
    "compact_chunk_tokens": "History bigger than this is summarised slice by slice (one short request each, then a merge) instead of in one near-full-window pass. 0 disables chunking.",
    "user_name": "Name included in the assistant's system prompt; blank omits it.",
    "preferred_language": "Language the model is asked to think and answer in; blank adds no line. The app stays in English.",
    "seat_name": "Name this seat asks the fleet registry to show in the footer and discover list.",
    "skills_enabled": "Offer indexed skills to the agent and load their full bodies only on request.",
    "skill_roots": "Additional folders scanned for skill indexes after the built-in library.",
    "mcp_enabled": "Start configured MCP servers so their external tools are available.",
    "theme_name": "Apply a built-in or saved palette to the interface.",
    "show_thinking": "Display model thinking while the reply is in progress.",
    "show_stop_line": "Place a visible divider where a reply finishes.",
    "show_stop_time": "Show the completion time beside a finished reply.",
    "autoscroll": "Keep the transcript following new replies as they arrive.",
    "error_message_style": "Show errors in plain language or with fuller technical detail.",
    "dialog_style": "Open interrupting dialogs in a sidebar or over the conversation.",
    "dialog_side": "Put sidebar dialogs on the left or right of the conversation.",
    "image_viewer_enabled": "Preview attached images in the interface.",
    "sidecar_enabled": "Prefer the optional native settings window over the Textual settings screen.",
    "footer_show_seat": "Display the fleet seat name in the footer.",
    "footer_show_thinking": "Display the current reasoning effort in the footer.",
    "footer_show_bg": "Display active background process count in the footer.",
    "footer_show_subagents": "Display active subagent count in the footer.",
    "footer_show_convo": "Display the first eight characters of the conversation ID in the footer.",
    "footer_show_context": "Display used and available context tokens in the footer.",
    "footer_show_context_pct": "Display the context window's used percentage in the footer.",
    "footer_show_tps": "Display last turn's generation speed in tokens per second.",
    "footer_show_cache": "Display prompt-cache warmth and hit rate, where the backend supplies them.",
    "footer_task_manager": "Show live CPU, memory, GPU, disk, and network meters in the footer.",
    "footer_show_key_hints": "Show keyboard-shortcut hints in the footer.",
    "footer_order": "Arrange visible footer facts left to right by their IDs.",
    "backend_chosen": "Remember that the engine was explicitly picked rather than inferred by default.",
    "claude_executable": "Executable used when LiteTUI launches the Claude backend.",
    "custom_api_key_env": "Environment variable name holding the custom provider's API key, not the key itself.",
    "custom_base_url": "Base URL for requests to a custom model provider.",
    "custom_context_length": "Context token limit advertised for the custom provider's model.",
    "llama_load_settings": "Saved loading parameters applied when opening llama.cpp models.",
    "llama_presets": "Named llama.cpp configurations available for later model loads.",
    "model_infer_overrides": "Inference parameters saved for individual models instead of all models.",
    "model_context_overrides": "Context length chosen for each model when you pick it with /model; the backend's own context setting follows the latest choice.",
    "mcp_disabled_servers": "Configured MCP server names prevented from starting.",
    "plugins_disabled": "Plugin names skipped when LiteTUI loads extensions.",
    "user_name_asked": "Remember that the first-run name question was already shown.",
    "custom_themes": "Custom color palettes stored for reuse in the theme picker.",
}


# Strata's run options are one catalog (strata_options.py); its words are registered here, not repeated.
FIELD_LABELS.update({o.field: o.label for o in strata_options.OPTIONS})
FIELD_LABELS[strata_options.EXTRA_FIELD] = strata_options.EXTRA_LABEL
FIELD_DESCRIPTIONS.update({o.field: o.full_help() for o in strata_options.OPTIONS})
FIELD_DESCRIPTIONS[strata_options.EXTRA_FIELD] = strata_options.EXTRA_HELP


def _field_description(name: str) -> str:
    return FIELD_DESCRIPTIONS[name]


def _fields(
    names: tuple[str, ...],
    *,
    scope: SettingScope,
    labels: dict[str, str] | None = None,
    keywords: dict[str, tuple[str, ...]] | None = None,
    summary: str = "",
) -> tuple[SettingFieldSpec, ...]:
    labels = labels or {}
    keywords = keywords or {}
    return tuple(
        SettingFieldSpec(
            name=name,
            label=labels.get(name, _friendly_label(name)),
            scope=scope,
            keywords=keywords.get(name, ()),
            description=_field_description(name),
            path=PATH_FIELDS.get(name, ""),
        )
        for name in names
    )


def _section(
    tab_id: str,
    tab_label: str,
    section_id: str,
    title: str,
    summary: str,
    names: tuple[str, ...],
    *,
    scope: SettingScope,
    keywords: tuple[str, ...] = (),
    labels: dict[str, str] | None = None,
    field_keywords: dict[str, tuple[str, ...]] | None = None,
    default_expanded: bool = False,
) -> SettingsSectionSpec:
    return SettingsSectionSpec(
        tab_id=tab_id,
        tab_label=tab_label,
        section_id=section_id,
        title=title,
        summary=summary,
        fields=_fields(names, scope=scope, labels=labels, keywords=field_keywords, summary=summary),
        keywords=keywords,
        default_expanded=default_expanded,
    )


SETTINGS_SECTIONS: tuple[SettingsSectionSpec, ...] = (
    _section(
        "model", "Model", "model-connection", "Connection & default model",
        "The first decisions to make when a conversation opens.",
        ("default_model", "pin_default_model", "default_context_length", "lm_host", "lmstudio_graded_thinking_models"),
        scope="conversation", keywords=("connect", "model", "context", "LM Studio", "reasoning"),
        default_expanded=True,
    ),
    _section(
        "model", "Model", "model-engine", "Engine selection",
        "Which backend owns inference and whether Codex owns the loop.",
        ("backend", "codex_native_engine"), scope="conversation", keywords=("backend", "engine", "Codex", "loop"),
    ),
    _section(
        "model", "Model", "model-router", "llama.cpp router",
        "The local router executable, address, and safe attach order.",
        ("llama_executable", "llama_host", "llama_attach_hosts"), scope="device", keywords=("router", "server", "attach", "address"),
    ),
    _section(
        "model", "Model", "model-discovery", "Model discovery",
        "Where GGUF models may be found before they enter the picker.",
        ("llama_scan_litesuite", "llama_scan_lmstudio", "llama_scan_hf_cache", "llama_models_dirs"), scope="device", keywords=("scan", "GGUF", "HuggingFace", "cache", "folders"),
    ),
    _section(
        "model", "Model", "model-loading", "Load lifecycle",
        "Resident-model budget and the control-plane timeout.",
        ("llama_models_max", "lms_load_timeout_s"), scope="device", keywords=("resident", "timeout", "load", "VRAM"),
    ),
    _section(
        "model", "Model", "model-prompt-cache", "Prompt cache",
        "How our llama.cpp router keeps a conversation through side calls.",
        ("llama_cache_ram_mib", "llama_slot_prompt_similarity", "llama_cache_idle_slots", "llama_default_kv_quant"), scope="device",
        keywords=("cache", "prefix", "slot", "similarity", "RAM", "idle", "KV", "q8_0", "quantisation", "flash"),
    ),
    _section(
        "model", "Model", "model-slot-persist", "Prompt cache across restarts",
        "Save the conversation's cache when an engine LiteTUI started stops, and restore it after the next start.",
        ("slot_persist_strata", "slot_persist_llama", "slot_persist_dir", "slot_persist_cap_gib", "slot_persist_replay_s"),
        scope="device", keywords=("cache", "prompt", "restart", "save", "restore", "slot", "disk", "Strata", "llama"),
    ),
    _section(
        "model", "Model", "model-anthropic", "Cloud account: Anthropic API",
        "Paid native Messages API, separate from Claude Agent OAuth. Saved keys override environment credentials.",
        ("anthropic_api_key", "anthropic_workspace_id"),
        scope="device", keywords=("Anthropic", "Claude", "API", "key", "paid", "workspace"),
    ),
    _section(
        "model", "Model", "model-free-keys", "Cloud accounts: free-tier keys",
        "One key per keyed free source; a saved key wins over its environment variable.",
        ("groq_api_key", "cerebras_api_key", "nvidia_api_key", "mistral_api_key",
         "github_models_token", "openrouter_api_key", "gemini_api_key", "ollama_api_key", "zai_api_key",
         "cloudflare_api_key", "longcat_api_key", "sealion_api_key"),
        scope="device", keywords=("free", "key", "Groq", "Cerebras", "NVIDIA", "Mistral", "GitHub", "OpenRouter", "Gemini",
                                  "Ollama", "Z.ai", "GLM", "Cloudflare", "LongCat", "SEA-LION"),
    ),
    _section(
        "ninfer", "NInfer", "ninfer-attach", "Attachment",
        "Connect to the engine LiteSuite started, or name a hand-started one.",
        ("ninfer_host", "ninfer_executable", "ninfer_artifact"), scope="device", keywords=("NVIDIA", "RTX 5090", "engine", "artifact"),
    ),
    _section(
        "ninfer", "NInfer", "ninfer-envelope", "Runtime envelope",
        "The startup flags that shape memory and parallel work.",
        ("ninfer_speed_preset", "ninfer_auto_long_anchors", "ninfer_derive_session_keys", "ninfer_fast_prefill_kernel", "ninfer_max_context", "ninfer_max_concurrency", "ninfer_kv_dtype", "ninfer_kv_capacity", "ninfer_host_kv_mib"), scope="device", keywords=("context", "parallel", "concurrency", "KV", "speed", "preset", "prefill", "fastest", "experts", "RAM"),
    ),
    _section(
        "ninfer", "NInfer", "ninfer-thinking", "Thinking",
        "Sent with every request, so it applies at once; no engine restart.",
        ("ninfer_thinking_budget",), scope="device", keywords=("thinking", "budget", "reasoning", "cut off", "think"),
    ),
    _section(
        "strata", "Strata", "strata-engine", "Engine",
        "Qwen3.8-Flash-Next on one GPU plus system RAM (github.com/Niko1221/Strata).",
        ("strata_host", "strata_root", "strata_config", "strata_max_context"), scope="device", keywords=("Qwen", "Flash-Next", "engine", "RAM", "context"),
    ),
    *(
        _section(
            "strata", "Strata", sec.section_id, sec.title, sec.summary,
            tuple(o.field for o in strata_options.options_for(sec.section_id))
            + ((strata_options.EXTRA_FIELD,) if sec.section_id == "strata-extra" else ()),
            scope="device", keywords=sec.keywords,
        )
        for sec in strata_options.SECTIONS
    ),
    _section(
        "xolotl", "Xolotl", "xolotl-engine", "Engine",
        "DeepSeek-V4.1-Flash on one GPU, a pinned RAM arena and NVMe (github.com/Indras-Mirror/Xolotl).",
        ("xolotl_host", "xolotl_root", "xolotl_config", "xolotl_max_context"), scope="device", keywords=("DeepSeek", "V4.1", "engine", "RAM", "arena", "context"),
    ),
    _section(
        "basalt", "Basalt", "basalt-engine", "Engine",
        "Qwen3.8-Flash-Next on an RTX 50 card plus system RAM (github.com/jesdga95/basalt).",
        ("basalt_host", "basalt_config", "basalt_packs_dir", "basalt_max_context"), scope="device", keywords=("Flash-Next", "engine", "RTX 50", "Blackwell", "context", "pack"),
    ),
    _section(
        "basalt", "Basalt", "basalt-load", "Load options",
        "What a Basalt start is given. Blank leaves Basalt's own default; everything applies on the next engine start.",
        ("basalt_speed", "basalt_kv", "basalt_vram_reserve_mib", "basalt_vram_elastic", "basalt_expert_cache", "basalt_max_running", "basalt_conversation_cache_mib", "basalt_spec", "basalt_vision", "basalt_extra_settings"),
        scope="device", keywords=("speed", "turbo", "mild", "normal", "fast", "kv", "vram", "reserve", "expert cache", "conversation cache", "draft", "spec", "vision", "extra"),
    ),
    _section(
        "basalt", "Basalt", "basalt-advanced", "Advanced",
        "For people who build Basalt themselves. Everyone else leaves it empty.",
        ("basalt_root",), scope="device", keywords=("build", "install folder", "own build"),
    ),
    _section(
        "voice", "Voice", "voice-speak", "Speak / TTS out",
        "Reply playback, voice choice, and the install/test path.",
        ("tts_enabled", "tts_litesuite_first", "tts_engine", "tts_voice", "tts_timeout", "tts_edge_voice"), scope="device", keywords=("speak", "TTS", "voice", "LiteSuite", "Microsoft", "offline", "timeout"),
    ),
    _section(
        "voice", "Voice", "voice-dictate", "Dictate / STT in",
        "Capture, transcribe, and place the result in the prompt input.",
        ("stt_model", "stt_mic", "stt_hotkey"), scope="device", keywords=("dictate", "STT", "microphone", "record", "Whisper"),
    ),
    _section(
        "generation", "Generation", "generation-reasoning", "Reasoning",
        "The level the loaded model can actually honor.",
        ("thinking_level",), scope="conversation", keywords=("thinking", "reasoning", "effort"), default_expanded=True,
    ),
    _section(
        "generation", "Generation", "generation-budget", "Output budgets",
        "Response ceilings for agent turns versus plain chat.",
        ("max_tokens_tools", "max_tokens_chat"), scope="defaults", keywords=("tokens", "budget", "output", "response"),
    ),
    _section(
        "generation", "Generation", "generation-sampling", "Sampling",
        "The controls that change how likely tokens are chosen.",
        ("temperature", "top_p", "top_k", "min_p", "repeat_penalty", "presence_penalty", "frequency_penalty"), scope="defaults", keywords=("sampling", "randomness", "probability", "penalty"),
    ),
    _section(
        "generation", "Generation", "generation-repro", "Reproducibility",
        "Make a run repeatable—or explicitly leave it random.",
        ("seed", "stop"), scope="defaults", keywords=("seed", "repeat", "stop strings", "deterministic"),
    ),
    _section(
        "agent", "Agent loop", "agent-subagent-routing", "Subagents · global route",
        "One backend and model shared by all instances; conversation overrides win.",
        ("subagent_route", "small_task_route", "allow_local_subagents"), scope="device", keywords=("Codex", "Claude", "global", "subagent", "child", "local"),
    ),
    _section(
        "agent", "Agent loop", "agent-routing", "Side-call routing",
        "Point background work at the right resident model.",
        ("subagent_route_override", "subagent_model", "tool_summary_model"), scope="conversation", keywords=("subagent", "side call", "summary", "child"),
    ),
    _section(
        "agent", "Agent loop", "agent-execution", "Execution limits",
        "How far a turn can run before it yields or moves work aside.",
        ("tools_enabled", "tool_iterations", "tool_auto_background_s", "parallel_tool_calls", "auto_continue_after_thinking", "retry_repeating_reply", "enter_interrupts"), scope="conversation", keywords=("tools", "iterations", "background", "parallel", "interrupt", "turn", "continue", "thinking", "repeat", "loop", "stuck"),
    ),
    _section(
        "agent", "Agent loop", "agent-authority", "Authority & approvals",
        "The host-enforced safety profile and standing decisions.",
        ("tool_policy_profile", "tool_always_allow", "tool_deny", "tool_trusted_interpreters", "relay_approval_timeout_s", "permission_judge"), scope="conversation", keywords=("authority", "approval", "permissions", "safety", "allow", "deny"),
    ),
    _section(
        "agent", "Agent loop", "agent-tools", "Tool surface",
        "Keep the model's advertised tools aligned with runtime policy.",
        ("tools_disabled",), scope="conversation", keywords=("tools", "disabled", "schemas", "registry"),
    ),
    _section(
        "agent", "Agent loop", "agent-egress", "Network egress block",
        "Keep tool calls, shell commands and fetches away from China and Chinese clouds.",
        ("egress_block_enabled", "egress_extra_blocked", "egress_allow"), scope="device", keywords=("egress", "block", "china", "firewall", "network", "proxy", "ip range"),
    ),
    _section(
        "agent", "Agent loop", "agent-context", "Tool-result context",
        "Choose raw, masked, or summarized tool output without destroying the sidecar.",
        ("tool_context_mode", "tool_context_threshold_chars"), scope="conversation", keywords=("tool output", "context", "mask", "summary"),
    ),
    _section(
        "compaction", "Compaction", "compact-trigger", "Trigger & resume",
        "When compaction starts, and whether an in-flight loop wakes again.",
        ("autocompact_enabled", "autocompact_at_percent", "wake_after_compact"), scope="conversation", keywords=("compact", "threshold", "resume", "wake"),
    ),
    _section(
        "compaction", "Compaction", "compact-summary", "Summary budget",
        "Give the summary enough room to be useful and durable.",
        ("compact_keep_first_order", "compact_max_tokens", "compact_thinking_level", "compact_max_tool_iters", "owner_domain_cap", "compact_chunk_tokens"), scope="conversation", keywords=("summary", "first order", "verbatim", "budget", "thinking", "tool rounds", "owner", "domain", "chunk", "slice", "map-reduce"),
    ),
    _section(
        "compaction", "Compaction", "compact-prefix-cache", "Prefix cache",
        "Let the engine reuse the conversation it already holds instead of re-reading it.",
        ("prefix_cache_backends",), scope="device", keywords=("cache", "prefix", "prefill", "reuse", "speed", "engine", "backend"),
    ),
    _section(
        "compaction", "Compaction", "compact-transcript", "Transcript presentation",
        "Keep what the user can scroll back to aligned with what the model sees.",
        ("clear_screen_after_compact", "compact_keep_recent", "compact_keep_recent_tokens"), scope="app", keywords=("transcript", "screen", "recent", "history", "tokens", "tail"),
    ),
    _section(
        "capabilities", "Capabilities", "cap-identity", "Fleet identity",
        "The name the harness registry sees.",
        ("user_name", "preferred_language", "seat_name"), scope="defaults", keywords=("user", "name", "fleet", "seat", "identity", "registry", "language"),
    ),
    _section(
        "capabilities", "Capabilities", "cap-skills", "Skills",
        "Load the index cheaply; fetch skill bodies only when needed.",
        ("skills_enabled", "skill_roots"), scope="device", keywords=("skills", "libraries", "roots", "Claude"),
    ),
    _section(
        "capabilities", "Capabilities", "cap-mcp", "MCP servers",
        "Start declared servers, then selectively disable individual names.",
        ("mcp_enabled",), scope="device", keywords=("MCP", "servers", "plugins", "external"),
    ),
    _section(
        "hooks", "Hooks", "hooks-scope", "Scope & inventory",
        "Expose the effective global/project chain before editing.",
        (), scope="device", keywords=("hooks", "events", "executable", "repair", "test"), default_expanded=True,
    ),
    _section(
        "hooks", "Hooks", "hooks-policy", "Lifecycle policy",
        "Enable, gate, and scope a hook without deleting its declaration.",
        (), scope="device", keywords=("hooks", "policy", "enabled", "observe", "gate"),
    ),
    _section(
        "hooks", "Hooks", "hooks-command", "Command contract",
        "Keep the hook ID, executable, arguments, and working directory together.",
        (), scope="device", keywords=("hooks", "command", "executable", "arguments", "cwd"),
    ),
    _section(
        "hooks", "Hooks", "hooks-runtime", "Runtime envelope",
        "Tune environment, timeout, and ordering for matching hooks.",
        (), scope="device", keywords=("hooks", "runtime", "environment", "timeout", "order"),
    ),
    _section(
        "hooks", "Hooks", "hooks-test", "Test & recovery",
        "Repair malformed JSON, save/reload, and run a sample event explicitly.",
        (), scope="device", keywords=("hooks", "test", "repair", "recovery", "reload"), default_expanded=True,
    ),
    _section(
        "themes", "Themes", "theme-active", "Active theme",
        "A quick selection surface for built-ins, ports, shades, and customs.",
        ("theme_name",), scope="app", keywords=("theme", "palette", "colors", "visual"), default_expanded=True,
    ),
    _section(
        "themes", "Themes", "theme-custom", "Custom theme identity",
        "Name the palette and make save behavior obvious.",
        (), scope="app", keywords=("custom", "name", "create", "edit"),
    ),
    _section(
        "themes", "Themes", "theme-tokens", "Palette tokens",
        "Edit the semantic, surface, thinking, tool, and footer vocabulary.",
        (), scope="app", keywords=("tokens", "foreground", "background", "footer", "thinking", "tool"),
    ),
    _section(
        "interface", "Interface", "interface-transcript", "Transcript & motion",
        "What stays visible while the model works.",
        ("show_thinking", "show_stop_line", "show_stop_time", "autoscroll", "error_message_style"), scope="app", keywords=("thinking", "stop", "completion", "follow", "output", "errors", "Plain Talk", "Full Detail"), default_expanded=True,
    ),
    _section(
        "interface", "Interface", "interface-dialogs", "Dialogs & media",
        "Choose whether interruptions cover the chat and how pasted images appear.",
        ("dialog_style", "dialog_side", "image_viewer_enabled", "sidecar_enabled"), scope="device", keywords=("dialog", "sidebar", "media", "image", "paste", "sidecar", "native"), field_keywords={"dialog_style": ("sidebar", "modal"), "dialog_side": ("sidebar", "left", "right"), "image_viewer_enabled": ("paste", "preview"), "sidecar_enabled": ("native", "optional", "window")},
    ),
    _section(
        "interface", "Interface", "interface-footer", "Footer telemetry",
        "Choose which runtime facts stay in the footer, then arrange them left to right.",
        ("footer_show_seat", "footer_show_thinking", "footer_show_bg", "footer_show_subagents", "footer_show_convo", "footer_show_context", "footer_show_context_pct", "footer_show_tps", "footer_show_cache", "footer_task_manager", "footer_show_key_hints", "footer_order"), scope="app", keywords=("footer", "telemetry", "left to right", "ordering", "status"), field_keywords={"footer_order": ("ordering", "left to right", "position",)}, default_expanded=True,
    ),
)


# Every public setting has a place in the same information architecture.
# These are current Settings fields that the earlier planned IA omitted.
_EXTRA_FIELDS = (
    ("model", "Model", "model-extra", "Connections & saved engines", "Choose where LiteTUI connects and what it remembers.",
     ("backend_chosen", "claude_executable", "custom_api_key_env", "custom_base_url", "custom_context_length", "llama_load_settings", "llama_presets", "model_context_overrides", "model_infer_overrides")),
    ("capabilities", "Capabilities", "cap-extra", "Connected extensions", "Choose which extensions and servers can run.",
     ("mcp_disabled_servers", "plugins_disabled", "user_name_asked")),
    ("themes", "Themes", "theme-saved", "Saved themes", "Your custom palettes live here.", ("custom_themes",)),
)
SETTINGS_SECTIONS += tuple(
    _section(tab_id, tab_label, section_id, title, summary, names, scope="mixed")
    for tab_id, tab_label, section_id, title, summary, names in _EXTRA_FIELDS
)


SETTINGS_TABS: tuple[SettingsTabSpec, ...] = tuple(
    SettingsTabSpec(
        tab_id=tab_id,
        label=next(section.tab_label for section in SETTINGS_SECTIONS if section.tab_id == tab_id),
        section_ids=tuple(section.section_id for section in SETTINGS_SECTIONS if section.tab_id == tab_id),
    )
    for tab_id in dict.fromkeys(section.tab_id for section in SETTINGS_SECTIONS)
)


def settings_sections_for_tab(tab_id: str) -> tuple[SettingsSectionSpec, ...]:
    return tuple(section for section in SETTINGS_SECTIONS if section.tab_id == tab_id)


def _search_text(section: SettingsSectionSpec) -> str:
    fields = " ".join(
        " ".join((field.name, field.label, field.description, *field.keywords))
        for field in section.fields
    )
    return " ".join((section.tab_label, section.title, section.summary, *section.keywords, fields)).lower()


def search_settings(query: str, active_tab: str | None = None) -> tuple[SettingSearchHit, ...]:
    """Find sections/fields without importing Textual or a persistence service."""
    terms = tuple(part for part in query.lower().split() if part)
    if not terms:
        return ()
    hits: list[SettingSearchHit] = []
    for section in SETTINGS_SECTIONS:
        if active_tab and section.tab_id != active_tab:
            continue
        haystack = _search_text(section)
        if not all(term in haystack for term in terms):
            continue
        matching_fields = tuple(
            field.name
            for field in section.fields
            if all(term in " ".join((field.name, field.label, field.description, *field.keywords)).lower() for term in terms)
        )
        scopes = tuple(dict.fromkeys(field.scope for field in section.fields))
        hits.append(SettingSearchHit(section.tab_id, section.tab_label, section.section_id, section.title, matching_fields, scopes))
    return tuple(hits)
