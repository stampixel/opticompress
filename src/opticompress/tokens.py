"""Client for Anthropic's free ``/v1/messages/count_tokens`` endpoint.

Used to measure the true *text* baseline for the counterfactual (un-transformed)
request, so realized savings are grounded in real numbers rather than estimated.
The endpoint is free and unbilled; the proxy fires it concurrently with the real
forward so its latency is hidden.
"""
from __future__ import annotations

from typing import Any

import httpx

COUNT_TOKENS_FIELDS = {
    "model",
    "messages",
    "system",
    "tools",
    "tool_choice",
    "thinking",
    "mcp_servers",
}


def _patch_orphan_tool_uses(body: dict) -> None:
    """count_tokens 400s on a tool_use with no matching tool_result. Append
    synthetic results so a mid-loop counterfactual body still counts cleanly."""
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return
    used: list[str] = []
    resulted: set[str] = set()
    for m in msgs:
        content = m.get("content") if isinstance(m, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                used.append(block["id"])
            elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                resulted.add(block["tool_use_id"])
    orphans = [u for u in used if u not in resulted]
    if orphans:
        body["messages"] = list(msgs) + [
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": u, "content": "ok"} for u in orphans],
            }
        ]


def build_count_tokens_body(body: Any) -> dict | None:
    if not isinstance(body, dict):
        return None
    out = {k: v for k, v in body.items() if k in COUNT_TOKENS_FIELDS}
    if not isinstance(out.get("model"), str) or not isinstance(out.get("messages"), list):
        return None
    _patch_orphan_tool_uses(out)
    return out


async def count_tokens(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    body: Any,
    *,
    timeout: float = 20.0,
) -> int | None:
    """Return input_tokens for `body`, or None on any failure (never raises)."""
    counted = build_count_tokens_body(body)
    if counted is None:
        return None
    try:
        resp = await client.post(
            f"{base_url}/v1/messages/count_tokens",
            headers=headers,
            json=counted,
            timeout=timeout,
        )
        if resp.status_code == 200:
            value = resp.json().get("input_tokens")
            return int(value) if isinstance(value, int) else None
    except Exception:
        return None
    return None
