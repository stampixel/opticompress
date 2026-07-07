# opticompress

**Optical context compression for Claude Code.** A local proxy that renders bulky
context into dense images so Claude reads *pixels* instead of *text tokens* — a
practical, deliberately honest application of DeepSeek-OCR's "Contexts Optical
Compression" ([arXiv:2510.18234](https://arxiv.org/abs/2510.18234)).

[![tests](https://github.com/stampixel/opticompress/actions/workflows/test.yml/badge.svg)](https://github.com/stampixel/opticompress/actions/workflows/test.yml)
[![demo](https://img.shields.io/badge/demo-stampixel.github.io%2Fopticompress-f2b53c)](https://stampixel.github.io/opticompress/)
[![arXiv](https://img.shields.io/badge/arXiv-2510.18234-b31b1b)](https://arxiv.org/abs/2510.18234)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

> **The honest one-liner:** this saves tokens only on *bulky* context rendered
> *densely*, and it is *lossy*. Rendering a short prompt as an image costs **more**
> tokens, not fewer. `opticompress` measures every substitution and only makes it
> when the image genuinely costs less — so on the wrong input it simply does nothing.

Live demo and the full write-up: **https://stampixel.github.io/opticompress/**

## Why this exists (and two things that aren't true)

The intuitive pitch — "a Claude Code hook grabs your prompt, turns it into an
image, and the model reads the image to save tokens" — is wrong in two ways, and
`opticompress` is built around the corrected version:

1. **A Claude Code hook cannot swap text for an image.** `UserPromptSubmit` can
   only *append* text or *block* a prompt; it can't replace the prompt or inject an
   image (confirmed in the hooks docs and by closed feature requests
   [claude-code#46761](https://github.com/anthropics/claude-code/issues/46761) and
   [#53330](https://github.com/anthropics/claude-code/issues/53330)). The only way
   to make the model receive an image *instead of* text is a **local proxy** Claude
   Code reaches through `ANTHROPIC_BASE_URL`. So `opticompress` is a proxy.

2. **On Claude, naively imaging text costs *more* tokens, not fewer.** Claude bills
   an image at `ceil(width/28) × ceil(height/28)` visual tokens (capped at 1568, or
   4784 on Fable 5 / Opus 4.8 / Sonnet 5). A legibly-rendered ~500-word page (~670
   text tokens) costs ~1,500–4,800 image tokens. Savings appear only when thousands
   of characters are packed into one dense image, and that trades fidelity for
   compression (DeepSeek-OCR: ~97% reconstruction at <10×, ~60% at 20×).

So `opticompress` compresses only **bulky** blocks, renders them **densely**, gates
every substitution on **measured** profitability, keeps exact-recall-critical
strings (paths, SHAs, UUIDs, flags) as text, and restricts imaging to capable
readers. It never images short prompts, the live turn, model output, or (by
default) the system prompt.

## How it works

```
 Claude Code ──▶  optc proxy (127.0.0.1:47821)  ──▶  api.anthropic.com
                    │  POST /v1/messages
                    │   • pick bulky tool_result / pasted-context blocks
                    │   • profitability gate  (image tokens < text tokens?)
                    │   • render → dense PNG  +  text "factsheet" of identifiers
                    │   • relocate cache_control onto the imaged prefix
                    │   • ANY error → forward the original request unchanged
                    ▼
                 ~/.opticompress/events.jsonl   (measured token savings per turn)
```

Everything else (short prompts, the live turn, non-allowlisted models, requests
that already contain images) is forwarded byte-for-byte, and responses stream back
verbatim. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/SIZING.md`](docs/SIZING.md), and [`docs/HONESTY.md`](docs/HONESTY.md).

## Install

```bash
pipx install opticompress          # or:  uv tool install opticompress  /  pip install opticompress
```

Python 3.10+. Bundles the [Spleen](https://github.com/fcambus/spleen) bitmap font
(BSD-2-Clause); no other assets or native dependencies.

## Quickstart — the proxy

```bash
optc proxy
# opticompress proxy on http://127.0.0.1:47821  [models=claude-fable-5 cell=5x8]
# Run Claude Code against it:
#
#     ANTHROPIC_BASE_URL=http://127.0.0.1:47821 claude
```

Use Claude Code as usual. The proxy images large `tool_result` bodies (file reads,
command output) and large pasted context, and logs measured savings to
`~/.opticompress/events.jsonl`. It can't break a session: any error forwards your
original request unchanged.

## The research demo — `render` and `bench`

```bash
optc render myfile.py --out ./out     # dense PNG page(s) + factsheet.txt + a token report
optc render myfile.py --count-tokens  # measure the real text baseline via the API
optc bench                            # density sweep + compression/fidelity table
optc bench --count-tokens             # measured baselines instead of estimates
```

`optc bench` with no input uses `opticompress`'s own source as a dense-code corpus:

```
cell    cols rows/pg pages  src_chars  img_tok  chars/tok  text_tok   ratio
---------------------------------------------------------------------------
5x8      513     181     1      62593     3312       18.9     16095    4.9x
8x16     321      90     3      62593    10396        6.0     16095    1.5x
12x24    214      60     5      62593    23368        2.7     16095    0.7x  <- loses to text
16x32    160      45     9      62593    41676        1.5     16095    0.4x  <- loses to text
```

At **5×8** on real dense code, one image carries ~19 source characters per visual
token — roughly **5× cheaper than text**. At **16×32** (verbatim-legible) the image
costs *more* than the text. That crossover is the DeepSeek-OCR tradeoff, measured
against Claude's own tokenizer. (Baselines are estimated; `--count-tokens` measures
them via Anthropic's `count_tokens` endpoint.)

## When it saves vs. when it costs more

| Situation | Result |
|---|---|
| A large `tool_result` / pasted block (≥ 6000 chars), dense, on Fable 5 | **Saves** (~3–5×), imaged |
| A short prompt or a small tool result | Costs more, **left as text** |
| Legible large font (12×24, 16×32) | Costs more, gate **declines** |
| Content full of unique identifiers | Imaged **+ a text factsheet** so identifiers survive |
| A non-allowlisted model, or an already-image request | **Passthrough**, byte-identical |

## Configuration

Every setting is an `OPTC_*` env var and a `proxy` flag (flag wins):

| Env | Flag | Default | Meaning |
|---|---|---|---|
| `OPTC_HOST` | `--host` | `127.0.0.1` | bind host |
| `OPTC_PORT` | `--port` | `47821` | bind port |
| `OPTC_UPSTREAM` | `--upstream` | `https://api.anthropic.com` | Anthropic base URL |
| `OPTC_MODELS` | `--models` | `claude-fable-5` | allowlist CSV; `off` disables imaging |
| `OPTC_CELL` | `--cell` | `5x8` | density rung (`5x8`, `8x16`, `12x24`, `16x32`) |
| `OPTC_MIN_CHARS` | `--min-chars` | `6000` | minimum block size to image |
| `OPTC_IMAGE_SYSTEM` | `--image-system` | `false` | also image the static system prompt (opt-in) |
| `OPTC_ENABLED` | `--disabled` | `true` | master switch |
| `OPTC_LOG` | `--log` | `~/.opticompress/events.jsonl` | telemetry path |

## Troubleshooting

- **It isn't compressing anything.** Check the model is allowlisted (default is
  `claude-fable-5` only — add yours with `--models a,b`), that blocks clear
  `--min-chars` (6000), and that they're actually profitable. Watch
  `~/.opticompress/events.jsonl`: `passthrough_reasons` tells you why.
- **`Address already in use`.** Another proxy is on the port — use `--port`.
- **Claude Code can't connect.** `ANTHROPIC_BASE_URL` must be the full URL,
  e.g. `http://127.0.0.1:47821` (with the scheme).
- **Non-English text renders as boxes.** The bundled font covers ASCII + Latin-1;
  other scripts become placeholders and count as `dropped`. Keep such content as
  text (`--models off`, or raise `--min-chars`).
- **The log shows a negative `token_cut`.** That's the tool being honest. The gate
  avoids emitting a net-loss image, but telemetry reports reality. Try a denser
  `--cell`, or accept that this workload isn't a fit.
- **Turn it off without stopping the proxy.** `--models off` (plain passthrough).

## Limitations

- **Lossy.** Verbatim recall from an image is unreliable; misses are silent
  confabulations, not errors. That's why identifiers ride along as a text factsheet
  and byte-exact content should stay text.
- **Model-dependent.** Dense 5×8 is legible to Fable-class readers; other models
  should use a larger `--cell` or stay off the allowlist.
- **Latin-1 glyphs.** Other scripts (CJK, smart punctuation, emoji) render as a
  placeholder box.

## Development

```bash
uv venv && uv pip install -e '.[dev]'
pytest -q        # cost math, deterministic rendering, factsheet, transform,
                 # cache-safety, proxy/SSE, savings, CLI
```

## References

- Wei, Sun & Li (DeepSeek-AI), *DeepSeek-OCR: Contexts Optical Compression*, 2025 —
  the idea this tool applies. [arXiv:2510.18234](https://arxiv.org/abs/2510.18234)
- Encoder lineage the paper builds on: SAM (Kirillov et al., 2023), CLIP (Radford et
  al., 2021), Vary (Wei et al., 2024); OCR baselines GOT-OCR2.0 and Nougat.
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
