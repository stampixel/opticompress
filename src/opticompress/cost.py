"""Claude image-token cost model and resolution tiers.

Claude bills an image at ``ceil(w/28) * ceil(h/28)`` visual tokens, computed on
the *resized* dimensions. Two tiers exist:

  - standard:    long edge <= 1568 px, cost <= 1568 visual tokens
  - high-res:    long edge <= 2576 px, cost <= 4784 visual tokens
                 (Claude Fable 5, Opus 4.8/4.7, Sonnet 5)

This module is pure math with no dependency on the renderer, so it can be used
both to size pages under the cap and to price arbitrary dimensions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# Each visual token corresponds to a 28x28 pixel patch.
PATCH = 28


@dataclass(frozen=True)
class Tier:
    name: str
    max_edge: int
    max_tokens: int


STANDARD = Tier("standard", 1568, 1568)
HIGH_RES = Tier("high-res", 2576, 4784)

# Models that read images on the high-resolution tier. Matched by prefix so
# version/context tags (e.g. "claude-fable-5[1m]") still resolve.
HIGH_RES_PREFIXES = (
    "claude-fable-5",
    "claude-mythos-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-sonnet-5",
)


def tier_for(model: str | None) -> Tier:
    base = (model if isinstance(model, str) else "").split("[", 1)[0].strip()
    return HIGH_RES if any(base.startswith(p) for p in HIGH_RES_PREFIXES) else STANDARD


def visual_tokens(width: int, height: int) -> int:
    """Exact Claude visual-token cost for an image of these pixel dimensions."""
    return math.ceil(width / PATCH) * math.ceil(height / PATCH)


def resize_to_caps(width: int, height: int, tier: Tier) -> tuple[int, int]:
    """Approximate Claude's server-side auto-resize: fit the long edge, then fit
    the visual-token budget. Guarantees the result is within both caps.

    Pixel dimensions are an approximation of Anthropic's exact algorithm; the
    token cost (the quantity we actually gate/price on) is always <= the cap.
    """
    w, h = int(width), int(height)
    if max(w, h) > tier.max_edge:
        s = tier.max_edge / max(w, h)
        w, h = max(1, round(w * s)), max(1, round(h * s))
    # Shrink until under the token budget (ceil interactions can nudge us over).
    guard = 0
    while visual_tokens(w, h) > tier.max_tokens and min(w, h) > PATCH and guard < 64:
        s = math.sqrt(tier.max_tokens / visual_tokens(w, h)) * 0.995
        w, h = max(1, int(w * s)), max(1, int(h * s))
        guard += 1
    return w, h


def image_cost_tokens(width: int, height: int, tier: Tier) -> int:
    """Visual-token cost after any resize the model would apply."""
    return visual_tokens(*resize_to_caps(width, height, tier))
