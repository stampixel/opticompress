"""Text -> dense PNG page(s).

Rendering invariant: pages are sized at or under the model's resolution-tier caps
so the API never resizes them (a server-side downscale would blur the glyphs and
waste the density). Output is byte-deterministic for a given input, which keeps
the imaged prefix stable for Claude's prompt cache.

Reflow (default): hard newlines are replaced by a distinct marker glyph (↵) and
the text is packed full-width, so short-line content (typical code) still reaches
useful density. A wrapped row that does not end in a marker continues on the next
row. Reflow trades exact line-break fidelity for compression; set ``reflow=False``
to keep one source line per row instead.
"""
from __future__ import annotations

import base64
import io
from dataclasses import dataclass

from PIL import Image, ImageDraw

from . import fonts
from .cost import PATCH, Tier

PAD = 4  # px border around the text block on every side
_NL = "\x00"  # internal newline sentinel used by reflow (stripped from real input)

# C0 control chars that are not layout-meaningful (keep tab=9, newline=10), plus DEL.
_STRIP = frozenset({c for c in range(0x20) if c not in (0x09, 0x0A)} | {0x7F})


@dataclass(frozen=True)
class Page:
    png: bytes
    width: int
    height: int
    chars: int
    rows: int
    dropped: int


def page_geometry(cell: fonts.Cell, tier: Tier) -> tuple[int, int]:
    """(cols, rows_per_page) for the densest page that stays within both caps."""
    cols = (tier.max_edge - 2 * PAD) // cell.w
    width = 2 * PAD + cols * cell.w
    patch_cols = -(-width // PATCH)  # ceil
    patch_rows = min(tier.max_tokens // patch_cols, tier.max_edge // PATCH)
    usable_h = patch_rows * PATCH - 2 * PAD
    rows_per_page = max(1, usable_h // cell.h)
    return cols, rows_per_page


def _minified_lines(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if any(ord(ch) in _STRIP for ch in text):
        text = "".join(ch for ch in text if ord(ch) not in _STRIP)
    lines: list[str] = []
    blank_run = 0
    for line in text.split("\n"):
        line = line.rstrip().expandtabs(4)
        if line == "":
            blank_run += 1
            if blank_run <= 2:  # collapse 3+ blank lines to 2
                lines.append("")
            continue
        blank_run = 0
        lines.append(line)
    return lines


def _reflow_rows(text: str, cols: int) -> list[str]:
    """Pack all content full-width, marking hard newlines with the ↵ sentinel."""
    stream = "".join(line + _NL for line in _minified_lines(text))
    rows = [stream[i : i + cols] for i in range(0, len(stream), cols)]
    return rows or [""]


def _wrapped_rows(text: str, cols: int) -> list[str]:
    """One source line per logical line; long lines soft-wrap (no marker)."""
    rows: list[str] = []
    for line in _minified_lines(text):
        if line == "":
            rows.append("")
            continue
        for i in range(0, len(line), cols):
            rows.append(line[i : i + cols])
    return rows or [""]


def _render_rows(rows: list[str], cell: fonts.Cell, cols: int) -> Page:
    # Size width to the widest actual row (never wider than the column budget), so
    # narrow content isn't billed for empty pixels. Bulky reflowed rows fill `cols`.
    used_cols = min(cols, max((len(r) for r in rows), default=1)) or 1
    width = 2 * PAD + used_cols * cell.w
    height = 2 * PAD + max(1, len(rows)) * cell.h
    img = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(img)
    font = fonts.load_cell_font(cell.key)
    box = fonts.missing_glyph(cell.key)
    nl = fonts.newline_glyph(cell.key)
    key = cell.key

    chars = 0
    dropped = 0
    for r, row in enumerate(rows):
        y = PAD + r * cell.h
        x = PAD
        run: list[str] = []

        def flush(x=None):
            nonlocal run
            if run:
                draw.text((x, y), "".join(run), font=font, fill=0)
            n = len(run)
            run = []
            return n

        for ch in row:
            chars += 1
            if ch == _NL:
                x += flush(x) * cell.w
                img.paste(nl, (x, y))
                x += cell.w
                continue
            if fonts.is_covered(key, ord(ch)):
                run.append(ch)
                continue
            x += flush(x) * cell.w
            img.paste(box, (x, y))
            x += cell.w
            dropped += 1
        flush(x)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False, compress_level=6)
    return Page(buf.getvalue(), width, height, chars, len(rows), dropped)


def render_pages(
    text: str,
    *,
    cell: str | fonts.Cell = fonts.DEFAULT_CELL,
    tier: Tier,
    cols: int | None = None,
    reflow: bool = True,
) -> list[Page]:
    c = fonts.CELLS[cell] if isinstance(cell, str) else cell
    geom_cols, rows_per_page = page_geometry(c, tier)
    use_cols = cols or geom_cols
    rows = _reflow_rows(text, use_cols) if reflow else _wrapped_rows(text, use_cols)
    pages: list[Page] = []
    for i in range(0, len(rows), rows_per_page):
        pages.append(_render_rows(rows[i : i + rows_per_page], c, use_cols))
    return pages


def page_to_image_block(png: bytes) -> dict:
    """A Claude Messages API image content block (base64 PNG)."""
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.standard_b64encode(png).decode("ascii"),
        },
    }
