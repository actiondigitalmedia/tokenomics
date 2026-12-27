"""Command line: python -m tokenomics <command> ...

  analyze FILE     before/after tokens and dollars for one prompt file
  condense FILE    write the condensed prompt (-o OUT, default stdout)
  history FILE     trim or summarize a JSON list of messages to a budget
  prices           list models and prices from prices.json
  lint FILE        find things that would break prompt caching
  run -- CMD       run a shell command and print its output compressed
  recall ID        print the original of something compressed lossily
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .caching import cache_savings, find_cache_breakers
from .condense import SAFE_STEPS, SMART_STEPS, condense
from .history import message_tokens, summarize_history, trim_history
from .pricing import Prices, Usage
from .tokens import count_tokens, estimate_tokens


def _counter(args):
    if not getattr(args, "exact", False):
        return estimate_tokens, False
    tokens, exact = count_tokens("probe", model=args.model, exact=True)
    if not exact:
        print("note: exact counting unavailable (needs `pip install anthropic` and "
              "credentials); using the offline estimate", file=sys.stderr)
        return estimate_tokens, False
    return (lambda t: count_tokens(t, model=args.model, exact=True)[0]), True


def _money(x: float) -> str:
    return f"${x:,.4f}" if x < 1 else f"${x:,.2f}"


def _condense(args, text):
    steps = args.steps.split(",") if args.steps else (SAFE_STEPS if args.mode == "safe" else SMART_STEPS)
    counter, exact = _counter(args)
    out, rep = condense(text, steps, query=args.query, budget_tokens=args.budget,
                        keep_first=args.keep_first, keep_last=args.keep_last, counter=counter)
    return out, rep, exact


def cmd_analyze(args):
    prices = Prices(args.prices)
    text = Path(args.file).read_text(encoding="utf-8", errors="replace")
    out, rep, exact = _condense(args, text)
    label = "exact" if exact else "estimated"
    print(f"File: {args.file}   model: {args.model}   tokens: {label}")
    print(f"Prompt tokens: {rep.before:,} -> {rep.after:,}  (saved {rep.saved:,}, {rep.pct:.1f}%)")
    for name, saved in rep.steps:
        if saved:
            print(f"  {name:<13} -{saved:,}")
    n, o = args.requests, args.output_tokens
    before = prices.cost(args.model, Usage(input=rep.before, output=o))
    after = prices.cost(args.model, Usage(input=rep.after, output=o))
    print(f"\nPer request ({o:,} output tokens assumed): {_money(before)} -> {_money(after)}")
    print(f"Over {n:,} requests: {_money(before * n)} -> {_money(after * n)}  "
          f"(saves {_money((before - after) * n)})")
    cs = cache_savings(prices, args.model, prefix_tokens=rep.after, variable_tokens=args.variable_tokens,
                       output_tokens=o, n_requests=n)
    if cs["note"]:
        print(f"Caching: {cs['note']}")
    else:
        print(f"+ prompt caching (prompt as a shared prefix, {args.variable_tokens} varying tokens per call): "
              f"{_money(cs['cached'])}  ({cs['pct']:.0f}% below uncached condensed)")
    print(f"+ batch API (50% off, async): {_money(cs['cached'] * prices.batch_discount)}")
    if args.compare:
        print("\nSame condensed request on each model:")
        for m, c in prices.compare(Usage(input=rep.after, output=o)):
            print(f"  {m:<20} {_money(c)} per request")
    warn = find_cache_breakers(out)
    if warn:
        print(f"\n{len(warn)} date/id-like strings found; if they change per request, keep them out of "
              f"the cached prefix (run `lint` to list them)")


def cmd_condense(args):
    text = Path(args.file).read_text(encoding="utf-8", errors="replace")
    out, rep, exact = _condense(args, text)
    if args.output and args.output != "-":
        Path(args.output).write_text(out, encoding="utf-8")
    else:
        sys.stdout.write(out)
    print(f"{rep.before:,} -> {rep.after:,} tokens ({rep.pct:.1f}% saved, "
          f"{'exact' if exact else 'estimated'})", file=sys.stderr)


def cmd_history(args):
    messages = json.loads(Path(args.file).read_text())
    before = sum(message_tokens(m) for m in messages)
    if args.mode == "trim":
        new = trim_history(messages, args.budget, keep_last=args.keep_last)
    else:
        summarizer = None
        if args.model_summary:
            from .history import claude_summarizer
            summarizer = claude_summarizer(args.model_summary)
        new = summarize_history(messages, args.budget, keep_last=args.keep_last, summarizer=summarizer)
    after = sum(message_tokens(m) for m in new)
    if args.output:
        Path(args.output).write_text(json.dumps(new, indent=1, ensure_ascii=False))
    print(f"{len(messages)} messages, ~{before:,} tokens -> {len(new)} messages, ~{after:,} tokens "
          f"({100 * (before - after) / before if before else 0:.1f}% saved, estimated)")


def cmd_prices(args):
    p = Prices(args.prices)
    print(f"{'model':<20}{'input':>8}{'output':>8}{'cache rd':>10}{'write5m':>9}  (USD / 1M tokens)")
    for m, r in p.models.items():
        print(f"{m:<20}{r['input']:>8}{r['output']:>8}{r['cache_read']:>10}{r['cache_write_5m']:>9}")


def cmd_run(args):
    import subprocess
    from .smart import smart_compress
    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not cmd:
        sys.exit("usage: tokenomics run -- <command> [args...]")
    p = subprocess.run(" ".join(cmd) if len(cmd) == 1 else cmd, shell=len(cmd) == 1,
                       capture_output=True, text=True, errors="replace")
    for stream, text in ((sys.stdout, p.stdout), (sys.stderr, p.stderr)):
        out, _ = smart_compress(text, min_tokens=args.min_tokens) if text else (text, None)
        stream.write(out)
    sys.exit(p.returncode)


def cmd_recall(args):
    from .store import recall
    sys.stdout.write(recall(args.id))


def cmd_lint(args):
    hits = find_cache_breakers(Path(args.file).read_text(encoding="utf-8", errors="replace"))
    print("\n".join(hits) if hits else "No obvious cache breakers found.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tokenomics", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prices", help="path to prices.json")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def condense_opts(p):
        p.add_argument("file")
        p.add_argument("--model", default="claude-opus-5-6")
        p.add_argument("--mode", choices=["smart", "safe"], default="smart",
                       help="smart: content-aware, originals kept for recall; safe: lossless steps only")
        p.add_argument("--steps", help=f"comma list overriding --mode (safe = {','.join(SAFE_STEPS)})")
        p.add_argument("--query", help="keep only chunks relevant to this question (lossy)")
        p.add_argument("--budget", type=int, help="token budget for --query selection")
        p.add_argument("--keep-first", type=int, default=1, help="leading chunks always kept with --query")
        p.add_argument("--keep-last", type=int, default=1, help="trailing chunks always kept with --query")
        p.add_argument("--exact", action="store_true", help="count with Anthropic's endpoint")

    a = sub.add_parser("analyze"); condense_opts(a)
    a.add_argument("--output-tokens", type=int, default=500)
    a.add_argument("--requests", type=int, default=1000)
    a.add_argument("--variable-tokens", type=int, default=200, help="per-call tokens outside the cached prefix")
    a.add_argument("--compare", action="store_true", help="price the request on every model")
    a.set_defaults(fn=cmd_analyze)

    c = sub.add_parser("condense"); condense_opts(c)
    c.add_argument("-o", "--output")
    c.set_defaults(fn=cmd_condense)

    h = sub.add_parser("history")
    h.add_argument("file", help="JSON list of {role, content} messages")
    h.add_argument("--budget", type=int, required=True)
    h.add_argument("--mode", choices=["trim", "summarize"], default="summarize")
    h.add_argument("--keep-last", type=int, default=2)
    h.add_argument("--model-summary", help="summarize with this model (costs money), e.g. claude-haiku-5-5")
    h.add_argument("-o", "--output")
    h.set_defaults(fn=cmd_history)

    r = sub.add_parser("run", help="run a command, compress its output, keep its exit code")
    r.add_argument("--min-tokens", type=int, default=200, help="leave shorter output untouched")
    r.add_argument("command", nargs=argparse.REMAINDER)
    r.set_defaults(fn=cmd_run)
    rc = sub.add_parser("recall"); rc.add_argument("id"); rc.set_defaults(fn=cmd_recall)

    p = sub.add_parser("prices"); p.set_defaults(fn=cmd_prices)
    l = sub.add_parser("lint"); l.add_argument("file"); l.set_defaults(fn=cmd_lint)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
