"""Density sweep — the reproducible demonstration of the compression/fidelity
tradeoff from DeepSeek-OCR, measured against Claude's own image tokenization."""
from __future__ import annotations

import glob
import os
from dataclasses import asdict, dataclass

from .cost import Tier, image_cost_tokens, tier_for
from .fonts import CELLS
from .render import page_geometry, render_pages

DEFAULT_CELLS = ["5x8", "8x16", "12x24", "16x32"]


@dataclass
class BenchRow:
    cell: str
    cols: int
    rows_per_page: int
    pages: int
    source_chars: int
    dropped: int
    image_tokens: int
    chars_per_image_token: float
    text_tokens: float
    text_measured: bool
    ratio: float


def estimate_text_tokens(text: str) -> float:
    """Rough chars-per-text-token for the current Claude tokenizer: symbol-dense
    code/JSON ~3.3, mixed ~3.7, prose ~4.0. Interpolate by alpha/space fraction."""
    if not text:
        return 0.0
    softness = sum(c.isalpha() or c.isspace() for c in text) / len(text)
    cpt = 3.3 + 0.7 * softness
    return len(text) / cpt


def default_corpus() -> str:
    """A real, dense code corpus that is always available: this package's source."""
    here = os.path.dirname(__file__)
    parts = []
    for path in sorted(glob.glob(os.path.join(here, "*.py"))):
        with open(path, encoding="utf-8") as fh:
            parts.append(fh.read())
    return "\n\n".join(parts)


def sweep(
    text: str,
    *,
    cells: list[str] | None = None,
    tier: Tier | None = None,
    model: str = "claude-fable-5",
    text_tokens: int | None = None,
) -> list[BenchRow]:
    tier = tier or tier_for(model)
    cells = cells or DEFAULT_CELLS
    tt = float(text_tokens) if text_tokens is not None else estimate_text_tokens(text)
    measured = text_tokens is not None
    source_chars = len(text)
    rows: list[BenchRow] = []
    for key in cells:
        cell = CELLS[key]
        cols, rpp = page_geometry(cell, tier)
        pages = render_pages(text, cell=key, tier=tier)
        img = sum(image_cost_tokens(p.width, p.height, tier) for p in pages)
        dropped = sum(p.dropped for p in pages)
        rows.append(
            BenchRow(
                cell=key,
                cols=cols,
                rows_per_page=rpp,
                pages=len(pages),
                source_chars=source_chars,
                dropped=dropped,
                image_tokens=img,
                chars_per_image_token=(source_chars / img) if img else 0.0,
                text_tokens=tt,
                text_measured=measured,
                ratio=(tt / img) if img else 0.0,
            )
        )
    return rows


def to_dicts(rows: list[BenchRow]) -> list[dict]:
    return [asdict(r) for r in rows]
