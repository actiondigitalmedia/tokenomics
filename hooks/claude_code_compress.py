#!/usr/bin/env python3
"""Claude Code PostToolUse hook: compress large tool output before Claude reads it.

Handles Bash output (stdout/stderr) and MCP tool output. Small outputs pass
through untouched; lossy compression leaves a `tokenomics recall <id>` marker
so Claude can fetch the full text with one Bash call. Any error -> no change.

Register in .claude/settings.json (adjust the path):

  {"hooks": {"PostToolUse": [{"matcher": "Bash|mcp__.*",
     "hooks": [{"type": "command",
                "command": "python3 /path/to/tokenomics/hooks/claude_code_compress.py"}]}]}}
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

MIN_TOKENS = int(os.environ.get("TOKENOMICS_MIN_TOKENS", "400"))


def main():
    try:
        event = json.load(sys.stdin)
        from tokenomics.smart import smart_compress
        from tokenomics.tokens import estimate_tokens
        tool, resp = event.get("tool_name", ""), event.get("tool_response")
        saved, new = 0, None
        if tool == "Bash" and isinstance(resp, dict) and not resp.get("isImage"):
            new = dict(resp)
            for k in ("stdout", "stderr"):
                v = resp.get(k)
                if isinstance(v, str) and v:
                    out, _ = smart_compress(v, min_tokens=MIN_TOKENS)
                    saved += estimate_tokens(v) - estimate_tokens(out)
                    new[k] = out
        elif tool.startswith("mcp__") and isinstance(resp, str):
            new, _ = smart_compress(resp, min_tokens=MIN_TOKENS)
            saved = estimate_tokens(resp) - estimate_tokens(new)
        elif tool.startswith("mcp__") and isinstance(resp, list):
            new = []
            for b in resp:
                if isinstance(b, dict) and b.get("type") == "text":
                    out, _ = smart_compress(b.get("text", ""), min_tokens=MIN_TOKENS)
                    saved += estimate_tokens(b.get("text", "")) - estimate_tokens(out)
                    b = {**b, "text": out}
                new.append(b)
        if new is not None and saved > 0:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "updatedToolOutput": new}}))
    except Exception:
        pass  # never break the agent: no output means the original result is used
    sys.exit(0)


if __name__ == "__main__":
    main()
