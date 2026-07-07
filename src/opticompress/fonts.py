"""Bitmap fonts and the density "rung" table.

We use bitmap fonts (Spleen), not TrueType: at the small cell sizes where optical
compression pays off, TrueType hinting + anti-aliasing mush the glyphs, and the
output is not byte-deterministic across FreeType/Pillow versions — which would
silently collapse Claude's prompt cache. Spleen renders crisp (pixels only 0/255)
and identically every time.

Coverage note: Pillow's ``.pil`` bitmap font holds one 256-glyph (Latin-1) page.
Codepoints outside Latin-1 (CJK, most symbols, the ↵/→ markers) are not drawable
and are rendered as a visible placeholder box and counted as "dropped".
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

from PIL import BdfFontFile, Image, ImageDraw, ImageFont

FONT_DIR = os.path.join(os.path.dirname(__file__), "assets", "fonts")


@dataclass(frozen=True)
class Cell:
    key: str
    w: int
    h: int
    stem: str


# Native Spleen sizes double as the density rungs — crisp at each size, for free.
CELLS: dict[str, Cell] = {
    "5x8": Cell("5x8", 5, 8, "spleen-5x8"),
    "8x16": Cell("8x16", 8, 16, "spleen-8x16"),
    "12x24": Cell("12x24", 12, 24, "spleen-12x24"),
    "16x32": Cell("16x32", 16, 32, "spleen-16x32"),
}

DEFAULT_CELL = "5x8"


def _ensure_pil(stem: str) -> str:
    """Convert the bundled BDF to Pillow's bitmap-font format on first use."""
    pil = os.path.join(FONT_DIR, stem + ".pil")
    if not os.path.exists(pil):
        bdf = os.path.join(FONT_DIR, stem + ".bdf")
        with open(bdf, "rb") as fp:
            BdfFontFile.BdfFontFile(fp).save(os.path.join(FONT_DIR, stem))
    return pil


@lru_cache(maxsize=None)
def load_cell_font(key: str) -> ImageFont.ImageFont:
    cell = CELLS[key]
    return ImageFont.load(_ensure_pil(cell.stem))


@lru_cache(maxsize=None)
def coverage(key: str) -> frozenset[int]:
    """The set of codepoints (0x20-0xFF) this bitmap font can draw."""
    font = load_cell_font(key)
    covered = {0x20}  # space always advances, even if the box glyph is blank
    for cp in range(0x20, 0x100):
        try:
            box = font.getbbox(chr(cp))
        except Exception:
            continue
        if box is not None:
            covered.add(cp)
    return frozenset(covered)


def is_covered(key: str, cp: int) -> bool:
    return cp in coverage(key)


@lru_cache(maxsize=None)
def missing_glyph(key: str) -> Image.Image:
    """A visible placeholder box for a codepoint the font cannot draw."""
    cell = CELLS[key]
    im = Image.new("L", (cell.w, cell.h), 255)
    d = ImageDraw.Draw(im)
    # Inset hollow box, sized to the cell.
    x0, y0 = 1, 1
    x1, y1 = cell.w - 2, cell.h - 2
    if x1 > x0 and y1 > y0:
        d.rectangle([x0, y0, x1, y1], outline=0)
    else:
        d.point((0, 0), fill=0)
    return im


@lru_cache(maxsize=None)
def newline_glyph(key: str) -> Image.Image:
    """A distinctive marker (approximating ↵) for a hard newline under reflow."""
    cell = CELLS[key]
    w, h = cell.w, cell.h
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    rx, by = w - 2, h - 3  # right stroke x, bottom stroke y
    d.line([(rx, 0), (rx, by)], fill=0)          # vertical stroke on the right
    d.line([(rx, by), (1, by)], fill=0)          # left along the near-bottom
    d.line([(1, by), (min(3, w - 1), max(0, by - 2))], fill=0)  # arrowhead up
    d.line([(1, by), (min(3, w - 1), min(h - 1, by + 2))], fill=0)  # arrowhead down
    return im
