"""Content-aware compression for what agents feed models: JSON tool results,
logs, test runner output. A router picks the compressor by content type.

  tabularize_json   lists of similar objects -> one header + CSV rows (lossless)
  sample_rows       very long tables -> head, tail, error rows, outliers (lossy)
  compress_log      repeated lines by template, errors and stack traces kept (lossy)
  compress_tests    passing-test lines collapsed to a count, failures kept (lossy)
  smart_compress    route by content; lossy results get a recall marker
"""
from __future__ import annotations

import csv
import io
import json
import re
import statistics
from collections import Counter, OrderedDict

from . import store
from .tokens import estimate_tokens

_ERRORISH = re.compile(r"\b(error|err|fail(ed|ure)?|fatal|exception|panic|critical|denied|timeout|traceback|"
                       r"refused|unhealthy|crash(ed)?|fixme|xxx|bug)\b|\w+(Error|Exception)\b", re.I)


# --- JSON ---------------------------------------------------------------------

def _scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if _scalar(v):
        return str(v)
    if isinstance(v, list) and all(_scalar(x) for x in v):
        return ";".join(_cell(x) for x in v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _flatten(d: dict, prefix: str = "", depth: int = 0) -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and v and depth < 2:
            out.update(_flatten(v, key + ".", depth + 1))
        else:
            out[key] = v
    return out


def _table(rows: list[dict], max_rows: int | None, lossy_info: list) -> str:
    flat = [_flatten(r) for r in rows]
    keys = list(OrderedDict((k, None) for r in flat for k in r))
    # fields with one value in every row are stated once
    common = {k: flat[0].get(k) for k in keys
              if all(k in r for r in flat) and all(r.get(k) == flat[0].get(k) for r in flat)
              and len(flat) > 2}
    cols = [k for k in keys if k not in common]
    _squeeze_text_columns(flat, cols)
    idx = list(range(len(flat)))
    omitted = 0
    if max_rows and len(flat) > max_rows:
        idx, omitted = sample_rows(flat, cols, max_rows)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for i in idx:
        w.writerow([_cell(flat[i].get(k)) for k in cols])
    head = f"[{len(flat)} rows]{{{','.join(cols)}}}"
    if common:
        head += " same in all rows: " + json.dumps(common, separators=(",", ":"), ensure_ascii=False)
    body = buf.getvalue()
    if omitted:
        body += f"... {omitted} more rows like these omitted\n"
        lossy_info.append(omitted)
    return head + "\n" + body


_REPEAT = re.compile(r"^(.{20,}?)(?:\s*\1)+\s*$", re.S)


def _collapse_repeats(v: str) -> str:
    """'A. B. A. B. A. B.' -> 'A. B. [x3]' (text that repeats itself)."""
    if len(v) > 5000:
        return v
    m = _REPEAT.match(v.strip())
    if not m:
        return v
    unit = m.group(1).strip()
    times = round(len(v.strip()) / len(m.group(1)))
    return f"{unit} [x{times}]" if times > 1 else v


def _squeeze_text_columns(flat: list[dict], cols: list[str]) -> None:
    """Lossless squeezes for long text columns: collapse self-repeating text,
    and replace a long value already shown in an earlier row with a pointer
    to that row (by a unique id column when there is one)."""
    key = next((k for k in cols if all(_scalar(r.get(k)) and r.get(k) is not None for r in flat)
                and len({r.get(k) for r in flat}) == len(flat)
                and max(len(str(r.get(k))) for r in flat) <= 24), None)
    for c in cols:
        vals = [r.get(c) for r in flat]
        if not any(isinstance(v, str) and len(v) >= 40 for v in vals):
            continue
        first: dict = {}
        for i, r in enumerate(flat):
            v = r.get(c)
            if not isinstance(v, str) or len(v) < 40:
                continue
            v = _collapse_repeats(v)
            if v in first:
                j = first[v]
                ref = f"{key}={flat[j][key]}" if key else f"row {j + 1}"
                r[c] = f"<same as {ref}>"
            else:
                first[v] = i
                r[c] = v


def sample_rows(rows: list[dict], cols: list[str], max_rows: int) -> tuple[list[int], int]:
    """Choose which rows to keep: first/last, any row that looks like an
    error, and numeric outliers (beyond 3 standard deviations)."""
    n = len(rows)
    keep = set(range(min(max_rows // 2, n))) | set(range(max(0, n - max_rows // 6), n))
    for i, r in enumerate(rows):
        if any(isinstance(v, str) and _ERRORISH.search(v) for v in r.values()) \
           or any(v is False and re.search(r"ok|success|healthy|valid", k, re.I) for k, v in r.items()) \
           or any(isinstance(v, int) and v >= 400 and re.search(r"status|code", k, re.I) for k, v in r.items()):
            keep.add(i)
    for k in cols:
        vals = [(i, r[k]) for i, r in enumerate(rows) if isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)]
        if len(vals) > 8:
            xs = [v for _, v in vals]
            mu, sd = statistics.fmean(xs), statistics.pstdev(xs)
            if sd:
                keep |= {i for i, v in vals if abs(v - mu) > 3 * sd}
            keep |= {max(vals, key=lambda x: x[1])[0], min(vals, key=lambda x: x[1])[0]}
    idx = sorted(keep)
    return idx, n - len(idx)


def _is_table(v) -> bool:
    if not (isinstance(v, list) and len(v) >= 3 and all(isinstance(x, dict) for x in v)):
        return False
    flat = [_flatten(x) for x in v]
    if not all(all(_scalar(y) or isinstance(y, list) and len(y) <= 5 for y in f.values()) for f in flat):
        return False
    keys = Counter(k for f in flat for k in f)
    shared = sum(1 for c in keys.values() if c >= 0.8 * len(flat))
    return shared >= 0.6 * len(keys)


def _render(v, max_rows, lossy, indent=0) -> str:
    pad = "  " * indent
    if _is_table(v):
        return _table(v, max_rows, lossy).rstrip("\n").replace("\n", "\n" + pad)
    if isinstance(v, dict) and any(_is_table(x) or isinstance(x, (dict, list)) for x in v.values()) and indent < 4:
        lines = []
        for k, x in v.items():
            if _scalar(x):
                lines.append(f"{pad}{k}: {_cell(x)}")
            else:
                lines.append(f"{pad}{k}:\n{pad}  " + _render(x, max_rows, lossy, indent + 1))
        return "\n".join(lines)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def tabularize_json(text: str, max_rows: int | None = None) -> tuple[str, int]:
    """Rewrite JSON whose arrays hold similar objects as header + CSV rows.
    Returns (text, rows_omitted). With max_rows=None nothing is dropped."""
    data = json.loads(text)
    lossy: list[int] = []
    out = _render(data, max_rows, lossy)
    return out + "\n", sum(lossy)


# --- logs ---------------------------------------------------------------------

_VOLATILE = [
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?"), "<ts>"),
    (re.compile(r"\b\d{2}:\d{2}:\d{2}(\.\d+)?\b"), "<time>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", re.I), "<hex>"),
    (re.compile(r"\b\d+(\.\d+)?(ms|s|kb|mb|gb|%)?\b", re.I), "<n>"),
]
_IMPORTANT = re.compile(r"\b(error|fatal|panic|exception|traceback|critical|warn(ing)?|fail(ed|ure)?|"
                        r"killed|oom|segfault|refused|denied|timeout|timed out)\b", re.I)


def _template(line: str) -> str:
    for pat, rep in _VOLATILE:
        line = pat.sub(rep, line)
    return line.strip()


def compress_log(text: str, keep_edges: int = 3, context: int = 15) -> tuple[str, int]:
    """Keep the first/last lines, every important line (errors, warnings,
    stack traces) and the first line of each repeated pattern with a count.
    Returns (text, lines_dropped)."""
    lines = text.split("\n")
    n = len(lines)
    counts = Counter(_template(l) for l in lines if l.strip())
    keep, seen = set(), set()
    for i, l in enumerate(lines):
        if _IMPORTANT.search(l):
            keep.add(i)
            j = i + 1  # keep the stack trace / indented continuation
            while j < n and j - i <= context and lines[j].strip() and (
                    lines[j][:1] in " \t" or lines[j].startswith(("at ", "File ", "Caused by"))
                    or re.match(r"^\w+(Error|Exception)\b", lines[j])):
                keep.add(j)
                j += 1
        t = _template(l)
        if l.strip() and t not in seen:
            seen.add(t)
            keep.add(i)
    # the last lines show where the log ended; keep them unless they only repeat a pattern
    for i in range(max(0, n - keep_edges), n):
        if lines[i].strip() and counts[_template(lines[i])] == 1:
            keep.add(i)
    last = max((i for i in range(n) if lines[i].strip()), default=None)
    if last is not None:
        keep.add(last)  # shows where (and when) the log ends
    out, dropped, shown = [], 0, Counter()
    for i in range(n):
        if i not in keep:
            dropped += 1
            continue
        line, t = lines[i], _template(lines[i])
        if line.strip() and counts[t] > 1 and shown[t] == 0:
            line += f"  [x{counts[t]} similar lines]"
        shown[t] += 1
        out.append(line)
    return "\n".join(out), dropped


# --- test runners -------------------------------------------------------------

_PASS = re.compile(
    r"(\bPASSED\b|^\s*(✓|✔|√)\s|^\s*--- PASS:|^=== (RUN|PAUSE|CONT)\s|^ok\s+\S+\s+[\d.]+s|"
    r"^test .+ \.\.\. ok$|^\s*PASS\s+\S|^\s*\[\s*OK\s*\]|^\s*Running\s+\S+ \(|\bpassed\b.*\(\d+ ?ms\))")


def looks_like_tests(text: str) -> bool:
    return len(re.findall(r"PASSED|FAILED|--- (PASS|FAIL)|✓|✕|\.\.\. ok|test result:|passed|failed", text)) >= 5


def compress_tests(text: str) -> tuple[str, int]:
    """Collapse passing-test lines into one count; keep failures, errors,
    tracebacks and the summary. Returns (text, lines_dropped)."""
    out, run = [], 0
    dropped = 0
    for line in text.split("\n"):
        if _PASS.search(line) and not re.search(r"FAIL|ERROR|panic", line):
            run += 1
            dropped += 1
            continue
        if run:
            out.append(f"[{run} passing test lines omitted]")
            run = 0
        out.append(line)
    if run:
        out.append(f"[{run} passing test lines omitted]")
    return "\n".join(out), dropped


# --- router -------------------------------------------------------------------

def detect_kind(text: str) -> str:
    s = text.strip()
    if s[:1] in "[{":
        try:
            json.loads(s)
            return "json"
        except ValueError:
            pass
    if "```" in text:
        return "text"  # mixed prose and blocks: handled piece by piece
    if looks_like_tests(text):
        return "tests"
    lines = [l for l in text.split("\n") if l.strip()]
    if len(lines) >= 20:
        tmpl = Counter(_template(l) for l in lines)
        stamped = sum(1 for l in lines if _VOLATILE[0][0].search(l) or _VOLATILE[1][0].search(l))
        if stamped > 0.5 * len(lines) or len(tmpl) < 0.6 * len(lines):
            return "log"
    return "text"


def smart_compress(text: str, *, max_rows: int = 60, keep_original: bool = True,
                   min_tokens: int = 200) -> tuple[str, dict]:
    """Route `text` to the right compressor. Lossy results get a recall
    marker (original saved locally). Returns (text, info). Never returns
    something longer than the input."""
    info = {"kind": "skip", "lossy": False}
    if estimate_tokens(text) < min_tokens:
        return text, info
    kind = detect_kind(text)
    info["kind"] = kind
    dropped = 0
    try:
        if kind == "json":
            out, dropped = tabularize_json(text, max_rows=max_rows)
        elif kind == "tests":
            out, dropped = compress_tests(text)
        elif kind == "log":
            out, dropped = compress_log(text)
        else:
            return _fenced(text, max_rows, keep_original, info)
    except Exception:
        return text, {"kind": kind, "lossy": False, "error": True}
    if estimate_tokens(out) >= estimate_tokens(text):
        return text, {"kind": kind, "lossy": False}
    if dropped:
        info["lossy"] = True
        if keep_original:
            out = out.rstrip("\n") + "\n" + store.marker(store.save(text)) + "\n"
    return out, info


_JSON_FENCE = re.compile(r"```json\s*\n(.*?)```", re.S)


def _fenced(text, max_rows, keep_original, info):
    """For prose with ```json blocks or embedded logs: compress each block."""
    lossy = False

    def fix(m):
        nonlocal lossy
        try:
            body, dropped = tabularize_json(m.group(1), max_rows=max_rows)
        except ValueError:
            return m.group(0)
        lossy |= bool(dropped)
        return "```\n" + body + "```"

    out = _JSON_FENCE.sub(fix, text)
    # a long run of log-like lines inside prose (never inside a ``` block)
    parts = re.split(r"(```.*?```|\n\n)", out, flags=re.S)
    for i, p in enumerate(parts):
        if p.startswith("```"):
            continue
        if p.count("\n") >= 20 and detect_kind(p) in ("log", "tests"):
            new, d = (compress_tests(p) if detect_kind(p) == "tests" else compress_log(p))
            if estimate_tokens(new) < estimate_tokens(p):
                parts[i] = new
                lossy |= bool(d)
    out = "".join(parts)
    if estimate_tokens(out) >= estimate_tokens(text):
        return text, info
    info["lossy"] = lossy
    if lossy and keep_original:
        out = out.rstrip("\n") + "\n" + store.marker(store.save(text)) + "\n"
    return out, info
