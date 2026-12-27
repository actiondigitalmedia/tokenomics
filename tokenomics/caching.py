"""Prompt-caching helpers: structure requests so the stable part caches,
spot things that silently break the cache, and price the savings."""
from __future__ import annotations

import json
import re

from .pricing import Prices, Usage

_BREAKERS = [
    (r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", "timestamp"),
    (r"\b(today is|current (date|time)|as of now)\b", "'today/current time' phrase"),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "UUID"),
    (r"\b1[6-9]\d{8}\b", "unix timestamp"),
    (r"\b(request|session|trace)[_ -]?id\s*[:=]", "per-request id"),
]


def find_cache_breakers(text: str) -> list[str]:
    """Warn about volatile content that would change the cached prefix on
    every request. Move these after the last cache breakpoint."""
    hits = []
    for pat, label in _BREAKERS:
        for m in re.finditer(pat, text, re.I):
            line = text.count("\n", 0, m.start()) + 1
            hits.append(f"line {line}: {label}: {m.group(0)!r}")
    return hits


TERSE_NOTE = ("Be concise. Answer directly without restating the question, preamble or a closing summary. "
              "Keep code, file paths, commands, numbers and error messages exact and complete.")


def build_cached_request(*, model: str, system: str, static_context: str | None = None,
                         tools: list[dict] | None = None, messages: list[dict],
                         max_tokens: int = 16000, ttl: str = "5m", auto_tail: bool = True,
                         terse: bool = False) -> dict:
    """Return kwargs for client.messages.create() laid out for caching:

      tools (sorted by name, so the order never changes)
      -> system prompt
      -> static context (docs, examples)   <- explicit breakpoint here
      -> messages                          <- automatic breakpoint follows the tail

    Keep anything that changes per request (dates, ids, the user's question)
    in `messages`, never in `system` or `static_context`.
    """
    cc = {"type": "ephemeral"} if ttl == "5m" else {"type": "ephemeral", "ttl": ttl}
    if terse:  # output tokens cost 5x input on Claude models
        system = system.rstrip() + "\n\n" + TERSE_NOTE
    blocks = [{"type": "text", "text": system}]
    if static_context:
        blocks.append({"type": "text", "text": static_context})
    blocks[-1]["cache_control"] = cc
    req = {"model": model, "max_tokens": max_tokens, "system": blocks, "messages": messages}
    if tools:
        req["tools"] = sorted(tools, key=lambda t: t.get("name", ""))
        # tools render before system, so the system breakpoint covers them too
    if auto_tail:
        req["cache_control"] = dict(cc)
    return req


def cache_savings(prices: Prices, model: str, *, prefix_tokens: int, variable_tokens: int,
                  output_tokens: int, n_requests: int, ttl: str = "5m") -> dict:
    """Cost of n requests that share a prefix, with and without caching.
    Assumes requests arrive within the TTL of each other (one write, then reads)."""
    r = prices.models[model]
    if prefix_tokens < r.get("min_cache_prefix", 1024):
        note = f"prefix {prefix_tokens} < {r.get('min_cache_prefix')} tokens: {model} won't cache it"
        cached_first = cached_rest = Usage(input=prefix_tokens + variable_tokens, output=output_tokens)
    else:
        note = ""
        w = {"cache_write_5m": prefix_tokens} if ttl == "5m" else {"cache_write_1h": prefix_tokens}
        cached_first = Usage(input=variable_tokens, output=output_tokens, **w)
        cached_rest = Usage(input=variable_tokens, output=output_tokens, cache_read=prefix_tokens)
    plain = prices.cost(model, Usage(input=prefix_tokens + variable_tokens, output=output_tokens)) * n_requests
    cached = prices.cost(model, cached_first) + prices.cost(model, cached_rest) * max(0, n_requests - 1)
    return {"uncached": plain, "cached": cached, "saved": plain - cached,
            "pct": 100 * (plain - cached) / plain if plain else 0.0, "note": note}


def make_batch_requests(prompts: dict[str, str], *, model: str, system: str | None = None,
                        max_tokens: int = 16000) -> list[dict]:
    """Requests for client.messages.batches.create(requests=...). Batch runs
    asynchronously (results within 24h) at 50% off every token, and the
    discount stacks with caching. Results come back in any order: key them
    by custom_id."""
    reqs = []
    for cid, prompt in prompts.items():
        params = {"model": model, "max_tokens": max_tokens,
                  "messages": [{"role": "user", "content": prompt}]}
        if system:
            params["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        reqs.append({"custom_id": cid, "params": params})
    return reqs
