"""Order tags (card P5-1, decision 113): the short name an order has at a broker.

At most 20 characters, uppercase letters and digits, a hash of the intent_id; a child of a slice
is hashed with its index. The same in backtest and live. The 20-character limit is from the
broker's forum, not its docs (docs/adapter-notes/zerodha.md). The order manager keeps the mapping
back to the intent_id.
"""

from __future__ import annotations

import base64
import hashlib
import re

TAG_LENGTH = 20
_TAG = re.compile(rf"[A-Z0-9]{{1,{TAG_LENGTH}}}")


def order_tag(intent_id: str, child: int | None = None) -> str:
    """The tag of an order, or of one child of a sliced order."""
    if child is not None and child < 0:
        raise ValueError("a child index cannot be negative")
    # NUL keeps a child's input apart from any other intent's.
    text = intent_id if child is None else f"{intent_id}\x00{child}"
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return base64.b32encode(digest).decode("ascii")[:TAG_LENGTH]  # A to Z and 2 to 7


def is_valid_tag(tag: str) -> bool:
    return _TAG.fullmatch(tag) is not None
