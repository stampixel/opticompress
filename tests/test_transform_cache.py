from opticompress.transform import split_static_dynamic, transform_messages

BIG = "def process(item):\n    return item.value * 2  # compute\n" * 400


def _tr(text):
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": text}]}


def _image_data(body):
    out = []
    for m in body.get("messages", []):
        c = m.get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                out.append(b["source"]["data"])
            if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                for x in b["content"]:
                    if isinstance(x, dict) and x.get("type") == "image":
                        out.append(x["source"]["data"])
    return out


def test_identical_input_yields_identical_images():
    mk = lambda: {"model": "claude-fable-5", "messages": [_tr(BIG), {"role": "user", "content": "go"}]}
    a = transform_messages(mk())
    b = transform_messages(mk())
    assert _image_data(a.body) and _image_data(a.body) == _image_data(b.body)


def test_cache_control_relocated_to_last_block():
    body = {
        "model": "claude-fable-5",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": BIG, "cache_control": {"type": "ephemeral"}}]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "next"},
        ],
    }
    r = transform_messages(body)
    blocks = r.body["messages"][0]["content"]
    marked = [i for i, b in enumerate(blocks) if isinstance(b, dict) and "cache_control" in b]
    assert marked == [len(blocks) - 1]  # exactly one, on the last emitted block


def test_split_static_dynamic_separates_volatile_tags():
    system = (
        "Core instructions here.\n"
        "<env>Today is 2026-07-07</env>\n"
        "<git_status>clean</git_status>\n"
        "More static documentation."
    )
    static, dynamic, _ = split_static_dynamic(system)
    assert "Core instructions" in static and "More static documentation" in static
    assert "2026-07-07" in dynamic and "clean" in dynamic
    assert "2026-07-07" not in static


def test_date_change_does_not_alter_static_slab():
    base = "Static docs.\n" + "x" * 8000 + "\n<env>Today is 2026-07-{}</env>"
    a, _, _ = split_static_dynamic(base.format("07"))
    b, _, _ = split_static_dynamic(base.format("08"))
    assert a == b  # byte-stable static slab despite the date changing
