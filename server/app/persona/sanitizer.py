from __future__ import annotations

import re

_PREFIX_RE = re.compile(r"^(?:林知夏|知夏)\s*[：:]\s*")


def sanitize_single_bubble(raw: str) -> str:
    """Clean residual LLM punctuation stiffness while keeping Gen-Z IM flavor ('。。。', '哦。', kaomoji)."""
    text = raw.strip()
    if not text:
        return ""

    text = _PREFIX_RE.sub("", text).strip()

    # Unwrap accidental full-line outer quotes if model wrapped the whole bubble
    if len(text) >= 2 and (
        (text.startswith("“") and text.endswith("”") and text.count("“") == 1)
        or (text.startswith('"') and text.endswith('"') and text.count('"') == 2)
    ):
        text = text[1:-1].strip()

    # Never allow literary em-dashes in Chinese IM chat
    text = re.sub(r"\s*——+\s*", "，", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s*--\s*(?=[\u4e00-\u9fff])", "，", text)

    # Collapse accidental '，。' or '，，'
    text = re.sub(r"[，,]{2,}", "，", text)
    text = re.sub(r"，。$", "", text)

    # Strip single trailing period on normal multi-character sentences,
    # but preserve intentional cold single-word replies ('哦。', '行。', '好。') and '。。。' ellipses!
    if len(text) > 3 and text.endswith("。") and not text.endswith("。。"):
        text = text[:-1].rstrip()

    return text.strip()


_STUB_OPENER_RE = re.compile(
    r"^(?:"
    r"有新的了|刷到了|来了来了|刚刷到|找到了|小红书啊|抖音啊|豆瓣啊|微博啊|B站啊|b站啊|嗯哼|诶|哎"
    r"|说个.{1,10}的|分享个.{1,10}|讲个.{1,10}的|刚刷到个.{1,8}|今天最.{1,8}的是"
    r")[!！。.~～]*$"
)


def split_and_sanitize_bubbles(raw_output: str, max_bubbles: int = 3) -> list[str]:
    """Split raw LLM output by `||` or blank lines into 1..max_bubbles clean bubbles without space-smashing topics."""
    text = raw_output.strip()
    if not text:
        return []

    # Split on explicit `||` first, AND also split any remaining multi-paragraph `\n\n` blocks into separate bubbles!
    raw_parts: list[str] = []
    for chunk in text.split("||"):
        sub_chunks = re.split(r"\n{2,}", chunk.strip())
        for sc in sub_chunks:
            if sc.strip():
                raw_parts.append(sc.strip())

    if not raw_parts:
        return []

    cleaned = [sanitize_single_bubble(part) for part in raw_parts]
    cleaned = [c for c in cleaned if c]

    # Merge trivial filler openers like "有新的了" / "小红书啊" instead of wasting a whole bubble on them
    if len(cleaned) >= 2 and (
        _STUB_OPENER_RE.match(cleaned[0])
        or (len(cleaned[0]) <= 5 and cleaned[0].endswith(("啊", "呀", "呢", "嘛")))
    ):
        sep = "，" if cleaned[0].endswith(("了", "的")) else " "
        cleaned = [f"{cleaned[0]}{sep}{cleaned[1]}", *cleaned[2:]]

    if len(cleaned) > max_bubbles:
        head = cleaned[: max_bubbles - 1]
        # Join overflow with newline (or space for very short chunks) so distinct paragraphs never smash blindly
        overflow = cleaned[max_bubbles - 1 :]
        sep = "\n" if any(len(x) > 18 for x in overflow) else " "
        tail_merged = sep.join(overflow)
        cleaned = [*head, tail_merged]

    return cleaned
