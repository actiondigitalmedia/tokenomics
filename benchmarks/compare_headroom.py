"""Head-to-head with headroom (pip install headroom-ai) on the agent samples.

Each sample is sent as a tool result inside a short agent conversation, the
way both tools see real traffic. Both outputs are measured with the same
token counter, and checked for the facts a model would need ('needles').

    python3 benchmarks/make_agent_samples.py
    HEADROOM_OFFLINE=1 HEADROOM_BEACON=off python3 benchmarks/compare_headroom.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tokenomics import estimate_tokens
from tokenomics.smart import smart_compress

D = Path(__file__).parent / "agent_samples"
needles = json.loads((D / "needles.json").read_text())

try:
    from headroom import compress as hr_compress
except ImportError:
    hr_compress = None
    print("headroom not installed; showing tokenomics only", file=sys.stderr)


def convo(text):
    return [{"role": "user", "content": "Look into this and tell me what is wrong."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "run", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": text}]},
            {"role": "assistant", "content": "Reading it now."},
            {"role": "user", "content": "Go on."}]


def headroom(text):
    r = hr_compress(convo(text), model="claude-opus-4-8")
    c = r.messages[2]["content"][0]["content"]
    if isinstance(c, list):
        c = "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    return c


rows = []
for name, ns in needles.items():
    text = (D / name).read_text()
    ours, _ = smart_compress(text)
    row = [name, estimate_tokens(text), estimate_tokens(ours), sum(n in ours for n in ns), len(ns)]
    if hr_compress:
        hr = headroom(text)
        row += [estimate_tokens(hr), sum(n in hr for n in ns)]
    rows.append(row)

hdr = "| Sample | Before | tokenomics | facts kept |"
sep = "|---|---:|---:|---:|"
if hr_compress:
    hdr += " headroom | facts kept |"
    sep += "---:|---:|"
print(hdr)
print(sep)
for r in rows:
    pct = lambda a: f"{a:,} ({100 * (r[1] - a) / r[1]:.0f}% less)"
    line = f"| {r[0]} | {r[1]:,} | {pct(r[2])} | {r[3]}/{r[4]} |"
    if hr_compress:
        line += f" {pct(r[5])} | {r[6]}/{r[4]} |"
    print(line)
