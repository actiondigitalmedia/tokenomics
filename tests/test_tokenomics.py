import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenomics import (Prices, Usage, build_cached_request, cache_savings, condense,
                        count_tokens, estimate_tokens, find_cache_breakers,
                        summarize_history, trim_history)
from tokenomics.condense import (dedup_chunks, dedup_lines, minify_json, normalize_whitespace,
                                 select_relevant, strip_boilerplate)
from tokenomics.history import exchanges


def test_estimate_is_monotonic_and_zero_for_empty():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") < estimate_tokens("hello world " * 10)


def test_count_tokens_falls_back_offline(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")  # nothing listening
    n, exact = count_tokens("some text here", exact=True)
    assert n > 0 and exact is False


def test_cost_math_and_batch():
    p = Prices()
    u = Usage(input=1_000_000, output=1_000_000)
    assert p.cost("claude-opus-5-6", u) == pytest.approx(24.0)
    assert p.cost("claude-opus-5-6", u, batch=True) == pytest.approx(12.0)
    assert p.cost("claude-opus-5-6", Usage(cache_read=1_000_000)) == pytest.approx(0.20)


def test_haiku_long_context_tier():
    p = Prices()
    short = p.cost("claude-haiku-5-5", Usage(input=100_000))
    long_ = p.cost("claude-haiku-5-5", Usage(input=100_001))
    assert long_ / short > 4.9


def test_usage_from_response_dict():
    u = Usage.from_response({"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100,
                             "cache_creation_input_tokens": 50})
    assert (u.input, u.output, u.cache_read, u.cache_write_5m) == (10, 5, 100, 50)


def test_unknown_model_message():
    with pytest.raises(KeyError, match="prices.json"):
        Prices().rates("gpt-nothing")


def test_whitespace_keeps_code_blocks():
    src = "a   b\n\n\n\n\nc  \n```\nx    =    1\n```\n"
    out = normalize_whitespace(src)
    assert "a b\n\nc\n" in out and "x    =    1" in out


def test_boilerplate_and_html():
    html = "<html><body>" + "<div><p>Hi</p></div>" * 5 + "<script>var x=1;</script>" \
           "<p>We use cookies here.</p><p>Real content &amp; more.</p></body></html>"
    out = strip_boilerplate(html)
    assert "var x" not in out and "cookies" not in out and "Real content & more." in out


def test_tracking_params_removed():
    out = strip_boilerplate("see https://ex.com/a?utm_source=x&utm_medium=y and https://ex.com/b?id=3&utm_campaign=z")
    assert "utm_" not in out and "https://ex.com/b?id=3" in out


def test_minify_json_whole_and_fenced():
    assert minify_json('{\n  "a": [1, 2]\n}') == '{"a":[1,2]}\n'
    out = minify_json('text\n```json\n{\n  "a": 1\n}\n```\n')
    assert '{"a":1}' in out


def test_dedup_lines():
    out = dedup_lines("ok\nok\nok\nok\nerror")
    assert out == "ok  [repeated 4x]\nerror"


def test_dedup_chunks_exact_and_near_but_keeps_new_facts():
    a = "Refunds go back to the original payment method and usually arrive within five business days."
    b = a.replace("usually", "normally")
    c = "Exports are emailed as a zip file once they finish, and owners can start them from Settings."
    out = dedup_chunks("\n\n".join([a, a, b, c]))
    assert out.count("Refunds") == 1 and "zip file" in out


def test_select_relevant_keeps_instructions_and_question():
    text = "INSTRUCTIONS: be brief.\n\nCats purr loudly.\n\nRefunds take five days.\n\nDogs bark.\n\nQ: how long do refunds take?"
    out = select_relevant(text, "how long do refunds take", budget_tokens=40, keep_first=1, keep_last=1)
    assert "INSTRUCTIONS" in out and "Refunds take five days" in out and "Q:" in out and "Cats" not in out


def test_condense_report_adds_up():
    text = (ROOT / "samples" / "tool_output.md").read_text()
    out, rep = condense(text)
    assert rep.after < rep.before
    assert sum(s for _, s in rep.steps) == rep.saved
    assert '"document-39"' in out  # no data lost by json minify


def _chat(n):
    msgs = []
    for i in range(n):
        msgs += [{"role": "user", "content": f"question {i} " * 20},
                 {"role": "assistant", "content": f"answer {i} " * 40}]
    return msgs


def test_trim_history_keeps_last_and_starts_with_user():
    msgs = _chat(10)
    out = trim_history(msgs, budget_tokens=400, keep_last=2)
    assert out[0]["role"] == "user" and out[-1] == msgs[-1] and len(out) < len(msgs)


def test_trim_never_splits_tool_pairs():
    msgs = [{"role": "user", "content": "go " * 200},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "f", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "r " * 200}]},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "next"}]
    assert len(exchanges(msgs)) == 2
    out = trim_history(msgs, budget_tokens=50, keep_last=1)
    assert out == [msgs[-1]]


def test_summarize_history_offline():
    msgs = _chat(8)
    out = summarize_history(msgs, budget_tokens=300, keep_last=2)
    assert len(out) == 4
    assert "earlier_conversation_summary" in out[0]["content"][0]["text"]
    assert msgs[0]["content"] != out[0]["content"]  # input not mutated
    assert isinstance(msgs[-4]["content"], str)


def test_cached_request_layout():
    req = build_cached_request(model="claude-opus-5-6", system="sys", static_context="docs",
                               tools=[{"name": "z"}, {"name": "a"}],
                               messages=[{"role": "user", "content": "hi"}])
    assert "cache_control" not in req["system"][0] and req["system"][1]["cache_control"]["type"] == "ephemeral"
    assert [t["name"] for t in req["tools"]] == ["a", "z"]
    assert req["cache_control"] == {"type": "ephemeral"}


def test_cache_savings_and_min_prefix():
    p = Prices()
    big = cache_savings(p, "claude-opus-5-6", prefix_tokens=10_000, variable_tokens=200,
                        output_tokens=300, n_requests=100)
    assert big["saved"] > 0 and not big["note"]
    small = cache_savings(p, "claude-opus-5-6", prefix_tokens=100, variable_tokens=200,
                          output_tokens=300, n_requests=100)
    assert small["saved"] == pytest.approx(0) and "won't cache" in small["note"]


def test_find_cache_breakers():
    hits = find_cache_breakers("Today is Monday. Request id: 5. 2026-12-27T05:00")
    assert len(hits) >= 3


def test_cli_runs(capsys):
    from tokenomics.cli import main
    main(["analyze", str(ROOT / "samples" / "rag_context.md"), "--compare"])
    out = capsys.readouterr().out
    assert "Prompt tokens" in out and "claude-haiku-5-5" in out
