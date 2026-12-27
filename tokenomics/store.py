"""Keep originals of anything compressed lossily, so nothing is truly lost.

Compressed text carries a marker like `[full text: tokenomics recall 3f2a9c1b7e10]`;
`python3 -m tokenomics recall 3f2a9c1b7e10` prints the original.
Store location: $TOKENOMICS_STORE or ~/.cache/tokenomics.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


def store_dir() -> Path:
    d = Path(os.environ.get("TOKENOMICS_STORE", Path.home() / ".cache" / "tokenomics"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def save(text: str) -> str:
    key = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]
    path = store_dir() / f"{key}.txt"
    if not path.exists():
        path.write_text(text, encoding="utf-8", errors="replace")
    return key


def recall(key: str) -> str:
    if not key.isalnum():
        raise ValueError("bad id")
    return (store_dir() / f"{key}.txt").read_text(encoding="utf-8", errors="replace")


def marker(key: str) -> str:
    return f"[full text: tokenomics recall {key}]"
