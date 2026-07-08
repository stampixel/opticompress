"""``optc`` — optical context compression for Claude Code.

Subcommands:
  proxy    run the ANTHROPIC_BASE_URL interceptor (live token savings in Claude Code)
  render   render text/file/stdin to dense PNG page(s) + factsheet + a token report
  bench    sweep density rungs and print the compression / fidelity table
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace

from . import __version__
from .config import Config
from .cost import HIGH_RES, STANDARD, image_cost_tokens, tier_for
from .fonts import CELLS


def _read_input(args) -> str | None:
    text = getattr(args, "text", None)
    if text is not None:
        return text
    src = getattr(args, "input", None)
    if src and src != "-":
        with open(src, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    if src == "-" or not sys.stdin.isatty():
        return sys.stdin.read()
    return None


def _tier_for(args, model):
    choice = getattr(args, "tier", "auto")
    if choice == "standard":
        return STANDARD
    if choice in ("high", "high-res", "highres"):
        return HIGH_RES
    return tier_for(model)


def _models(value):
    if value is None:
        return None
    return tuple(p.strip() for p in value.split(",") if p.strip())


# --------------------------------------------------------------------------- render
def _cmd_render(args) -> int:
    from .factsheet import factsheet_text
    from .render import page_to_image_block, render_pages
    from .report import format_render_report

    text = _read_input(args)
    if not text:
        print("render: provide a FILE, --text, or piped stdin", file=sys.stderr)
        return 2
    model = args.model
    tier = _tier_for(args, model)
    pages = render_pages(text, cell=args.cell, tier=tier, reflow=not args.no_reflow)
    factsheet = "" if args.no_factsheet else factsheet_text(text)

    text_tokens = None
    if args.count_tokens:
        text_tokens = _measure_text_tokens(text, model, args)

    if args.json:
        import json

        blocks = [page_to_image_block(p.png) for p in pages]
        out = {
            "model": model,
            "tier": tier.name,
            "pages": [
                {"width": p.width, "height": p.height, "tokens": image_cost_tokens(p.width, p.height, tier)}
                for p in pages
            ],
            "image_tokens": sum(image_cost_tokens(p.width, p.height, tier) for p in pages),
            "source_chars": len(text),
            "dropped_chars": sum(p.dropped for p in pages),
            "factsheet": factsheet,
            "text_tokens": text_tokens,
            "image_blocks": blocks if args.emit_blocks else None,
        }
        print(json.dumps(out, indent=2))
    else:
        print(format_render_report(text, pages, tier, model, factsheet, text_tokens))

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for i, p in enumerate(pages):
            with open(os.path.join(args.out, f"page-{i:03d}.png"), "wb") as fh:
                fh.write(p.png)
        if factsheet:
            with open(os.path.join(args.out, "factsheet.txt"), "w", encoding="utf-8") as fh:
                fh.write(factsheet + "\n")
        print(f"\nwrote {len(pages)} page(s) to {args.out}/", file=sys.stderr)
    return 0


# --------------------------------------------------------------------------- bench
def _cmd_bench(args) -> int:
    from .bench import default_corpus, sweep
    from .report import bench_to_csv, bench_to_json, format_bench_table

    text = _read_input(args)
    if not text:
        text = default_corpus()
        print(f"bench: no input given — using this package's own source ({len(text)} chars)\n", file=sys.stderr)

    model = args.model
    tier = _tier_for(args, model)
    cells = _models(args.cells) or None
    if cells:
        cells = list(cells)
        bad = [c for c in cells if c not in CELLS]
        if bad:
            print(f"bench: unknown cell(s): {', '.join(bad)}. valid: {', '.join(CELLS)}", file=sys.stderr)
            return 2

    text_tokens = None
    if args.count_tokens:
        text_tokens = _measure_text_tokens(text, model, args)
        if text_tokens is None:
            print("bench: count_tokens failed (no/invalid API key?) — falling back to estimate", file=sys.stderr)

    rows = sweep(text, cells=cells, tier=tier, model=model, text_tokens=text_tokens)

    if args.json:
        print(bench_to_json(rows, model))
    elif args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as fh:
            fh.write(bench_to_csv(rows))
        print(f"wrote {args.csv}", file=sys.stderr)
    else:
        print(format_bench_table(rows, model))

    if args.emit_site:
        _emit_site(text, rows, model, args)
    return 0


def _emit_site(text, rows, model, args) -> None:
    import json

    from .bench import to_dicts
    from .render import render_pages

    # Dev-only flag: write into the repo's site/assets. Find the repo root (nearest
    # ancestor of the CWD or this package that has both pyproject.toml and site/),
    # rather than blindly walking up from the package dir — which lands in
    # site-packages/site/assets on a wheel install and writes to the wrong place.
    root = None
    for base in (os.getcwd(), os.path.dirname(os.path.abspath(__file__))):
        d = base
        while True:
            if os.path.isfile(os.path.join(d, "pyproject.toml")) and os.path.isdir(os.path.join(d, "site")):
                root = os.path.join(d, "site", "assets")
                break
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
        if root:
            break
    if root is None:
        print("bench: --emit-site must run from a source checkout (no site/ dir found)", file=sys.stderr)
        return
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "bench.json"), "w", encoding="utf-8") as fh:
        json.dump({"model": model, "measured": bool(rows and rows[0].text_measured), "rows": to_dicts(rows)}, fh, indent=2)
    sample = render_pages(text, cell="5x8", tier=_tier_for(args, model))
    if sample:
        with open(os.path.join(root, "sample.png"), "wb") as fh:
            fh.write(sample[0].png)
    print(f"emitted site assets to {root}/", file=sys.stderr)


def _measure_text_tokens(text, model, args):
    import asyncio

    import httpx

    from .tokens import count_tokens

    api_key = getattr(args, "api_key", None) or os.environ.get("ANTHROPIC_API_KEY")
    upstream = (getattr(args, "upstream", None) or "https://api.anthropic.com").rstrip("/")
    if not api_key:
        return None

    async def run():
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        body = {"model": model, "messages": [{"role": "user", "content": text}]}
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await count_tokens(client, upstream, headers, body)

    try:
        return asyncio.run(run())
    except Exception:
        return None


# --------------------------------------------------------------------------- proxy
def _cmd_proxy(args) -> int:
    import uvicorn

    from .proxy import build_app

    cfg = Config.from_env().merge(
        host=args.host,
        port=args.port,
        upstream=(args.upstream.rstrip("/") if args.upstream else None),
        models=_models(args.models),
        cell=args.cell,
        min_chars=args.min_chars,
        log_path=args.log,
        image_system=(True if args.image_system else None),
        enabled=(False if args.disabled else None),
    )
    if args.no_fallback:
        cfg = replace(cfg, fallback_model=None)
    elif args.fallback:
        cfg = replace(cfg, fallback_model=args.fallback)
    app = build_app(cfg)
    base = f"http://{cfg.host}:{cfg.port}"
    state = "imaging OFF (passthrough)" if not cfg.imaging_enabled else f"models={','.join(cfg.models)} cell={cfg.cell} fallback={cfg.fallback_model or 'off'}"
    print(f"opticompress proxy on {base}  [{state}]")
    print(f"log: {cfg.resolved_log_path}\n")
    print("Run Claude Code against it:\n")
    print(f"    ANTHROPIC_BASE_URL={base} claude\n")
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning")
    return 0


# --------------------------------------------------------------------------- parser
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="optc", description="Optical context compression for Claude Code")
    p.add_argument("--version", action="version", version=f"opticompress {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    cells = ",".join(CELLS)

    pr = sub.add_parser("render", help="render text/file/stdin to dense PNG page(s) + token report")
    pr.add_argument("input", nargs="?", help="input file, or - for stdin")
    pr.add_argument("--text", help="inline text instead of a file")
    pr.add_argument("--cell", default="5x8", choices=list(CELLS), help="density rung (default 5x8)")
    pr.add_argument("--tier", default="auto", choices=["auto", "standard", "high"], help="resolution tier")
    pr.add_argument("--model", default="claude-fable-5", help="model (selects tier when --tier auto)")
    pr.add_argument("--out", help="directory to write page-NNN.png + factsheet.txt")
    pr.add_argument("--no-factsheet", action="store_true")
    pr.add_argument("--no-reflow", action="store_true", help="one source line per row (higher fidelity, less dense)")
    pr.add_argument("--count-tokens", action="store_true", help="measure the text baseline via the API")
    pr.add_argument("--api-key", help="API key for --count-tokens (else ANTHROPIC_API_KEY)")
    pr.add_argument("--json", action="store_true")
    pr.add_argument("--emit-blocks", action="store_true", help="include base64 image blocks in --json output")
    pr.set_defaults(func=_cmd_render)

    pb = sub.add_parser("bench", help="sweep density rungs; print the compression/fidelity table")
    pb.add_argument("input", nargs="?", help="input file, - for stdin, or omit to use this package's source")
    pb.add_argument("--text", help="inline text instead of a file")
    pb.add_argument("--cells", default=cells, help=f"comma list of rungs (default {cells})")
    pb.add_argument("--tier", default="auto", choices=["auto", "standard", "high"])
    pb.add_argument("--model", default="claude-fable-5")
    pb.add_argument("--count-tokens", action="store_true", help="measure text baseline via the API")
    pb.add_argument("--api-key", help="API key for --count-tokens (else ANTHROPIC_API_KEY)")
    pb.add_argument("--emit-site", action="store_true", help="write site/assets/{bench.json,sample.png}")
    pb.add_argument("--csv", help="write rows to this CSV path")
    pb.add_argument("--json", action="store_true")
    pb.set_defaults(func=_cmd_bench)

    pp = sub.add_parser("proxy", help="run the ANTHROPIC_BASE_URL interceptor")
    pp.add_argument("--host", help="bind host (default 127.0.0.1)")
    pp.add_argument("--port", type=int, help="bind port (default 47821)")
    pp.add_argument("--upstream", help="Anthropic base URL (default https://api.anthropic.com)")
    pp.add_argument("--models", help="allowlist CSV, or 'off' to disable imaging (default claude-fable-5)")
    pp.add_argument("--cell", choices=list(CELLS), help="density rung (default 5x8)")
    pp.add_argument("--min-chars", type=int, help="minimum block size to image (default 6000)")
    pp.add_argument("--image-system", action="store_true", help="also image the static system prompt (opt-in)")
    pp.add_argument("--disabled", action="store_true", help="run as a plain passthrough proxy")
    pp.add_argument("--log", help="telemetry JSONL path")
    pp.add_argument("--fallback", help="model that serves a request if the allowlisted model returns a safety refusal (default claude-opus-4-8)")
    pp.add_argument("--no-fallback", action="store_true", help="disable the server-side refusal fallback")
    pp.set_defaults(func=_cmd_proxy)

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        # Downstream pipe closed (e.g. `optc bench | head`) — exit quietly.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
    except KeyboardInterrupt:
        return 130
    except OSError as e:
        # Unreadable file, port already in use, etc. — a clean message, not a traceback.
        print(f"optc: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
