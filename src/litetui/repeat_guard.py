"""Has a streaming reply got stuck repeating itself?

Local models sometimes fall into a cycle and write the same few lines until the output limit. Seen twice on
2026-12-07: 25,015 and 24,836 tokens of the same lines while thinking, minutes of the GPU for nothing. An
engine that watches for one token repeated does not see it: the cycle is a sentence long.

Repetition of any length is what a compressor finds, so the measure is how small the newest 4,000 characters
get. Measured on 3,432 stored replies of 4,000 characters or more (2026-12-26): the two loops reach 0.02 and
0.04, the most repetitive healthy reply 0.12. The line is drawn between them.
"""
from __future__ import annotations

import zlib

from litetui.subagent_routing import LOCAL_BACKENDS

#: Only engines on this machine: a "custom" server is often remote, and there a dropped reply is billed.
BACKENDS = LOCAL_BACKENDS - {"custom"}

WINDOW = 4_000
#: Compressed size over plain size. Below this the window is a loop.
RATIO = 0.06
#: Look again after this many new characters; one look costs well under a millisecond.
_STEP = 1_000

#: What the model reads instead of its dropped reply. It is a message in the conversation, so the retry is not
#: the same request again (at temperature 0 that would loop the same way), and whoever reads the conversation
#: later sees where the reply went.
RETRY = ("[LiteTUI] Your last reply got stuck repeating the same text, so it was stopped and dropped. Continue from "
         "the messages above: give your answer or make the tool call, and do not repeat yourself.")


class RepeatGuard:
    """One per request. Thinking and answer are watched apart: they are two texts, not one."""

    def __init__(self) -> None:
        self._tail = {"thinking": "", "answer": ""}
        self._new = {"thinking": 0, "answer": 0}

    def stuck(self, where: str, piece: str | None) -> bool:
        """Take the next piece of the stream; True when the newest WINDOW characters are a loop."""
        if not piece:
            return False
        tail = self._tail[where] = (self._tail[where] + piece)[-WINDOW:]
        self._new[where] += len(piece)
        if len(tail) < WINDOW or self._new[where] < _STEP:
            return False
        self._new[where] = 0
        data = tail.encode("utf-8", "replace")
        return len(zlib.compress(data, 6)) < RATIO * len(data)
