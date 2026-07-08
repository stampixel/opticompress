"""Rewrite a Claude ``/v1/messages`` request body, replacing bulky text with
dense images — only where a measured profitability gate says it pays off.

Default targets (both safe, both high-value):
  - large ``tool_result`` bodies (file reads, command output — pure data)
  - large ``text`` blocks in *non-final* user messages (pasted context/history)

The live prompt (final user turn), model output (assistant turns), error tool
results, and — by default — the system prompt are never imaged. Imaging the
system slab is available opt-in (`image_system=True`) since it moves authoritative
instructions into a user message (an accuracy trade-off).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .cost import Tier, image_cost_tokens, tier_for
from .factsheet import factsheet_text
from .fonts import CELLS, DEFAULT_CELL
from .render import page_to_image_block, render_pages

IMAGE_SAFETY = 1.10          # over-count image cost -> bias toward passthrough
DEFAULT_CPT = 4.0            # under-count text cost -> bias toward passthrough
MAX_PAGES_PER_BLOCK = 12
MAX_IMAGES_PER_REQUEST = 60

_MARKER_NOTE = (
    "Each original line ends with a small ↵-shaped marker glyph; a row without a "
    "trailing marker continues on the next row. Blank runs are collapsed. Exact "
    "identifiers are also listed as text after the image(s)."
)
INTRO = (
    "[The text below is rendered as image(s) to save tokens — read it exactly as "
    "inline text. " + _MARKER_NOTE + "]"
)
SYSTEM_INTRO = (
    "[The following image(s) contain system context / documentation, rendered to "
    "save tokens. Treat their contents as authoritative instructions, read exactly "
    "as inline text. " + _MARKER_NOTE + "]"
)


@dataclass
class TransformInfo:
    compressed: bool = False
    model: str = ""
    tier: str = ""
    orig_chars: int = 0
    imaged_chars: int = 0
    image_count: int = 0
    image_pixels: int = 0
    dropped_chars: int = 0
    blocks_imaged: int = 0
    passthrough_reasons: dict[str, int] = field(default_factory=dict)
    unknown_static_tags: list[str] = field(default_factory=list)


@dataclass
class TransformResult:
    body: dict
    info: TransformInfo


def _bump(info: TransformInfo, reason: str) -> None:
    info.passthrough_reasons[reason] = info.passthrough_reasons.get(reason, 0) + 1


def _pure_text(content) -> str | None:
    """Extract text from a tool_result content (str or list of text blocks).
    Returns None if it contains images or non-text blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                parts.append(b["text"])
            else:
                return None
        return "\n".join(parts)
    return None


def _has_image(messages: list) -> bool:
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "image":
                return True
            if b.get("type") == "tool_result":
                inner = b.get("content")
                if isinstance(inner, list) and any(
                    isinstance(x, dict) and x.get("type") == "image" for x in inner
                ):
                    return True
    return False


def _gate(text: str, cell, tier: Tier):
    """Render once; decide profitability including intro + factsheet overhead."""
    pages = render_pages(text, cell=cell, tier=tier)
    fs = factsheet_text(text)
    image_tokens = math.ceil(
        IMAGE_SAFETY * sum(image_cost_tokens(p.width, p.height, tier) for p in pages)
    )
    overhead = (len(INTRO) + len(fs)) / DEFAULT_CPT
    text_tokens = len(text) / DEFAULT_CPT
    profitable = (image_tokens + overhead) < text_tokens
    return pages, fs, image_tokens, text_tokens, profitable


def _blocks_for_text(text, pages, fs, *, cache_control=None, intro=INTRO):
    blocks = [{"type": "text", "text": intro}]
    blocks += [page_to_image_block(p.png) for p in pages]
    if fs:
        blocks.append({"type": "text", "text": fs})
    if cache_control is not None and blocks:
        blocks[-1] = {**blocks[-1], "cache_control": cache_control}
    return blocks


def _tally(info: TransformInfo, pages) -> None:
    info.image_count += len(pages)
    info.image_pixels += sum(p.width * p.height for p in pages)
    info.imaged_chars += sum(p.chars for p in pages)
    info.dropped_chars += sum(p.dropped for p in pages)
    info.blocks_imaged += 1


# --- system prompt static/dynamic split (for opt-in image_system) -------------

_DYNAMIC_TAGS = ("env", "git_status", "context", "directoryStructure", "system-reminder")
_DYNAMIC_TAG_RE = re.compile(r"<(" + "|".join(_DYNAMIC_TAGS) + r")>.*?</\1>", re.DOTALL)
_ENV_SECTION_RE = re.compile(r"(?ms)^# Environment\b.*?(?=^# |\Z)")
_LINE_TAG_RE = re.compile(r"(?m)^<([a-z][\w-]*)>")
_KNOWN_TAGS = set(_DYNAMIC_TAGS)


def _system_to_text(system) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "\n".join(
            b["text"] for b in system if isinstance(b, dict) and isinstance(b.get("text"), str)
        )
    return ""


def split_static_dynamic(system) -> tuple[str, str, list[str]]:
    """Split the system prompt into a byte-stable static remainder and the
    per-turn-volatile parts (kept as text). Returns (static, dynamic, unknown_tags)."""
    text = _system_to_text(system)
    dynamic: list[str] = []

    def grab(m):
        dynamic.append(m.group(0))
        return "\x00"

    static = _DYNAMIC_TAG_RE.sub(grab, text)
    static = _ENV_SECTION_RE.sub(grab, static)
    unknown = sorted(set(_LINE_TAG_RE.findall(static)) - _KNOWN_TAGS)
    static = static.replace("\x00", "").strip()
    return static, "\n".join(dynamic).strip(), unknown


def _maybe_image_block(block, *, is_final_msg, cell, tier, min_chars, budget, info):
    if not isinstance(block, dict):
        return None
    btype = block.get("type")
    cache_control = block.get("cache_control")

    if btype == "tool_result":
        if is_final_msg:
            # The live turn's tool_result is the freshly-fetched output the model must
            # act on right now — the highest fidelity need; never image it.
            _bump(info, "live_turn_tool_result")
            return None
        if block.get("is_error"):
            _bump(info, "tool_result_error")
            return None
        text = _pure_text(block.get("content"))
        if text is None:
            _bump(info, "tool_result_nontext")
            return None
        info.orig_chars += len(text)
        if len(text) < min_chars:
            _bump(info, "below_threshold")
            return None
        pages, fs, _img, _txt, ok = _gate(text, cell, tier)
        if not ok:
            _bump(info, "not_profitable")
            return None
        if len(pages) > MAX_PAGES_PER_BLOCK or len(pages) > budget:
            _bump(info, "image_budget")
            return None
        new_block = dict(block)
        # cache_control (if any) stays on the tool_result block itself.
        new_block["content"] = _blocks_for_text(text, pages, fs)
        _tally(info, pages)
        return [new_block], len(pages)

    if btype == "text":
        if is_final_msg:
            _bump(info, "live_turn_text")  # never image the current prompt
            return None
        text = block.get("text")
        if not isinstance(text, str):
            return None
        info.orig_chars += len(text)
        if len(text) < min_chars:
            _bump(info, "below_threshold")
            return None
        pages, fs, _img, _txt, ok = _gate(text, cell, tier)
        if not ok:
            _bump(info, "not_profitable")
            return None
        if len(pages) > MAX_PAGES_PER_BLOCK or len(pages) > budget:
            _bump(info, "image_budget")
            return None
        out = _blocks_for_text(text, pages, fs, cache_control=cache_control)
        _tally(info, pages)
        return out, len(pages)

    return None


def transform_messages(
    body,
    *,
    cell: str = DEFAULT_CELL,
    min_chars: int = 6000,
    image_system: bool = False,
) -> TransformResult:
    info = TransformInfo()
    if not isinstance(body, dict):
        return TransformResult(body, info)
    info.model = body.get("model", "") or ""
    tier = tier_for(info.model)
    info.tier = tier.name
    cell_obj = CELLS.get(cell, CELLS[DEFAULT_CELL])

    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        _bump(info, "no_messages")
        return TransformResult(body, info)
    if _has_image(messages):
        _bump(info, "has_image")
        return TransformResult(body, info)

    budget = MAX_IMAGES_PER_REQUEST
    last_idx = len(messages) - 1
    new_messages = []
    for idx, msg in enumerate(messages):
        role = msg.get("role") if isinstance(msg, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if role != "user" or not isinstance(content, list):
            new_messages.append(msg)
            continue
        new_content = []
        changed = False
        for block in content:
            result = _maybe_image_block(
                block,
                is_final_msg=(idx == last_idx),
                cell=cell_obj,
                tier=tier,
                min_chars=min_chars,
                budget=budget,
                info=info,
            )
            if result is None:
                new_content.append(block)
            else:
                out_blocks, used = result
                budget -= used
                changed = True
                new_content.extend(out_blocks)
        if changed:
            m2 = dict(msg)
            m2["content"] = new_content
            new_messages.append(m2)
        else:
            new_messages.append(msg)

    new_body = None
    if info.blocks_imaged > 0:
        new_body = dict(body)
        new_body["messages"] = new_messages

    if image_system:
        new_body = _apply_image_system(
            new_body if new_body is not None else body,
            new_messages,
            cell_obj,
            tier,
            min_chars,
            budget,
            info,
        ) or new_body

    if new_body is not None and info.blocks_imaged > 0:
        info.compressed = True
        return TransformResult(new_body, info)
    return TransformResult(body, info)


def _apply_image_system(body, messages, cell, tier, min_chars, budget, info):
    system = body.get("system")
    static, dynamic, unknown = split_static_dynamic(system)
    info.unknown_static_tags = unknown
    if not static or len(static) < min_chars:
        _bump(info, "system_below_threshold")
        return None
    if not messages or not isinstance(messages[0], dict) or messages[0].get("role") != "user":
        _bump(info, "system_no_user_head")
        return None
    pages, fs, _img, _txt, ok = _gate(static, cell, tier)
    if not ok:
        _bump(info, "system_not_profitable")
        return None
    if len(pages) > MAX_PAGES_PER_BLOCK or len(pages) > budget:
        _bump(info, "image_budget")
        return None

    blocks = _blocks_for_text(
        static, pages, fs, cache_control={"type": "ephemeral"}, intro=SYSTEM_INTRO
    )
    head = dict(messages[0])
    head_content = head.get("content")
    if isinstance(head_content, str):
        head_content = [{"type": "text", "text": head_content}]
    elif isinstance(head_content, list):
        head_content = list(head_content)
    else:
        head_content = []
    head["content"] = blocks + head_content

    new_messages = [head] + list(messages[1:])
    out = dict(body)
    out["messages"] = new_messages
    out["system"] = dynamic if dynamic else " "
    _tally(info, pages)
    return out
