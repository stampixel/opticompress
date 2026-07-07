# opticompress

**Optical context compression for Claude Code.** `opticompress` renders bulky
text context into dense images so Claude reads *pixels* instead of *text tokens* —
a practical, deliberately honest application of DeepSeek-OCR's "Contexts Optical
Compression" ([arXiv:2510.18234](https://arxiv.org/abs/2510.18234)).

> **The honest one-liner:** this only saves tokens on *bulky* context rendered
> *densely*, and it is *lossy*. Rendering a short prompt as an image costs **more**
> tokens, not fewer. `opticompress` measures every substitution and only makes it
> when the image genuinely costs less — so on the wrong input it simply does nothing.

---

## Why this exists (and two things that are not true)

The intuitive pitch — "a Claude Code hook grabs your prompt, turns it into an
image, and the model reads the image to save tokens" — is wrong in two ways, and
`opticompress` is designed around the corrected version:

1. **A Claude Code hook cannot swap text for an image.** The `UserPromptSubmit`
   hook can only *append* text or *block* a prompt; it can't replace the prompt or
   inject an image (confirmed in the hooks docs and by closed feature requests
   [claude-code#46761](https://github.com/anthropics/claude-code/issues/46761),
   [#53330](https://github.com/anthropics/claude-code/issues/53330)). The only way
   to make the model receive an image *instead of* text is a **local proxy** that
   Claude Code reaches through `ANTHROPIC_BASE_URL`. So `opticompress` is a proxy.

2. **On Claude, naively imaging text costs *more* tokens, not fewer.** Claude bills
   an image at `ceil(width/28) × ceil(height/28)` visual tokens (capped at 1568, or
   4784 on Fable 5 / Opus 4.8 / Sonnet 5). A legibly-rendered ~500-word page (~670
   text tokens) costs ~1,500–4,800 image tokens — 2–7× *worse*. Real savings appear
   only when thousands of characters are packed into one dense image, and that
   trades fidelity for compression. DeepSeek-OCR reports ~97% reconstruction at
   <10× compression but ~60% at 20×.

So `opticompress` compresses only **bulky** blocks, renders them **densely**, gates
every substitution on **measured** profitability, keeps exact-recall-critical
strings (paths, SHAs, UUIDs, flags) as accompanying **text**, and restricts imaging
to capable readers (default allowlist: `claude-fable-5`). It never images short
prompts, the live turn, model output, or (by default) the system prompt.

## Install

```bash
pipx install opticompress        # or:  uv tool install opticompress  /  pip install opticompress
```

Requires Python 3.10+. Bundles the [Spleen](https://github.com/fcambus/spleen)
bitmap font (BSD-2-Clause); no other assets or native deps.

## Quickstart — the proxy

```bash
optc proxy
# opticompress proxy on http://127.0.0.1:47821  [models=claude-fable-5 cell=5x8]
# Run Claude Code against it:
#
#     ANTHROPIC_BASE_URL=http://127.0.0.1:47821 claude
```

Then use Claude Code as usual. The proxy transparently images large `tool_result`
bodies (file reads, command output) and large pasted context, forwards everything
else untouched, streams responses back verbatim, and logs measured savings to
`~/.opticompress/events.jsonl`. **On any error it forwards your original request
unchanged** — it can't break a session.

Useful flags: `--models a,b` (allowlist; `off` disables imaging), `--cell 8x16`
(less dense, higher fidelity), `--min-chars N` (block size threshold),
`--image-system` (also image the static system prompt — opt-in), `--disabled`
(plain passthrough).

## The research demo — `render` and `bench`

`optc render` turns text/a file/stdin into dense PNG page(s) plus a factsheet and a
token report:

```bash
optc render myfile.py --out ./out        # writes page-000.png + factsheet.txt
optc render myfile.py --count-tokens      # measure the real text baseline via the API
```

`optc bench` sweeps the density rungs and prints the compression/fidelity curve.
With no input it uses `opticompress`'s own source as a dense-code corpus:

```
$ optc bench
cell    cols rows/pg pages  src_chars  img_tok  chars/tok  text_tok   ratio
---------------------------------------------------------------------------
5x8      513     181     1      62593     3312       18.9     16095    4.9x
8x16     321      90     3      62593    10396        6.0     16095    1.5x
12x24    214      60     5      62593    23368        2.7     16095    0.7x  <- loses to text
16x32    160      45     9      62593    41676        1.5     16095    0.4x  <- loses to text

text_tok estimated (pass --count-tokens for measured). ratio = text_tok / img_tok (>1 = image is cheaper).
```

At **5×8** on real dense code, one image carries ~19 source characters per visual
token — roughly **5× cheaper than text**. At **16×32** (verbatim-legible) the image
costs *more* than the text. That crossover *is* the DeepSeek-OCR tradeoff, measured
against Claude's own tokenizer. (These text baselines are estimated;
`--count-tokens` with an API key uses Anthropic's `count_tokens` endpoint for the
real number.)

## When it saves vs. when it costs more

| Situation | Result |
|---|---|
| A large `tool_result` / pasted block (≥ 6000 chars), dense, on Fable 5 | **Saves** (~3–5×) — imaged |
| A short prompt or a small tool result | Costs more — **left as text** |
| Legible large font (12×24, 16×32) | Costs more — gate **declines** |
| Content full of unique identifiers | Imaged **+ a text factsheet** so identifiers survive |
| A non-allowlisted model, or an already-image request | **Passthrough**, byte-identical |

## How it works (one paragraph)

The proxy parses `/v1/messages`, and if the model is allowlisted, hands the body to
a transform that renders each bulky, profitable block to a dense PNG (bitmap font,
byte-deterministic, sized to stay under Claude's image caps so the API never
resizes it), replaces the block's text with `[intro] + image(s) + [factsheet]`, and
relocates any `cache_control` breakpoint onto the last image so the imaged prefix
still caches. It fires Anthropic's free `count_tokens` on the original body
concurrently to measure the text baseline, forwards the (possibly rewritten)
request, streams the SSE response straight back, and logs a measured savings row.
See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/SIZING.md`](docs/SIZING.md),
and [`docs/HONESTY.md`](docs/HONESTY.md).

## Limitations (read these)

- **Lossy.** Verbatim recall of exact strings from an image is unreliable; that's
  why identifiers ride along as a text factsheet and byte-exact content should stay
  text. Misses are silent (the model may confabulate), not errors.
- **Model-dependent.** Dense 5×8 is legible to Fable-class models; other models
  should use a larger `--cell` or stay off the allowlist. Default allowlist is
  `claude-fable-5`.
- **Latin-1 glyphs.** The bundled bitmap font covers ASCII + Latin-1; other scripts
  (CJK, smart punctuation, emoji) render as a placeholder box and are counted as
  `dropped`.
- **Savings are conditional and measured.** The token cut can be negative on the
  wrong input; `opticompress` logs it honestly and the gate avoids emitting a
  net-loss image in the first place.

## Development

```bash
uv venv && uv pip install -e '.[dev]'
pytest -q        # 40 tests: cost math, deterministic rendering, factsheet, transform, cache, proxy/SSE, savings
```

## References

- Wei, Sun & Li (DeepSeek-AI), *DeepSeek-OCR: Contexts Optical Compression*, 2025 —
  the compression idea this tool applies. [arXiv:2510.18234](https://arxiv.org/abs/2510.18234)
- Vision-encoder lineage the paper builds on: SAM (Kirillov et al., 2023), CLIP
  (Radford et al., 2021), Vary (Wei et al., 2024); OCR baselines GOT-OCR2.0 (Wei et
  al., 2024) and Nougat (Blecher et al., 2023).
- Anthropic docs for the cost model: image tokenization (`ceil(w/28)×ceil(h/28)`),
  resolution tiers, and the `count_tokens` endpoint.

```bibtex
@misc{wei2025deepseekocr,
  title         = {DeepSeek-OCR: Contexts Optical Compression},
  author        = {Wei, Haoran and Sun, Yaofeng and Li, Yukun},
  year          = {2025},
  eprint        = {2510.18234},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CV},
  doi           = {10.48550/arXiv.2510.18234},
  url           = {https://arxiv.org/abs/2510.18234}
}
```

## License

MIT (see [LICENSE](LICENSE)). Bundles the Spleen font (BSD-2-Clause,
`src/opticompress/assets/fonts/LICENSE-spleen`).
