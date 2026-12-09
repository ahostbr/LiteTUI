"""The xCreate thinking floor (Ryan 2026-12-07 "Thinking floor first"): `strata_thinking_floor` — the Strata
section's switch next to "Cap thinking (tokens)" — carries `reasoning_floor_tokens` per CHAT request on
Basalt: on -> 25000 (turn_engine.XCREATE_THINKING_FLOOR_TOKENS), off -> 0 (an explicit none over the
server's own default), As configured -> nothing. The room follows the BIGGER of budget and floor, never
their sum (the serve side lifts a smaller budget up to the floor). A compaction never carries a floor: a
25000-token hold on every summary would make the card crawl."""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from litetui.settings import Settings
from litetui.turn_engine import XCREATE_THINKING_FLOOR_TOKENS, TurnEngine

SRC = Path(__file__).resolve().parents[1] / "src" / "litetui"
FLOOR = XCREATE_THINKING_FLOOR_TOKENS
KEY = "reasoning_floor_tokens"


def _chat(**over):
    args = dict(model_id="m", messages=[{"role": "user", "content": "hi"}], tools_enabled=True,
                max_tokens_tools=16384, max_tokens_chat=222, request_overrides={}, thinking_level=None, tools=[])
    args.update(over)
    return TurnEngine.chat_request(**args)


# ── the setting and its table row ──

def test_the_switch_is_a_strata_catalog_row_of_the_right_shape():
    from litetui import strata_options as so
    opt = so.BY_FIELD["strata_thinking_floor"]
    assert opt.kind == "switch" and opt.target == ("key", "thinking_floor")
    assert opt.section == "strata-server"
    assert "strata_thinking_floor" in so.FIELD_NAMES


def test_the_floor_for_reads_the_switch_per_backend():
    assert TurnEngine.thinking_floor_for(Settings(strata_thinking_floor="on"), "basalt") == FLOOR
    assert TurnEngine.thinking_floor_for(Settings(strata_thinking_floor="off"), "basalt") == 0
    for blank in (None, ""):
        assert TurnEngine.thinking_floor_for(Settings(strata_thinking_floor=blank), "basalt") is None
    # Basalt only: the other backends' servers do not know the key.
    for backend in ("strata", "xolotl", "ninfer", "lmstudio", ""):
        assert TurnEngine.thinking_floor_for(Settings(strata_thinking_floor="on"), backend) is None


# ── the chat request ──

def test_on_carries_the_floor_and_the_room():
    k = _chat(backend_name="basalt", thinking_floor=FLOOR)
    assert k["extra_body"][KEY] == FLOOR
    assert k["max_tokens"] == 16384 + FLOOR


def test_off_carries_an_explicit_zero_and_no_room():
    k = _chat(backend_name="basalt", thinking_floor=0)
    assert k["extra_body"][KEY] == 0
    assert k["max_tokens"] == 16384


def test_as_configured_carries_neither():
    k = _chat(backend_name="basalt")
    assert KEY not in (k.get("extra_body") or {})
    assert k["max_tokens"] == 16384


def test_the_room_follows_the_bigger_of_budget_and_floor_never_the_sum():
    # Budget under the floor: the serve side lifts the budget to the floor, so the room is the floor's.
    k = _chat(backend_name="basalt", thinking_budget=12288, thinking_level="xhigh", thinking_floor=FLOOR)
    assert k["extra_body"][KEY] == FLOOR
    assert k["max_tokens"] == 16384 + FLOOR
    assert "reasoning_budget_tokens" not in k["extra_body"]   # basalt keeps its no-budget-key gate
    # Budget over the floor: the room is the budget's.
    k = _chat(backend_name="basalt", thinking_budget=30000, thinking_level="xhigh", thinking_floor=FLOOR)
    assert k["max_tokens"] == 16384 + 30000
    # Budget alone: exactly what the budget path always gave (T1318's room rule, basalt arm).
    k = _chat(backend_name="basalt", thinking_budget=16384, thinking_level="xhigh")
    assert k["max_tokens"] == 16384 + 16384


def test_a_non_thinking_request_gets_neither_key_nor_room():
    for off in (dict(thinking_level="off"),
                dict(request_overrides={"enable_thinking": False}),
                dict(request_overrides={"reasoning_effort": "none"})):
        k = _chat(backend_name="basalt", thinking_floor=FLOOR, **off)
        assert KEY not in (k.get("extra_body") or {})
        assert k["max_tokens"] == 16384


@pytest.mark.parametrize("backend", ["strata", "xolotl", "ninfer", "lmstudio", "codex", ""])
def test_another_backend_gets_neither_the_key_nor_the_room(backend):
    k = _chat(backend_name=backend, thinking_floor=FLOOR)
    assert KEY not in (k.get("extra_body") or {})
    assert k["max_tokens"] == 16384


# ── chat only: a compaction never carries a floor ──

def test_a_compaction_takes_no_floor_at_all():
    assert "thinking_floor" not in inspect.signature(TurnEngine.compact_request).parameters
    k = TurnEngine.compact_request(model_id="m", messages=[{"role": "user", "content": "sum"}],
                                   max_tokens=333, thinking_level="low", tools_enabled=False, tools=None,
                                   backend_name="basalt")
    assert KEY not in (k.get("extra_body") or {})
    assert k["max_tokens"] == 333


# ── the wiring in app.py ──

def test_only_the_chat_call_in_app_asks_for_the_floor():
    text = (SRC / "app.py").read_text(encoding="utf-8")
    calls = len(re.findall(r"TurnEngine\.(?:chat_request|compact_request)\(", text))
    assert calls == 4  # one chat site, two compaction sites, the T1460 slice (bf71c0e5)
    floors = len(re.findall(
        r"thinking_floor=TurnEngine\.thinking_floor_for\(self\.settings, self\.backend\.name\)", text))
    assert floors == 1