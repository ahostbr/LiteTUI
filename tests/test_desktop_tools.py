"""pccontrol and chrome as tool verbs — the wrappers exist for the traps.

Wrapping a CLI is trivial. What these two wrappers are FOR is translating
failure modes that are silent or misleading, so the tests worth having are the
ones about those, not about the happy paths:

  pccontrol  a failed `activate` does not stop a later paste, so the wrapper
             must tell the caller to stop; and `paste` reports a character count
             that must be checked before pressing Enter.
  chrome     a connection error while idle is NORMAL (python is the server, the
             extension is the client), and `shot` returns an image, which a tool
             result structurally cannot carry.
"""
import sys
from pathlib import Path

# The repo root, one level up since the tests moved into tests/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from litetui import chrome_tool
from litetui import pccontrol_tool

ok = []
#: The labels that FAILED. `ok` is bools, which is all an exit status needed; a
#: pytest arm has to be able to say WHICH check failed, and a bool cannot.
#: Recorded alongside rather than by changing `ok`, so `sum(ok)` / `all(ok)` /
#: `len(ok)` keep meaning exactly what they meant (T700).
failures: list[str] = []


def chk(label, cond):
    ok.append(bool(cond))
    if not cond:
        failures.append(label)
    print(f"  {'ok  ' if cond else 'FAIL'}  {label}")


print("=== pccontrol: the spec warns about both traps ===")
d = pccontrol_tool.PCCONTROL_TOOL_SPEC["function"]["description"]
chk("🔴 warns a failed activate does not stop a paste",
    "does not stop" in d and "focus" in d)
chk("🔴 warns to check paste's character count before Enter",
    "do NOT press Enter" in d and "matches" in d)
chk("tells the model coordinates address windows, titles often cannot",
    "Coordinates address windows" in d)
chk("points at marker for checking aim before clicking", "WITHOUT clicking" in d)

print("\n=== pccontrol: arguments are required, never guessed ===")
for label, args, needle in [
    ("no action", {}, "`action` is required"),
    ("unknown action", {"action": "explode"}, "unknown action"),
    ("click without coords", {"action": "click"}, "`x` and `y` are required"),
    ("marker without coords", {"action": "marker"}, "`x` and `y` are required"),
    ("paste without text", {"action": "paste"}, "`text` is required"),
    ("keypress without key", {"action": "keypress"}, "`key` is required"),
    ("activate without target", {"action": "activate"}, "`target` is required"),
    ("screenshot without monitor", {"action": "screenshot"}, "`monitor` is required"),
]:
    r = pccontrol_tool.run(args)
    chk(f"{label:26s} -> explains", r.startswith("[error]") and needle in r)

print("\n=== pccontrol: nothing raises, whatever it is handed ===")
for args in ({}, {"action": None}, {"action": 42}, {"action": "click", "x": "nope", "y": 1}):
    try:
        r = pccontrol_tool.run(args)
        chk(f"{str(args)[:34]:36s} -> str", isinstance(r, str))
    except Exception as e:
        chk(f"{str(args)[:34]:36s} -> RAISED {type(e).__name__}", False)

print("\n=== pccontrol: no shell, so no argument rewriting ===")
src = Path(pccontrol_tool.__file__).read_text(encoding="utf-8")
chk("🔴 invokes with an argv LIST via ttyguard, never a shell string",
    "ttyguard.run([sys.executable" in src and "shell=True" not in src)
chk("...and the reason is recorded (a leading / gets rewritten by some shells)",
    "leading `/`" in src or "leading /" in src)
chk("screenshot returns a PATH and defers to view_image",
    "Use view_image with that path" in src)

print("\n=== chrome: the idle state is translated, not surfaced raw ===")
chk("recognises a refused connection", chrome_tool._looks_like_no_relay("ERR_CONNECTION_REFUSED"))
chk("...and its python spellings",
    chrome_tool._looks_like_no_relay("Max retries exceeded with url")
    and chrome_tool._looks_like_no_relay("No connection could be made because the target machine actively refused it"))
chk("does NOT fire on an ordinary page error",
    not chrome_tool._looks_like_no_relay("404 Not Found"))
chk("🔴 the hint says it is NORMAL, not a page failure", "NORMAL idle state" in chrome_tool._RELAY_HINT)
# The remedy CHANGED: it used to say "python chrome-bridge/bridge.py serve",
# which named the pre-move path AND asked a human to do it. The agent owns
# the relay's lifecycle now, so the remedy is a call it can make itself.
chk("...and gives a remedy the agent can perform itself",
    'action="start"' in chrome_tool._RELAY_HINT)

print("\n=== chrome: shot cannot return the picture ===")
csrc = Path(chrome_tool.__file__).read_text(encoding="utf-8")
d2 = chrome_tool.CHROME_TOOL_SPEC["function"]["description"]
# e3957d96: shot now attaches its picture to the next message on a vision model.
chk("🔴 the spec says the shot's picture is attached to the next message",
    "attached to your next message automatically" in d2)
chk("...and that a byte-identical repeat is not attached again", "NOT attached again" in d2)
chk("the implementation refuses to claim success on a missing file",
    "reported success but wrote nothing" in csrc)

print("\n=== chrome: arguments ===")
for label, args, needle in [
    ("no action", {}, "`action` is required"),
    ("unknown action", {"action": "nope"}, "unknown action"),
    ("nav without url", {"action": "nav"}, "`url` is required"),
    ("click with neither", {"action": "click"}, "`selector`"),
]:
    r = chrome_tool.run(args)
    chk(f"{label:22s} -> explains", r.startswith("[error]") and needle in r)

print("\n=== both go through ttyguard, so neither can wreck the terminal ===")
for name, s in (("pccontrol", src), ("chrome", csrc)):
    chk(f"{name:10s} imports ttyguard", "import ttyguard" in s)
    chk(f"{name:10s} makes no raw subprocess call", "subprocess.run(" not in s and "subprocess.Popen(" not in s)


# ── the same checks, as a pytest arm (T700) ─────────────────────────────
#
# 🔴 THIS FILE IS NAMED `test_*` AND NOTHING HAS EVER RUN IT. A module-level
# `sys.exit` raises SystemExit during collection, which pytest reports as
# INTERNALERROR and which abandons the WHOLE invocation — not just this file.
# Ten files in this directory were in that state (T699 fixed two, T700 the
# rest); each abort hid the others, which is why the class kept looking small.


def test_every_check_in_this_file_passed() -> None:
    assert ok, "no check ran — the body above did not execute"
    assert failures == [], failures


if __name__ == "__main__":
    print(f"\n{sum(ok)}/{len(ok)} passed")
    sys.exit(0 if all(ok) else 1)
