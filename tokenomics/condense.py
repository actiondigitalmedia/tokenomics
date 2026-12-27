"""Lossless-ish and lossy condensers for prompt text and context.

Each step is a plain function str -> str so you can use them one at a time.
`condense()` chains them and reports tokens saved per step.

Safe (meaning-preserving) steps run by default:
  whitespace, boilerplate, json, dedup_lines, dedup_chunks
Lossy steps run only when asked:
  relevant (keep chunks most related to a query, within a token budget)
"""
from __future__ import annotations

import html
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from .tokens import estimate_tokens

_FENCE = re.compile(r"(```.*?```)", re.S)


def _outside_code(text: str, fn) -> str:
    """Apply fn only to text outside ``` fenced code blocks."""
    parts = _FENCE.split(text)
    return "".join(p if p.startswith("```") else fn(p) for p in parts)


# --- whitespace -----------------------------------------------------------

def normalize_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)            # trailing spaces
    def prose(p: str) -> str:
        p = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", p)    # inner space runs
        return re.sub(r"\n{3,}", "\n\n", p)              # blank-line runs
    return _outside_code(text, prose).strip() + "\n"


# --- boilerplate ----------------------------------------------------------

DEFAULT_BOILERPLATE = [
    r"^\s*(accept|reject) (all )?cookies.*$",
    r"^.*we use cookies.*$",
    r"^\s*(©|\(c\)|copyright).*all rights reserved.*$",
    r"^\s*subscribe to (our|the) newsletter.*$",
    r"^\s*(share|follow us) on (twitter|x|facebook|linkedin).*$",
    r"^\s*(skip to (main )?content|back to top|toggle navigation)\s*$",
    r"^\s*(advertisement|sponsored)\s*$",
]
_TAGS_DROP = re.compile(r"<(script|style|noscript|svg|nav|footer|header)\b.*?</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_URL = re.compile(r"https?://[^\s)\]>\"']+")
_TRACK_KEYS = re.compile(r"^(utm_\w+|fbclid|gclid|mc_eid|mc_cid|ref|ref_src)$", re.I)


def strip_tracking(url: str) -> str:
    """Drop analytics query parameters (utm_*, fbclid, gclid, ...) from a URL."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit(url)
    if not parts.query:
        return url
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACK_KEYS.match(k)]
    return urlunsplit(parts._replace(query=urlencode(q)))


def looks_like_html(text: str) -> bool:
    return len(re.findall(r"</?(div|p|span|a|li|td|br|html|body)\b", text, re.I)) >= 5


def strip_html(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = _TAGS_DROP.sub("", text)
    text = re.sub(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
                  lambda m: f"[{m.group(2)}]({html.unescape(m.group(1))})" if m.group(1).startswith("http") else m.group(2),
                  text, flags=re.I | re.S)
    text = re.sub(r"<(br|/p|/div|/li|/h\d|/tr)\b[^>]*>", "\n", text, flags=re.I)
    text = _TAG.sub("", text)
    return html.unescape(text)


def strip_boilerplate(text: str, patterns: list[str] | None = None) -> str:
    if looks_like_html(text):
        text = strip_html(text)
    def clean(p: str) -> str:
        p = re.sub(r"<!--.*?-->", "", p, flags=re.S)
        p = re.sub(r"!\[([^\]]*)\]\([^)]*\)", lambda m: f"[image: {m.group(1)}]" if m.group(1) else "", p)
        p = _URL.sub(lambda m: strip_tracking(m.group(0)), p)
        p = re.sub(r"^\s*([-=*_~#])\1{4,}\s*$", "", p, flags=re.M)  # decoration lines
        for pat in patterns if patterns is not None else DEFAULT_BOILERPLATE:
            p = re.sub(pat, "", p, flags=re.I | re.M)
        return p
    return _outside_code(text, clean)


# --- json -----------------------------------------------------------------

def minify_json(text: str) -> str:
    """Re-serialize JSON compactly: whole-text JSON or ```json fenced blocks."""
    stripped = text.strip()
    if stripped[:1] in "[{":
        try:
            return json.dumps(json.loads(stripped), separators=(",", ":"), ensure_ascii=False) + "\n"
        except ValueError:
            pass
    def fix(m):
        try:
            body = json.dumps(json.loads(m.group(2)), separators=(",", ":"), ensure_ascii=False)
            return f"```{m.group(1)}\n{body}\n```"
        except ValueError:
            return m.group(0)
    return re.sub(r"```(json)\s*\n(.*?)```", fix, text, flags=re.S)


# --- dedup ----------------------------------------------------------------

def dedup_lines(text: str, min_run: int = 3) -> str:
    """Collapse runs of identical consecutive lines (logs, tables of blanks)."""
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        j = i
        while j + 1 < len(lines) and lines[j + 1] == lines[i]:
            j += 1
        run = j - i + 1
        if run >= min_run and lines[i].strip():
            out.append(f"{lines[i]}  [repeated {run}x]")
        else:
            out.extend(lines[i:j + 1])
        i = j + 1
    return "\n".join(out)


def split_chunks(text: str) -> list[str]:
    """Paragraph chunks; fenced code blocks stay whole."""
    chunks = []
    for part in _FENCE.split(text):
        if part.startswith("```"):
            chunks.append(part)
        else:
            chunks.extend(c for c in re.split(r"\n\s*\n", part) if c.strip())
    return chunks


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


def _shingles(s: str, k: int = 3) -> set:
    w = _words(s)
    return {tuple(w[i:i + k]) for i in range(max(1, len(w) - k + 1))}


def dedup_chunks(text: str, threshold: float = 0.9, min_words: int = 6) -> str:
    """Drop paragraphs that repeat an earlier one exactly or nearly. "Nearly"
    means the word sequences match at >= `threshold` (difflib ratio), so a
    one-word edit of a long paragraph is a duplicate but a chunk that adds a
    sentence of new facts is not. First copy wins. Raise threshold toward 1.0
    to be more conservative."""
    from difflib import SequenceMatcher
    kept, seen_exact, seen = [], set(), []  # seen: (shingles, words)
    for chunk in split_chunks(text):
        words = _words(chunk)
        key = " ".join(words)
        if key and key in seen_exact:
            continue
        if len(words) >= min_words:
            sh = _shingles(chunk)
            if any(len(sh & osh) / len(sh | osh) > 0.2  # cheap prefilter
                   and SequenceMatcher(None, words, ow, autojunk=False).ratio() >= threshold
                   for osh, ow in seen):
                continue
            seen.append((sh, words))
        if key:
            seen_exact.add(key)
        kept.append(chunk.strip("\n"))
    return "\n\n".join(kept) + "\n"


# --- relevance (lossy) ----------------------------------------------------

_STOP = set("a an the and or of to in on for is are was were be been it this that with as at by from"
            " what which who how why when where do does did can could should would i you we they".split())


def bm25_scores(query: str, chunks: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    docs = [[w for w in _words(c) if w not in _STOP] for c in chunks]
    q = [w for w in _words(query) if w not in _STOP]
    if not docs or not q:
        return [0.0] * len(chunks)
    avg = sum(map(len, docs)) / len(docs) or 1
    df = Counter(w for d in docs for w in set(d))
    n = len(docs)
    scores = []
    for d in docs:
        tf, s = Counter(d), 0.0
        for w in q:
            if tf[w]:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * len(d) / avg))
        scores.append(s)
    return scores


def select_relevant(text: str, query: str, budget_tokens: int,
                    keep_first: int = 0, keep_last: int = 0) -> str:
    """Keep the chunks most relevant to `query` that fit in `budget_tokens`,
    in their original order. The first `keep_first` chunks (instructions) and
    last `keep_last` chunks (the question) always stay."""
    chunks = split_chunks(text)
    scores = bm25_scores(query, chunks)
    must = set(range(min(keep_first, len(chunks))))
    must |= set(range(max(0, len(chunks) - keep_last), len(chunks)))
    used = sum(estimate_tokens(chunks[i]) for i in must)
    chosen = set(must)
    for i in sorted(range(len(chunks)), key=lambda i: -scores[i]):
        if i in chosen or scores[i] <= 0:
            continue
        t = estimate_tokens(chunks[i])
        if used + t <= budget_tokens:
            chosen.add(i)
            used += t
    return "\n\n".join(chunks[i].strip("\n") for i in sorted(chosen)) + "\n"


# --- pipeline -------------------------------------------------------------

def smart(text: str) -> str:
    """Content-aware step (JSON tables, logs, test output). See smart.py."""
    from .smart import smart_compress
    return smart_compress(text)[0]


SAFE_STEPS = ["whitespace", "boilerplate", "json", "dedup_lines", "dedup_chunks"]
SMART_STEPS = ["whitespace", "boilerplate", "smart", "json", "dedup_lines", "dedup_chunks"]
_FUNCS = {
    "smart": smart,
    "whitespace": normalize_whitespace,
    "boilerplate": strip_boilerplate,
    "json": minify_json,
    "dedup_lines": dedup_lines,
    "dedup_chunks": dedup_chunks,
}


@dataclass
class CondenseReport:
    before: int
    after: int
    steps: list[tuple[str, int]] = field(default_factory=list)  # (step, tokens saved)

    @property
    def saved(self) -> int:
        return self.before - self.after

    @property
    def pct(self) -> float:
        return 100.0 * self.saved / self.before if self.before else 0.0


def condense(text: str, steps: list[str] | None = None, *, query: str | None = None,
             budget_tokens: int | None = None, keep_first: int = 1,
             keep_last: int = 1, counter=estimate_tokens) -> tuple[str, CondenseReport]:
    """Run the safe steps, then (if query and budget are given) relevance
    selection. Returns (new_text, report). Token counts use `counter`."""
    steps = list(SAFE_STEPS if steps is None else steps)
    if query and budget_tokens and "relevant" not in steps:
        steps.append("relevant")
    before = cur_tokens = counter(text)
    report = CondenseReport(before=before, after=before)
    for name in steps:
        if name == "relevant":
            if not (query and budget_tokens):
                raise ValueError("'relevant' needs query and budget_tokens")
            new = select_relevant(text, query, budget_tokens, keep_first=keep_first, keep_last=keep_last)
        else:
            new = _FUNCS[name](text)
        t = counter(new)
        report.steps.append((name, cur_tokens - t))
        text, cur_tokens = new, t
    report.after = cur_tokens
    return text, report
