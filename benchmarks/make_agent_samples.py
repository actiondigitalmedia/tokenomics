"""Agent-style tool outputs for benchmarking (deterministic, synthetic).
Each sample has 'needles': facts a model must still be able to see."""
import json
import random
from pathlib import Path

OUT = Path(__file__).parent / "agent_samples"
OUT.mkdir(exist_ok=True)
rnd = random.Random(42)
needles = {}

# 1. code search results
mods = ["auth", "billing", "users", "search", "orders", "notify", "admin", "export"]
res = []
for i in range(100):
    m = rnd.choice(mods)
    res.append({"file": f"src/{m}/handlers_{i % 13}.py", "line": rnd.randint(10, 900),
                "snippet": f"def handle_{m}_{i}(request, ctx):  # {rnd.choice(['TODO refactor', 'validate input', 'retry on 429', 'legacy path'])}",
                "score": round(rnd.uniform(0.2, 0.9), 3), "repo": "acme/platform", "branch": "main",
                "language": "python"})
res[57]["snippet"] = "def handle_refund_webhook(request, ctx):  # FIXME raises KeyError when currency missing"
res[57]["score"] = 0.99
(OUT / "code_search.json").write_text(json.dumps({"query": "handle_", "total": 100, "results": res}, indent=2))
needles["code_search.json"] = ["handle_refund_webhook", "KeyError"]

# 2. incident log
lines = []
t0 = 3600 * 14
for i in range(420):
    t = t0 + i * 2
    ts = f"2026-12-26T{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}.{rnd.randint(0, 999):03d}Z"
    kind = rnd.random()
    if kind < 0.55:
        lines.append(f"{ts} INFO  api-gw request_id={rnd.getrandbits(48):012x} GET /v1/orders/{rnd.randint(1000, 9999)} 200 {rnd.randint(8, 90)}ms")
    elif kind < 0.85:
        lines.append(f"{ts} INFO  worker-{rnd.randint(1, 4)} heartbeat ok queue_depth={rnd.randint(0, 40)}")
    else:
        lines.append(f"{ts} DEBUG db-pool connections active={rnd.randint(5, 20)} idle={rnd.randint(0, 10)}")
lines.insert(300, "2026-12-26T14:10:01.002Z WARN  db-pool connection wait 2400ms exceeds 1000ms threshold")
lines.insert(330, "2026-12-26T14:11:05.117Z ERROR orders-svc unhandled exception processing order 88213\n"
                  "Traceback (most recent call last):\n  File \"orders/service.py\", line 212, in settle\n"
                  "    total = cart.total + fees[currency]\nKeyError: 'JPY'")
lines.insert(360, "2026-12-26T14:12:44.900Z FATAL orders-svc pod orders-7c9f restarted: OOMKilled (memory limit 512Mi)")
(OUT / "incident.log").write_text("\n".join(lines) + "\n")
needles["incident.log"] = ["KeyError: 'JPY'", "OOMKilled", "2400ms"]

# 3. pytest -v output
out = ["============================= test session starts ==============================",
       "platform linux -- Python 3.12.4, pytest-8.3.2", "collected 312 items", ""]
for i in range(312):
    name = f"tests/test_{mods[i % 8]}.py::test_case_{i}"
    status = "FAILED" if i in (88, 241) else "PASSED"
    out.append(f"{name} {status} [{100 * (i + 1) // 312:3d}%]")
out += ["", "=================================== FAILURES ===================================",
        "_________________________ test_case_88 _________________________",
        "    def test_case_88():", ">       assert settle(order) == 1200", "E       AssertionError: assert 1180 == 1200",
        "tests/test_search.py:41: AssertionError",
        "_________________________ test_case_241 ________________________",
        "    def test_case_241():", ">       export(fmt='pdf')", "E       TimeoutError: renderer did not respond in 30s",
        "tests/test_billing.py:77: TimeoutError",
        "=========================== short test summary info ============================",
        "FAILED tests/test_search.py::test_case_88 - AssertionError: assert 1180 == 1200",
        "FAILED tests/test_billing.py::test_case_241 - TimeoutError: renderer did not respond in 30s",
        "======================== 2 failed, 310 passed in 41.22s ========================"]
(OUT / "pytest_verbose.txt").write_text("\n".join(out) + "\n")
needles["pytest_verbose.txt"] = ["assert 1180 == 1200", "TimeoutError", "2 failed, 310 passed"]

# 4. issue list (prose-heavy JSON)
issues = []
for i in range(40):
    issues.append({"number": 1000 + i, "title": f"{rnd.choice(['Crash', 'Slow', 'Wrong total', 'Typo'])} in {rnd.choice(mods)} page",
                   "state": "open", "user": {"login": f"user{rnd.randint(1, 30)}", "type": "User", "site_admin": False},
                   "labels": [rnd.choice(["bug", "perf", "ui"])], "comments": rnd.randint(0, 12),
                   "created_at": f"2026-12-{rnd.randint(1, 26):02d}T10:00:00Z",
                   "body": "Steps to reproduce: open the page, click save, wait. Expected the change to persist. "
                           "Actual: nothing happens and the console shows a warning. " * rnd.randint(1, 3)})
issues[17]["title"] = "Data loss: export deletes drafts older than 30 days"
issues[17]["labels"] = ["bug", "security"]
(OUT / "issues.json").write_text(json.dumps(issues, indent=2))
needles["issues.json"] = ["Data loss: export deletes drafts", "1017"]

(OUT / "needles.json").write_text(json.dumps(needles, indent=1))
print("agent samples written:", ", ".join(needles))
