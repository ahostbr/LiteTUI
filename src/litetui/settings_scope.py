"""Canonical persistence ownership. New Settings fields require a decision here."""
from dataclasses import dataclass, fields
from enum import Enum

from litetui import strata_options


class SettingScope(str, Enum):
    CONVERSATION = 'conversation'
    DEFAULTS = 'defaults'
    DEVICE = 'device'


@dataclass(frozen=True)
class SettingSpec:
    key: str
    scope: SettingScope
    apply_timing: str = 'next_turn'
    sensitive: bool = False


_CONVERSATION = '''custom_base_url custom_api_key_env custom_context_length lm_host ninfer_host
strata_host xolotl_host basalt_host default_model default_context_length
pin_default_model backend codex_native_engine llama_host llama_executable
llama_attach_hosts llama_models_max llama_load_settings model_infer_overrides
lms_load_timeout_s max_tokens_tools max_tokens_chat thinking_level
lmstudio_graded_thinking_models temperature top_p top_k min_p repeat_penalty
presence_penalty frequency_penalty seed stop tool_iterations tool_auto_background_s parallel_tool_calls auto_continue_after_thinking retry_repeating_reply relay_approval_timeout_s
subagent_model subagent_route_override tool_summary_model tools_enabled tool_policy_profile tool_always_allow
tool_deny tool_trusted_interpreters tools_disabled tool_context_mode tool_context_threshold_chars
compact_max_tool_iters owner_domain_cap compact_max_tokens compact_keep_recent compact_keep_recent_tokens compact_keep_first_order compact_chunk_tokens compact_thinking_level
autocompact_enabled autocompact_at_percent wake_after_compact skills_enabled
skill_roots mcp_enabled mcp_disabled_servers plugins_disabled'''.split()
# What the engine LiteTUI launches is started with (context length, KV sizing, which artifact/config/install):
# the engine is one process on this machine, so these are DEVICE settings, as the Settings tabs already say.
# Kept per conversation they were lost on every new conversation or relaunch, which is born from the global
# defaults (Ryan 2026-10-24: Strata context set to 100K, engine kept starting at 150K).
_ENGINE_LAUNCH = '''ninfer_executable ninfer_artifact ninfer_max_context ninfer_max_concurrency ninfer_kv_dtype ninfer_kv_capacity ninfer_host_kv_mib ninfer_speed_preset ninfer_auto_long_anchors ninfer_derive_session_keys ninfer_fast_prefill_kernel strata_root strata_config strata_max_context xolotl_root xolotl_config xolotl_max_context basalt_root basalt_config basalt_packs_dir basalt_max_context basalt_kv basalt_vram_reserve_mib basalt_vram_elastic basalt_expert_cache basalt_conversation_cache_mib basalt_spec basalt_max_running basalt_vision basalt_speed basalt_extra_settings llama_cache_ram_mib llama_slot_prompt_similarity llama_cache_idle_slots llama_default_kv_quant slot_persist_strata slot_persist_llama slot_persist_dir'''.split()
# Strata's run options (strata_options.py): launch flags and keys, so device settings applied at the next start.
_STRATA_OPTIONS = list(strata_options.FIELD_NAMES)
_DEVICE = '''egress_block_enabled egress_extra_blocked egress_allow model_context_overrides permission_judge small_task_route subagent_route allow_local_subagents claude_executable llama_scan_litesuite llama_scan_lmstudio llama_scan_hf_cache
llama_models_dirs enter_interrupts clear_screen_after_compact theme_name custom_themes
show_thinking show_stop_line show_stop_time autoscroll error_message_style dialog_style dialog_side
image_viewer_enabled footer_show_seat footer_show_thinking footer_show_bg
footer_show_subagents footer_show_convo footer_show_context footer_show_context_pct
footer_show_tps footer_show_cache footer_task_manager footer_show_key_hints footer_order prefix_cache_backends tts_enabled tts_litesuite_first tts_timeout tts_engine tts_voice tts_edge_voice
stt_model stt_mic stt_hotkey sidecar_enabled
groq_api_key cerebras_api_key nvidia_api_key mistral_api_key github_models_token
openrouter_api_key gemini_api_key ollama_api_key zai_api_key cloudflare_api_key
longcat_api_key sealion_api_key anthropic_api_key anthropic_workspace_id
slot_persist_cap_gib slot_persist_replay_s ninfer_thinking_budget'''.split()
# seat_name is read at process start (agent_launch_context.ordinary names the next seat from the shared
# file), so it is a DEFAULT. Filed under conversation it was saved into one conversation's snapshot and the
# next launch never saw it (T0836).
_DEFAULTS = ['backend_chosen', 'llama_presets', 'user_name', 'user_name_asked', 'preferred_language', 'seat_name']
_RECONNECT = set('claude_executable custom_base_url custom_api_key_env custom_context_length lm_host ninfer_host strata_host xolotl_host basalt_host llama_host backend default_model codex_native_engine pin_default_model skills_enabled skill_roots mcp_enabled mcp_disabled_servers'.split())
_RESTART = set(_STRATA_OPTIONS) | set('strata_root strata_config strata_max_context xolotl_root xolotl_config xolotl_max_context basalt_root basalt_config basalt_packs_dir basalt_max_context basalt_kv basalt_vram_reserve_mib basalt_vram_elastic basalt_expert_cache basalt_conversation_cache_mib basalt_spec basalt_max_running basalt_vision basalt_speed basalt_extra_settings ninfer_executable ninfer_artifact ninfer_max_context ninfer_max_concurrency ninfer_kv_dtype ninfer_kv_capacity ninfer_host_kv_mib ninfer_speed_preset ninfer_auto_long_anchors ninfer_derive_session_keys ninfer_fast_prefill_kernel llama_executable llama_attach_hosts llama_models_max llama_cache_ram_mib llama_slot_prompt_similarity llama_cache_idle_slots llama_default_kv_quant plugins_disabled slot_persist_strata slot_persist_llama slot_persist_dir'.split())

SETTING_SPECS = {}
for scope, names in ((SettingScope.CONVERSATION, _CONVERSATION),
                     (SettingScope.DEVICE, _DEVICE + _ENGINE_LAUNCH + _STRATA_OPTIONS),
                     (SettingScope.DEFAULTS, _DEFAULTS)):
    for name in names:
        if name in SETTING_SPECS:
            raise ValueError(f'Duplicate scope mapping: {name}')
        timing = ('restart' if name in _RESTART else 'reconnect' if name in _RECONNECT
                  else 'reload' if name in ('default_context_length', 'llama_load_settings')
                  else 'immediate' if scope == SettingScope.DEVICE else 'next_turn')
        SETTING_SPECS[name] = SettingSpec(name, scope, timing, sensitive=name == 'anthropic_api_key')


def validate_registry(registry=None):
    from litetui.settings import Settings
    registry = SETTING_SPECS if registry is None else registry
    expected = {f.name for f in fields(Settings)}
    missing, extra = expected - registry.keys(), registry.keys() - expected
    invalid = [k for k, spec in registry.items()
               if spec.key != k or not isinstance(spec.scope, SettingScope)]
    if missing or extra or invalid:
        raise ValueError(f'Invalid settings scopes: missing={sorted(missing)}, extra={sorted(extra)}, invalid={invalid}')
