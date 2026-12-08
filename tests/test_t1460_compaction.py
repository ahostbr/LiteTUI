"""T1460: the compaction rework — token tail, rolling summary, file lists, chunking.

Pure-helper coverage: the statics on LiteTUI plus the settings defaults and the
prompt files. The wiring inside _compact_body/_stream keeps its existing guards
(test_autocompact, test_compaction_ui, test_compaction_recovery, ...); the
source-level assertions below pin the once-per-turn recovery latch the way
test_autocompact pins its own call sites.
"""
import json
from pathlib import Path

from litetui.app import CHUNK_CONTEXT_PREFIX, SLICE_PROMPT, SUMMARY_MARKER, LiteTUI
from litetui.settings import Settings

SRC = Path(__file__).resolve().parents[1] / "src" / "litetui"


def user(text):
    return {"role": "user", "content": text}


def asst(text):
    return {"role": "assistant", "content": text}


def tool(call_id, text):
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def call_msg(call_id, name, path, *, nested=False, args=None):
    """An assistant message carrying one tool call, in either conversation shape."""
    if args is None:
        args = json.dumps({"path": path})
    tc = ({"id": call_id, "type": "function",
           "function": {"name": name, "arguments": args}} if nested
          else {"id": call_id, "name": name, "arguments": args})
    return {"role": "assistant", "content": None, "tool_calls": [tc]}


# ---------------------------------------------------------------- tail: old behaviour preserved

def test_safe_tail_message_count_unchanged():
    msgs = [user(f"u{i}") if i % 2 == 0 else asst(f"a{i}") for i in range(10)]
    assert LiteTUI._safe_tail(msgs, 4) == msgs[6:]


def test_safe_tail_snaps_back_to_boundary():
    msgs = [user("u"), call_msg("x", "read", "a.py"), tool("x", "result"),
            asst("a"), user("u2")]
    # A naive start at the tool result is invalid; the scan backs up to the
    # assistant message that owns the call.
    assert LiteTUI._safe_tail(msgs, 3) == msgs[1:]


def test_safe_tail_malformed_history_is_empty():
    msgs = [tool("ghost", "orphan result"), user("u")]
    assert LiteTUI._safe_tail(msgs, 2) == []


# ---------------------------------------------------------------- tail: token-sized

def test_tail_token_start_walks_back_by_chars_over_4():
    msgs = [user("x" * 4000) for _ in range(10)]  # 1000 estimated tokens each
    assert LiteTUI._tail_token_start(msgs, 2500) == 7  # three messages fill the budget


def test_safe_tail_tokens_respects_budget():
    msgs = [user(f"u{i}" + "x" * 1997) if i % 2 == 0 else asst("x" * 2000)
            for i in range(20)]  # ~500 tokens each
    tail = LiteTUI._safe_tail_tokens(msgs, 1200, 0)
    assert len(tail) == 3  # 1500 tokens >= the 1200 budget, snapped at a clean boundary
    assert tail == msgs[-3:]


def test_safe_tail_tokens_floor_wins_when_shallower():
    msgs = [user("x" * 100) if i % 2 == 0 else asst("x" * 100) for i in range(20)]
    tail = LiteTUI._safe_tail_tokens(msgs, 25, 4)  # budget ~1 message, floor 4
    assert len(tail) == 4


def test_safe_tail_tokens_zero_falls_back_to_message_count():
    msgs = [user("u")] * 8
    assert LiteTUI._safe_tail_tokens(msgs, 0, 4) == LiteTUI._safe_tail(msgs, 4)


def _pair_intact(tail):
    """Every tool result in the tail is answered by a call inside the tail, and
    no result precedes its call."""
    seen_calls, seen_results = set(), []
    for m in tail:
        if m.get("role") == "tool":
            seen_results.append(m.get("tool_call_id"))
        else:
            for tc in (m.get("tool_calls") or []):
                seen_calls.add(tc.get("id"))
    for rid in seen_results:
        if rid not in seen_calls:
            return False
    return True


def test_safe_tail_tokens_never_splits_a_tool_pair():
    msgs = [user("x" * 100),
            call_msg("A", "read", "a.py"),
            tool("A", "z" * 3000),
            asst("w" * 100),
            user("q" * 100)]
    # The token walk lands mid-pair; the boundary scan must keep call+result together.
    tail = LiteTUI._safe_tail_tokens(msgs, 800, 0)
    assert _pair_intact(tail)
    ids = [tc.get("id") for m in tail for tc in (m.get("tool_calls") or [])]
    rids = [m.get("tool_call_id") for m in tail if m.get("role") == "tool"]
    assert ids == rids or not rids


# ---------------------------------------------------------------- rolling: previous summary

def test_previous_summary_text_extracts_and_keeps_handoff():
    body = [user(SUMMARY_MARKER + "\n\n## Goal\nfix the thing"),
            asst("Understood — I have that context."),
            user("new message")]
    assert LiteTUI._previous_summary_text(body) == "## Goal\nfix the thing"
    with_handoff = [user(SUMMARY_MARKER + "\n\nSUM"
                         + "\n\n[Agent's pre-compaction handoff]\nH"), asst("x")]
    out = LiteTUI._previous_summary_text(with_handoff)
    assert "SUM" in out and "H" in out  # the handoff rides along, store block does not exist here


def test_previous_summary_text_cuts_the_store_block():
    body = [user(SUMMARY_MARKER + "\n\nSUM"
                 + "\n\n[Your store as it is on disk now]" + "STUFF")]
    assert LiteTUI._previous_summary_text(body) == "SUM"


def test_previous_summary_text_absent():
    assert LiteTUI._previous_summary_text([user("plain")]) is None
    assert LiteTUI._previous_summary_text([]) is None
    assert LiteTUI._previous_summary_text([asst("plain")]) is None


def test_strip_summary_pair_removes_marker_and_boilerplate():
    head = [user(SUMMARY_MARKER + "\n\n## Goal\nx"),
            asst("Understood — I have that context."),
            user("aged slice")]
    assert LiteTUI._strip_summary_pair(head) == [user("aged slice")]


def test_strip_summary_pair_keeps_non_boilerplate_reply():
    head = [user(SUMMARY_MARKER + "\n\n## Goal\nx"),
            asst("something else entirely"),
            user("aged slice")]
    assert LiteTUI._strip_summary_pair(head) == [asst("something else entirely"), user("aged slice")]


def test_strip_summary_pair_without_marker_is_unchanged():
    head = [user("plain"), user("aged slice")]
    assert LiteTUI._strip_summary_pair(head) == head


# ---------------------------------------------------------------- cumulative file lists

def test_file_lists_from_text_parses_and_dedups():
    text = ("<read-files>\na.py\nb.py\na.py\n</read-files>\n\n"
            "<modified-files>\nc.py\n</modified-files>")
    read, modified = LiteTUI._file_lists_from_text(text)
    assert read == ["a.py", "b.py"]
    assert modified == ["c.py"]
    assert LiteTUI._file_lists_from_text("no blocks here") == ([], [])


def test_file_ops_in_both_shapes():
    msgs = [call_msg("1", "read", "a.py"),
            call_msg("2", "edit", "b.py", nested=True),
            call_msg("3", "write", "c.py"),
            {"role": "assistant", "content": None,
             "tool_calls": [{"id": "4", "name": "bash", "arguments": json.dumps({"command": "ls"})}]},
            call_msg("5", "read", "d.py", args="{not json"),
            call_msg("6", "read", "a.py")]  # duplicate of 1
    read, modified = LiteTUI._file_ops_in(msgs)
    assert read == ["a.py"]
    assert modified == ["b.py", "c.py"]


def test_merge_paths_is_an_ordered_union():
    assert LiteTUI._merge_paths(["a", "b"], ["b", "c"], []) == ["a", "b", "c"]


def test_with_file_blocks_guarantees_both_blocks():
    computed_read = ["a.py"]
    computed_modified = ["b.py"]
    out = LiteTUI._with_file_blocks("## Goal\nx", computed_read, computed_modified)
    assert out.endswith("</modified-files>")
    assert "<read-files>\na.py\n</read-files>" in out
    assert "<modified-files>\nb.py\n</modified-files>" in out


def test_with_file_blocks_unions_model_lines_first():
    summary = ("## Goal\nx\n\n<read-files>\nmodel.py\n</read-files>"
               "\n\n<modified-files>\n</modified-files>")
    out = LiteTUI._with_file_blocks(summary, ["a.py"], ["b.py"])
    read_block = out.split("<read-files>")[1].split("</read-files>")[0]
    assert read_block.strip().splitlines() == ["model.py", "a.py"]


def test_with_file_blocks_nothing_to_add_leaves_summary_alone():
    assert LiteTUI._with_file_blocks("## Goal\nx  ", [], []) == "## Goal\nx"


# ---------------------------------------------------------------- slice serialization

def test_serialize_slice_format_and_caps():
    big_result = "z" * 5000
    big_args = json.dumps({"path": "a.py", "old": "q" * 2000})
    msgs = [
        {"role": "system", "content": "skip me"},
        user("hello", ),
        {"role": "assistant", "content": "working",
         "reasoning_content": "HIDDEN THOUGHT",
         "tool_calls": [{"id": "1", "name": "read", "arguments": big_args}]},
        tool("1", big_result),
    ]
    out = LiteTUI._serialize_slice(msgs)
    assert "[User]: hello" in out
    assert "[Assistant]: working" in out
    assert "[Assistant tool calls]: read(" in out
    assert "[Tool result]:" in out
    assert "HIDDEN THOUGHT" not in out          # thinking is omitted, as in Pi
    assert "skip me" not in out                   # system never rides a slice
    assert "arguments truncated" in out           # args capped at 300
    assert "tool result truncated, 3,000 chars" in out  # result capped at 2000


def test_serialize_slice_joins_list_content():
    msgs = [{"role": "user", "content": [{"text": "part one"}, {"text": "part two"}]}]
    assert LiteTUI._serialize_slice(msgs) == "[User]: part one part two"


# ---------------------------------------------------------------- chunking

def test_chunk_head_respects_budget_and_preserves_everything():
    head = [user("x" * 4000) for _ in range(10)]  # 1000 tokens each
    chunks = LiteTUI._chunk_head(head, 2500)
    assert len(chunks) == 5  # two per slice: a third would make 3000 > 2500
    assert all(len(c) == 2 for c in chunks)
    flat = [m for c in chunks for m in c]
    assert flat == head


def test_chunk_head_oversized_message_is_its_own_slice():
    head = [user("x" * 12000), user("y" * 100), user("z" * 100)]  # 3000, 25, 25 tokens
    chunks = LiteTUI._chunk_head(head, 100)
    assert len(chunks) == 2  # the oversized message alone; y+z fit together (50 <= 100)
    assert chunks[0] == [head[0]]
    assert chunks[1] == [head[1], head[2]]


def test_wire_estimator_counts_tool_arguments():
    m = {"role": "assistant", "content": None,
         "tool_calls": [{"id": "1", "name": "write",
                         "arguments": json.dumps({"path": "a.py", "content": "z" * 4000})}]}
    assert LiteTUI._msg_wire_chars(m) >= 4000
    msgs = [user("x" * 4000), m, user("y" * 100)]
    # The tail walk must SEE the big write call, not skip it as content-less:
    # ~25 + ~1025 wire tokens reach the 1000 budget AT the write message, so
    # the walk stops with start == 1. Content-only would miss it (start == 0).
    assert LiteTUI._tail_token_start(msgs, 1000) == 1


def test_chunk_head_empty():
    assert LiteTUI._chunk_head([], 1000) == []


# ---------------------------------------------------------------- settings + prompts + latch

def test_settings_defaults():
    s = Settings()
    # Opt-in by design: 0 keeps the message-count contract every existing
    # compaction test pins; Pi's 20000 is a one-line flip after Ryan's
    # before/after comparison.
    assert s.compact_keep_recent_tokens == 0
    assert s.compact_chunk_tokens == 49152


def test_prompts_carry_the_structured_format():
    compact = (SRC / "prompts" / "compact.md").read_text(encoding="utf-8")
    owner = (SRC / "prompts" / "compact-owner.md").read_text(encoding="utf-8")
    for text in (compact, owner):
        for needle in ("## Goal", "## Constraints & Preferences", "## Progress",
                       "### Done", "### In Progress", "### Blocked", "## Key Decisions",
                       "## Next Steps", "## Critical Context", "<read-files>",
                       "<modified-files>", "STEP 1 — PERSIST"):
            assert needle in text, needle
    assert "NOW.md" in owner  # the owner STEP 1 survived verbatim


def test_chunk_and_slice_constants_exist():
    assert SLICE_PROMPT and CHUNK_CONTEXT_PREFIX and SUMMARY_MARKER


def test_recovery_latch_is_once_per_turn():
    src = (SRC / "app.py").read_text(encoding="utf-8")
    # One latch, three doors: overflow, guard-clamped length, early length.
    assert src.count("overflow_recovered = True") == 3
    assert src.count("not overflow_recovered") >= 3
    assert "self._safe_tail_tokens(" in src