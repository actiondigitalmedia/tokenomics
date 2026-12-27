"""Cost estimates from prices.json (USD per million tokens)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PRICES = Path(__file__).resolve().parent.parent / "prices.json"


@dataclass
class Usage:
    """Token counts for one request. `input` is the uncached remainder."""
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0

    @property
    def prompt_tokens(self) -> int:
        return self.input + self.cache_read + self.cache_write_5m + self.cache_write_1h

    @classmethod
    def from_response(cls, usage) -> "Usage":
        """Build from an Anthropic response.usage object (or dict)."""
        get = (lambda k: usage.get(k)) if isinstance(usage, dict) else (lambda k: getattr(usage, k, None))
        cc = get("cache_creation") or {}
        cc_get = (lambda k: cc.get(k)) if isinstance(cc, dict) else (lambda k: getattr(cc, k, None))
        w1h = cc_get("ephemeral_1h_input_tokens") or 0
        w5m = cc_get("ephemeral_5m_input_tokens")
        if w5m is None:
            w5m = (get("cache_creation_input_tokens") or 0) - w1h
        return cls(input=get("input_tokens") or 0, output=get("output_tokens") or 0,
                   cache_read=get("cache_read_input_tokens") or 0,
                   cache_write_5m=w5m, cache_write_1h=w1h)


class Prices:
    def __init__(self, path: str | Path | None = None):
        data = json.loads(Path(path or DEFAULT_PRICES).read_text())
        self.models: dict = data["models"]
        self.batch_discount: float = data.get("batch_discount", 0.5)
        self.geo_us: float = data.get("inference_geo_us_multiplier", 1.1)
        self.default_model: str = data.get("default_model", next(iter(self.models)))

    def rates(self, model: str, prompt_tokens: int = 0) -> dict:
        try:
            r = self.models[model]
        except KeyError:
            raise KeyError(f"unknown model {model!r}; add it to prices.json "
                           f"(known: {', '.join(sorted(self.models))})") from None
        thr = r.get("long_context_threshold")
        if thr and prompt_tokens > thr:
            return r["long_context"]
        return r

    def cost(self, model: str, usage: Usage, *, batch: bool = False,
             us_only: bool = False) -> float:
        r = self.rates(model, usage.prompt_tokens)
        dollars = (usage.input * r["input"] + usage.output * r["output"]
                   + usage.cache_read * r["cache_read"]
                   + usage.cache_write_5m * r["cache_write_5m"]
                   + usage.cache_write_1h * r["cache_write_1h"]) / 1_000_000
        if batch:
            dollars *= self.batch_discount
        if us_only:
            dollars *= self.geo_us
        return dollars

    def compare(self, usage: Usage, models: list[str] | None = None, **kw) -> list[tuple[str, float]]:
        models = models or list(self.models)
        return sorted(((m, self.cost(m, usage, **kw)) for m in models), key=lambda x: x[1])
