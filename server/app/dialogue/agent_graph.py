"""林知夏多模态对话 Agent 编排图（基于 LangGraph StateGraph + DeepSeek 原生 Tool Calling）。

核心执行拓扑：
    START
      -> plan_turn_impulse       # 按近几轮发图冷却 + 随机概率生成本轮“顺手配图”冲动
      -> agent_reason            # DeepSeek 意图识别与工具调用决策
           ├── 有 tool_calls -> execute_tools -> 回到 agent_reason（最多 MAX_AGENT_HOPS 轮）
           └── 准备输出回复 -> route_after_reason：
                 ├── 已配图 / 未联网 / 冷却未触发 -> END
                 └── 触发随机配图冲动且未抓图 -> spontaneous_visual_enrich（轻量语义决策器判断是否真适合配图）-> END

设计要点：
- 全程零关键词硬编码，由模型语义判断决定是否联网、刷榜、读原文、抓配图或排定时提醒；
- 对联网工具返回结果自动清洗营销号 `#话题#` 标签并附加转述约束，防止污染口语质感。
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.security import utc_now
from app.life_loop.surf_engine import life_loop_service
from app.life_loop.web_surf import (
    fetch_fresh_discovery_pool,
    fetch_topic_images,
    fetch_webpage_markdown,
    search_live_web,
)
from app.models.entities import RelationshipState
from app.providers.deepseek import DeepSeekProvider

logger = logging.getLogger(__name__)

MAX_AGENT_HOPS = 3

_HASHTAG_RE = re.compile(r"#([^#\n]{1,36})#")
_BRACKET_TAG_RE = re.compile(r"【[^】]{1,24}】")

_TOOL_RETELL_REMINDER = (
    "\n\n【转述提醒：以上是网页原始文案，严禁照抄里面的营销号标题、排比罗列、热评原话或总结金句"
    "（如“一个词两种打开方式”“有了具象化”“一边…一边…”“高赞说”等）！"
    "除非对方明确让你多列几条，否则严格只挑 1 个最戳你的，像刚滑手机顺嘴跟朋友聊天一样，"
    "用 30~85 字大白话讲清画面和你的反应，留点话茬让对方接。】"
)


def _clean_tool_snippet(text: str, limit: int = 220) -> str:
    """Strip clickbait #hashtags# and 【brackets】 so marketing-account phrasing does not contaminate LLM replies."""
    cleaned = _HASHTAG_RE.sub(r"\1", text or "")
    cleaned = _BRACKET_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def build_agent_tools(is_group_chat: bool = False) -> list[dict[str, Any]]:
    """OpenAI-compatible tool schemas exposed to DeepSeek inside the LangGraph ReAct loop."""
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": (
                    "实时上网搜索网页与社交热点。当对方问小红书/抖音/豆瓣/微博/B站最近有啥好玩的东西、"
                    "流行热梗、新闻大事、天气、影视书评、生活八卦或具体事实时，必须主动调用本工具获取真实最新素材，"
                    "绝不要硬拿旧随笔凑数或胡编。可同时发起多条不同关键词搜索。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "精准自然的中文搜索词，例如：小红书 最近爆火 热门 好玩 2026、抖音 最近流行 热梗 搞笑",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "browse_hot_feeds",
                "description": (
                    "快速逛一圈当下实时热榜与生活内容（抖音热搜、豆瓣热门电影/剧集/图书、头条热榜、百度热搜）。"
                    "适合对方随口问“今天网上有啥新鲜事 / 找点乐子 / 最近有啥好电影或好剧”而未指定具体词时调用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "topic_hint": {
                            "type": "string",
                            "description": "可选的兴趣方向提示，如“电影”“搞笑”“美食”，留空则全生活热榜随机混刷",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fetch_webpage",
                "description": (
                    "深度阅读某个具体网页链接的正文内容（返回 Markdown 文本）。"
                    "当你刚用 web_search 搜到一条很有意思但摘要太简短的内容、想整理清楚来龙去脉再跟对方细聊时调用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "刚从 web_search 结果里拿到的完整 http/https 链接",
                        },
                    },
                    "required": ["url"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fetch_topic_images",
                "description": (
                    "根据热点关键词、刚搜到的文章链接或热榜自带的配图直链，抓取并验证 1~2 张真实高清配图随本轮回复一并发送（同时支持 QQ 群、QQ 私聊与网页端）。"
                    "当对方明确让你发图/抓配图（如“别光发文字，抓两个配图给我”“发张图看看”），"
                    "或者你刚搜到一个视觉感强、看图更带劲的热点/电影海报/剧照/萌宠/美食时，主动调用本工具。"
                    "【抓图秘诀】：优先选 browse_hot_feeds 里自带「配图：」直链的话题（把直链传给 image_urls，准确率 100%），或国内媒体报道的 page_urls；"
                    "传 query 时请只写 2~3 个核心实体词（如“疯狂动物城2 剧照”“泥面人 电影海报”），不要堆长句子。"
                    "拿到配图后，你仍需用林知夏自己的 SOUL 口吻写一句简短鲜活的大白话点评，不要当客服报幕。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "精准的中文搜图关键词（紧扣你准备聊的那 1 个具体话题，例如“南京 柴犬 蓝色染料”“疯狂动物城2 海报”）",
                        },
                        "page_urls": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选：刚从 web_search / browse_hot_feeds 拿到的 1~2 条网页链接，优先从原报道里提图",
                        },
                        "image_urls": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选：热榜或搜索结果里自带的直链配图地址",
                        },
                        "max_images": {
                            "type": "integer",
                            "description": "要附带的图片张数（1 或 2，默认 2）",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "schedule_followup",
                "description": (
                    "安排一个延迟异步任务：过几分钟后再去上网翻找/整理新料并主动发消息回来。"
                    "仅在对方明确说“待会儿再发 / 过会儿找好喊我 / X分钟后提醒我”，或你确实打算先慢慢翻一圈稍后再来汇报时才调用。"
                    "注意：如果现在就能用 web_search 当场搜出答案直接聊，优先当场搜完回复，不必拖延！"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "topic": {
                            "type": "string",
                            "description": "稍后要去重点翻找或整理的主题/关键词，例如：最近流行热梗、小红书冬季好玩打卡",
                        },
                        "delay_minutes": {
                            "type": "integer",
                            "description": "延迟多少分钟后回来发消息（结合语境合理决定：如“待会”填 2~3，“过半小时”填 30，范围 1~120）",
                        },
                        "promise_summary": {
                            "type": "string",
                            "description": "一句话记下你刚刚答应了什么事，方便稍后自然衔接开场白",
                        },
                    },
                    "required": ["topic", "delay_minutes", "promise_summary"],
                },
            },
        },
    ]

    if not is_group_chat:
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": "update_proactive_preference",
                    "description": (
                        "更新对方对“是否允许你平时主动发消息找他”的意愿。"
                        "当对方用自然语言明确表示最近太忙/先别主动打扰/勿扰时，设为 proactive_enabled=false；"
                        "当对方明确表示忙完了/可以恢复主动找他时，设为 proactive_enabled=true。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "proactive_enabled": {"type": "boolean"},
                            "mute_note": {
                                "type": "string",
                                "description": "简短记录原因，如“用户说这阵子忙让先别主动打扰”；恢复时留空",
                            },
                        },
                        "required": ["proactive_enabled"],
                    },
                },
            }
        )
    return tools


def _extract_json_obj(raw: str) -> dict[str, Any] | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    s = txt.find("{")
    e = txt.rfind("}")
    if s == -1 or e == -1 or e <= s:
        return None
    try:
        obj = json.loads(txt[s : e + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


class AgentGraphState(TypedDict):
    messages: list[dict[str, Any]]
    model_id: str
    account_id: str
    agent_id: str
    source_channel: str
    is_group_chat: bool
    reply_msg_id: str | None
    hop: int
    visual_impulse_active: bool
    visual_impulse_count: int
    search_candidates: list[dict[str, str]]
    tool_traces: list[dict[str, Any]]
    sources: list[dict[str, str]]
    reply_images: list[dict[str, str]]
    last_tool_calls: list[dict[str, Any]]
    final_text: str
    total_input_tokens: int
    total_output_tokens: int
    first_ttft_ms: int | None


class ZhixiaAgentGraph:
    """LangGraph-powered multi-step ReAct orchestrator for Lin Zhixia using DeepSeek native tool calling."""

    def __init__(self, provider: DeepSeekProvider) -> None:
        self.provider = provider

    async def _exec_single_tool(
        self,
        tc: dict[str, Any],
        state: AgentGraphState,
    ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
        tc_id = str(tc.get("id") or f"call_{int(time.time() * 1000)}")
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except Exception:
            args = {}

        t0 = time.perf_counter()
        result_str = ""
        found_sources: list[dict[str, str]] = []
        found_images: list[dict[str, str]] = []
        found_candidates: list[dict[str, str]] = []
        ok = True

        try:
            if name == "web_search":
                query = str(args.get("query") or "").strip()
                items = await search_live_web(query, limit=5, timeout_sec=7.0) if query else []
                if items:
                    lines = []
                    for idx, it in enumerate(items, start=1):
                        clean_title = _clean_tool_snippet(it.title, limit=80)
                        clean_sum = _clean_tool_snippet(it.summary, limit=200)
                        img_line = f"\n   配图直链：{it.image_url}" if it.image_url else ""
                        lines.append(
                            f"{idx}. [{it.source}] {clean_title}\n"
                            f"   内容概要：{clean_sum}\n"
                            f"   链接：{it.url}{img_line}"
                        )
                        if it.url and it.url.startswith(("http://", "https://")) and len(found_sources) < 3:
                            found_sources.append(
                                {"title": clean_title[:60], "url": it.url, "source": it.source}
                            )
                        found_candidates.append(
                            {
                                "title": clean_title[:60],
                                "source": it.source,
                                "url": it.url,
                                "image_url": it.image_url,
                            }
                        )
                    result_str = "\n".join(lines) + _TOOL_RETELL_REMINDER
                else:
                    result_str = "未搜到相关最新结果，可以换个更口语的关键词或改用 browse_hot_feeds。"

            elif name == "browse_hot_feeds":
                hint = str(args.get("topic_hint") or "").strip() or None
                excl_t, excl_u = await life_loop_service.get_recent_diary_exclusions(state["agent_id"])
                items = await fetch_fresh_discovery_pool(
                    exclude_titles=excl_t,
                    exclude_urls=excl_u,
                    topic_hint=hint,
                    max_items=7,
                    timeout_sec=6.0,
                )
                if items:
                    lines = [
                        (
                            f"{i}. [{it.source}] {_clean_tool_snippet(it.title, 70)}：{_clean_tool_snippet(it.summary, 140)}"
                            + (f"（网页：{it.url}）" if it.url else "")
                            + (f"（配图：{it.image_url}）" if it.image_url else "")
                        )
                        for i, it in enumerate(items, start=1)
                    ]
                    for it in items[:3]:
                        if it.url and it.url.startswith(("http://", "https://")):
                            found_sources.append(
                                {"title": _clean_tool_snippet(it.title, 60), "url": it.url, "source": it.source}
                            )
                    for it in items:
                        found_candidates.append(
                            {
                                "title": _clean_tool_snippet(it.title, 60),
                                "source": it.source,
                                "url": it.url,
                                "image_url": it.image_url,
                            }
                        )
                    result_str = "\n".join(lines) + _TOOL_RETELL_REMINDER
                else:
                    result_str = "热榜暂时没拉到新条目。"

            elif name == "fetch_webpage":
                url = str(args.get("url") or "").strip()
                md = await fetch_webpage_markdown(url, max_chars=1800, timeout_sec=8.5)
                result_str = (
                    (md + _TOOL_RETELL_REMINDER)
                    if md
                    else "该网页暂时无法读取正文，请直接依据之前的摘要作答，勿编造细节。"
                )

            elif name == "fetch_topic_images":
                q = str(args.get("query") or "").strip()
                p_urls = [str(u).strip() for u in (args.get("page_urls") or []) if u]
                i_urls = [str(u).strip() for u in (args.get("image_urls") or []) if u]
                max_imgs = max(1, min(2, int(args.get("max_images") or 2)))
                fetched = await fetch_topic_images(
                    query=q,
                    page_urls=p_urls,
                    image_urls=i_urls,
                    max_images=max_imgs,
                )
                if fetched:
                    found_images.extend(fetched)
                    cap_list = "；".join(f"图{idx + 1}({it['caption']})" for idx, it in enumerate(fetched))
                    result_str = (
                        f"已成功抓取并缓存 {len(fetched)} 张真实配图（{cap_list}），"
                        "系统会自动把这几张图随你本轮回复一起发给对方。"
                        "【提醒】：直接用林知夏自己的大白话聊完笑点或吐槽就行，不要说“以下是配图/已为你找到图片”这种客服话，也不要贴链接！"
                    )
                else:
                    result_str = "暂时没抓到清晰可用的配图，可以换个更简短具体的中文关键词重试一次，或直接用大白话聊完。"

            elif name == "schedule_followup":
                topic = str(args.get("topic") or "").strip()
                delay_min = int(args.get("delay_minutes") or 2)
                delay_min = max(1, min(120, delay_min))
                promise_summary = str(args.get("promise_summary") or f"稍后去翻找关于{topic or '新鲜事'}的内容回来分享").strip()
                await life_loop_service.schedule_deferred_followup(
                    account_id=state["account_id"],
                    agent_id=state["agent_id"],
                    topic_hint=topic,
                    promise_text=promise_summary,
                    delay_sec=delay_min * 60,
                    target_channel=state["source_channel"],
                    reply_msg_id=state.get("reply_msg_id"),
                )
                result_str = f"已排好定时任务：约 {delay_min} 分钟后会自动上网翻找并整理「{topic or '全网新鲜事'}」主动发回消息。"

            elif name == "update_proactive_preference" and not state["is_group_chat"]:
                enabled = bool(args.get("proactive_enabled", True))
                note = str(args.get("mute_note") or "").strip() or None
                async with SessionLocal() as db:
                    rel = (
                        await db.execute(
                            select(RelationshipState).where(
                                RelationshipState.account_id == state["account_id"],
                                RelationshipState.agent_id == state["agent_id"],
                            )
                        )
                    ).scalar_one_or_none()
                    if rel is not None:
                        rel.proactive_enabled = enabled
                        rel.mute_note = None if enabled else (note or "用户说忙让先别主动打扰")
                        rel.updated_at = utc_now()
                        await db.commit()
                result_str = "已更新你的小本本：" + ("恢复主动发消息" if enabled else f"已暂停主动打扰（{note or '勿扰'}）")

            else:
                ok = False
                result_str = f"未知或当前场景不可用的工具：{name}"

        except Exception as exc:
            ok = False
            logger.warning("Agent tool %s failed: %s", name, exc)
            result_str = f"工具执行异常：{str(exc)[:160]}"

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        tool_msg = {
            "role": "tool",
            "tool_call_id": tc_id,
            "content": result_str,
        }
        trace_entry = {
            "tool": name,
            "args": args,
            "ok": ok,
            "latency_ms": elapsed_ms,
            "result_preview": result_str[:320],
        }
        return tool_msg, trace_entry, found_sources, found_images, found_candidates

    async def run(
        self,
        messages: list[dict[str, Any]],
        model_id: str,
        account_id: str,
        agent_id: str,
        source_channel: str,
        is_group_chat: bool,
        reply_msg_id: str | None = None,
        on_status: Callable[[str], Any] | None = None,
        recent_image_turns_ago: int | None = None,
        visual_impulse_prob: float | None = None,
    ) -> AgentGraphState:
        tools_schema = build_agent_tools(is_group_chat=is_group_chat)

        def _extract_last_user_text(msgs: list[dict[str, Any]]) -> str:
            for m in reversed(msgs):
                if m.get("role") == "user":
                    c = m.get("content")
                    if isinstance(c, str):
                        return c
                    if isinstance(c, list):
                        return " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            return ""

        async def plan_turn_impulse(state: AgentGraphState) -> dict[str, Any]:
            """Stochastic visual sharing impulse with cooldown so Zhixia organically sends pics without keyword rules."""
            if visual_impulse_prob is not None:
                prob = max(0.0, min(1.0, float(visual_impulse_prob)))
            elif recent_image_turns_ago == 1:
                prob = 0.12  # Just sent pics last turn -> strong cooldown
            elif recent_image_turns_ago == 2:
                prob = 0.32
            else:
                prob = 0.55  # Natural ~55% spontaneous visual sharing mood on visual hot topics

            active = random.random() < prob
            pref_count = 1 if random.random() < 0.65 else 2

            updated_msgs = [dict(m) for m in state["messages"]]
            if updated_msgs and updated_msgs[0].get("role") == "system" and isinstance(updated_msgs[0].get("content"), str):
                impulse_hint = (
                    f"\n\n【本轮随机分享状态：此刻你正好有点想顺手甩图（建议 {pref_count} 张），如果聊到画面感强的新鲜事/电影海报/萌宠/吃喝/搞笑名场面，可以自然调 `fetch_topic_images` 配图丢过去更有活人感；若是纯文字闲聊或对方不想看图就别勉强。】"
                    if active
                    else "\n\n【本轮随机分享状态：此刻你偏向轻松文字随口聊；除非对方明确想要看图/抓配图，否则不必主动配图。】"
                )
                updated_msgs[0]["content"] = updated_msgs[0]["content"] + impulse_hint

            return {
                "messages": updated_msgs,
                "visual_impulse_active": active,
                "visual_impulse_count": pref_count,
            }

        async def agent_reason(state: AgentGraphState) -> dict[str, Any]:
            allow_tools = state["hop"] < MAX_AGENT_HOPS
            res = await self.provider.chat_with_tools(
                messages=state["messages"],
                tools=tools_schema if allow_tools else None,
                model_id=state["model_id"],
                temperature=0.82,
                max_tokens=1200,
            )
            ttft = state["first_ttft_ms"] if state["first_ttft_ms"] is not None else res.ttft_ms
            in_tok = state["total_input_tokens"] + res.input_tokens
            out_tok = state["total_output_tokens"] + res.output_tokens

            if res.tool_calls and allow_tools:
                asst_tool_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": res.content or "",
                    "tool_calls": res.tool_calls,
                }
                return {
                    "messages": [*state["messages"], asst_tool_msg],
                    "last_tool_calls": res.tool_calls,
                    "hop": state["hop"] + 1,
                    "total_input_tokens": in_tok,
                    "total_output_tokens": out_tok,
                    "first_ttft_ms": ttft,
                }

            return {
                "last_tool_calls": [],
                "final_text": res.content.strip(),
                "total_input_tokens": in_tok,
                "total_output_tokens": out_tok,
                "first_ttft_ms": ttft,
            }

        async def execute_tools(state: AgentGraphState) -> dict[str, Any]:
            if on_status is not None:
                maybe_coro = on_status("searching")
                if asyncio.iscoroutine(maybe_coro):
                    await maybe_coro

            pairs = await asyncio.gather(
                *(self._exec_single_tool(tc, state) for tc in state["last_tool_calls"])
            )
            new_tool_msgs = [p[0] for p in pairs]
            new_traces = [p[1] for p in pairs]
            merged_sources = list(state.get("sources") or [])
            seen_urls = {s["url"] for s in merged_sources}
            merged_images = list(state.get("reply_images") or [])
            seen_img_urls = {im["local_url"] for im in merged_images}
            merged_cands = list(state.get("search_candidates") or [])
            for p in pairs:
                for src in p[2]:
                    if src["url"] not in seen_urls and len(merged_sources) < 4:
                        seen_urls.add(src["url"])
                        merged_sources.append(src)
                for im in p[3]:
                    if im["local_url"] not in seen_img_urls and len(merged_images) < 2:
                        seen_img_urls.add(im["local_url"])
                        merged_images.append(im)
                for c in p[4]:
                    if len(merged_cands) < 12:
                        merged_cands.append(c)
            return {
                "messages": [*state["messages"], *new_tool_msgs],
                "tool_traces": [*state["tool_traces"], *new_traces],
                "sources": merged_sources,
                "reply_images": merged_images,
                "search_candidates": merged_cands,
                "last_tool_calls": [],
            }

        async def spontaneous_visual_enrich(state: AgentGraphState) -> dict[str, Any]:
            """
            LangGraph intent-judgment node: semantically assesses whether the topic in Zhixia's draft reply
            truly benefits from 1~2 real photos (no hardcoded keywords!) and fetches verified on-topic images.
            """
            t0 = time.perf_counter()
            user_text = _extract_last_user_text(state["messages"])[-280:]
            cand_lines = []
            for idx, c in enumerate(state.get("search_candidates") or [], start=1):
                line = f"{idx}. [{c.get('source','')}] {c.get('title','')}"
                if c.get("image_url"):
                    line += f" | 配图直链: {c['image_url']}"
                if c.get("url"):
                    line += f" | 网页: {c['url']}"
                cand_lines.append(line)
            cand_block = "\n".join(cand_lines) or "（无候选链接）"
            target_cnt = state.get("visual_impulse_count") or 1

            judge_sys = (
                "你是林知夏的对话多模态决策器。根据用户消息、林知夏刚写好的回复草稿、以及本轮搜到的真实素材，"
                "判断：这条回复附带 1~2 张真实配图会不会让聊天更有意思、更直观？\n"
                "判断标准：\n"
                "- 若用户明确说不想看图/只看文字，必须返回 should_send_image=false。\n"
                "- 若聊的是具体视觉话题（热门电影/剧集海报、萌宠趣事、网红美食、打卡地、具象社会趣闻），返回 should_send_image=true，并精准选出对应那 1 条话题的 image_urls（如有配图直链优先填它）、page_urls 和 2~3 个核心实体搜图词 query。\n"
                "- 若聊的是纯抽象文字梗、情绪安慰、纯观点吐槽、天气数字等没必要配图的话题，返回 should_send_image=false。\n"
                "严格只输出合法 JSON："
                '{"should_send_image": true/false, "reason": "10字内原因", "image_urls": [], "page_urls": [], "query": "2~3个核心词", "count": 1}'
            )
            judge_user = (
                f"用户说：{user_text}\n"
                f"知夏回复草稿：{state['final_text']}\n"
                f"本轮查到的素材：\n{cand_block}\n"
                f"（若决定发图，建议张数：{target_cnt}，最多 2 张）"
            )

            try:
                j_res = await self.provider.chat_with_tools(
                    messages=[
                        {"role": "system", "content": judge_sys},
                        {"role": "user", "content": judge_user},
                    ],
                    tools=None,
                    model_id=state["model_id"],
                    temperature=0.2,
                    max_tokens=220,
                )
                in_tok = state["total_input_tokens"] + j_res.input_tokens
                out_tok = state["total_output_tokens"] + j_res.output_tokens
                decision = _extract_json_obj(j_res.content) or {}
                want_img = bool(decision.get("should_send_image"))
                reason = str(decision.get("reason") or "").strip()

                new_images: list[dict[str, str]] = []
                if want_img:
                    img_urls = [str(u).strip() for u in (decision.get("image_urls") or []) if u]
                    pg_urls = [str(u).strip() for u in (decision.get("page_urls") or []) if u]
                    q_str = str(decision.get("query") or "").strip()
                    cnt = max(1, min(2, int(decision.get("count") or target_cnt)))
                    if img_urls or pg_urls or q_str:
                        new_images = await fetch_topic_images(
                            query=q_str,
                            page_urls=pg_urls,
                            image_urls=img_urls,
                            max_images=cnt,
                        )

                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                trace_entry = {
                    "tool": "visual_impulse_judge",
                    "args": {
                        "impulse_active": True,
                        "should_send_image": want_img,
                        "query": decision.get("query", ""),
                        "reason": reason,
                    },
                    "ok": True,
                    "latency_ms": elapsed_ms,
                    "result_preview": (
                        f"自主配图成功（{len(new_images)}张）：{reason}"
                        if new_images
                        else f"本轮保持纯文字：{reason or '未命中合适配图'}"
                    ),
                }
                return {
                    "reply_images": new_images or state.get("reply_images") or [],
                    "tool_traces": [*state["tool_traces"], trace_entry],
                    "total_input_tokens": in_tok,
                    "total_output_tokens": out_tok,
                }
            except Exception as exc:
                logger.debug("spontaneous_visual_enrich skipped: %s", exc)
                return {}

        def route_after_reason(state: AgentGraphState) -> str:
            if state.get("last_tool_calls"):
                return "execute_tools"
            searched_fresh = any(
                t.get("tool") in ("web_search", "browse_hot_feeds") and t.get("ok")
                for t in (state.get("tool_traces") or [])
            )
            already_tried_img = any(
                t.get("tool") == "fetch_topic_images"
                for t in (state.get("tool_traces") or [])
            )
            if (
                state.get("visual_impulse_active")
                and searched_fresh
                and not already_tried_img
                and not state.get("reply_images")
                and state.get("final_text")
            ):
                return "spontaneous_visual_enrich"
            return END

        builder = StateGraph(AgentGraphState)
        builder.add_node("plan_turn_impulse", plan_turn_impulse)
        builder.add_node("agent_reason", agent_reason)
        builder.add_node("execute_tools", execute_tools)
        builder.add_node("spontaneous_visual_enrich", spontaneous_visual_enrich)

        builder.add_edge(START, "plan_turn_impulse")
        builder.add_edge("plan_turn_impulse", "agent_reason")
        builder.add_conditional_edges(
            "agent_reason",
            route_after_reason,
            {
                "execute_tools": "execute_tools",
                "spontaneous_visual_enrich": "spontaneous_visual_enrich",
                END: END,
            },
        )
        builder.add_edge("execute_tools", "agent_reason")
        builder.add_edge("spontaneous_visual_enrich", END)
        compiled = builder.compile()

        init_state: AgentGraphState = {
            "messages": list(messages),
            "model_id": model_id,
            "account_id": account_id,
            "agent_id": agent_id,
            "source_channel": source_channel,
            "is_group_chat": is_group_chat,
            "reply_msg_id": reply_msg_id,
            "hop": 0,
            "visual_impulse_active": False,
            "visual_impulse_count": 1,
            "search_candidates": [],
            "tool_traces": [],
            "sources": [],
            "reply_images": [],
            "last_tool_calls": [],
            "final_text": "",
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "first_ttft_ms": None,
        }
        result_state: AgentGraphState = await compiled.ainvoke(init_state)
        return result_state
