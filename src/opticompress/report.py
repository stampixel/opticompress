"""Plain-text / JSON / CSV formatting for the render and bench reports."""
from __future__ import annotations

import csv
import io
import json

from .bench import BenchRow, to_dicts
from .cost import Tier, image_cost_tokens
from .render import Page


def format_bench_table(rows: list[BenchRow], model: str) -> str:
    measured = rows[0].text_measured if rows else False
    header = (
        f"{'cell':<7}{'cols':>5}{'rows/pg':>8}{'pages':>6}{'src_chars':>11}"
        f"{'img_tok':>9}{'chars/tok':>11}{'text_tok':>10}{'ratio':>8}"
    )
    lines = [header, "-" * len(header)]
    for r in rows:
        loses = r.ratio < 1.0
        lines.append(
            f"{r.cell:<7}{r.cols:>5}{r.rows_per_page:>8}{r.pages:>6}{r.source_chars:>11}"
            f"{r.image_tokens:>9}{r.chars_per_image_token:>11.1f}{r.text_tokens:>10.0f}"
            f"{r.ratio:>7.1f}x" + ("  <- loses to text" if loses else "")
        )
    lines.append("")
    src = "measured via count_tokens" if measured else "estimated (pass --count-tokens for measured)"
    lines.append(f"text_tok {src}. ratio = text_tok / img_tok (>1 = image is cheaper). model={model}")
    return "\n".join(lines)


def bench_to_json(rows: list[BenchRow], model: str) -> str:
    return json.dumps(
        {"model": model, "measured": bool(rows and rows[0].text_measured), "rows": to_dicts(rows)},
        indent=2,
    )


def bench_to_csv(rows: list[BenchRow]) -> str:
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(to_dicts(rows)[0].keys()))
        w.writeheader()
        w.writerows(to_dicts(rows))
    return buf.getvalue()


def format_render_report(
    text: str,
    pages: list[Page],
    tier: Tier,
    model: str,
    factsheet: str,
    text_tokens: float | None,
) -> str:
    img = sum(image_cost_tokens(p.width, p.height, tier) for p in pages)
    dropped = sum(p.dropped for p in pages)
    lines = [
        f"model={model}  tier={tier.name}  pages={len(pages)}",
        f"source chars : {len(text)}",
        f"image tokens : {img}" + (f"  ({dropped} chars dropped as placeholders)" if dropped else ""),
    ]
    for i, p in enumerate(pages):
        lines.append(f"  page {i}: {p.width}x{p.height}px  {image_cost_tokens(p.width, p.height, tier)} tok")
    if text_tokens is not None:
        src = "measured" if isinstance(text_tokens, int) else "estimated"
        ratio = (text_tokens / img) if img else 0.0
        verdict = "image is cheaper" if ratio > 1 else "TEXT is cheaper — not worth imaging"
        lines.append(f"text tokens  : {text_tokens:.0f} ({src})")
        lines.append(f"ratio        : {ratio:.1f}x  ({verdict})")
    if factsheet:
        lines.append("")
        lines.append(factsheet)
    return "\n".join(lines)
