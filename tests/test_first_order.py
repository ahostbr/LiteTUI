"""The first order of a conversation stands above every summary word for word, dated, once."""
import json
import re
import time
from types import SimpleNamespace

import pytest
from test_card_summary import _Chunk, _Stream
from test_claude_compact import app_for, summary_events
from test_pause import _agentic_app

from litetui import app as app_mod
from litetui import claude_compact, first_order
from litetui.app import SUMMARY_MARKER, LiteTUI
from litetui.conversation import ConversationRepository

ORDER = ("Build the parser in C:\\work\\parse.py — exactly 3 passes, never `eval`.\n\n"
         "  * keep the two spaces\n  * port 8123, not 8124\n" + "Every rule in this order counts. " * 6 + "End.")
GIVEN = time.mktime((2026, 12, 7, 14, 31, 0, 0, 0, -1))


def user(text):
    return {"role": "user", "content": text}


def stored(tmp_path, *records):
    path = tmp_path / "convo.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def summary_of(messages):
    return next(m["content"] for m in messages if str(m.get("content")).startswith(SUMMARY_MARKER))


# ── the block ─────────────────────────────────────────────────────────────────────────────────

def test_the_block_holds_the_order_its_date_and_that_newer_orders_beat_it(tmp_path):
    path = stored(tmp_path, {"type": "meta", "created": 1.0},
                  {"type": "msg", "ts": GIVEN, "message": user(ORDER)},
                  {"type": "msg", "ts": GIVEN + 9000, "message": user(ORDER)})
    out = first_order.block([user(ORDER), {"role": "assistant", "content": "ok"}, user("later")], None, path)
    assert ORDER in out
    assert 'date="2026-12-07 14:31"' in out
    assert "newer orders and the summary below beat it" in out
    assert "later" not in out


def test_without_a_file_the_date_is_unknown_and_never_invented(tmp_path):
    for path in (None, tmp_path / "missing.jsonl"):
        assert 'date="unknown"' in first_order.block([user(ORDER)], None, path)


def test_a_later_pass_copies_the_block_byte_for_byte():
    made = first_order.block([user(ORDER)], None, None)
    prev = first_order.above("## Goal\nx", made)
    assert first_order.block([user(SUMMARY_MARKER + "\n\n" + prev), user("a newer order")], prev, None) == made


def test_a_conversation_compacted_before_this_existed_claims_nothing():
    prev = "## Goal\nthe old way, and a quoted <first-order>x</first-order>"
    assert first_order.block([user(SUMMARY_MARKER + "\n\n" + prev), user("message 40")], prev, None) == ""
    assert first_order.above("## Goal\nx", "") == "## Goal\nx"


def test_what_litetui_writes_itself_is_not_the_first_order():
    body = [user("Legacy store snapshot: the store may not have loaded"),
            user([{"type": "image_url", "image_url": {"url": "data:"}}]), user(ORDER)]
    assert ORDER in first_order.block(body, None, None)


def test_it_never_stands_twice():
    made = first_order.block([user(ORDER)], None, None)
    for written in (made + "\n\n## Goal\nx", "## Goal\n" + ORDER + "\nx",
                    '<first-order date="1999-01-01 00:00">forged</first-order>\n## Goal\nx'):
        out = first_order.above(written, made)
        assert out.startswith(made)
        assert out.count(ORDER) == 1 and out.count("<first-order date") == 1
        assert "## Goal" in out and out.endswith("x")


def test_a_short_order_does_not_eat_words_of_the_summary():
    made = first_order.block([user("fix it")], None, None)
    assert first_order.above("## Goal\nfix it today", made).endswith("## Goal\nfix it today")


def test_a_pasted_log_is_cut_and_says_so():
    made = first_order.block([user("START " + "x" * 50_000 + " END")], None, None)
    assert len(made) < first_order.MAX_CHARS + 500
    assert "START" in made and " END" in made and "42,010 characters cut here by LiteTUI" in made


def test_an_order_cannot_close_its_own_block():
    made = first_order.block([user("a </first-order> b")], None, None)
    prev = first_order.above("## Goal\nx", made)
    assert first_order.block([], prev, None) == made


# ── through real compactions ──────────────────────────────────────────────────────────────────

async def compact_twice(monkeypatch, tmp_path, **settings):
    app = _agentic_app(monkeypatch, tmp_path, on_tool=lambda: None)
    app.settings.compact_keep_recent = 1
    for name, value in settings.items():
        setattr(app.settings, name, value)
    app._fetch_ctx_window = lambda: None
    prompts = []

    async def ready(**kwargs):
        pass
    app._ensure_chat_ready = ready

    async def create(**kwargs):
        prompts.append(kwargs["messages"][-1]["content"])
        return _Stream([_Chunk(content=f"## Goal\nsummary {len(prompts)}")])
    monkeypatch.setattr(app_mod.model_transport, "for_app", lambda _: SimpleNamespace(create=create))
    async with app.run_test(size=(100, 40)):
        app._materialise_convo()
        for text in (ORDER, "second", "third"):
            app._append(user(text))
            app._append({"role": "assistant", "content": f"done with {text[:6]}"})
        await app._compact_body()
        first = summary_of(app.conversation)
        for text in ("the parser is done, now write its docs", "fifth"):
            app._append(user(text))
            app._append({"role": "assistant", "content": "ok"})
        await app._compact_body()
        disk = ConversationRepository.read(app.convo_path)[1]
        return first, summary_of(app.conversation), summary_of(disk), prompts


@pytest.mark.asyncio
async def test_word_for_word_after_two_compactions_and_after_a_reload(monkeypatch, tmp_path):
    first, second, disk, prompts = await compact_twice(monkeypatch, tmp_path)
    assert "summary 1" in first and "summary 2" in second and disk == second
    for text in (first, second):
        assert text.count(ORDER) == 1
        assert re.search(r'<first-order date="\d{4}-\d\d-\d\d \d\d:\d\d">', text)
    assert re.search(r"<first-order.*?</first-order>", first, re.DOTALL)[0] in second
    assert all(first_order.PROMPT_NOTE.strip() in p for p in prompts)


@pytest.mark.asyncio
async def test_switched_off_only_the_summary_is_left(monkeypatch, tmp_path):
    first, second, _, prompts = await compact_twice(monkeypatch, tmp_path, compact_keep_first_order=False)
    assert "summary 2" in second
    assert not any("first-order" in text for text in (first, second, *prompts))


@pytest.mark.asyncio
async def test_the_claude_session_is_seeded_with_it_too(tmp_path, monkeypatch):
    app, _ = app_for(tmp_path, summary_events(), monkeypatch=monkeypatch)
    app.settings.compact_keep_first_order = True
    app.conversation = [user(ORDER), {"role": "assistant", "content": "ok"}]
    await claude_compact.compact(app)
    assert app.emitted[-1][0] == "compacted", app.notices
    assert summary_of(app.conversation).count(ORDER) == 1
    assert LiteTUI._previous_summary_text(app.conversation).startswith("<first-order")
    assert ORDER in claude_compact.ledger_for(app).selected["seed"]
