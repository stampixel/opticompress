import json

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from opticompress.config import Config
from opticompress.proxy import build_app

SSE = [
    b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":100,"cache_creation_input_tokens":0,"cache_read_input_tokens":0,"output_tokens":1}}}\n\n',
    b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}\n\n',
    b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":20}}\n\n',
    b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n",
]

# A 200 stream carrying no usage block at all — the empty-tap case.
SSE_NO_USAGE = [
    b'event: message_start\ndata: {"type":"message_start","message":{}}\n\n',
    b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n',
    b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n",
]

# A 200 stream that read cache (warm turn).
SSE_WARM = [
    b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":100,"cache_creation_input_tokens":0,"cache_read_input_tokens":5000,"output_tokens":1}}}\n\n',
    b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":20}}\n\n',
    b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n",
]


def _make_upstream(record, sse=None, reject_images=False):
    sse = SSE if sse is None else sse

    async def messages(request):
        b = await request.json()
        record.setdefault("bodies", []).append(b)
        record["body"] = b
        record["headers"] = {k.lower(): v for k, v in request.headers.items()}
        if reject_images and _has_image(b):
            return JSONResponse({"type": "error", "error": {"type": "request_too_large"}}, status_code=413)

        async def gen():
            for part in sse:
                yield part

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def count_tokens(request):
        record["count_called"] = True
        return JSONResponse({"input_tokens": 12345})

    async def catchall(request):
        return JSONResponse({"ok": True, "path": request.url.path})

    return Starlette(
        routes=[
            Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/{path:path}", catchall, methods=["GET", "POST"]),
        ]
    )


def _client(cfg, record, **upstream_kw):
    upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=_make_upstream(record, **upstream_kw)))
    return TestClient(build_app(cfg, client=upstream))


def _has_image(body):
    for m in body.get("messages", []):
        c = m.get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                return True
            if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                if any(isinstance(x, dict) and x.get("type") == "image" for x in b["content"]):
                    return True
    return False


def _bulky_body(model="claude-fable-5"):
    return {
        "model": model,
        "messages": [
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x" * 9000}]},
            {"role": "user", "content": "summarize the output above"},
        ],
    }


def test_transform_images_bulky_tool_result(tmp_path):
    rec = {}
    log = tmp_path / "events.jsonl"
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(log))
    with _client(cfg, rec) as c:
        r = c.post(
            "/v1/messages",
            json=_bulky_body(),
            headers={"x-api-key": "sk-test", "anthropic-version": "2023-06-01", "accept-encoding": "gzip"},
        )
    assert r.status_code == 200
    assert "message_stop" in r.text                       # SSE streamed back intact
    assert _has_image(rec["body"])                        # forwarded body was transformed
    assert rec["headers"].get("x-api-key") == "sk-test"   # auth forwarded
    assert rec["headers"].get("accept-encoding") == "identity"
    assert rec.get("count_called")                        # baseline probe fired
    rows = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    msg = next(r for r in rows if r.get("event") == "messages")
    assert msg["image_count"] >= 1
    assert msg["baseline_tokens"] == 12345
    assert msg["token_cut"] > 0


def test_disallowed_model_is_passthrough(tmp_path):
    rec = {}
    log = tmp_path / "events.jsonl"
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(log))
    with _client(cfg, rec) as c:
        r = c.post("/v1/messages", json=_bulky_body(model="claude-3-5-haiku-latest"))
    assert r.status_code == 200
    assert not _has_image(rec["body"])  # untouched
    if log.exists():
        assert all(json.loads(x).get("event") != "messages" for x in log.read_text().splitlines() if x.strip())


def test_count_tokens_passthrough(tmp_path):
    rec = {}
    cfg = Config(upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec) as c:
        r = c.post("/v1/messages/count_tokens", json={"model": "claude-fable-5", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["input_tokens"] == 12345


def test_transform_error_falls_back_to_original(tmp_path, monkeypatch):
    rec = {}
    import opticompress.proxy as pmod

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(pmod, "transform_messages", boom)
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec) as c:
        r = c.post("/v1/messages", json=_bulky_body())
    assert r.status_code == 200
    assert not _has_image(rec["body"])  # original forwarded despite the transform error
    assert "fallbacks" not in rec["body"]  # and no fallback injection — bytes unchanged


def test_arbitrary_path_passthrough(tmp_path):
    rec = {}
    cfg = Config(upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec) as c:
        r = c.get("/v1/models")
    assert r.status_code == 200 and r.json()["path"] == "/v1/models"


def test_injects_refusal_fallback_for_allowlisted(tmp_path):
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec) as c:
        c.post("/v1/messages", json=_bulky_body(),
               headers={"x-api-key": "sk-test", "anthropic-version": "2023-06-01"})
    assert rec["body"].get("fallbacks") == [{"model": "claude-opus-4-8"}]
    assert "server-side-fallback-2026-06-01" in rec["headers"].get("anthropic-beta", "")


def test_no_fallback_for_disallowed_model(tmp_path):
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec) as c:
        c.post("/v1/messages", json=_bulky_body(model="claude-3-5-haiku-latest"))
    assert "fallbacks" not in rec["body"]  # non-allowlisted passes through untouched


def test_fallback_can_be_disabled(tmp_path):
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up",
                 log_path=str(tmp_path / "events.jsonl"), fallback_model=None)
    with _client(cfg, rec) as c:
        c.post("/v1/messages", json=_bulky_body(), headers={"x-api-key": "sk-test"})
    assert "fallbacks" not in rec["body"]


def test_rejected_transform_retries_original(tmp_path):
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(tmp_path / "events.jsonl"))
    with _client(cfg, rec, reject_images=True) as c:
        r = c.post("/v1/messages", json=_bulky_body(),
                   headers={"x-api-key": "sk-test", "anthropic-version": "2023-06-01"})
    assert r.status_code == 200 and "message_stop" in r.text   # rescued, not a failed turn
    assert len(rec["bodies"]) == 2
    assert _has_image(rec["bodies"][0])       # first attempt: the imaged request (rejected 413)
    assert not _has_image(rec["bodies"][1])   # retry: the caller's original text


def test_no_savings_when_usage_missing(tmp_path):
    # A 200 response with no usage block must NOT log a fabricated token_cut.
    log = tmp_path / "events.jsonl"
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(log))
    with _client(cfg, rec, sse=SSE_NO_USAGE) as c:
        c.post("/v1/messages", json=_bulky_body(), headers={"x-api-key": "sk-test"})
    rows = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    msg = next(r for r in rows if r.get("event") == "messages")
    assert msg["token_cut"] is None
    assert msg["effective_savings_tokens"] is None


def test_warm_savings_priced_under_same_cache_state(tmp_path):
    # On a warm turn the text counterfactual must be priced warm too (full-reuse),
    # not as a fresh cache-write — otherwise effective_savings inflates ~12x.
    log = tmp_path / "events.jsonl"
    rec = {}
    cfg = Config(models=("claude-fable-5",), upstream="http://up", log_path=str(log))
    with _client(cfg, rec, sse=SSE_WARM) as c:
        c.post("/v1/messages", json=_bulky_body(), headers={"x-api-key": "sk-test"})
    rows = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    msg = next(r for r in rows if r.get("event") == "messages")
    # baseline 12345 priced warm (12345*0.10=1234.5) minus actual (100 + 5000*0.10=600)
    assert msg["effective_savings_tokens"] == 634.5
