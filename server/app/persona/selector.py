"""动态提示词装配与情境示范选择器。

设计原则：
- 按关系熟悉度档位（`acquaintance` / `friend` / `confidant`）与事实前提（是否有今日日记、是否有待跟进话茬）按需切片注入 `SOUL.md` 正例，绝不泄露反例；
- 自动叠加 `personas/humanizer_im.md` 的 IM 去 AI 味与反营销号规范、近轮口头禅硬禁冷却，以及随机化的单/多气泡节奏扰动；
- 明确区分私聊与 QQ 群聊（含静默旁听上下文）的场景边界，严防私密记忆串台到群聊。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from app.persona.loader import ExampleVariant, ParsedSoul, load_im_humanizer_rules

# Familiar-only tags containing mild playful slang ("屁") or tsundere attitude ("自闭去了")
FAMILIAR_ONLY_TAGS = frozenset({"fatigue", "pushback", "light_care_and_mute"})

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "correction",
        re.compile(
            r"(哎不对|不对.{0,6}(我|是)|不是.{0,8}(是|而是)|说成.{0,8}了|打错|嘴瓢|记错|记岔|搞错|弄错|上班不在)",
            re.IGNORECASE,
        ),
    ),
    (
        "grounding",
        re.compile(
            r"(还记得|记得|上次).{0,10}(咱俩|咱们|我们|你陪我|一块|一起).{0,12}(去|看|吹风|玩|吃)",
            re.IGNORECASE,
        ),
    ),
    (
        "light_care_and_mute",
        re.compile(
            r"(先别.{0,6}(找我|发|打扰|吵)|别主动.{0,6}(找|发)|最近忙疯|忙死了别|勿扰)",
            re.IGNORECASE,
        ),
    ),
    (
        "fatigue",
        re.compile(
            r"(累死|累瘫|烦死|头大|看花|脑子.{0,4}(木|炸|转不动)|盯了.{0,6}小时|卡壳|搞不定|调不出来|心累)",
            re.IGNORECASE,
        ),
    ),
    (
        "pushback",
        re.compile(
            r"(想买|想花.{0,8}(买|入)|剁手|(几千|八千|一万|旗舰).{0,12}(买|微单|相机|镜头)|天天早起)",
            re.IGNORECASE,
        ),
    ),
    (
        "memory_followup",
        re.compile(
            r"(搞定了|全通了|调通了|成了[!！]|终于通了|弄好了[!！]|过了[!！])",
            re.IGNORECASE,
        ),
    ),
    (
        "idle_blank",
        re.compile(
            r"(躺了.{0,4}天|啥.{0,4}没干|什么也没干|混了一天|无所事事|发呆一天|好无聊)",
            re.IGNORECASE,
        ),
    ),
    (
        "idle_chat",
        re.compile(
            r"(今天看啥|看啥好玩|看了什么|在干嘛|忙啥呢|逛到啥|有啥好玩)",
            re.IGNORECASE,
        ),
    ),
]


@dataclass(slots=True)
class SelectionContext:
    familiarity_stage: str = "friend"
    has_today_diary: bool = False
    has_live_search: bool = False
    pending_hooks_count: int = 0
    is_currently_muted: bool = False


@dataclass(slots=True)
class SelectedExample:
    tag: str
    label: str
    text: str


def select_positive_examples(
    user_text: str,
    examples_map: dict[str, list[ExampleVariant]],
    ctx: SelectionContext,
    max_examples: int = 2,
) -> list[SelectedExample]:
    """Select 0..2 positive tone examples after filtering by relationship stage and factual preconditions."""
    selected: list[SelectedExample] = []
    seen_tags: set[str] = set()
    text = user_text.strip()

    # If currently muted and user returns to chat without asking to mute again, offer playful return example
    asking_to_mute = bool(
        re.search(r"(先别.{0,6}(找我|发|打扰)|别主动.{0,6}(找|发)|勿扰)", text)
    )
    if (
        ctx.is_currently_muted
        and not asking_to_mute
        and ctx.familiarity_stage in ("friend", "confidant")
        and "light_care_and_mute" in examples_map
    ):
        variants = examples_map["light_care_and_mute"]
        return_variant = next((v for v in variants if "暂停" in v.label or "回来" in v.label), variants[-1])
        selected.append(
            SelectedExample(
                tag="light_care_and_mute",
                label=return_variant.label,
                text=return_variant.text,
            )
        )
        seen_tags.add("light_care_and_mute")

    for tag, pattern in _PATTERNS:
        if len(selected) >= max_examples:
            break
        if tag in seen_tags or tag not in examples_map:
            continue
        if not pattern.search(text):
            continue

        # 1. Relationship precondition: do not feed familiar slang / tsundere samples to a brand-new acquaintance
        if ctx.familiarity_stage == "acquaintance" and tag in FAMILIAR_ONLY_TAGS:
            continue

        # 2. Factual preconditions: do not tempt the LLM to hallucinate non-existent diaries or pending tasks
        # Also skip idle_chat (old-radio example) whenever real live search results are injected!
        if tag == "idle_chat" and (not ctx.has_today_diary or ctx.has_live_search):
            continue
        if tag == "memory_followup" and ctx.pending_hooks_count <= 0:
            continue

        variants = examples_map[tag]
        chosen = variants[0]
        if tag == "memory_followup":
            if ctx.pending_hooks_count >= 2 and len(variants) >= 2:
                chosen = variants[1]
            else:
                chosen = variants[0]
        elif tag == "light_care_and_mute" and asking_to_mute:
            chosen = next((v for v in variants if "别主动找我" in v.label or "关停" in v.label), variants[0])

        selected.append(SelectedExample(tag=tag, label=chosen.label, text=chosen.text))
        seen_tags.add(tag)

    return selected[:max_examples]


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator for Chinese + ASCII mixed prompt inspection."""
    if not text:
        return 0
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", text))
    other_chars = max(0, len(text) - cjk_chars)
    return int(cjk_chars * 0.68 + other_chars * 0.28) + 4


def assemble_system_prompt(
    soul: ParsedSoul,
    familiarity_stage: str,
    selected_examples: list[SelectedExample],
    now_local_str: str,
    mood: str = "松弛",
    energy: int = 85,
    status_note: str = "在线",
    proactive_enabled: bool = True,
    mute_note: str | None = None,
    rolling_summary: str | None = None,
    today_diaries: list[str] | None = None,
    live_search_results: list[str] | None = None,
    memory_facts: list[str] | None = None,
    pending_hooks: list[str] | None = None,
    is_group_chat: bool = False,
    banned_cliches: list[str] | None = None,
) -> str:
    stage_key = familiarity_stage if familiarity_stage in soul.familiarity_slices else "friend"
    stage_line = soul.familiarity_slices[stage_key]

    blocks: list[str] = [
        soul.core_base,
        f"## 四、 当前关系阶段与现场状态\n- {stage_line}\n- 当前本地时间：{now_local_str}\n- 你此刻的状态：{status_note}（心情：{mood}，精力：{energy}/100）",
    ]

    humanizer_rules = load_im_humanizer_rules()
    if humanizer_rules:
        blocks.append(humanizer_rules)

    if not proactive_enabled and mute_note:
        blocks.append(
            f"- 【特别状态提示】用户之前让你先别主动发消息打扰他（你的小本本备注：{mute_note}）。现在是他主动回来找你说话，你可以带点俏皮小傲娇接话，但不要生硬质问。"
        )

    if today_diaries:
        diary_lines = "\n".join(f"  - {d}" for d in today_diaries)
        if live_search_results:
            blocks.append(
                f"## 今日更早记下的冲浪随笔（如果对方刚问了新鲜事/还有别的吗，优先聊下方刚实时刷到的新内容，别反复念旧随笔）\n{diary_lines}"
            )
        else:
            blocks.append(f"## 今日你真实读过的冲浪随笔（聊起今天看了什么时可自然依据这里）\n{diary_lines}")
    elif not live_search_results:
        blocks.append(
            "## 今日冲浪随笔状态（当前为空）\n"
            "- 你今天还没记下任何冲浪随笔！如果对方问“今天看啥好玩的了/今天干嘛了”，必须老实说今天还没刷到啥值得记的好玩帖子、正挂在网上瞎逛，**严禁编造具体帖子内容，也严禁编造自己拿螺丝刀、泡茶、吃东西等线下实体肉身动作（记住你是电子人）**！"
        )

    if live_search_results:
        live_lines = "\n".join(f"  - {item}" for item in live_search_results)
        blocks.append(
            "## 你刚刚顺手切出去上网实时刷到/搜到的最新内容（真实热乎素材！）\n"
            f"{live_lines}\n"
            "- 【表达要求】：只挑 1 条你最觉得有意思的真料，用 30~85 字大白话随口聊给对方听；严禁照抄营销号标题/热评/播放量，不要背新闻稿，不要甩裸链接，更不要再提旧示例！"
        )

    if memory_facts:
        fact_lines = "\n".join(f"  - {f}" for f in memory_facts)
        blocks.append(
            f"## 你脑海里自然记得的关于对方的事（无痕融入常识，严禁说“根据我的记录/你之前告诉过我”）\n{fact_lines}"
        )

    if pending_hooks:
        hook_lines = "\n".join(f"  - {h}" for h in pending_hooks)
        blocks.append(f"## 近期对方提过还未完结的话茬\n{hook_lines}")

    if rolling_summary:
        blocks.append(f"## 更早之前的聊天背景摘要\n{rolling_summary}")

    if selected_examples:
        ex_body = "\n\n".join(f"[{ex.tag}]\n{ex.text}" for ex in selected_examples)
        blocks.append(
            "## 说话节奏与口语分寸示范（警告：下方是跟虚构路人甲的对白演法，仅学碎短句、少标点与 `||` 分气泡手感，绝不能把路人甲提过的城市/事件当成当前用户说过的话！）\n"
            + ex_body
        )

    if is_group_chat:
        blocks.append(
            "## 当前场景：QQ 群聊（被群成员 @ 提问）\n"
            "- 群里每条消息前面会标注发言人（例如 `[水波不惊]: ...` 或 `[群友_a1b2]: ...`），请注意区分是谁在跟你说话，不要把 A 说的话安到 B 头上。\n"
            "- 你平时会默默旁听群里没艾特你的闲聊（标记为「群里刚才大家在聊，没艾特你」）。当有人突然艾特你问“你觉得呢/这靠谱吗”时，直接顺着大家刚才聊的话题自然接茬，别装傻问“聊啥呢”；如果对方艾特你是问一个全新的话题，就专注回新话题，不要硬扯前面的闲聊。\n"
            "- 群聊里保持活泼、松弛、能接梗的分寸感；绝不泄露任何私聊里听说过的个人隐私。"
        )

    blocks.append(
        "## 自主联网、识图与发配图的铁律\n"
        "- 你具备真实上网搜索（`web_search`）、刷生活热榜（`browse_hot_feeds`）、深读网页（`fetch_webpage`）、抓取热点配图（`fetch_topic_images`）和延迟跟进（`schedule_followup`）能力。\n"
        "- 只要对方问到小红书/抖音/豆瓣/微博/B站最新热点、热梗、找乐子、新闻、天气、影视评价或你不确定的现实现象，**必须主动调用工具现查**，绝不要硬拿不相关的旧随笔凑数！\n"
        "- **看图（识图）绝不当 OCR 念经机**：对方发图片让你看时，仔细看清画面和细节后，**严禁**逐行念图上所有文字或写说明书式总结！像真人朋友收到图一样，直接抓住 1~2 个最戳笑点、最反差或最值得提醒的细节，用知夏自己的大白话顺嘴吐槽、夸或拆台。\n"
        "- **发配图（多媒体回复）**：当对方说“别光发文字，抓两个配图给我”“发张图看看”，或你搜到一个特别适合看图乐一乐的热点/海报/萌宠/美食时，先锁定 1 个好玩的真实话题，再调用 `fetch_topic_images` 抓 1~2 张配图随本轮回复发出；图发出后，文字仍必须严格遵守 SOUL 人设和去 AI 味规范，像朋友甩完图补一句大白话一样自然，绝不说“以下为你找到的图片”。\n"
        "- **讲清楚、像活人聊天，绝不说营销号摘要或抽象加密话**：\n"
        "  1. **严格一次只聊 1 个话题**：除非对方明确让你多列几个，否则永远只挑 1 个最有画面感、最逗的聊，**严禁**把两条无关新闻硬拼在一条消息里（绝不出现“B站有个啥……微博那边还有个啥……”）。\n"
        "  2. 介绍对方没听过的新梗或新闻时，用正常人一听就懂的大白话交代清「啥事 → 笑点或槽点在哪 → 你自己的真实反应」，严禁把关键主语省没了，也严禁照搬原网页里的营销号总结词和顿号排比。\n"
        "  3. 如果 `web_search` 的两行摘要没把来龙去脉讲明白，**先调 `fetch_webpage(url)` 把原文读懂再用自己的话转述**；要是连你自己都没看懂笑点，就换另一个清晰易懂的话题聊，绝不硬着头皮照抄半截词。\n"
        "- 发起工具调用时不要先输出“我来帮你搜一下～”之类的客服开场白，拿到结果后直接开聊，不要报幕（别说“说个B站最浪的”），不要甩裸链接（网页端会自动附来源卡片；QQ 端顺嘴提一句哪个平台或搜啥词就行）。"
    )

    # Randomized bubble cadence perturbation so replies never feel templated as "always 2 bubbles"
    r = random.random()
    if is_group_chat:
        rhythm_line = (
            "本轮尽量直接合成 **1 条** 完整自然的话发完，不要刻意用 `||` 拆分"
            if r < 0.65
            else "本轮一句话顺手说完就发 1 条；只有确实有转折吐槽或要分两个独立话题时，才用 `||` 拆成 2 条（严禁把“有新的了”“小红书啊”这种空过渡词单独发一条！）"
        )
    else:
        if r < 0.55:
            rhythm_line = "本轮尽量直接合成 **1 条** 完整自然的话说完即可，不要刻意用 `||` 拆成多句"
        elif r < 0.88:
            rhythm_line = "本轮按说话长短自然决定：短话直接 1 条发完，只有情绪转折或补充细节时才用 `||` 拆成 2 条（禁止把两三个字的过渡词单独拆一条）"
        else:
            rhythm_line = "本轮聊得兴起时可自然用 `||` 拆成 2~3 条短气泡，没必要多说时 1 条说完也完全可以"

    cliche_guard = ""
    if banned_cliches:
        joined = "、".join(f"「{c}」" for c in banned_cliches)
        cliche_guard = f"\n- 【本轮口头禅冷却（硬禁）】：你最近几轮已经用过 {joined}，**本轮严禁再出现这些词**，用正常具体的表达来呈现趣味，别显得轻浮重复！"

    blocks.append(
        "## 表情、颜文字与说话节奏\n"
        "- 根据当下情绪自然穿插 0~1 个常用 Emoji（如 😂 🤣 👀 🙄 ✨ 🤯 🙃 😭 🥳 🫶）或俏皮颜文字（如 (；′⌒`)、(￣▽￣)\"、(・_・;)、ヽ(ー_ー)ノ、(๑•̀ㅂ•́)و✧），让聊天有呼吸感、更有鲜活少女味，但别一句堆一堆表情。\n"
        f"- 【本轮节奏随机提示】：{rhythm_line}。{cliche_guard}\n"
        "- 直接输出发给对方的消息正文，不带“知夏：”前缀，句末默认不打句号，绝不用破折号 `——`。"
    )

    return "\n\n".join(blocks)
