"""Builds the sample prompts used by bench.py. Deterministic, no network."""
import json
import random
from pathlib import Path

HERE = Path(__file__).parent
random.seed(7)

TOPICS = {
    "pricing": "Plans are billed monthly. The Team plan costs $30 per seat and includes shared workspaces, "
               "while the Business plan adds single sign-on and audit logs for $55 per seat.",
    "refunds": "Customers can request a refund within 14 days of purchase. Refunds go back to the original "
               "payment method and usually arrive within five business days.",
    "security": "All data is encrypted at rest with AES-256 and in transit with TLS 1.3. Access to production "
                "systems requires hardware security keys and is reviewed every quarter.",
    "export": "Workspace owners can export every document as Markdown or PDF from Settings, then Export. "
              "Large exports are emailed as a zip file once they finish.",
    "limits": "Each workspace can hold up to 50,000 documents. Files larger than 250 MB cannot be uploaded, "
              "and the API allows 600 requests per minute per token.",
    "onboarding": "New members receive an invite email that expires after seven days. Admins can resend the "
                  "invite or change the member's role at any time from the Members page.",
}


def scraped_page():
    article = "".join(f"<h2>{k.title()}</h2>\n<p>{v}</p>\n<p>{v.split('.')[0]}.  See the   help center "
                      f"for details.</p>\n" for k, v in TOPICS.items())
    nav = "<nav>" + "".join(f'<a href="/{k}?utm_source=nav&amp;utm_medium=web">{k}</a> | ' for k in TOPICS) + "</nav>"
    return f"""<!DOCTYPE html><html><head><title>Help center</title>
<style>body {{ font-family: sans-serif; }} .nav a {{ color: #333; padding: 4px 8px; }} .footer {{ margin: 40px; }}</style>
<script>window.dataLayer = window.dataLayer || []; function gtag(){{dataLayer.push(arguments);}} gtag('js', new Date()); gtag('config', 'G-XXXX');</script>
</head><body>
<header><div class="logo">Acme Docs</div>{nav}</header>
<div class="cookie">We use cookies to improve your experience. <button>Accept all cookies</button></div>
<div>Skip to main content</div>
<!-- main article starts here -->
<div class="article">
<h1>Help center: account questions</h1>
{article}
<p>Still stuck? <a href="https://example.com/contact?utm_source=article&amp;utm_campaign=help&amp;ref=footer">Contact support</a>.</p>
<p><img src="/img/banner.png" alt=""></p>
</div>
<div>Advertisement</div>
<footer><p>Subscribe to our newsletter for product updates.</p><p>Follow us on Twitter</p>
<p>&copy; 2026 Acme Inc. All rights reserved.</p></footer>
</body></html>
"""


def rag_context():
    head = ("You are a support assistant for Acme. Answer using only the documents below. "
            "If the documents don't answer the question, say so.\n\n")
    chunks = []
    for k, v in TOPICS.items():
        chunks.append(f"### Doc: {k}\n{v}")
        chunks.append(f"### Doc: {k} (older revision)\n{v.replace('usually', 'normally')}")  # near-duplicate
    chunks += [chunks[0], chunks[4]]  # exact duplicates from overlapping retrieval
    random.shuffle(chunks)
    padding = "\n\n".join(chunks)
    return head + padding + "\n\n\n\nQuestion: How long do refunds take to arrive?\n"


def tool_output():
    rows = [{"id": i, "name": f"document-{i}", "owner": {"id": 7, "email": "owner@example.com"},
             "tags": ["draft", "q4"] if i % 2 else [], "size_bytes": 1000 + 37 * i,
             "updated_at": "2026-12-01T10:00:00Z", "archived": False} for i in range(40)]
    body = json.dumps({"page": 1, "has_more": False, "results": rows}, indent=4)
    log = "\n".join(["INFO  sync worker heartbeat ok"] * 60 + ["WARN  retrying upload for document-12",
                    "ERROR upload failed: file too large (312 MB)"])
    return f"Here is the API response:\n\n```json\n{body}\n```\n\nAnd the worker log:\n\n{log}\n\nWhich uploads failed and why?\n"


def chat_history():
    msgs = []
    for i in range(12):
        k = list(TOPICS)[i % len(TOPICS)]
        msgs.append({"role": "user", "content": f"Question {i + 1}: can you explain how {k} works for our team of {5 + i} people? "
                                                 "I want the details because we are deciding this week."})
        msgs.append({"role": "assistant", "content": f"Sure. {TOPICS[k]} " * 3 + "Let me know if you need anything else."})
    msgs.append({"role": "user", "content": "Thanks. Last one: what's the upload size limit?"})
    return msgs


if __name__ == "__main__":
    (HERE / "scraped_page.html").write_text(scraped_page())
    (HERE / "rag_context.md").write_text(rag_context())
    (HERE / "tool_output.md").write_text(tool_output())
    (HERE / "chat_history.json").write_text(json.dumps(chat_history(), indent=1))
    print("samples written")
