# Sizing & the cost model

Everything rests on one fact: **an image's token cost is fixed by its pixel
dimensions, not by how much text is inside it.** Pack more legible characters into
the same pixels and each visual token carries more information.

## Claude's image tokenization

```
visual_tokens(w, h) = ceil(w / 28) * ceil(h / 28)
```

computed on the *resized* image. Claude fits the image under two caps
(aspect-preserving):

| Tier | Models | Max long edge | Max visual tokens |
|---|---|---|---|
| standard | everything else | 1568 px | 1568 |
| high-res | Fable 5, Opus 4.8/4.7, Sonnet 5 | 2576 px | 4784 |

If an image exceeds either cap the server downscales it — which would blur our
glyphs. So `opticompress` always renders **under** the cap (see geometry below) and
the API never resizes it. `cost.resize_to_caps` mirrors the server's fit-edge-then-
fit-tokens resize and is used to price arbitrary (hand-fed) dimensions.

**Worked example.** A 1568×752 page: `ceil(1568/28) × ceil(752/28) = 56 × 27 =
1512` visual tokens — under the 1568 standard cap, so no resize.

## Bitmap fonts, not TrueType

At the small cell sizes where compression pays off (≤12 px), Pillow's TrueType path
(FreeType hinting + anti-aliasing) turns glyphs to mush and produces output that is
**not byte-deterministic** across FreeType/Pillow versions — which would silently
collapse Claude's prompt cache (a changed prefix invalidates everything after it).

`opticompress` bundles [Spleen](https://github.com/fcambus/spleen) (BSD-2-Clause), a
fixed-cell bitmap console font whose native sizes *are* the density rungs. Bitmap
rendering is crisp (pixels are exactly `{0, 255}`, no anti-aliasing) and identical
every time. Coverage is Latin-1 (Pillow's `.pil` bitmap font holds one 256-glyph
page); other codepoints render as a placeholder box and are counted as `dropped`. A
synthesized ↵ glyph marks hard newlines under reflow.

## Page geometry

Constants: `PATCH = 28`, `PAD = 4` px border. For a cell `w×h` on a tier:

```
cols          = (max_edge - 2·PAD) // w
width         = 2·PAD + cols·w
patch_cols    = ceil(width / 28)
patch_rows    = min(max_tokens // patch_cols, max_edge // 28)
rows_per_page = (patch_rows·28 - 2·PAD) // h
```

This guarantees `visual_tokens(width, height) ≤ max_tokens` and `edge ≤ max_edge`
for a full page, so the API never resizes. Content beyond `rows_per_page` starts a
new page. Narrow content is rendered at its actual width (never the full column
budget), so small inputs aren't billed for empty pixels.

## Reflow vs. line-preserving

- **Reflow (default):** hard newlines become a ↵ marker and text is packed
  full-width. Short-line code (which otherwise wastes horizontal space and renders
  to many rows) reaches useful density. A wrapped row with no trailing marker
  continues on the next row. Trades exact line-break fidelity for compression.
- **Line-preserving (`--no-reflow` / `reflow=False`):** one source line per row.
  Higher fidelity, lower density; useful when line structure matters.

## Density table (measured on ~68k chars of dense Python, high-res tier)

Both the image and text sides are measured through Anthropic's `count_tokens`
(reproduce with `optc bench --count-tokens`); the plain-text baseline is 27,274 tokens.

| cell | cols | rows/pg | pages | image tokens | src chars / image token | text tokens | ratio |
|---|---|---|---|---|---|---|---|
| 5×8 | 513 | 181 | 1 | 3,588 | **19.0** | 27,274 | **7.6×** |
| 8×16 | 321 | 90 | 3 | 11,408 | 6.0 | 27,274 | 2.4× |
| 12×24 | 214 | 60 | 6 | 25,484 | 2.7 | 27,274 | 1.1× — barely beats text |

Measured on dense code — the favorable case. Sparse prose (~3.5 chars/text-token)
compresses far less and often loses, which is what the profitability gate exists for.

**Why 5×8 wins and big cells lose.** At 5×8, ~19 source chars ride on each visual
token — well above dense code's measured ~2.5 chars/text-token, so the image is ~7.6×
cheaper. Grow the glyphs and each visual token carries fewer chars until the image
costs more than the text (12×24 is already only 1.1×). The crossover is exactly the
fidelity/compression tradeoff: bigger glyphs are more legible but cost more per
character. The standard tier (1568-token cap) shows the same shape at ~⅓ the page
capacity.

Default cell is **5×8**, gated to the `claude-fable-5` allowlist (the reader shown to
handle dense rendering). Choose a larger `--cell` for more fidelity at less savings.
