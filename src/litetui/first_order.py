"""The first order of a conversation, kept word for word through every compaction.

A summary retells the first order in the model's own words, and the next summary retells that. Measured on
160 stored conversations (2026-12-26): word for word after 3 of 211 compactions, and of the paths, numbers
and ids it named 68% were left after the first compaction. So the host puts the order above the summary
itself, in one block that is copied, never rewritten. The block says when the order was given and that newer
orders beat it: without that, an order long done would look like the task again ten compactions later.
"""
from __future__ import annotations

import json
import re
import time
from itertools import islice
from pathlib import Path

from litetui.conversation import ConversationRepository

#: Longer than any first order seen so far (median 580 characters, longest 2,850). A pasted log is cut here,
#: and the block says so.
MAX_CHARS = 8_000
#: A shorter order repeated in the summary costs nothing, and replacing it could hit an ordinary word.
_QUOTE_MIN = 200

#: Added to the compaction prompt, so the model does not spend its summary on a copy.
PROMPT_NOTE = ("\n\n[The first order of this conversation stays above your summary word for word, in a <first-order> "
               "block the host writes. Do not copy it. Say in Goal what the task is NOW: newer orders beat the first.]")

_NOTE = ("(Kept word for word by LiteTUI from the start of this conversation. It may be done or changed since: newer "
         "orders and the summary below beat it.)")
_BLOCK = re.compile(r"<first-order\b[^>]*>.*?</first-order>", re.DOTALL)
#: What LiteTUI itself writes as a user message before anybody has given an order.
_STORE_NOTICE = "Legacy store snapshot:"


def _text(message: dict) -> str:
    content = message.get("content")
    if message.get("role") != "user" or not isinstance(content, (str, list)):
        return ""
    text = ConversationRepository.flatten(content)
    return "" if text == "[image]" or text.startswith(_STORE_NOTICE) else text


def _given_at(text: str, convo_path: Path | None) -> str:
    """When the order was written, from the conversation file; messages in memory carry no time."""
    try:
        with Path(convo_path).open("rb") as f:
            for line in islice(f, 500):  # it is the first order: near the top, or not there (a fork's snapshot)
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(rec, dict) and rec.get("type") == "msg" and isinstance(rec.get("message"), dict)
                        and _text(rec["message"]) == text):
                    return time.strftime("%Y-%m-%d %H:%M", time.localtime(rec["ts"]))
    except (OSError, TypeError, KeyError, ValueError, OverflowError):
        pass
    return "unknown"


def block(body: list[dict], prev_summary: str | None, convo_path: Path | None) -> str:
    """The block to put above the new summary; "" when there is no first order to keep.

    `body` is the conversation without its system message, `prev_summary` what an earlier compaction left. A
    conversation compacted before this existed has lost its first message here, and the oldest one still in
    memory is not the first order, so nothing is claimed.
    """
    if prev_summary is not None:
        carried = _BLOCK.match(prev_summary)
        return carried.group(0) if carried else ""
    order = next((text for text in map(_text, body) if text), "")
    if not order:
        return ""
    given = _given_at(order, convo_path)
    if len(order) > MAX_CHARS:
        head, tail = order[:MAX_CHARS * 3 // 4], order[-(MAX_CHARS // 4):]
        order = f"{head}\n[… {len(order) - MAX_CHARS:,} characters cut here by LiteTUI …]\n{tail}"
    order = order.replace("</first-order>", "</ first-order>")  # it must not close its own block
    return f'<first-order date="{given}">\n{_NOTE}\n\n{order}\n</first-order>'


def above(summary: str, order_block: str) -> str:
    """The summary with the block above it, and no second copy of the order inside it."""
    if not order_block:
        return summary
    summary = _BLOCK.sub("", summary)
    order = order_block.split(_NOTE, 1)[-1].removesuffix("</first-order>").strip()
    if len(order) >= _QUOTE_MIN:
        summary = summary.replace(order, "(the first order, word for word above)")
    return f"{order_block}\n\n{summary.strip()}"
