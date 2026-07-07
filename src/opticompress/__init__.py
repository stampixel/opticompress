"""opticompress — optical context compression for Claude Code.

Render bulky text context into dense images so the model reads pixels instead of
text tokens. Inspired by DeepSeek-OCR "Contexts Optical Compression"
(arXiv:2510.18234), applied honestly to Claude's pixel-based image tokenization.
"""
from __future__ import annotations

from .cost import (
    PATCH,
    STANDARD,
    HIGH_RES,
    Tier,
    tier_for,
    visual_tokens,
    resize_to_caps,
    image_cost_tokens,
)
from .fonts import CELLS, Cell
from .render import Page, render_pages, page_to_image_block

__version__ = "0.1.0"

__all__ = [
    "PATCH",
    "STANDARD",
    "HIGH_RES",
    "Tier",
    "tier_for",
    "visual_tokens",
    "resize_to_caps",
    "image_cost_tokens",
    "CELLS",
    "Cell",
    "Page",
    "render_pages",
    "page_to_image_block",
    "__version__",
]
