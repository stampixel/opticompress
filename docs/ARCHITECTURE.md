# Architecture

`opticompress` is a local, Anthropic-compatible HTTP proxy plus a rendering/
measurement core. Claude Code talks to it via `ANTHROPIC_BASE_URL`; it rewrites
`POST /v1/messages` to swap bulky text for dense images, and forwards everything
else untouched.

```
                     ANTHROPIC_BASE_URL=http://127.0.0.1:47821
Claude Code ───────────────▶ opticompress proxy ───────────────▶ api.anthropic.com
                               │  parse /v1/messages
                               │  model allowlisted?  ── no ─▶ forward unchanged
                               │  transform (in try)  ── err ─▶ forward unchanged
                               │    • pick bulky blocks
                               │    • profitability gate (measured)
                               │    • render dense PNG + factsheet
                               │    • relocate cache_control
                               │  count_tokens(original)  ← concurrent baseline probe
                               ▼
                            stream SSE response back verbatim (tee a copy for telemetry)
                               ▼
                            ~/.opticompress/events.jsonl  (measured savings)
```

## Modules

| Module | Responsibility |
|---|---|
| `cost.py` | Pure math: `visual_tokens = ceil(w/28)·ceil(h/28)`, `resize_to_caps`, `image_cost_tokens`, resolution `Tier`s, `tier_for(model)`. |
| `fonts.py` | Bitmap-font loading (Spleen BDF → Pillow `.pil`), the `CELLS` density table, glyph coverage, and synthesized placeholder / newline glyphs. |
| `render.py` | `render_pages(text, cell, tier, reflow)` → deterministic PNG `Page`s; text prep (minify, tab-expand, reflow with the ↵ marker), pagination under caps, `page_to_image_block`. |
| `factsheet.py` | Regex extraction of exact-recall-critical strings; substring-collapse dedupe; shape-tiered 64-token budget; deterministic ordering. |
| `transform.py` | `transform_messages(body)` → rewritten body + `TransformInfo`; block selection, profitability gate, image+factsheet assembly, `cache_control` relocation, optional system-slab imaging. |
| `tokens.py` | `count_tokens` client + `build_count_tokens_body` (field filter, orphan `tool_use` patch). |
| `telemetry.py` | JSONL writer + cache-aware savings math (`savings_tokens`, `actual_effective`, `baseline_effective`). |
| `proxy.py` | Starlette app: `/v1/messages` (transform + stream), `/v1/messages/count_tokens` (passthrough), catch-all passthrough; the SSE `_UsageTap`; fail-safe forwarding. |
| `bench.py` | Density sweep (`sweep`) + `default_corpus` (the package's own source). |
| `report.py` | Text / JSON / CSV formatting for `render` and `bench`. |
| `config.py` | `Config` dataclass; `OPTC_*` env resolution; model allowlist; log path. |
| `cli.py` | `optc proxy | render | bench`. |

## Proxy request lifecycle (`handle_messages`)

1. **Read** the raw body; parse JSON (parse failure → forward raw).
2. **Allowlist** — if `model` isn't allowed (default `claude-fable-5`) or imaging is
   disabled, forward byte-identical.
3. **Transform inside `try`** — any exception logs `transform_error` and forwards
   the original bytes. This is the core safety guarantee: a transform bug degrades
   to a no-op, never a failed request.
4. **Baseline probe** — if the request was compressed, fire `count_tokens` on the
   *original* (counterfactual) body concurrently. The endpoint is free and unbilled,
   and the call overlaps the real forward, so its latency is hidden.
5. **Forward** to `<upstream>/v1/messages` with filtered headers: hop-by-hop dropped,
   `anthropic-version` / `anthropic-beta` / the API key forwarded, and
   `accept-encoding: identity` set so the response is parseable and simple to relay.
6. **Stream** the upstream response back verbatim as a `StreamingResponse`, teeing a
   copy into `_UsageTap` (SSE or JSON) to accumulate `usage` and `stop_reason` — the
   client path is never blocked on or altered by the tee.
7. **Telemetry** — once the stream drains, await the baseline, compute `token_cut`
   and the secondary cache-aware `effective_savings_tokens`, and append one JSONL row.

`passthrough` handles `count_tokens`, `/v1/models`, batches, files, and anything
non-Anthropic: forward method/path/query/headers/body unchanged, stream back.

## Transform decision procedure

For each **user** message, for each content block:

- **`tool_result`** — skip if it's on the final (live) message (the fresh output the
  model must act on this turn), if `is_error` (the API forbids images inside an error
  result), if non-text content, or if below `min_chars` (default 6000). Otherwise run
  the gate; if profitable, replace `content` with `[intro, image(s), factsheet]`.
- **`text`** — never in the final message (that's the live prompt). Otherwise same
  threshold + gate; on success emit `[intro, image(s), factsheet]`, moving any
  `cache_control` onto the last emitted block.
- Assistant turns, the system prompt (by default), short blocks, and requests that
  already contain an image are left untouched. Every skip is tallied in
  `passthrough_reasons`.

The **profitability gate** (`transform._gate`) renders once and compares
`image_tokens × 1.10 + overhead` against `len(text) / 4.0` — it over-counts the
image and under-counts the text, so a misprediction forgoes savings rather than
emitting a net-loss image.

**`cache_control` is relocated, never added.** Images live inside user messages /
`tool_result` content (the API rejects images in `system`). The optional
`image_system=True` path splits the system prompt into a byte-stable static slab and
per-turn-volatile tags (`<env>`, `<git_status>`, …), images the static slab into the
first user message, and leaves the dynamic text in `system`.

## Fail-safe guarantees

- Any transform exception → original request forwarded unchanged.
- `count_tokens` failure → baseline is `None`, the row contributes no savings; the
  request proceeds.
- Telemetry writes are best-effort and never raise into the request path.
- SSE bytes are relayed verbatim; only a copy is parsed.
- A transformed request rejected by the API (`400`/`413`, e.g. too many/too-large
  images) → the caller's original bytes are re-forwarded so the turn still completes.
- A false-positive safety `refusal` on an allowlisted model → transparently re-served
  by `OPTC_FALLBACK` (server-side fallback) rather than failing the turn.
- Savings are recorded only on a successful turn (`status == 200`) that reported usage;
  a failed, unparsed, or refused turn logs `null`, never a fabricated cut.

## Configuration (`OPTC_*` env, overridden by CLI flags)

| Env | Flag | Default | Meaning |
|---|---|---|---|
| `OPTC_HOST` | `--host` | `127.0.0.1` | bind host |
| `OPTC_PORT` | `--port` | `47821` | bind port |
| `OPTC_UPSTREAM` | `--upstream` | `https://api.anthropic.com` | Anthropic base URL |
| `OPTC_MODELS` | `--models` | `claude-fable-5` | allowlist CSV; `off` disables imaging |
| `OPTC_CELL` | `--cell` | `5x8` | density rung |
| `OPTC_MIN_CHARS` | `--min-chars` | `6000` | minimum block size to image |
| `OPTC_IMAGE_SYSTEM` | `--image-system` | `false` | also image the static system slab |
| `OPTC_ENABLED` | `--disabled` | `true` | master switch |
| `OPTC_LOG` | `--log` | `~/.opticompress/events.jsonl` | telemetry path |
| `OPTC_FALLBACK` | `--fallback` / `--no-fallback` | `claude-opus-4-8` | model that re-serves a request when the allowlisted model returns a safety `refusal`; `off` disables |
| `ANTHROPIC_API_KEY` | (env) | (forward client's) | key injected into upstream requests when the client sends none — env only for `proxy` (`render`/`bench` also take `--api-key`) |

## Tests

```bash
uv pip install -e '.[dev]' && pytest -q
```

The suite covers the cost math, deterministic rendering, the factsheet, the transform
(including cache-safety, the safety rules, and the live-turn guard), the proxy
(passthrough, SSE relay, fail-safe, the refusal fallback, transformed-request retry,
and the empty-tap / warm savings guards) against a mock upstream, and the savings
accounting.
