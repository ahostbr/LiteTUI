"""`bench.request`: the measured request, against a server whose speed is known."""
from __future__ import annotations

import json
import time

import pytest

from _litebench import MODEL, FakeOpenAI, Rpc, argv, config, done, text, thought, usage

TTFT, GAP, TOKENS = 0.2, 0.02, 41  # 50 tokens a second


def steady(body):
    return [TTFT, text("a"), *(step for _ in range(TOKENS - 1) for step in (GAP, text("a"))), done("stop"),
            usage(100, TOKENS)]


@pytest.fixture
def ready(tmp_path):
    opened = []

    def start(*replies, **changes):
        fake = FakeOpenAI(list(replies))
        changes = {"mcp": {}, "tools_allow": [], **changes}
        rpc = Rpc(argv(config(tmp_path / "run", **changes), fake.url), home=tmp_path / "home", cwd=tmp_path)
        opened.extend([rpc, fake])
        return rpc, fake, rpc.until("litebench.ready")["snapshot"]
    yield start
    for item in opened:
        item.close()


def ask(rpc, id, **more):
    rpc.send(type="bench.request", id=id, messages=[{"role": "user", "content": "go"}],
             **{"max_tokens": 64, "temperature": 0, "seed": 7, **more})


def test_the_numbers_are_the_servers_own(ready):
    rpc, fake, _ = ready(steady)
    for i in range(3):  # the first request also opens the connection
        ask(rpc, f"r{i}")
        s = rpc.until("bench.sample", id=f"r{i}")
    assert s["error"] is None
    assert s["ttft_ms"] == pytest.approx(TTFT * 1000, abs=20)
    assert s["decode_ms"] == pytest.approx(GAP * (TOKENS - 1) * 1000, rel=0.05)
    assert s["total_ms"] >= s["ttft_ms"] + s["decode_ms"]
    assert (s["deltas"], s["finish_reason"], s["content"]) == (TOKENS, "stop", "a" * TOKENS)
    assert s["usage"]["completion_tokens"] == TOKENS
    assert s["timings"] is None  # this engine reports none: null, not 0


def test_the_very_first_request_is_not_charged_for_our_own_start_up(ready):
    rpc, _, _ = ready(steady)
    ask(rpc, "a")
    # Opening the connection is in it, as on any route. Loading our client library was too: 240 ms.
    assert rpc.until("bench.sample", id="a")["ttft_ms"] == pytest.approx(TTFT * 1000, abs=100)


def test_the_first_token_is_timed_the_same_when_the_engine_opens_its_reply_late(ready):
    rpc, _, _ = ready(lambda body: ["LATE", *steady(body)])
    for i in range(2):
        ask(rpc, f"r{i}")
        s = rpc.until("bench.sample", id=f"r{i}")
    assert s["ttft_ms"] == pytest.approx(TTFT * 1000, abs=20)


def test_the_request_goes_out_exactly_as_asked(ready):
    rpc, fake, _ = ready(steady)
    ask(rpc, "a")
    rpc.until("bench.sample", id="a")
    ask(rpc, "b", max_tokens=None, seed=None)
    rpc.until("bench.sample", id="b")
    same = {"model": MODEL, "messages": [{"role": "user", "content": "go"}], "stream": True,
            "stream_options": {"include_usage": True}, "temperature": 0}
    assert fake.chats == [{**same, "max_tokens": 64, "seed": 7}, same]


def test_reasoning_and_the_engines_own_timings_are_kept_apart(ready):
    timings = {"predicted_per_second": 55.5, "draft_n": 3}
    rpc, _, _ = ready(lambda body: [thought("hm"), 0.1, text("yes"), done("stop", timings=timings), usage(4, 2)])
    ask(rpc, "a")
    s = rpc.until("bench.sample", id="a")
    assert (s["reasoning"], s["content"], s["timings"]) == ("hm", "yes", timings)
    assert s["first_content_ms"] - s["ttft_ms"] == pytest.approx(100, abs=20)


def test_four_requests_run_together(ready):
    rpc, fake, _ = ready(steady)
    for i in range(4):
        ask(rpc, f"r{i}")
    samples = [rpc.until("bench.sample") for _ in range(4)]
    assert sorted(s["id"] for s in samples) == ["r0", "r1", "r2", "r3"]
    assert fake.open_most == 4
    # Against what the server really did: four streams at once may slow the server itself down.
    for seen, sent in zip(sorted(s["decode_ms"] for s in samples), sorted(fake.sent_ms), strict=True):
        assert seen == pytest.approx(sent, rel=0.05)


def test_a_failed_request_is_one_failed_sample_and_is_not_sent_again(ready):
    rpc, fake, _ = ready(lambda body: [text("a"), 0.05, text("b"), "BREAK"], lambda body: ["REFUSE"])
    ask(rpc, "a")
    s = rpc.until("bench.sample", id="a")
    assert s["error"] and s["content"] == "ab" and s["usage"] is None
    ask(rpc, "b")
    s = rpc.until("bench.sample", id="b")
    assert "out of memory" in s["error"] and s["ttft_ms"] is None and s["decode_ms"] is None
    time.sleep(1.5)  # longer than the client library's own retry delay
    assert len(fake.chats) == 2


def test_a_request_that_cannot_be_sent_is_refused(ready):
    rpc, fake, _ = ready(steady)
    rpc.send(type="bench.request", id="a", messages=[], temperature=0)
    assert rpc.until("response", id="a")["error"] == "messages must be a list"
    rpc.send(type="bench.request", id="b", messages=[{"role": "user", "content": "x"}])
    assert rpc.until("response", id="b")["error"] == "temperature must be a number"
    assert fake.chats == []


def test_the_snapshot_tells_what_the_run_has(ready, tmp_path):
    changes = {"settings": {"temperature": 0.25, "seed": 1234, "thinking_level": "off"}}
    _, fake, snapshot = ready(steady, **changes)
    assert json.loads((tmp_path / "run" / "snapshot.json").read_text(encoding="utf-8")) == snapshot
    assert not list((tmp_path / "run").glob("*.part"))
    assert (snapshot["schema"], snapshot["run_id"]) == ("litebench.litetui-snapshot/1", "run-1")
    assert (snapshot["model"], snapshot["base_url"], snapshot["backend"]) == (MODEL, fake.url, "custom")
    assert snapshot["sampling"] == {"temperature": 0.25, "seed": 1234} and snapshot["sampling_not_sent"] == []
    assert (snapshot["max_turns"], snapshot["max_output_tokens"]) == (5, 777)
    assert snapshot["tools_offered"] == [] and snapshot["launch_error"] is None


def test_a_missing_tool_blocks_the_run_and_is_named(ready):
    rpc, fake, snapshot = ready(steady, tools_allow=["mcp__bench__alpha"])
    assert snapshot["tools_missing"] == ["mcp__bench__alpha"]
    assert "mcp__bench__alpha" in snapshot["launch_error"]
    ask(rpc, "a")
    assert "mcp__bench__alpha" in rpc.until("response", id="a")["error"]
    assert fake.chats == []


def test_events_also_go_to_the_file_a_visible_run_is_followed_by(ready, tmp_path):
    out = tmp_path / "events.jsonl"
    rpc, _, _ = ready(lambda body: [text("hello"), done("stop"), usage(5, 1)], events_out=str(out))
    rpc.send(type="prompt", id="p", message="hi")
    rpc.until("turn_end")
    kinds = [json.loads(line)["type"] for line in out.read_text(encoding="utf-8").splitlines()]
    assert kinds.index("litebench.ready") < kinds.index("turn_start") < kinds.index("turn_end")
    assert "usage" in kinds
