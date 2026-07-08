"""Anthropic-compatible interception proxy.

Point Claude Code at it with ``ANTHROPIC_BASE_URL``. It rewrites the request body
for ``POST /v1/messages`` (swapping bulky text for dense images), forwards
everything else untouched, and streams responses back verbatim. It never fails a
request it can't transform: any error forwards the original bytes unchanged.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from .config import Config
from .telemetry import Telemetry, savings_tokens
from .tokens import build_count_tokens_body, count_tokens
from .transform import transform_messages

# Headers we must not forward verbatim (hop-by-hop or recomputed by the client).
_HOP_BY_HOP = frozenset(
    {
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "accept-encoding",
    }
)
_RESP_DROP = frozenset({"connection", "keep-alive", "transfer-encoding", "content-length"})

# Anthropic beta for the server-side refusal fallback: a false-positive safety
# refusal on the primary model is transparently re-served by a fallback model
# within the same request instead of failing the turn.
FALLBACK_BETA = "server-side-fallback-2026-06-01"


def _forward_headers(headers, cfg: Config) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in _HOP_BY_HOP:
            continue
        out[k] = v
    out["accept-encoding"] = "identity"  # keep responses parseable + simple to forward
    out.setdefault("anthropic-version", "2023-06-01")
    if cfg.api_key and "x-api-key" not in {k.lower() for k in out} and "authorization" not in {
        k.lower() for k in out
    }:
        out["x-api-key"] = cfg.api_key
    return out


def _resp_headers(resp: httpx.Response) -> dict[str, str]:
    return {k: v for k, v in resp.headers.items() if k.lower() not in _RESP_DROP}


class _UsageTap:
    """Incrementally extracts token usage + stop_reason from an SSE (or JSON) body."""

    def __init__(self) -> None:
        self.input = 0
        self.cache_create = 0
        self.cache_read = 0
        self.output = 0
        self.stop_reason: str | None = None
        self._buf = b""

    def feed_sse(self, chunk: bytes) -> None:
        self._buf += chunk
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == b"[DONE]":
                continue
            try:
                self._consume(json.loads(payload))
            except Exception:
                pass

    def feed_json(self, body: bytes) -> None:
        try:
            self._consume(json.loads(body))
        except Exception:
            pass

    def _consume(self, obj: dict) -> None:
        if not isinstance(obj, dict):
            return
        usage = None
        t = obj.get("type")
        if t == "message_start":
            usage = obj.get("message", {}).get("usage")
        elif t == "message_delta":
            usage = obj.get("usage")
            sr = obj.get("delta", {}).get("stop_reason")
            if sr:
                self.stop_reason = sr
        elif "usage" in obj:  # non-streaming JSON message
            usage = obj.get("usage")
            self.stop_reason = obj.get("stop_reason", self.stop_reason)
        if isinstance(usage, dict):
            self.input = usage.get("input_tokens") or self.input
            self.cache_create = usage.get("cache_creation_input_tokens") or self.cache_create
            self.cache_read = usage.get("cache_read_input_tokens") or self.cache_read
            self.output = usage.get("output_tokens") or self.output


def _system_sha8(body) -> str | None:
    if not isinstance(body, dict):
        return None
    system = body.get("system")
    if isinstance(system, list):
        system = "".join(b.get("text", "") for b in system if isinstance(b, dict))
    if not isinstance(system, str) or not system:
        return None
    return hashlib.sha256(system.encode("utf-8", "ignore")).hexdigest()[:8]


async def _stream_upstream(client, method, url, headers, content):
    request = client.build_request(method, url, headers=headers, content=content)
    resp = await client.send(request, stream=True)
    return resp


async def handle_messages(request: Request) -> StreamingResponse:
    cfg: Config = request.app.state.cfg
    client: httpx.AsyncClient = request.app.state.client
    tele: Telemetry = request.app.state.telemetry
    started = time.monotonic()

    raw = await request.body()
    up_headers = _forward_headers(request.headers, cfg)

    body = None
    try:
        body = json.loads(raw)
    except Exception:
        body = None

    forward = raw
    info = None
    compressed = False
    out_body = None
    transform_ok = True
    allow = isinstance(body, dict) and cfg.allows_model(body.get("model"))
    if allow:
        try:
            result = transform_messages(
                body, cell=cfg.cell, min_chars=cfg.min_chars, image_system=cfg.image_system
            )
            info = result.info
            if info.compressed:
                out_body = result.body
                compressed = True
        except Exception:
            transform_ok = False
            info = None
            tele.log({"event": "transform_error", "model": body.get("model")})

    # Server-side refusal fallback. Fable-class models can return a false-positive
    # safety `refusal` on benign content (infra/security code); without a fallback
    # that turn just fails. Inject it for every allowlisted request (imaged or not:
    # the classifier fires on content, not modality). Skipped when the transform
    # threw, so the "forward the original bytes unchanged on error" guarantee holds.
    # Never mutates `body`, so the count_tokens baseline still probes the true
    # text counterfactual.
    fallback_on = False
    if allow and transform_ok and cfg.fallback_model and body.get("model") != cfg.fallback_model:
        base = out_body if out_body is not None else body
        if "fallbacks" not in base:
            base = {**base, "fallbacks": [{"model": cfg.fallback_model}]}
        out_body = base
        fallback_on = True

    if out_body is not None:
        forward = json.dumps(out_body).encode("utf-8")

    fwd_headers = up_headers
    if fallback_on:
        fwd_headers = dict(up_headers)
        existing = next((k for k in fwd_headers if k.lower() == "anthropic-beta"), None)
        prior = fwd_headers.pop(existing) if existing else ""
        betas = [b.strip() for b in prior.split(",") if b.strip()]
        if FALLBACK_BETA not in betas:
            betas.append(FALLBACK_BETA)
        fwd_headers["anthropic-beta"] = ",".join(betas)

    baseline_task = None
    if compressed and build_count_tokens_body(body) is not None:
        baseline_task = asyncio.create_task(
            count_tokens(client, cfg.upstream, up_headers, body)
        )

    resp = await _stream_upstream(client, "POST", f"{cfg.upstream}/v1/messages", fwd_headers, forward)
    # If the transformed (imaged) request is rejected for what we did to it — too
    # large (413) or malformed (400) — fall back to the caller's original bytes so the
    # turn still succeeds. (429/5xx are upstream conditions; retrying the larger text
    # body wouldn't help, so those pass through as-is.)
    if compressed and resp.status_code in (400, 413):
        await resp.aclose()
        if baseline_task is not None:
            baseline_task.cancel()
            baseline_task = None
        tele.log({"event": "transformed_rejected", "status": resp.status_code, "model": body.get("model")})
        compressed = False
        resp = await _stream_upstream(client, "POST", f"{cfg.upstream}/v1/messages", up_headers, raw)
    is_sse = "text/event-stream" in resp.headers.get("content-type", "")
    encoded = bool(resp.headers.get("content-encoding"))
    tap = _UsageTap()

    async def body_iter():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
                if compressed and not encoded:
                    (tap.feed_sse if is_sse else tap.feed_json)(chunk)
        finally:
            await resp.aclose()
            if compressed and baseline_task is not None:
                await _finalize(tele, cfg, info, body, tap, baseline_task, resp.status_code, started)

    return StreamingResponse(
        body_iter(), status_code=resp.status_code, headers=_resp_headers(resp)
    )


async def _finalize(tele, cfg, info, orig_body, tap, baseline_task, status, started):
    try:
        baseline = await baseline_task
    except Exception:
        baseline = None
    actual_total = tap.input + tap.cache_create + tap.cache_read
    # Cache-aware effective savings (secondary view). Price BOTH sides under the same
    # observed cache state: if the real request read cache, the text counterfactual is
    # priced warm too. With no per-session prior to refine reuse, assume full reuse
    # (prev_cacheable = cacheable) — conservative, since it makes the text baseline cheaper.
    warm = baseline is not None and tap.cache_read > 0
    eff = savings_tokens(
        input_tokens=tap.input,
        cache_create=tap.cache_create,
        cache_read=tap.cache_read,
        baseline=baseline,
        baseline_cacheable=(baseline if warm else 0),
        prev_cacheable=(baseline if warm else 0),
    )
    row = {
        "event": "messages",
        "model": info.model,
        "tier": info.tier,
        "status": status,
        "stop_reason": tap.stop_reason,
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
        "input_tokens": tap.input,
        "cache_creation_input_tokens": tap.cache_create,
        "cache_read_input_tokens": tap.cache_read,
        "output_tokens": tap.output,
        "actual_input_tokens": actual_total,
        "baseline_tokens": baseline,
        "token_cut": (baseline - actual_total) if baseline is not None else None,
        "effective_savings_tokens": round(eff, 1) if eff is not None else None,
        "image_count": info.image_count,
        "image_pixels": info.image_pixels,
        "imaged_chars": info.imaged_chars,
        "dropped_chars": info.dropped_chars,
        "blocks_imaged": info.blocks_imaged,
        "system_sha8": _system_sha8(orig_body),
        "unknown_static_tags": info.unknown_static_tags,
        "passthrough_reasons": info.passthrough_reasons,
    }
    # Only trust savings when the turn actually succeeded and reported usage. A failed
    # turn (non-200), an unparsed body (empty tap), or a refusal would otherwise log
    # token_cut = baseline - 0 = baseline — a fabricated "win" on a turn that didn't work.
    trustworthy = status == 200 and actual_total > 0 and tap.stop_reason != "refusal"
    if not trustworthy:
        row["token_cut"] = None
        row["effective_savings_tokens"] = None
    tele.log(row)


async def passthrough(request: Request) -> StreamingResponse:
    cfg: Config = request.app.state.cfg
    client: httpx.AsyncClient = request.app.state.client
    raw = await request.body()
    up_headers = _forward_headers(request.headers, cfg)
    url = cfg.upstream + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    resp = await _stream_upstream(client, request.method, url, up_headers, raw)

    async def body_iter():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(
        body_iter(), status_code=resp.status_code, headers=_resp_headers(resp)
    )


def build_app(cfg: Config, client: httpx.AsyncClient | None = None) -> Starlette:
    @asynccontextmanager
    async def lifespan(app: Starlette):
        app.state.cfg = cfg
        app.state.telemetry = Telemetry(cfg.resolved_log_path)
        owns_client = client is None
        app.state.client = client or httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
        try:
            yield
        finally:
            if owns_client:
                await app.state.client.aclose()

    routes = [
        Route("/v1/messages/count_tokens", passthrough, methods=["POST"]),
        Route("/v1/messages", handle_messages, methods=["POST"]),
        Route("/{path:path}", passthrough, methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]),
    ]
    return Starlette(routes=routes, lifespan=lifespan)
