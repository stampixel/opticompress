# Honesty: what this does and doesn't save

`opticompress` is built to never overclaim. This document is the fine print.

## When imaging saves tokens — and when it costs more

Claude prices an image by pixel area (`ceil(w/28)·ceil(h/28)`, capped), **not** by a
small flat cost. So the question is always: does the image carry more characters per
visual token than text carries per text token (~3.3–4.0 chars/text-token)?

| Input | Outcome |
|---|---|
| Bulky (≥ 6000 chars), dense, on a capable reader | Image ~3–5× cheaper → **imaged** |
| Short prompt / small tool result | Image costs more → **left as text** |
| Legible large font (12×24, 16×32) | < ~2.7 chars/visual-token → **gate declines** |
| The live user turn, assistant output, error tool results | **Never touched** |

Rendering text as an image is *not* a universal win on Claude. It pays only in the
narrow regime of bulky content rendered densely — which is exactly the regime where
`tool_result` bodies and pasted context live, and exactly where the profitability
gate fires.

## DeepSeek-OCR's curve vs. Claude's tokenizer

DeepSeek-OCR ([arXiv:2510.18234](https://arxiv.org/abs/2510.18234)) shows optical
compression is *feasible*: ~97% text reconstruction at <10× compression, ~60% at
20×. But those ratios come from DeepSeek's **purpose-built** vision encoder (16×
downsampling to 64–400 vision tokens per page). Claude tokenizes images by **pixel
area**, a completely different function — so the compression you get on Claude is
whatever the pixel math yields (see [SIZING.md](SIZING.md)), typically ~5× at 5×8,
not DeepSeek's headline numbers. `opticompress` inherits the *idea*, not the ratios.

## Lossiness

Reading text back from an image is lossy, and misses are **silent confabulations**,
not errors — a language prior can repair a mangled word but has no signal on a hex
SHA. Mitigations:

- **Factsheet.** Exact-recall-critical strings (URLs, file paths, UUIDs, git SHAs,
  versions, CLI flags, big numbers, `CONST_IDS`, tickets/CVEs) are extracted and
  shipped as accompanying **text**, so identifiers survive even if the image is
  misread. Deterministic and byte-stable (cache-safe), budgeted to ~64 tokens with
  zero-redundancy identifiers protected first.
- **Model allowlist.** Dense 5×8 is legible to Fable-class readers; the default
  allowlist is `claude-fable-5`. Other models should use a larger `--cell` or stay
  off the list.
- **Latin-1 only.** Non-Latin-1 codepoints (CJK, smart punctuation, emoji) render as
  a placeholder box and are counted as `dropped`. Keep byte-exact content as text.

## The profitability gate is deliberately conservative

`transform._gate` over-counts the image (`× 1.10`) and under-counts the text
(`chars / 4.0`, plus intro+factsheet overhead) before deciding. A misprediction
therefore forgoes savings rather than emitting a net-loss image.

## What the telemetry claims — and doesn't

Each compressed request appends one JSONL row to `~/.opticompress/events.jsonl` with
measured quantities from the real response (`input_tokens`,
`cache_creation_input_tokens`, `cache_read_input_tokens`, `output_tokens`) and the
counterfactual baseline (`baseline_tokens`, from `count_tokens`).

- **`token_cut = baseline_tokens − actual_input_tokens`** is the headline metric: how
  many fewer input tokens the transformed request carried than the text version
  would have. It is **cache-agnostic** (cache changes the *price* of each token, not
  the count) and **can be negative** — it is never floored or hidden.
- **`effective_savings_tokens`** is a secondary, cache-aware estimate that prices
  both sides under the same observed cache state. Warmth is decided *only* by the
  real request's `cache_read_input_tokens > 0` — never by wall-clock guessing.
- A request without a trustworthy baseline probe contributes **nothing** (fields are
  `null`), and **refusals are excluded** (they emit ~no output and would look
  artificially cheap).
- `system_sha8` fingerprints the system prompt so you can detect cache drift (a
  changing hash across a session means the cached prefix broke).

## Run it yourself

**Measured bench numbers** (instead of the estimated defaults):

```bash
optc bench --count-tokens --api-key $ANTHROPIC_API_KEY
```

**End-to-end against a live Claude Code session:**

1. `optc proxy` in one terminal.
2. `ANTHROPIC_BASE_URL=http://127.0.0.1:47821 claude` in another.
3. Run a task that pulls in a large file or pastes a big block.
4. Inspect `~/.opticompress/events.jsonl`:
   - `image_count ≥ 1` and `token_cut > 0` on dense turns;
   - `cache_read_input_tokens > 0` from the second turn onward (the imaged prefix is
     caching);
   - `system_sha8` stable across turns.
5. **Fidelity check:** ask the model to quote an identifier that appears in a
   factsheet (should be exact) versus one that lives *only* in the image (may be
   confabulated). That contrast is the lossiness limit, made visible — and the
   reason the factsheet exists.

If the numbers don't come out positive on your workload, that's the tool being
honest: point `--models off`, raise `--min-chars`, or use a larger `--cell`.
