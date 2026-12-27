import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tokenomics import estimate_tokens
from tokenomics.smart import (compress_log, compress_tests, detect_kind, smart_compress,
                              tabularize_json)
from tokenomics.store import recall


def test_tabularize_is_lossless_without_row_limit():
    rows = [{"id": i, "name": f"n{i}", "ok": True, "meta": {"team": "core"}} for i in range(20)]
    out, dropped = tabularize_json(json.dumps(rows))
    assert dropped == 0
    assert all(f"{i},n{i}" in out for i in range(20))
    assert '"ok":true' in out and '"meta.team":"core"' in out  # constant fields stated once
    assert estimate_tokens(out) < estimate_tokens(json.dumps(rows, indent=2)) / 3


def test_row_sampling_keeps_errors_and_extremes():
    rows = [{"id": i, "status": 200, "ms": 20} for i in range(200)]
    rows[133] = {"id": 133, "status": 503, "ms": 20}
    rows[150] = {"id": 150, "status": 200, "ms": 9000}
    out, dropped = tabularize_json(json.dumps(rows), max_rows=30)
    assert dropped > 0 and "133,503" in out and "150,200,9000" in out


def test_repeated_long_text_points_back():
    body = "Steps to reproduce: open the page and click save. Nothing happens."
    rows = [{"number": 10 + i, "body": body} for i in range(2)] + [{"number": 99, "body": "other text that is long enough to count"}]
    out, _ = tabularize_json(json.dumps(rows))
    assert out.count("Steps to reproduce") == 1 and "<same as number=10>" in out


def test_log_keeps_errors_and_counts_repeats():
    lines = [f"2026-01-01T00:00:{i % 60:02d}Z INFO heartbeat ok n={i}" for i in range(200)]
    lines.insert(120, "2026-01-01T00:02:00Z ERROR db timeout\nTraceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad")
    out, dropped = compress_log("\n".join(lines))
    assert "ERROR db timeout" in out and "ValueError: bad" in out and "x200 similar lines" in out
    assert dropped > 150


def test_tests_keep_failures():
    text = "\n".join([f"tests/t.py::test_{i} PASSED" for i in range(50)] +
                     ["tests/t.py::test_x FAILED", "E   assert 1 == 2", "1 failed, 50 passed"])
    assert detect_kind(text) == "tests"
    out, dropped = compress_tests(text)
    assert dropped == 50 and "test_x FAILED" in out and "assert 1 == 2" in out and "50 passing" in out


def test_smart_never_grows_and_marks_lossy_with_recall(tmp_path, monkeypatch):
    monkeypatch.setenv("TOKENOMICS_STORE", str(tmp_path))
    prose = "Plain prose sentence number one. " * 5
    assert smart_compress(prose)[0] == prose
    text = (ROOT / "benchmarks" / "agent_samples" / "incident.log").read_text()
    out, info = smart_compress(text)
    assert info["lossy"] and "tokenomics recall" in out
    key = out.rsplit("recall ", 1)[1].split("]")[0]
    assert recall(key) == text


def test_hook_rewrites_bash_output_shape():
    big = (ROOT / "benchmarks" / "agent_samples" / "pytest_verbose.txt").read_text()
    event = {"tool_name": "Bash", "tool_response": {"stdout": big, "stderr": "", "interrupted": False, "isImage": False}}
    p = subprocess.run([sys.executable, str(ROOT / "hooks" / "claude_code_compress.py")],
                       input=json.dumps(event), capture_output=True, text=True)
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    assert set(out["updatedToolOutput"]) == {"stdout", "stderr", "interrupted", "isImage"}
    assert len(out["updatedToolOutput"]["stdout"]) < len(big) / 4


def test_hook_ignores_small_and_bad_input():
    for payload in ['{"tool_name":"Bash","tool_response":{"stdout":"hi","stderr":""}}', "not json"]:
        p = subprocess.run([sys.executable, str(ROOT / "hooks" / "claude_code_compress.py")],
                           input=payload, capture_output=True, text=True)
        assert p.returncode == 0 and p.stdout == ""


def test_run_keeps_exit_code():
    p = subprocess.run([sys.executable, "-m", "tokenomics", "run", "--", "exit 3"], cwd=ROOT,
                       capture_output=True, text=True)
    assert p.returncode == 3
