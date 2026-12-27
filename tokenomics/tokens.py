"""Token counting.

`estimate_tokens` is an offline heuristic (no network, no dependencies). It is
an ESTIMATE: good for comparing before/after on the same text, not for billing.
`count_tokens` uses Anthropic's count_tokens endpoint when the `anthropic`
package and credentials are available, and falls back to the estimate.
"""
from __future__ import annotations

import math
import re

# Rough BPE-like pieces: words, digit runs, single symbols, whitespace runs.
_PIECE = re.compile(r"[A-Za-z]+|\d+|[^\sA-Za-z\d]|\s+")


def estimate_tokens(text: str) -> int:
    """Offline token estimate for Claude-style tokenizers (heuristic)."""
    if not text:
        return 0
    n = 0
    for piece in _PIECE.findall(text):
        c = piece[0]
        if c.isalpha() and c.isascii():
            # short common words are one token; long words split into ~5-char pieces
            n += 1 if len(piece) <= 6 else math.ceil(len(piece) / 5)
        elif c.isdigit():
            n += math.ceil(len(piece) / 3)
        elif c.isspace():
            # a single space is usually merged into the next word; newlines and
            # indentation runs cost tokens
            if piece == " ":
                continue
            n += max(1, math.ceil(len(piece.replace(" ", "")) / 2) + (1 if "  " in piece else 0))
        elif c.isascii():
            n += 1
        else:
            n += max(1, math.ceil(len(piece.encode("utf-8")) / 3))
    return n


def count_tokens(text: str | None = None, *, model: str = "claude-opus-5-6",
                 messages: list | None = None, system=None, tools=None,
                 exact: bool = False) -> tuple[int, bool]:
    """Return (tokens, is_exact).

    With exact=True, calls client.messages.count_tokens (free endpoint, needs
    credentials). Any failure falls back to the offline estimate, with
    is_exact=False so callers can label the number.
    """
    if messages is None:
        messages = [{"role": "user", "content": text or ""}]
    if exact:
        try:
            from anthropic import Anthropic  # optional dependency
            kwargs = {"model": model, "messages": messages}
            if system is not None:
                kwargs["system"] = system
            if tools is not None:
                kwargs["tools"] = tools
            resp = Anthropic().messages.count_tokens(**kwargs)
            return resp.input_tokens, True
        except Exception:  # no package, no credentials, network: fall back
            pass
    total = 0
    for m in messages:
        total += _estimate_content(m.get("content"))
    if system is not None:
        total += _estimate_content(system)
    return total, False


def _estimate_content(content) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return estimate_tokens(content)
    total = 0
    for block in content:
        if isinstance(block, dict):
            total += estimate_tokens(block.get("text", "") or "")
        else:
            total += estimate_tokens(str(block))
    return total
