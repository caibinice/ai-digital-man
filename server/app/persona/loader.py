from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.core.config import PERSONAS_DIR


@dataclass(slots=True)
class ExampleVariant:
    label: str
    text: str


@dataclass(slots=True)
class ParsedSoul:
    agent_id: str
    version: str
    display_name: str
    call_name: str
    persona_line: str
    age_vibe: str
    timezone: str
    active_hours: str
    seed_curiosities: list[dict[str, Any]]
    soul_hash: str
    raw_markdown: str
    core_base: str
    familiarity_slices: dict[str, str]
    examples: dict[str, list[ExampleVariant]]
    diary_slice: str


def _extract_block(text: str, block_name: str) -> str:
    pattern = rf"<!--\s*\[SLICE:{re.escape(block_name)}:START\]\s*-->(.*?)<!--\s*\[SLICE:{re.escape(block_name)}:END\]\s*-->"
    match = re.search(pattern, text, flags=re.DOTALL)
    if not match:
        raise ValueError(f"SOUL.md missing required slice markers for [SLICE:{block_name}]")
    return match.group(1).strip()


def _split_core_and_familiarity(core_raw: str) -> tuple[str, dict[str, str]]:
    parts = re.split(r"^##\s*四、.*$", core_raw, maxsplit=1, flags=re.MULTILINE)
    core_base = parts[0].strip()
    familiarity_map: dict[str, str] = {}

    if len(parts) > 1:
        fam_section = parts[1]
        for stage_key in ("acquaintance", "friend", "confidant"):
            m = re.search(
                rf"^-\s*\*\*`{stage_key}`([^*]*)\*\*[：:]\s*(.+)$",
                fam_section,
                flags=re.MULTILINE,
            )
            if m:
                stage_title = f"{stage_key}{m.group(1)}"
                familiarity_map[stage_key] = f"【当前相处阶段：{stage_title}】{m.group(2).strip()}"

    if not familiarity_map:
        raise ValueError("SOUL.md [SLICE:CORE] missing familiarity stage definitions.")
    return core_base, familiarity_map


def _parse_positive_examples(examples_raw: str) -> dict[str, list[ExampleVariant]]:
    sections = re.split(r"^###\s+`\[tag:([a-z0-9_]+)\]`\s*(.*)$", examples_raw, flags=re.MULTILINE)
    result: dict[str, list[ExampleVariant]] = {}
    # sections: [preamble, tag1, title1, body1, tag2, title2, body2, ...]
    for idx in range(1, len(sections), 3):
        tag = sections[idx].strip()
        body = sections[idx + 2]
        user_match = re.search(r"\*\*用户[^*]*\*\*[：:]\s*\*?[“\"`]?([^”\"`\n]+)[”\"`]?\"?\*?", body)
        user_prompt = user_match.group(1).strip() if user_match else ""

        variants: list[ExampleVariant] = []
        for line in body.splitlines():
            stripped = line.strip()
            # Strictly discard ❌ negative examples! Only extract ✅ positive lines.
            if not stripped.startswith("- ✅"):
                continue
            m = re.match(r"^-\s*✅\s*\*\*([^*]+)\*\*[：:]\s*(.+)$", stripped)
            if not m:
                continue
            raw_label = m.group(1).strip()
            raw_reply = m.group(2).strip()
            if raw_reply.startswith("`") and raw_reply.endswith("`"):
                raw_reply = raw_reply[1:-1].strip()
            elif (raw_reply.startswith("*“") and raw_reply.endswith("”*")) or (
                raw_reply.startswith("“") and raw_reply.endswith("”")
            ):
                raw_reply = raw_reply.strip("*“”")

            formatted = (
                f"（虚构路人甲：{user_prompt}）\n知夏语气示范：{raw_reply}"
                if user_prompt
                else f"知夏语气示范：{raw_reply}"
            )
            variants.append(ExampleVariant(label=raw_label, text=formatted))

        if variants:
            result[tag] = variants

    if not result:
        raise ValueError("SOUL.md [SLICE:EXAMPLES] yielded zero positive examples.")
    return result


def load_im_humanizer_rules(humanizer_path: Path | None = None) -> str:
    """Load the compact runtime anti-AI / anti-marketing-account IM rules shared across personas."""
    path = humanizer_path or (PERSONAS_DIR / "humanizer_im.md")
    if not path.exists():
        return ""
    raw_md = path.read_text(encoding="utf-8")
    try:
        return _extract_block(raw_md, "RUNTIME")
    except ValueError:
        return raw_md.strip()


def parse_soul_file(soul_path: Path | None = None, agent_id: str = "zhixia") -> ParsedSoul:
    path = soul_path or (PERSONAS_DIR / agent_id / "SOUL.md")
    if not path.exists():
        raise FileNotFoundError(f"SOUL.md not found at {path}")

    raw_md = path.read_text(encoding="utf-8")
    soul_hash = hashlib.sha256(raw_md.encode("utf-8")).hexdigest()

    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw_md, flags=re.DOTALL)
    if not fm_match:
        raise ValueError(f"SOUL.md at {path} missing YAML frontmatter.")
    meta = yaml.safe_load(fm_match.group(1)) or {}

    core_raw = _extract_block(raw_md, "CORE")
    examples_raw = _extract_block(raw_md, "EXAMPLES")
    diary_slice = _extract_block(raw_md, "DIARY_RULES")

    core_base, familiarity_slices = _split_core_and_familiarity(core_raw)
    examples = _parse_positive_examples(examples_raw)

    return ParsedSoul(
        agent_id=str(meta.get("agent_id", agent_id)),
        version=str(meta.get("version", "1.0.0")),
        display_name=str(meta.get("display_name", "林知夏")),
        call_name=str(meta.get("call_name", "知夏")),
        persona_line=str(meta.get("persona_line", "general_companion")),
        age_vibe=str(meta.get("age_vibe", "21岁上下")),
        timezone=str(meta.get("timezone", "Asia/Shanghai")),
        active_hours=str(meta.get("active_hours", "09:00-23:30")),
        seed_curiosities=list(meta.get("seed_curiosities", [])),
        soul_hash=soul_hash,
        raw_markdown=raw_md,
        core_base=core_base,
        familiarity_slices=familiarity_slices,
        examples=examples,
        diary_slice=diary_slice,
    )
