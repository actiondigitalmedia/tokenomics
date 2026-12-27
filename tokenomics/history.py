"""Keep conversation history inside a token budget.

Two tools:
  trim_history      drop the oldest exchanges (lossy, free)
  summarize_history replace old exchanges with a short summary (offline
                    extractive by default, or a cheap model if you pass one)

Caching note: every rewrite of old history invalidates the prompt cache from
that point on. Rewrite rarely and in big steps (the `target_ratio` below):
when over budget, shrink to well under it, then append-only until the next
time you cross the budget.
"""
from __future__ import annotations

import re
from typing import Callable

from .tokens import estimate_tokens


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            parts.append(b.get("text", ""))
        elif b.get("type") == "tool_use":
            parts.append(f"[called tool {b.get('name')}]")
        elif b.get("type") == "tool_result":
            c = b.get("content")
            parts.append("[tool result] " + (_text_of(c) if c else ""))
    return "\n".join(parts)


def message_tokens(m: dict, counter=estimate_tokens) -> int:
    return counter(_text_of(m.get("content"))) + 4  # small per-message overhead


def _is_tool_result(m: dict) -> bool:
    c = m.get("content")
    return isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)


def exchanges(messages: list[dict]) -> list[list[dict]]:
    """Group messages into exchanges. An exchange starts at a user message that
    is not a tool result, so tool_use/tool_result pairs never get split."""
    groups: list[list[dict]] = []
    for m in messages:
        if m["role"] == "user" and not _is_tool_result(m) or not groups:
            groups.append([m])
        else:
            groups[-1].append(m)
    return groups


def trim_history(messages: list[dict], budget_tokens: int, *, keep_last: int = 2,
                 target_ratio: float = 0.7, counter=estimate_tokens) -> list[dict]:
    """Drop oldest exchanges until the history fits. When trimming is needed,
    trims down to budget*target_ratio so the next few turns are append-only
    (cache-friendly). Always keeps the last `keep_last` exchanges."""
    total = sum(message_tokens(m, counter) for m in messages)
    if total <= budget_tokens:
        return messages
    target = int(budget_tokens * target_ratio)
    groups = exchanges(messages)
    while len(groups) > keep_last and total > target:
        dropped = groups.pop(0)
        total -= sum(message_tokens(m, counter) for m in dropped)
    return [m for g in groups for m in g]


def extractive_summary(messages: list[dict], max_chars_per_msg: int = 160) -> str:
    """Offline summary: first sentence of each message, labelled by role."""
    lines = []
    for m in messages:
        text = re.sub(r"\s+", " ", _text_of(m.get("content"))).strip()
        if not text:
            continue
        first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        if len(first) > max_chars_per_msg:
            first = first[:max_chars_per_msg].rsplit(" ", 1)[0] + "..."
        lines.append(f"- {m['role']}: {first}")
    return "\n".join(lines)


def claude_summarizer(model: str = "claude-haiku-5-5", max_tokens: int = 1024) -> Callable[[list[dict]], str]:
    """A summarizer that calls a cheap Claude model. Needs the `anthropic`
    package and credentials; costs real money per call. Falls back to the
    extractive summary on refusal or error."""
    def summarize(old: list[dict]) -> str:
        try:
            from anthropic import Anthropic
            transcript = "\n\n".join(f"{m['role'].upper()}: {_text_of(m.get('content'))}" for m in old)
            resp = Anthropic().messages.create(
                model=model,
                max_tokens=max_tokens,
                output_config={"effort": "low"},
                system="You compress chat transcripts. Keep decisions, facts, numbers, names, open "
                       "questions and anything the assistant promised. Drop pleasantries. Plain bullets.",
                messages=[{"role": "user", "content": f"<transcript>\n{transcript}\n</transcript>\n\nSummarize it."}],
            )
            if resp.stop_reason == "refusal":
                return extractive_summary(old)
            return "".join(b.text for b in resp.content if b.type == "text").strip()
        except Exception:
            return extractive_summary(old)
    return summarize


def summarize_history(messages: list[dict], budget_tokens: int, *, keep_last: int = 2,
                      summarizer: Callable[[list[dict]], str] | None = None,
                      counter=estimate_tokens) -> list[dict]:
    """If over budget, fold all but the last `keep_last` exchanges into a
    summary placed at the top of the first kept user message."""
    total = sum(message_tokens(m, counter) for m in messages)
    groups = exchanges(messages)
    if total <= budget_tokens or len(groups) <= keep_last:
        return messages
    old = [m for g in groups[:-keep_last] for m in g]
    kept = [dict(m) for g in groups[-keep_last:] for m in g]
    summary = (summarizer or extractive_summary)(old)
    note = {"type": "text", "text": f"<earlier_conversation_summary>\n{summary}\n</earlier_conversation_summary>"}
    first = kept[0]
    content = first["content"]
    first["content"] = [note] + ([{"type": "text", "text": content}] if isinstance(content, str) else list(content))
    return kept
