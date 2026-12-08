"""F1: the read tool's truncation note must be impossible to miss, and honest.

Ryan's ruling via sender (2026-12-08): "make the read tool's 50 KB
truncation note impossible to miss (name the saved full-text path up
front)". The reproduction (temp-working-dir/f1-repro/repro.py) measured
what an agent actually received before this change:

  * the note sat at the END of up to 51 KB of content — the missable
    position the review described;
  * its continuation offset was limit-based (`end + 1`), so when the BYTE
    cap cut mid-content it could point thousands of lines past what was
    shown — the note that exists to prevent believing you have the data
    was itself able to make you skip it;
  * through the second layer (cap_tool_result, >50 K-char results) the
    sidecar holds the ALREADY-CAPPED text while its pointer line says
    "Full output" — file-level truth had to come from the read note
    itself, which makes the note the only honest surface.

So: the note moves to the FIRST line, names the file (the full text IS
the file), the range actually shown, and an offset counted in COMPLETE
lines — a partially-cut line is re-shown on the next read rather than
half-skipped. A line that alone exceeds the cap says so instead of
looping.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from litetui import tool_context
from litetui.plugins import core_tools as ct

NOTE_RE = re.compile(r"\[read TRUNCATED[^\]]*\]")
OFFSET_RE = re.compile(r"offset=(\d+)")


def _read(args):
    return ct.tool_read(args)


def _note_of(result):
    m = NOTE_RE.search(result)
    return m.group(0) if m else None


def test_truncation_note_is_the_first_line(tmp_path):
    """Up front — the ruling's word. The old note rode at the END of 51 KB."""
    p = tmp_path / "big.txt"
    # write_bytes: write_text would translate \n to \r\n on Windows and the
    # served-content assertions must see exactly the bytes this file means.
    p.write_bytes(("\n".join(f"line {i:05d} " + "x" * 30 for i in range(3000))
                   ).encode("utf-8"))
    result = _read({"path": str(p)})
    assert result.startswith("[read TRUNCATED"), (
        f"the truncation note is not the first line: {result[:120]!r}")
    assert _note_of(result), "no TRUNCATED note at all"


def test_the_line_cap_note_quotes_an_exact_offset(tmp_path):
    """2000-line cap on short lines: 2000 complete lines shown, continue at
    2001. The range in the note must match what was actually served."""
    p = tmp_path / "lines.txt"
    p.write_bytes(("\n".join(f"line {i:05d}" for i in range(3000))).encode("utf-8"))
    result = _read({"path": str(p)})
    note = _note_of(result)
    assert note and "of 3000" in note, f"the note does not name the total: {note!r}"
    assert str(p) in note, f"the note does not name the file (the full text): {note!r}"
    next_offset = int(OFFSET_RE.search(note).group(1))
    assert next_offset == 2001, f"the continuation offset is not exact: {next_offset}"
    body = result[len(note) + 1:]
    served = body.split("\n")
    assert len(served) == 2000, f"served {len(served)} lines, cap says 2000"
    assert served[0] == "line 00000" and served[-1] == "line 01999"


def test_the_byte_cap_never_skips_lines(tmp_path):
    """THE honesty bug: 1900 fat lines — the line cap never fires, the BYTE
    cap cuts mid-content. The old note quoted the limit-based `end + 1`
    (1901) while only ~1190 lines were served: the continuation would have
    skipped ~700 unserved lines. The new offset counts COMPLETE lines only;
    the partial tail is re-shown, never skipped."""
    p = tmp_path / "fat.txt"
    p.write_bytes(("\n".join(f"LINE {i:05d} " + "y" * 30 for i in range(1900))).encode("utf-8"))
    result = _read({"path": str(p)})
    note = _note_of(result)
    assert note, f"no note on a byte-capped read: {result[:120]!r}"
    next_offset = int(OFFSET_RE.search(note).group(1))
    body = result[len(note) + 1:]
    served = body.split("\n")
    # Every served line before the last is complete and contiguous from 1.
    for i, line in enumerate(served[:-1]):
        assert line == f"LINE {i:05d} " + "y" * 30, (
            f"served line {i} is not LINE {i:05d}: {line[:40]!r}")
    complete = len(served) - 1
    assert next_offset == complete + 1, (
        f"offset {next_offset} does not match the {complete} complete lines served")
    # The continuation resumes exactly at the first line NOT fully shown —
    # no skip, and the partial tail is re-shown from its start.
    resume = _read({"path": str(p), "offset": next_offset})
    assert resume.split("\n", 1)[0].startswith(f"LINE {next_offset - 1:05d}"), (
        f"the continuation skipped or double-counted: {resume[:80]!r}")


def test_a_single_line_over_the_cap_says_so_instead_of_looping(tmp_path):
    """Minified JSON shape: one line, 60 KB. Nothing complete can be shown;
    the note must say that instead of pointing at the same offset forever."""
    p = tmp_path / "one.json"
    p.write_bytes(('{"blob": "' + "z" * 60_000 + '"}').encode("utf-8"))
    result = _read({"path": str(p)})
    assert result.startswith("[read TRUNCATED"), result[:120]
    assert "alone exceeds" in _note_of(result), (
        f"the single-huge-line case is not explained: {_note_of(result)!r}")


def test_the_limit_read_note_is_first_and_the_content_intact(tmp_path):
    """The informational 'more lines' note joins the head — one mechanism,
    one position — and the served content is byte-for-byte the file's."""
    p = tmp_path / "small.txt"
    p.write_bytes(b"one\ntwo\nthree\nfour\nfive\n")
    result = _read({"path": str(p), "limit": 3})
    assert result.startswith("[read —"), f"the more-lines note is not up front: {result[:80]!r}"
    # split("\n") counts the trailing empty element: a 5-line file ending in
    # \n is "6" by the tool's existing line semantics — F1 moves the note,
    # it does not redefine the count.
    assert "3 more lines after line 3 of 6" in result, result[:100]
    assert "Continue with offset=4" in result, result[:100]
    body = result.split("]\n", 1)[1]
    assert body == "one\ntwo\nthree", f"the served content changed: {body!r}"


def test_an_untouched_read_carries_no_note(tmp_path):
    """The control: a read inside both caps is exactly the file."""
    p = tmp_path / "tiny.txt"
    p.write_bytes(b"just text\n")
    assert _read({"path": str(p)}) == "just text\n"


def test_note_survives_the_second_layer(tmp_path):
    """Through cap_tool_result (>50 K results are replaced by a head+tail
    excerpt of 1500/2500 chars), the head note must still be in front of
    the agent — it is the only file-level truth the capped layer carries."""
    p = tmp_path / "big2.txt"
    # write_bytes: write_text would translate \n to \r\n on Windows and the
    # served-content assertions must see exactly the bytes this file means.
    p.write_bytes(("\n".join(f"line {i:05d} " + "x" * 30 for i in range(3000))
                   ).encode("utf-8"))
    raw = _read({"path": str(p)})
    assert len(raw) > tool_context.TOOL_RESULT_CAP, "repro no longer exercises the cap layer"
    final = tool_context.cap_tool_result(raw, tmp_path / "convo", tmp_path / "data", "read")
    assert "[read TRUNCATED" in final[:1500], (
        f"the note did not survive into the head excerpt: {final[:200]!r}")


def test_the_old_tail_wording_is_gone(tmp_path):
    """One note, up front, in the new shape — the tail-anchored old wording
    must not linger anywhere in the result."""
    p = tmp_path / "big3.txt"
    # write_bytes: write_text would translate \n to \r\n on Windows and the
    # served-content assertions must see exactly the bytes this file means.
    p.write_bytes(("\n".join(f"line {i:05d} " + "x" * 30 for i in range(3000))
                   ).encode("utf-8"))
    result = _read({"path": str(p)})
    assert "[truncated at 2000 lines" not in result, "the old tail note survived"
    assert result.count("Continue with offset=") == 1, (
        f"the continuation guidance is duplicated: {result.count('Continue with offset=')}")