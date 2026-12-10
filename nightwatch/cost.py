"""What a model call cost: the provider's reported figure first, a price table second."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

_PRICES_FILE = Path(__file__).with_name("prices.json")
# Unknown model on a paid endpoint and no reported cost: price high so the limit errs on stopping.
DEFAULT_PRICE = {"input": 15.0, "output": 75.0}


@dataclass
class CallCost:
    usd: float
    source: str          # "provider" | "estimate" | "estimate:default" | "local"
    input_tokens: int
    output_tokens: int


def _get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is None:
        extra = getattr(obj, "model_extra", None) or getattr(obj, "__pydantic_extra__", None)
        if isinstance(extra, dict):
            value = extra.get(name)
    return value


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def reported_cost(usage: Any) -> Optional[float]:
    """The provider's own dollar figure, if the response carries one (OpenRouter and most gateways
    put it at ``usage.cost``)."""
    for name in ("cost", "total_cost", "cost_usd"):
        value = _get(usage, name)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def tokens(usage: Any) -> tuple[int, int]:
    inp = _int(_get(usage, "prompt_tokens")) or _int(_get(usage, "input_tokens"))
    out = _int(_get(usage, "completion_tokens")) or _int(_get(usage, "output_tokens"))
    return inp, out


def _bundled_prices() -> dict:
    try:
        return json.loads(_PRICES_FILE.read_text())
    except Exception:
        return {}


def _lookup(model: str, table: dict) -> Optional[dict]:
    if not model:
        return None
    if model in table:
        return table[model]
    bare = model.split("/")[-1]
    for key, price in table.items():
        if key.split("/")[-1] == bare:
            return price
    return None


def is_local(base_url: str) -> bool:
    host = (urlparse(base_url or "").hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")


def cost_of(response: Any, *, model: str = "", base_url: str = "", user_prices: Optional[dict] = None) -> CallCost:
    usage = _get(response, "usage")
    inp, out = tokens(usage)
    reported = reported_cost(usage)
    if reported is not None:
        return CallCost(reported, "provider", inp, out)
    if is_local(base_url):
        return CallCost(0.0, "local", inp, out)
    price = _lookup(model, user_prices or {}) or _lookup(model, _bundled_prices())
    source = "estimate"
    if price is None:
        price, source = DEFAULT_PRICE, "estimate:default"
    usd = inp / 1e6 * float(price.get("input", 0)) + out / 1e6 * float(price.get("output", 0))
    return CallCost(usd, source, inp, out)
