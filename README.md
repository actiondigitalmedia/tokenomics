# tokenomics

Python toolkit that shrinks what you send to a model and shows what it saves in dollars.
Python 3.10+, no required dependencies, works offline. Anything that calls a model is optional.

New in v0.2: content-aware compression for agent tool output (JSON tables, logs, test runs),
a recall store so lossy cuts can be undone, `run` to wrap shell commands, and a Claude Code hook.

## Quick start

```
cd tokenomics
python3 -m tokenomics analyze my_prompt.txt                 # before/after tokens and dollars
python3 -m tokenomics analyze my_prompt.txt --compare       # same request priced on every model
python3 -m tokenomics condense my_prompt.txt -o slim.txt    # write the condensed prompt
python3 -m tokenomics condense context.md --query "How long do refunds take?" --budget 2000
python3 -m tokenomics history chat.json --budget 8000 -o chat_slim.json
python3 -m tokenomics lint system_prompt.txt                # find things that break caching
python3 -m tokenomics run -- pytest -v                      # run a command, compressed output, same exit code
python3 -m tokenomics recall 3f2a9c1b7e10                   # get back the original of a lossy cut
python3 -m tokenomics prices
python3 bench.py                                            # re-measure the table below
python3 -m pytest -q tests
```

Useful `analyze` options: `--model claude-sonnet-5-6`, `--requests 50000`, `--output-tokens 800`,
`--mode safe` (lossless steps only; default is `smart`), `--steps whitespace,json` (pick steps),
`--exact` (see below).

## Use it inside Claude Code

`hooks/claude_code_compress.py` is a PostToolUse hook. It compresses large Bash and MCP tool
output before Claude reads it, leaves small output alone, and never blocks a tool: on any error
Claude gets the original. Add to `.claude/settings.json` (fix the path):

```json
{"hooks": {"PostToolUse": [{"matcher": "Bash|mcp__.*",
  "hooks": [{"type": "command", "command": "python3 /path/to/tokenomics/hooks/claude_code_compress.py"}]}]}}
```

Lossy cuts end with `[full text: tokenomics recall <id>]`, so Claude can fetch the full output
with one command when it needs it. Set `TOKENOMICS_MIN_TOKENS` to change the size threshold (400).

## What it does

| Piece | File | Lossless? |
|---|---|---|
| Token estimate and exact count | `tokenomics/tokens.py` | n/a |
| Cost per model: input, output, cache reads/writes, batch, US-only routing, Haiku 5.5 long-prompt tier | `tokenomics/pricing.py` + `prices.json` | n/a |
| Whitespace cleanup (code blocks left alone) | `condense.py` `normalize_whitespace` | yes |
| HTML to text, cookie/newsletter/footer lines, tracking params in URLs, decoration lines | `condense.py` `strip_boilerplate` | content kept |
| Compact JSON | `condense.py` `minify_json` | yes |
| JSON lists of similar objects -> one header + CSV rows; constant fields stated once; repeated long text points back to the first copy | `smart.py` `tabularize_json` | yes |
| Very long tables: keep head, tail, error rows, outliers, extremes | `smart.py` `sample_rows` | **lossy**, recallable |
| Logs: one line per repeating pattern with a count; every error, warning and stack trace kept | `smart.py` `compress_log` | **lossy**, recallable |
| Test runs (pytest, jest, go, cargo): passing lines collapsed to a count, failures kept | `smart.py` `compress_tests` | **lossy**, recallable |
| Router that picks the compressor by content type | `smart.py` `smart_compress` | never returns more than it got |
| Terse-answer note for the system prompt (output costs 5x input) | `caching.py` `TERSE_NOTE`, `terse=True` | n/a |
| Collapse repeated log lines | `condense.py` `dedup_lines` | yes (keeps a count) |
| Drop exact and near-duplicate paragraphs (one-word edits) | `condense.py` `dedup_chunks` | near-lossless |
| Keep only chunks relevant to a question, within a token budget (BM25) | `condense.py` `select_relevant` | **lossy** |
| Trim old turns / fold them into a summary | `history.py` | **lossy** |
| Lay out requests for prompt caching; price caching; build batch requests | `caching.py` | n/a |

In code:

```python
from tokenomics import condense, Prices, Usage, build_cached_request
slim, report = condense(text)                        # safe steps
print(report.before, report.after, report.steps)
Prices().cost("claude-opus-5-6", Usage(input=report.after, output=500))
req = build_cached_request(model="claude-opus-5-6", system=SYSTEM, static_context=DOCS,
                           messages=[{"role": "user", "content": question}])
# client.messages.create(**req)
```

## Measured savings

From `python3 bench.py` (samples come from `samples/make_samples.py` and
`benchmarks/make_agent_samples.py`, all synthetic). Claude Opus 5.6, 1,000 requests,
300 output tokens each, smart mode, **token counts are offline estimates**.

| Sample | Tokens before | After | Saved | Cost before | After |
|---|---:|---:|---:|---:|---:|
| Scraped help page (HTML) | 1,143 | 420 | 63% | $10.57 | $7.68 |
| RAG context with duplicate chunks | 726 | 341 | 53% | $8.90 | $7.36 |
| RAG context, only chunks relevant to the question | 726 | 96 | 87% | $8.90 | $6.38 |
| Pretty JSON tool output + noisy log | 5,406 | 731 | 86% | $27.62 | $8.92 |
| Code search, 100 JSON results | 10,535 | 1,728 | 84% | $48.14 | $12.91 |
| Incident log, 423 lines | 15,816 | 331 | 98% | $69.26 | $7.32 |
| pytest -v, 312 tests, 2 failing | 6,866 | 640 | 91% | $33.46 | $8.56 |
| GitHub issue list, 40 issues (JSON) | 8,875 | 1,700 | 81% | $41.50 | $12.80 |
| 25-message chat, offline summary of old turns | 2,029 | 533 | 74% | $14.12 | $8.13 |

Caching a 20,000-token shared prefix over 1,000 requests: $86.80 -> $10.90 (87% saved);
with the batch API on top: $5.45.

## How it compares (December 2026)

Head to head with [headroom](https://github.com/headroomlabs-ai/headroom) 0.46.0 on the same
agent samples, each sent as a tool result, both measured with the same counter, and checked for
the facts a model needs (`benchmarks/compare_headroom.py`). headroom ran offline, so its
downloadable ML text model was not used; its README reports 21-57% on real agent sessions.

| Sample | Before | tokenomics | headroom | Facts kept (both) |
|---|---:|---:|---:|---:|
| Code search, 100 results | 10,535 | 1,772 (83% less) | 4,963 (53% less) | all |
| Same, lossless (no rows dropped) | 10,535 | 3,966 (62% less) | 4,963 (53% less) | all |
| Incident log | 15,816 | 335 (98% less) | 853 (95% less) | all |
| pytest -v output | 6,866 | 642 (91% less) | 6,866 (no change) | all |
| GitHub issue list | 8,875 | 1,700 (81% less) | 2,690 (70% less) | all |

[rtk](https://github.com/rtk-ai/rtk) wasn't run (installs a native binary); it rewrites 100+ shell
commands and reports 60-90% less command output on its own demos.

Feature check:

| | tokenomics | headroom | rtk |
|---|---|---|---|
| JSON / log / test-output compression | yes | yes | yes (per command) |
| Undo a lossy cut | `recall` | `headroom_retrieve` (MCP) | `rtk recall` |
| Claude Code integration | PostToolUse hook | `headroom wrap` | PreToolUse hook |
| Other agents (Cursor, Codex, Aider...) | no | 17+ | 18 |
| API proxy for any language | no | yes | yes (pro) |
| ML text compression, AST code compression, images | no | yes | no |
| Cost in dollars per model, caching and batch math | **yes** | partial | dashboard |
| History trimming / summary, relevance selection for RAG | **yes** | memory features | no |
| Dependencies | none | Python + Rust core | Rust binary |
| Licence | yours | Apache-2.0 | Apache-2.0 + BUSL engine |

Where they are ahead: breadth of integrations, a proxy, ML text compression, speed, and real-world
validation by thousands of users. Our numbers are on synthetic samples and need checking on real
traffic. No code from either project is used here.

Output tokens cost 5x input on every Claude model, so dollar savings are smaller than token
savings when outputs are long. Asking for shorter answers is often the cheapest lever of all.

## Where the biggest savings are, in order

1. **Prompt caching** for anything repeated (system prompt, tools, docs, conversation so far).
   Reads cost 0.05x input on Opus/Sonnet 5.5-5.6. Keep stable content first, put dates, ids and
   the user's question after the breakpoint, and check `usage.cache_read_input_tokens` > 0.
   Prefixes under the model's minimum (512 tokens on current models) silently don't cache.
2. **Batch API** for work nobody waits on: 50% off every token, stacks with caching.
3. **Condense the context** (this toolkit): boilerplate, duplicates, pretty JSON, irrelevant chunks.
4. **History**: rewriting old turns breaks the cache from that point, so `trim_history` shrinks to
   70% of the budget in one step and then lets the conversation grow append-only again.
5. **Model and effort**: price the same request on each model with `--compare`, but judge cost per
   finished task, not per request. A cheaper model that needs retries isn't cheaper.

## Token counts: estimate vs exact

By default counts come from an offline heuristic, fine for before/after comparisons, not for
billing. For exact Claude counts, install the SDK and sign in, then pass `--exact`
(`count_tokens` is a free endpoint):

```
pip install anthropic
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python3 -m tokenomics analyze my_prompt.txt --exact
python3 bench.py --exact
```

Don't use OpenAI's `tiktoken` for Claude; it undercounts.

## Optional model-based summary

`history.py` has `claude_summarizer("claude-haiku-5-5")`, used by
`python3 -m tokenomics history chat.json --budget 8000 --model-summary claude-haiku-5-5`.
It calls the API (real cost, small at Haiku 5.5's $0.10/$0.50 per million tokens) and falls back
to the offline summary on error or refusal. Not run while building this, since no key was available.

## Prices

`prices.json` holds Claude API prices in USD per million tokens, checked against
https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-27. Edit it when prices change.
To price another provider's model, add an entry with the same keys (`input`, `output`,
`cache_read`, `cache_write_5m`, `cache_write_1h`, `min_cache_prefix`); for providers without
cache writes, set the write prices equal to `input`.
