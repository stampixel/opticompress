from opticompress.transform import transform_messages

BIG = "x" * 8000  # above the 6000-char threshold and cheap to image


def _tool_result_msg(text, is_error=False):
    b = {"type": "tool_result", "tool_use_id": "toolu_1", "content": text}
    if is_error:
        b["is_error"] = True
    return {"role": "user", "content": [b]}


def _images(body):
    out = []
    for m in body.get("messages", []):
        c = m.get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                out.append((m.get("role"), b))
            if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                for x in b["content"]:
                    if isinstance(x, dict) and x.get("type") == "image":
                        out.append(("tool_result", x))
    return out


def test_large_tool_result_is_imaged():
    body = {"model": "claude-fable-5", "messages": [_tool_result_msg(BIG), {"role": "user", "content": "summarize"}]}
    r = transform_messages(body)
    assert r.info.compressed and r.info.blocks_imaged == 1
    assert _images(r.body)
    assert body["messages"][0]["content"][0]["content"] == BIG  # original untouched


def test_short_tool_result_untouched():
    body = {"model": "claude-fable-5", "messages": [_tool_result_msg("short"), {"role": "user", "content": "hi"}]}
    r = transform_messages(body)
    assert not r.info.compressed and r.body is body
    assert r.info.passthrough_reasons.get("below_threshold", 0) >= 1


def test_error_tool_result_untouched():
    body = {"model": "claude-fable-5", "messages": [_tool_result_msg(BIG, is_error=True), {"role": "user", "content": "hi"}]}
    r = transform_messages(body)
    assert not r.info.compressed
    assert r.info.passthrough_reasons.get("tool_result_error", 0) >= 1


def test_live_prompt_text_never_imaged():
    body = {"model": "claude-fable-5", "messages": [{"role": "user", "content": [{"type": "text", "text": BIG}]}]}
    r = transform_messages(body)
    assert not r.info.compressed
    assert r.info.passthrough_reasons.get("live_turn_text", 0) >= 1


def test_non_final_large_text_is_imaged():
    body = {
        "model": "claude-fable-5",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": BIG}]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "now do X"},
        ],
    }
    r = transform_messages(body)
    assert r.info.compressed and r.info.blocks_imaged == 1
    assert any(role == "user" for role, _ in _images(r.body))


def test_existing_image_is_passthrough():
    body = {
        "model": "claude-fable-5",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                    {"type": "text", "text": BIG},
                ],
            }
        ],
    }
    r = transform_messages(body)
    assert not r.info.compressed
    assert r.info.passthrough_reasons.get("has_image", 0) >= 1


def test_disallowed_model_still_transforms_here():
    # transform_messages itself is model-agnostic; the proxy applies the allowlist.
    body = {"model": "some-model", "messages": [_tool_result_msg(BIG), {"role": "user", "content": "go"}]}
    r = transform_messages(body)
    assert r.info.compressed  # gating by model happens in the proxy layer


def test_never_puts_image_in_system():
    body = {"model": "claude-fable-5", "system": "S" * 8000, "messages": [_tool_result_msg(BIG), {"role": "user", "content": "go"}]}
    r = transform_messages(body, image_system=True)
    assert isinstance(r.body.get("system"), str)  # dynamic text or minimal, never image blocks


def test_final_turn_tool_result_not_imaged():
    # A tool_result in the final message is the fresh live-turn output — keep it text.
    body = {"model": "claude-fable-5", "messages": [_tool_result_msg(BIG)]}
    r = transform_messages(body)
    assert not r.info.compressed
    assert r.info.passthrough_reasons.get("live_turn_tool_result", 0) >= 1


def test_non_string_model_does_not_crash():
    body = {"model": 123, "messages": [_tool_result_msg(BIG), {"role": "user", "content": "go"}]}
    r = transform_messages(body)  # must not raise
    assert isinstance(r.body, dict)


def test_realistic_claude_code_shape():
    # system as a list of blocks with cache_control, a tools array, thinking,
    # streaming, and a multi-turn tool_use/tool_result sequence.
    body = {
        "model": "claude-fable-5",
        "system": [{"type": "text", "text": "You are Claude Code.", "cache_control": {"type": "ephemeral"}}],
        "tools": [{"name": "Read", "description": "read a file", "input_schema": {"type": "object"}}],
        "stream": True,
        "thinking": {"type": "adaptive"},
        "messages": [
            {"role": "assistant", "content": [
                {"type": "text", "text": "reading"},
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"path": "x.py"}},
            ]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": BIG}]},
            {"role": "user", "content": "summarize the file"},
        ],
    }
    r = transform_messages(body)
    assert r.info.compressed and r.info.blocks_imaged == 1
    assert r.body["stream"] is True                    # untouched fields pass through
    assert isinstance(r.body["system"], list)
    assert r.body["tools"] == body["tools"]


def test_image_system_moves_slab_into_user_message():
    system = "You are a helpful assistant.\n# Docs\n" + ("detail line here\n" * 2000)
    body = {"model": "claude-fable-5", "system": system, "messages": [{"role": "user", "content": "hello"}]}
    r = transform_messages(body, image_system=True)
    assert r.info.compressed
    assert any(role == "user" for role, _ in _images(r.body))
    assert isinstance(r.body["system"], str)
