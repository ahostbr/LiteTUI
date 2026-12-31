"""The footer carries the seat's fleet identity, and refuses to claim one it lacks.

the user: "his footer needs to show his liteharness name, thinking level and first
chunk of his convo uuid."

The interesting case is the UNREGISTERED one. A seat can fail to register --
liteharness absent, CLI errored -- and a footer that prints the name anyway is a
green light for something that never happened. That is the same class of bug as
the wizard health check counting duplicates as success, in a different pane.
"""
import sys
from pathlib import Path

# The repo root, one level up since the tests moved into tests/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from litetui import app as app_mod
from litetui import appsvc, turnstats

ok = []
#: The labels that FAILED. `ok` is bools, which is all the script needed for an
#: exit status; a pytest arm has to be able to say WHICH check failed, and a
#: bool cannot. Recorded alongside rather than by changing `ok`, so `sum(ok)` /
#: `all(ok)` / `len(ok)` below keep meaning exactly what they meant (T699).
failures: list[str] = []


def chk(label, cond):
    ok.append(bool(cond))
    if not cond:
        failures.append(label)
    print(f"  {'ok  ' if cond else 'FAIL'}  {label}")


class FakeSeat:
    def __init__(self, registered, name="BlackGrid"):
        self.registered = registered
        self.name = name


class FakeApp:
    ctx_label_text = app_mod.LiteTUI.ctx_label_text
    permission_label_text = app_mod.LiteTUI.permission_label_text
    footer_display_order = app_mod.LiteTUI.footer_display_order
    # Renamed when the early-return bug was fixed: the old _append_tps could be
    # skipped entirely when the context window had not resolved.
    _append_tps_into = appsvc.append_tps_into

    def __init__(self, seat=None, think=None, convo="", used=None, mx=None, tps=None,
                 settings=None, width=None):
        # The footer reads per-field toggles now. Default them ALL ON so every
        # assertion below keeps testing the field it was written for rather than
        # accidentally passing because the field is switched off.
        from litetui.settings import Settings

        self.settings = settings if settings is not None else Settings()
        self.seat = seat
        self.thinking_level = think
        self.convo_id = convo
        self.ctx_used = used
        self.ctx_max = mx
        # `tps` stays on the app -- it is the reactive the footer reads.
        # The bookkeeping behind it moved to turnstats.TpsState (T070 O4-c).
        self.tps = tps
        if width is not None:
            self._footer_available_width = width - 1


CONVO = "4f3a1c9d-2b7e-4a11-9c30-8e5f6d1b2a44"

print("=== a registered seat is named ===")
t = FakeApp(FakeSeat(True), "low", CONVO, 5087, 100096).ctx_label_text.plain
print("   ", t)
chk("shows the harness NAME", "BlackGrid" in t)
chk("shows the thinking level", "think:low" in t)
chk("shows the first chunk of the convo uuid", "4f3a1c9d" in t)
chk("...only the first chunk, not the whole uuid", CONVO not in t)
chk("still shows the context readout", "ctx 5,087 / 100,096" in t)

print("\n=== narrow panes keep identity and percent instead of clipping the tail ===")
narrow = FakeApp(FakeSeat(True, "OpenBolt"), "high", CONVO, 27000, 100000,
                 tps=42.3, width=76)
narrow._active_tool_profile = app_mod.tool_policy.AUTONOMOUS
line = narrow.ctx_label_text.plain
print("   ", line)
chk("76 columns keeps the seat", "OpenBolt" in line)
chk("76 columns keeps the context percent", "27%" in line)
chk("76 columns keeps the reasoning effort", "think:high" in line)
chk("narrow status retains conversation when it fits", "4f3a1c9d" in line)
chk("narrow status fits the 75-cell label",
    narrow.ctx_label_text.cell_len <= 75)

# At 75 total columns, the status line has 74 cells; permission is separate.
tighter = FakeApp(FakeSeat(True, "OpenBolt"), "high", CONVO, 27000, 100000,
                  tps=42.3, width=75)
tighter._active_tool_profile = app_mod.tool_policy.AUTONOMOUS
tighter_line = tighter.ctx_label_text.plain
chk("75 columns keeps status and permission facts",
    all(field in tighter_line for field in ("OpenBolt", "think:high", "27%"))
    and ">> acts without asking" in tighter.permission_label_text.plain
    and "plan:off" in tighter.permission_label_text.plain)
chk("context counts remain when the second line frees space", "ctx " in tighter_line)
chk("75-column status fits its 74-cell label", tighter.ctx_label_text.cell_len <= 74)

for seat_name, width in (
    ("Marquee-Dijkstra5", 76),
    ("Marquee-Dijkstra5", 75),
    ("マーキー探偵五号", 76),
):
    long_seat = FakeApp(FakeSeat(True, seat_name), "high", CONVO,
                        27000, 100000, tps=42.3, width=width)
    long_seat._active_tool_profile = app_mod.tool_policy.AUTONOMOUS
    long_line = long_seat.ctx_label_text.plain
    limit = width - 1
    chk(f"{seat_name!r} at {width} keeps status and permission facts",
        all(field in long_line for field in ("think:high", "27%", seat_name))
        and ">> acts without asking" in long_seat.permission_label_text.plain
        and "plan:off" in long_seat.permission_label_text.plain)
    chk(f"{seat_name!r} at {width} retains its full name when it fits",
        seat_name in long_line)
    chk(f"{seat_name!r} at {width} fits", long_seat.ctx_label_text.cell_len <= limit)

# At this intermediate width compact separators alone are enough. No optional
# field may be discarded merely because the roomy separators did not fit.
compact_only = FakeApp(FakeSeat(True, "OpenBolt"), "high", CONVO,
                       27000, 100000, tps=42.3, width=121)
compact_only._active_tool_profile = app_mod.tool_policy.AUTONOMOUS
compact_line = compact_only.ctx_label_text.plain
chk("intermediate width retains optional fields before dropping them",
    all(field in compact_line for field in (
        "42.3 tok/s", "4f3a1c9d", "ctx 27,000", "OpenBolt", "think:high",
    )))

wide = FakeApp(FakeSeat(True, "OpenBolt"), "high", CONVO, 27000, 100000,
               tps=42.3, width=200)
wide._active_tool_profile = app_mod.tool_policy.AUTONOMOUS
wide_line = wide.ctx_label_text.plain
chk("wide width leaves every configured field unchanged",
    all(field in wide_line for field in (
        "OpenBolt", "think:high", "4f3a1c9d",
        "ctx 27,000 / 100,000", "27%", "42.3 tok/s",
    )) and ">> acts without asking" in wide.permission_label_text.plain
    and "plan:off" in wide.permission_label_text.plain)

print("\n=== 🔴 an UNREGISTERED seat must not claim a name ===")
t = FakeApp(FakeSeat(False), None, CONVO).ctx_label_text.plain
print("   ", t)
chk("does NOT print the name it does not hold", "BlackGrid" not in t)
chk("says so plainly instead", "unregistered" in t)
chk("no seat object at all is also handled", "no seat" in FakeApp(None).ctx_label_text.plain)

print("\n=== unset thinking reads as the server default, not as 'off' ===")
t = FakeApp(FakeSeat(True), None, CONVO).ctx_label_text.plain
chk("unset renders as think:default", "think:default" in t)
chk("...and never as think:off (they are different states)", "think:off" not in t)

print("\n=== degrades rather than crashing ===")
t = FakeApp(FakeSeat(True), "high", "", None, None).ctx_label_text.plain
chk("no conversation yet -> the id is simply absent", "think:high" in t and "ctx" in t)
chk("no context numbers yet -> em dash, no exception", "ctx \u2014" in t)

print("\n=== the recompose constraints the Footer class already encodes ===")
src = Path(app_mod.__file__).read_text(encoding="utf-8")

# WHOLE-PACKAGE source, not app.py's. The ctx-label check below is an invariant
# about how the label is ADDRESSED, not about which file constructs it -- and
# 4e6125e proved the difference by moving the construction site to widgets.py
# while the property itself held (classes="ctx-label" once, id="ctx-label" zero).
# Reading one file made a correct lift look like a regression: red test, named
# assertion, real diff, and nothing actually broken.
#
# A gate spelled `"literal" in <one file>` asserts TWO things and declares one --
# the property, and silently "...and it lives HERE". T070 is a project whose
# entire purpose is moving code out of app.py, so the undeclared half is the half
# that breaks.
#
# The two chk() calls after this one still read `src` on purpose: their subjects
# genuinely live in app.py today and they pass. They are on the SAME fuse -- O2
# lifts method groups next -- so re-scope them when they move, do not pre-empt it.
pkg_src = "".join(
    p.read_text(encoding="utf-8", errors="replace")
    for p in sorted(Path(app_mod.__file__).parent.rglob("*.py"))
)
chk("the label is still addressed by CLASS, never a fixed id",
    'classes="ctx-label"' in pkg_src and 'id="ctx-label"' not in pkg_src)
chk("_refresh_ctx_label still updates EVERY match (a transient duplicate is cosmetic)",
    'for label in labels:' in src)
chk("changing the thinking level refreshes the footer, not just the header",
    "self._update_header()" in src and src.count("self._refresh_ctx_label()") >= 4)

print("\n=== tok/s ===")
import time as _t

a = FakeApp(FakeSeat(True), "low", CONVO, 5087, 100096)
chk("absent before any turn -> the footer simply omits it",
    "tok/s" not in a.ctx_label_text.plain)

a = FakeApp(FakeSeat(True), "low", CONVO, 5087, 100096, tps=42.34)
line = a.ctx_label_text.plain
print("   ", line)
chk("rendered to one decimal", "42.3 tok/s" in line)
chk("\U0001F534 LAST on the line -- the label is dock:right, so this IS the right edge",
    line.rstrip().endswith("42.3 tok/s"))
chk("ctx still sits to its left", line.index("ctx 5,087") < line.index("42.3 tok/s"))

print("\n=== the clock starts at the first token, and that token is not counted ===")
s = turnstats.TpsState()
s.start()
chk("a fresh turn clears the clock", s.t0 is None and s.n == 0)
s.tick()
chk("first delta starts the clock and counts nothing (nothing to divide by yet)",
    s.t0 is not None and s.n == 0)
s.tick()
s.tick()
chk("later deltas count", s.n == 2)

print("\n=== the SERVER's count replaces the delta estimate ===")
s = turnstats.TpsState()
s.start()
s.tick()
s.t0 = _t.monotonic() - 2.0          # pretend 2s of generation
s.n = 10                             # the live estimate had counted 10 deltas
rate = s.final(60)                   # the server says 60 real tokens
chk("uses usage.completion_tokens, not the delta count",
    rate is not None and abs(rate - 30.0) < 1.0)
chk("...which is 3x what the delta estimate alone would have shown", rate > 20)

print("\n=== it never divides by zero, and never fabricates a rate ===")
s = turnstats.TpsState()
s.start()
chk("\U0001F534 no first token yet -> returns None rather than inventing a number",
    s.final(100) is None)
s = turnstats.TpsState()
s.start()
s.tick()
chk("server reported 0 completion tokens -> nothing to publish", s.final(0) is None)

print("\n=== repaint throttle: this runs on EVERY token of every turn ===")
s = turnstats.TpsState()
s.start()
s.tick()
s.t0 = _t.monotonic() - 1.0
published = [r for r in [s.tick()] if r is not None]
first_paint = s.painted
for _ in range(50):
    r = s.tick()
    if r is not None:
        published.append(r)
chk("50 further deltas do not repaint 50 times", s.painted == first_paint)
# Stronger than the old `a.tps is not None`: that could not distinguish "one
# publish" from "fifty-one publishes", because every one of them wrote the same
# attribute. Counting what the app WOULD publish can.
chk("...and exactly one value was published, not fifty-one", len(published) == 1)

# ── the same checks, as a pytest arm (T699) ─────────────────────────────
#
# 🔴 THIS FILE IS NAMED `test_*` AND NOTHING HAS EVER RUN IT. It ended in a
# module-level `sys.exit`, so importing it during collection raised SystemExit
# and pytest reported INTERNALERROR — which takes down the WHOLE run, not just
# this file. Anyone assembling a list from disk got no results for any of it.
#
# ⚠️ `collect_ignore` WAS TRIED FIRST AND MEASURED INSUFFICIENT: it covers a
# directory walk, not a path named on the command line, and a disk-derived list
# is passed file by file. Neither it nor a `pytest_ignore_collect` hook stopped
# the abort. The defect is the module-level side effect, so that is what moved.
#
# ⬜ THE CHECKS THEMSELVES ARE UNTOUCHED. They run at import, as they always
# have; what changed is that the EXIT is behind `__main__` and a real arm reads
# the result. `python tests/test_footer.py` behaves exactly as before.


def test_every_footer_check_passed() -> None:
    assert ok, "no check ran — the body above did not execute"
    assert failures == [], failures


if __name__ == "__main__":
    print(f"\n{sum(ok)}/{len(ok)} passed")
    sys.exit(0 if all(ok) else 1)
