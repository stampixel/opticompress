"""JSONL telemetry and honest, cache-aware savings accounting.

Both the actual (imaged) request and the text counterfactual are priced under the
*same observed cache state*, because the cache discount is provider behavior, not
our win. Warmth is decided only by the real request's ``cache_read_input_tokens``
(never by wall-clock guessing). A request without a trustworthy baseline probe
contributes zero. Savings may be negative and are never floored or hidden.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any

CACHE_CREATE_RATE = 1.25
CACHE_READ_RATE = 0.10


def actual_effective(input_tokens: int, cache_create: int, cache_read: int) -> float:
    """Effective input-token cost the model actually charged this turn."""
    return input_tokens + cache_create * CACHE_CREATE_RATE + cache_read * CACHE_READ_RATE


def baseline_effective(baseline: int, cacheable: int, warm: bool, prev_cacheable: int = 0) -> float:
    """Effective cost the un-transformed (text) request *would* have charged,
    priced under the same cache state the real request observed."""
    baseline = max(0, baseline)
    cacheable = max(0, min(cacheable, baseline))
    cold_tail = baseline - cacheable
    if not warm:
        # Real request wasn't a cache read, so the text prefix would be cold too.
        return cacheable * CACHE_CREATE_RATE + cold_tail
    reused = max(0, min(prev_cacheable, cacheable))
    grown = cacheable - reused
    return reused * CACHE_READ_RATE + grown * CACHE_CREATE_RATE + cold_tail


def savings_tokens(
    *,
    input_tokens: int,
    cache_create: int,
    cache_read: int,
    baseline: int | None,
    baseline_cacheable: int | None,
    prev_cacheable: int = 0,
) -> float | None:
    """Effective-token savings vs. the text counterfactual, or None if we lack a
    trustworthy baseline probe (in which case this request contributes nothing)."""
    if baseline is None:
        return None
    cacheable = baseline_cacheable if baseline_cacheable is not None else 0
    warm = cache_read > 0
    a = actual_effective(input_tokens, cache_create, cache_read)
    b = baseline_effective(baseline, cacheable, warm, prev_cacheable)
    return b - a


class Telemetry:
    """Append-only JSONL event writer. Best-effort: never raises into the proxy."""

    def __init__(self, path: str):
        self.path = os.path.expanduser(path)
        self._lock = threading.Lock()

    def log(self, record: dict[str, Any]) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            line = json.dumps(record, ensure_ascii=False, sort_keys=True)
            with self._lock, open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass  # telemetry must never break a request
