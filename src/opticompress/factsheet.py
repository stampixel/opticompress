"""Exact-recall "factsheet".

Rendering is lossy on zero-redundancy strings — a language prior can repair a
mangled word but has no signal on a hex SHA or a UUID. So we extract precision-
critical tokens and ship them as accompanying *text* that stays byte-stable in
the cached prefix, right next to the image.

Deterministic by construction (fixed pattern set, stable sort, no clock/rng) so
the emitted text is identical for identical input — required for cache stability.
"""
from __future__ import annotations

import re

DEFAULT_BUDGET_TOKENS = 64
_CHARS_PER_TOKEN = 4
_MAX_VALUE_LEN = 200

# (name, tier, pattern). Lower tier = higher priority (protected first under budget).
# tier 0: zero-redundancy, silent-failure-if-misread. tier 2: long & reconstructable.
_PATTERNS: list[tuple[str, int, re.Pattern]] = [
    ("uuid", 0, re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("cve", 0, re.compile(r"\bCVE-\d{4}-\d{4,7}\b")),
    ("ticket", 0, re.compile(r"\b[A-Z]{2,}-\d{1,6}\b")),
    ("const", 0, re.compile(r"\b[A-Z][A-Z0-9]{2,}(?:_[A-Z0-9]+)+\b")),
    ("flag", 0, re.compile(r"(?<!\w)--?[A-Za-z][\w-]+")),
    ("sha", 0, re.compile(r"\b[0-9a-fA-F]{7,40}\b")),
    ("filepath", 1, re.compile(r"(?<![\w/])(?:\.{0,2}/|~/)[\w./-]+\.\w{1,8}\b")),
    ("dirpath", 1, re.compile(r"(?<![\w.])(?:/[\w.-]+){2,}/?")),
    ("version", 1, re.compile(r"\bv?\d+\.\d+(?:\.\d+)?(?:[-+][\w.]+)?\b")),
    ("bignum", 1, re.compile(r"\b\d[\d,]{4,}(?:\.\d+)?\b")),
    ("url", 2, re.compile(r"https?://[^\s'\"<>)\]]+")),
]

_URL_LIMIT = 8


def _extract(text: str) -> dict[str, list[int]]:
    """value -> [best_tier, count]."""
    found: dict[str, list[int]] = {}
    for name, tier, pat in _PATTERNS:
        for m in pat.finditer(text):
            value = m.group(0)
            if len(value) > _MAX_VALUE_LEN:
                continue
            if name == "sha" and not any(c.isdigit() for c in value):
                continue  # plain hex words like "deadbeef" are not identifiers
            slot = found.get(value)
            if slot is None:
                found[value] = [tier, 1]
            else:
                slot[0] = min(slot[0], tier)
                slot[1] += 1
    return found


def select(text: str, budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> list[tuple[int, str, int]]:
    """Return the chosen (tier, value, count) items within the token budget."""
    found = _extract(text)
    if not found:
        return []
    # Collapse values that are substrings of a longer selected value.
    by_len = sorted(found, key=lambda v: (-len(v), v))
    kept: list[str] = []
    for v in by_len:
        if any(v != k and v in k for k in kept):
            continue
        kept.append(v)
    items = [(found[v][0], v, found[v][1]) for v in kept]
    items.sort(key=lambda it: (it[0], it[1]))  # tier asc, then lexicographic -> stable

    out: list[tuple[int, str, int]] = []
    used = 0
    urls = 0
    for tier, value, count in items:
        if value.startswith(("http://", "https://")):
            if urls >= _URL_LIMIT:
                continue
            urls += 1
        cost = max(1, (len(value) + 3) // _CHARS_PER_TOKEN)
        if out and used + cost > budget_tokens:
            break  # tier-0 items were sorted first, so they get the budget first
        out.append((tier, value, count))
        used += cost
    return out


def factsheet_text(text: str, budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> str:
    items = select(text, budget_tokens)
    if not items:
        return ""
    body = " · ".join(f"{v}×{c}" if c > 1 else v for _, v, c in items)
    return f"[Exact identifiers from the rendered image above — quote these verbatim if referenced: {body}]"
