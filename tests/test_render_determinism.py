from opticompress import cost, render
from opticompress.fonts import CELLS


def test_pages_stay_within_caps():
    text = "x" * 200_000
    for key in CELLS:
        for tier in (cost.STANDARD, cost.HIGH_RES):
            pages = render.render_pages(text, cell=key, tier=tier)
            assert pages
            for p in pages:
                assert max(p.width, p.height) <= tier.max_edge
                assert cost.visual_tokens(p.width, p.height) <= tier.max_tokens


def test_render_is_byte_deterministic():
    text = "def foo(x):\n    return x * 2  # comment\n" * 300
    a = render.render_pages(text, cell="5x8", tier=cost.STANDARD)
    b = render.render_pages(text, cell="5x8", tier=cost.STANDARD)
    assert [p.png for p in a] == [p.png for p in b]


def test_ascii_and_latin1_have_no_drops():
    # ASCII + Latin-1 accents (é, ü, ñ) render directly; non-Latin-1 punctuation
    # such as the em-dash would instead become a placeholder (see the CJK test).
    text = "The quick brown fox - café résumé piñata über {}[]()<>=+-*/ 0123456789 #!?;:"
    pages = render.render_pages(text, cell="5x8", tier=cost.STANDARD)
    assert sum(p.dropped for p in pages) == 0


def test_cjk_counts_as_dropped():
    pages = render.render_pages("hello 世界 test", cell="8x16", tier=cost.STANDARD)
    assert sum(p.dropped for p in pages) >= 2  # two CJK chars -> placeholder boxes


def test_small_input_makes_a_small_page():
    pages = render.render_pages("hi there", cell="5x8", tier=cost.STANDARD)
    assert len(pages) == 1
    assert pages[0].height < 60  # a couple rows tall, not a full capped page


def test_pagination_splits_long_input():
    # line-preserving mode: one source line per row makes page count predictable.
    _, rows_per_page = render.page_geometry(CELLS["16x32"], cost.STANDARD)
    text = "\n".join(f"line {i}" for i in range(rows_per_page * 2 + 5))
    pages = render.render_pages(text, cell="16x32", tier=cost.STANDARD, reflow=False)
    assert len(pages) == 3


def test_reflow_packs_short_lines_denser_than_line_preserving():
    text = "\n".join(f"line {i}" for i in range(4000))
    reflowed = render.render_pages(text, cell="5x8", tier=cost.STANDARD, reflow=True)
    preserved = render.render_pages(text, cell="5x8", tier=cost.STANDARD, reflow=False)
    assert sum(p.height for p in reflowed) < sum(p.height for p in preserved)
