"""Measure savings on the sample prompts and print a Markdown table.

    python3 bench.py            # offline estimates
    python3 bench.py --exact    # Anthropic's count_tokens (needs credentials; free endpoint)
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from tokenomics import Prices, Usage, cache_savings, condense, count_tokens, estimate_tokens, summarize_history
from tokenomics.condense import SMART_STEPS
from tokenomics.history import message_tokens

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="claude-opus-5-6")
ap.add_argument("--exact", action="store_true")
ap.add_argument("--requests", type=int, default=1000)
ap.add_argument("--output-tokens", type=int, default=300)
args = ap.parse_args()

counter = estimate_tokens
if args.exact:
    if count_tokens("probe", model=args.model, exact=True)[1]:
        counter = lambda t: count_tokens(t, model=args.model, exact=True)[0]
    else:
        print("exact counting unavailable, using estimates", file=sys.stderr)

prices = Prices()
S = ROOT / "samples"
cases = [
    ("Scraped help page (HTML)", S / "scraped_page.html", {}),
    ("RAG context with duplicate chunks", S / "rag_context.md", {}),
    ("RAG context, only chunks relevant to the question", S / "rag_context.md",
     {"query": "How long do refunds take to arrive?", "budget_tokens": 150}),
    ("Pretty JSON tool output + noisy log", S / "tool_output.md", {}),
]
A = ROOT / "benchmarks" / "agent_samples"
if A.exists():
    cases += [("Code search, 100 JSON results", A / "code_search.json", {}),
              ("Incident log, 423 lines", A / "incident.log", {}),
              ("pytest -v, 312 tests, 2 failing", A / "pytest_verbose.txt", {}),
              ("GitHub issue list, 40 issues (JSON)", A / "issues.json", {})]
rows = []
for name, path, kw in cases:
    _, rep = condense(path.read_text(), SMART_STEPS, counter=counter, **kw)
    rows.append((name, rep.before, rep.after))

msgs = json.loads((S / "chat_history.json").read_text())
new = summarize_history(msgs, budget_tokens=600, keep_last=2)
b = sum(message_tokens(m, counter) for m in msgs)
a = sum(message_tokens(m, counter) for m in new)
rows.append(("25-message chat, offline summary of old turns", b, a))

kind = "exact" if counter is not estimate_tokens else "estimated"
print(f"Model {args.model}, {args.requests:,} requests, {args.output_tokens} output tokens each, tokens {kind}.\n")
print("| Sample | Tokens before | After | Saved | Cost before | After |")
print("|---|---:|---:|---:|---:|---:|")
for name, before, after in rows:
    cb = prices.cost(args.model, Usage(input=before, output=args.output_tokens)) * args.requests
    ca = prices.cost(args.model, Usage(input=after, output=args.output_tokens)) * args.requests
    print(f"| {name} | {before:,} | {after:,} | {100 * (before - after) / before:.0f}% | ${cb:,.2f} | ${ca:,.2f} |")

cs = cache_savings(prices, args.model, prefix_tokens=20_000, variable_tokens=200,
                   output_tokens=args.output_tokens, n_requests=args.requests)
print(f"\nCaching a 20,000-token shared prefix over {args.requests:,} requests: "
      f"${cs['uncached']:,.2f} -> ${cs['cached']:,.2f} ({cs['pct']:.0f}% saved); "
      f"with the batch API on top: ${cs['cached'] * prices.batch_discount:,.2f}.")
