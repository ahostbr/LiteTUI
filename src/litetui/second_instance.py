"""Should this model load ask the human first? (T690)

the user's ruling (a-62edbbe0, 2026-09-12): two LiteTUI instances SHARE a model
server and run in parallel — *"both should be able to use the model at the same
time ... llama.cpp supports parallel and lmstudio does for exactly this"*. What
he wants guarded is the other thing: *"THE HUMAN MUST BE WARNED THAT LOADING
different models in different instances WILL CAUSE MULTIPLE MODELS IN VRAM! AND
CAN CAUSE OOM ... EVERY TIME a model would be swapped or loaded."*

🔴 SO THE TRIGGER IS VRAM, NOT CONTENTION. Two instances talking to the same
loaded model cost one set of weights and raise nothing. A load that ADDS a
second set is the whole hazard, and it is the only thing that prompts.

⬜ THE DECISION IS HERE AND THE DIALOG IS IN `app.py`, because this is the part
worth testing exhaustively and none of it needs a running terminal. The rule has
three inputs and they are all knowable without drawing anything.
"""

from __future__ import annotations


#: Kept free beside the weights: what a load takes besides its file.
HEADROOM_MIB = 1024


def needs_vram_confirmation(*, sibling: str | None, already_loaded: bool,
                            need_mib: int | None = None, free_mib: int | None = None) -> bool:
    """True when a load must ask first: another LiteTUI is open AND the numbers say the model does not fit.

    Another window alone is no reason (the user, 2026-12-30: only real out of memory, no imagined ones). When
    either number is unknown the model is loaded, and a real refusal by the engine is the answer.

    `sibling` is the name of another live local-model LiteTUI (None when none is
    present), and
    `already_loaded` says whether the server is ALREADY serving this model.

    ⚠️ NO LOCAL SIBLING MEANS NO PROMPT EVEN FOR A SWAP. A single local
    instance swapping models replaces its own weights; there is no second set.
    Prompting there would be the noise that teaches someone to stop reading.
    """
    if sibling is None or already_loaded or need_mib is None or free_mib is None:
        return False
    return need_mib + HEADROOM_MIB > free_mib


def _numbers(need_mib: int | None, free_mib: int | None) -> str:
    if need_mib is None or free_mib is None:
        return ""
    return f" It needs about {need_mib / 1024:.1f} GB on the graphics card and {free_mib / 1024:.1f} GB is free."


def warning_text(sibling: str, model: str, *, needs_restart: bool = False,
                 need_mib: int | None = None, free_mib: int | None = None) -> str:
    """What the human reads. Two shapes, because the costs differ.

    🔴 THE RESTART CASE IS A DIFFERENT SENTENCE, NOT A LOUDER ONE. A hot load
    adds weights; regenerating the preset means RESTARTING the shared server,
    which interrupts whatever the other instance is doing mid-turn. Telling
    someone "this may use more VRAM" while the real cost is "the other window's
    answer stops" would be the wrong warning delivered convincingly.
    """
    if needs_restart:
        return (
            f"Another LiteTUI instance is running ({sibling}).\n\n"
            f"{model} is not in this server's preset, so loading it means "
            f"RESTARTING the shared llama.cpp server — that interrupts "
            f"{sibling} mid-turn.\n\n"
            f"Restart the shared server and load {model}?"
        )
    return (
        f"{model} may not fit.{_numbers(need_mib, free_mib)}\n\n"
        f"Another LiteTUI is open ({sibling}) and may be using the graphics card.\n\n"
        f"Load {model} anyway?"
    )


def refusal_text(sibling: str, model: str, need_mib: int | None = None, free_mib: int | None = None) -> str:
    """What a HEADLESS child answers instead of prompting.

    🔴 IT REFUSES; IT DOES NOT ASSUME YES. An rpc child has no keyboard, and the
    host (LiteSuite) renders refusals loudly already. Auto-approving here would
    put a second model on the card on behalf of a human who was never asked —
    the exact outcome the modal exists to prevent, reached by the one path that
    cannot show it.
    """
    return (
        f"refused: {model} may not fit beside {sibling}.{_numbers(need_mib, free_mib)} "
        f"Load it from a LiteTUI window, or use the model that is already loaded."
    )
