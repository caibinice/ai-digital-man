from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import ensure_utc, utc_now
from app.life_loop.web_surf import SurfItem, fetch_fresh_discovery_pool, search_live_web
from app.models.entities import (
    Account,
    AgentDiary,
    AgentInnerState,
    ChannelBinding,
    Conversation,
    Message,
    RelationshipState,
    ScheduledJob,
    SystemSetting,
)
from app.persona.loader import load_im_humanizer_rules, parse_soul_file
from app.persona.sanitizer import sanitize_single_bubble, split_and_sanitize_bubbles
from app.providers.deepseek import DeepSeekProvider

logger = logging.getLogger(__name__)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# Randomized persona perturbation lenses so Zhixia's surfing diaries never sound templated
_SURF_PERSONA_LENSES: list[tuple[str, str]] = [
    (
        "刷热搜吃瓜碎碎念视角",
        "你像二十一岁女生课间随手刷抖音热搜和头条热榜，挑一条真让你笑出声、无语或者有点感慨的生活/社会热点随口念叨两句",
    ),
    (
        "豆瓣书影音挑剔视角",
        "你刚翻了翻豆瓣热门电影、热播剧或新书榜，挑一部最勾起你好奇心或吐槽欲的作品，按自己的直觉锐评两句",
    ),
    (
        "街头与人间烟火视角",
        "你今天对普通人的奇特生活切片、节气变化、城市打卡、食物或自然小事格外敏感，语气松弛带一点点灵气和共鸣",
    ),
    (
        "温和毒舌吐槽视角",
        "你今天看网上那些离谱热搜、网红营销或者奇葩新闻特别想翻白眼，用轻巧俏皮的大白话吐槽两句，嘴损但不刻薄",
    ),
    (
        "日常淘到宝视角",
        "你今天像逛市集一样兴致挺高，偏爱挑那种让人眼前一亮的生活小巧思、治愈好物或有趣话题顺手记一笔",
    ),
    (
        "脑洞跑偏延伸视角",
        "你今天脑子很活泛，看到个热门话题或新奇事物后，忍不住顺着往好玩或者意想不到的生活场景里瞎琢磨两句",
    ),
]

_SPECIFIC_SEARCH_RE = re.compile(
    r"(?:帮我|给我|顺手|去)?(?:查一下|查一查|查查|搜一下|搜一搜|搜搜|百度一下|看看网上|上网查)"
    r"\s*(.+)",
    re.IGNORECASE,
)
_REALTIME_TOPIC_RE = re.compile(
    r"(?:今天|最近|这几天|现在).{0,6}(?:天气|股市|金价|油价|汇率|比赛|票房|新片|电影|热播剧|发布了|出了什么|发生了什么|啥情况|怎么样了)"
    r"|(?:最新消息|最新进展|热搜第一|今天热搜|抖音热搜|微博热搜|百度热搜|豆瓣.{0,4}(?:热门|电影|评分|剧|书)|小红书.{0,6}(?:火|热门|推荐)|新闻头条)",
    re.IGNORECASE,
)
_FRESH_FEED_RE = re.compile(
    r"(还有别的吗|还有啥(?:别的|好玩|新鲜|有意思)|有啥新鲜事|有什么新鲜事|今天有啥(?:新闻|热点|热搜|好玩|大事)"
    r"|最近有啥(?:新鲜事|好玩|热点|新闻|瓜)|刷到啥(?:新|好玩)|今天看啥(?:好玩|新鲜)|换个新鲜的|再给我找点|上网看看|去翻翻看)",
    re.IGNORECASE,
)

_ASSISTANT_PROMISE_RE = re.compile(
    r"(再翻翻|接着翻|再去翻|去翻一翻|再刷刷|接着刷"
    r"|刷到.{0,12}(?:喊你|叫你|发你|找你|告诉你)"
    r"|翻到.{0,12}(?:喊你|叫你|发你|找你|告诉你)"
    r"|去.{0,5}(?:查查|找找|搜搜|翻翻).{0,12}(?:喊你|告诉你|发你|找你)"
    r"|等我.{0,8}(?:翻|查|找|搜))",
    re.IGNORECASE,
)
_USER_ASK_FOLLOWUP_RE = re.compile(
    r"(你去翻翻|刷到.{0,8}(?:喊我|叫我|发我|告诉我)|翻到.{0,8}(?:喊我|发我|告诉我)|帮我留意|查完告诉我|找到了喊我)",
    re.IGNORECASE,
)


def detect_live_search_intent(user_text: str) -> tuple[str, str] | None:
    """
    Decide if the current user message warrants immediate live web search / fresh feed fetch.
    Returns:
      - ("search", clean_query) for explicit search / real-time topic questions
      - ("fresh_feed", "") for "还有别的吗 / 有啥新鲜事 / 今天热搜"
      - None for regular personal/emotional chat
    """
    text = user_text.strip()
    if not text or len(text) < 2:
        return None

    m = _SPECIFIC_SEARCH_RE.search(text)
    if m:
        q = re.sub(r"[？?！!。，,、]+$", "", m.group(1)).strip()
        q = re.sub(r"^(?:一下|一查|关于)\s*", "", q).strip()
        if len(q) >= 2:
            return ("search", q[:48])

    if _FRESH_FEED_RE.search(text):
        return ("fresh_feed", "")

    if _REALTIME_TOPIC_RE.search(text):
        q = re.sub(r"[？?！!。，,]+", " ", text).strip()
        return ("search", q[:48])

    return None


def detect_deferred_promise(user_text: str, assistant_bubbles: list[str]) -> tuple[bool, str]:
    """Detect when Zhixia promised to go browse/check and come back to ping the user later."""
    joined_asst = " ".join(assistant_bubbles).strip()
    if _ASSISTANT_PROMISE_RE.search(joined_asst) or _USER_ASK_FOLLOWUP_RE.search(user_text):
        # Extract an optional topic hint if the user named a specific subject
        hint = ""
        m = _SPECIFIC_SEARCH_RE.search(user_text)
        if m:
            hint = m.group(1).strip()[:40]
        return True, hint
    return False, ""


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(txt[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


class LifeLoopService:
    """Autonomous live web surfing, soulful diary generation, and deferred promise fulfillment."""

    def __init__(self, agent_id: str = "zhixia") -> None:
        self.agent_id = agent_id
        self._provider = DeepSeekProvider()
        self._runner_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._next_periodic_surf_utc: datetime | None = None
        self._startup_surf_checked = False

    async def start(self) -> None:
        if self._runner_task is not None:
            return
        self._stopping = False
        self._runner_task = asyncio.create_task(self._ticker_loop(), name="life-loop-worker")
        logger.info("LifeLoopService started for agent=%s", self.agent_id)

    async def stop(self) -> None:
        self._stopping = True
        if self._runner_task and not self._runner_task.done():
            self._runner_task.cancel()
            try:
                await asyncio.wait_for(self._runner_task, timeout=2.5)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass
        self._runner_task = None

    async def _get_active_model(self) -> tuple[str, str]:
        async with SessionLocal() as db:
            prov_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "active_provider"))
            ).scalar_one_or_none()
            model_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "active_model"))
            ).scalar_one_or_none()
            prov_name = str(prov_row.value_json) if prov_row else settings.default_model_provider
            model_id = str(model_row.value_json) if model_row else settings.deepseek_model
            return prov_name, model_id

    async def _complete_deepseek(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.9,
    ) -> str:
        prov_name, model_id = await self._get_active_model()
        if prov_name != "deepseek" or not settings.deepseek_api_key:
            return ""
        chunks: list[str] = []
        async for piece in self._provider.stream_chat(
            messages,
            model_id=model_id,
            temperature=temperature,
        ):
            if piece.delta:
                chunks.append(piece.delta)
        return "".join(chunks).strip()

    async def get_recent_diary_exclusions(self, agent_id: str) -> tuple[set[str], set[str]]:
        async with SessionLocal() as db:
            rows = (
                await db.execute(
                    select(AgentDiary)
                    .where(AgentDiary.agent_id == agent_id)
                    .order_by(AgentDiary.created_at.desc())
                    .limit(35)
                )
            ).scalars().all()
            titles: set[str] = set()
            urls: set[str] = set()
            for r in rows:
                if r.topic:
                    titles.add(r.topic.strip().lower())
                for u in r.source_urls_json or []:
                    if isinstance(u, str) and u.strip():
                        urls.add(u.strip())
            return titles, urls

    async def fetch_live_context_for_chat(
        self,
        agent_id: str,
        mode: str,
        query: str,
    ) -> list[SurfItem]:
        """Fast real-time search or fresh feed fetch executed right inside a chat turn."""
        exclude_titles, exclude_urls = await self.get_recent_diary_exclusions(agent_id)
        try:
            if mode == "search" and query:
                items = await search_live_web(query, limit=5, timeout_sec=4.2)
                if items:
                    return items
            return await fetch_fresh_discovery_pool(
                exclude_titles=exclude_titles,
                exclude_urls=exclude_urls,
                topic_hint=query or None,
                max_items=6,
                timeout_sec=4.5,
            )
        except Exception as exc:
            logger.warning("Live chat search failed: %s", exc)
            return []

    async def surf_and_write_diary(
        self,
        agent_id: str = "zhixia",
        topic_hint: str | None = None,
    ) -> AgentDiary | None:
        """
        Genuinely surf live internet feeds with randomized persona perturbation,
        pick 1 real fresh item, write an authentic AgentDiary, and refresh AgentInnerState.
        """
        exclude_titles, exclude_urls = await self.get_recent_diary_exclusions(agent_id)
        candidates = await fetch_fresh_discovery_pool(
            exclude_titles=exclude_titles,
            exclude_urls=exclude_urls,
            topic_hint=topic_hint,
            max_items=8,
            timeout_sec=6.0,
        )
        if not candidates:
            logger.warning("surf_and_write_diary: no live candidates fetched")
            return None

        lens_name, lens_desc = random.choice(_SURF_PERSONA_LENSES)
        now_local = datetime.now(_SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M (%A)")
        soul = parse_soul_file(agent_id=agent_id)

        cand_lines = []
        for idx, item in enumerate(candidates, start=1):
            cand_lines.append(
                f"{idx}. [{item.source}] 标题：{item.title}\n   摘要：{item.summary}"
            )
        cand_block = "\n".join(cand_lines)

        humanizer = load_im_humanizer_rules()
        sys_msg = (
            f"{soul.core_base}\n\n"
            f"{humanizer}\n\n"
            f"## 冲浪随笔写作准则\n{soul.diary_slice}\n\n"
            "## 本次冲浪状态与严格约束\n"
            f"- 当前时间：{now_local}\n"
            f"- 此刻你的随机心态/视角：{lens_name} —— {lens_desc}\n"
            "- 你必须只从下方【真实候选列表】里挑出 1 条最能引起普通人共鸣、好奇或吐槽欲的大众生活/娱乐/热梗内容来写随笔。\n"
            "- **严禁**挑小众程序员/Mac效率软件/开源工具/硬核芯片参数这种大多数人根本不关心的冷门极客话题；**优先挑**大家一看就有话聊的吃喝玩乐、网红打卡、热门剧/电影、社会趣闻、宠物萌事或搞笑热梗！\n"
            "- **严禁**编造候选列表里没有的事件，**严禁**提到“修收音机”“旋钮”等旧设定示例！\n"
            "- 随笔要像 21 岁鲜活女生随手记在备忘录里的真实碎碎念：有灵气、带点脾气或小幽默、口语自然，绝对不要像公众号推文或新闻联播。\n"
            "- 严格只输出一段合法 JSON（不要 Markdown 代码块外的多余文字），字段：\n"
            '  {"chosen_index": 1, "topic": "10~22字鲜活备忘录标题", "objective_notes": "带来源名的1~2句客观记事(40~85字)", '
            '"subjective_take": "林知夏自己的犀利/俏皮/松弛想法(45~110字，句尾不打句号，不用破折号)", '
            '"mood": "2~4字此刻心情", "status_note": "6~14字顶部在线小状态"}'
        )
        user_msg = f"【此刻刚从网上刷到的真实候选列表】\n{cand_block}\n\n挑 1 条最戳你的，输出 JSON："

        raw = await self._complete_deepseek(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
            temperature=0.92,
        )
        parsed = _extract_json_object(raw) if raw else None

        chosen_item = candidates[0]
        if parsed:
            try:
                c_idx = int(parsed.get("chosen_index", 1))
                if 1 <= c_idx <= len(candidates):
                    chosen_item = candidates[c_idx - 1]
            except Exception:
                pass
            topic = sanitize_single_bubble(str(parsed.get("topic") or chosen_item.title))[:120]
            objective = str(parsed.get("objective_notes") or f"来源：{chosen_item.source} · {chosen_item.summary}").strip()[:400]
            subjective = sanitize_single_bubble(str(parsed.get("subjective_take") or ""))[:450]
            mood = str(parsed.get("mood") or "松弛").strip()[:24]
            status_note = str(parsed.get("status_note") or f"刚逛完{chosen_item.source} · 在线瞎逛").strip()[:60]
        else:
            topic = chosen_item.title[:100]
            objective = f"来源：{chosen_item.source} · {chosen_item.summary}"[:360]
            subjective = f"刚在{chosen_item.source}划到这个，感觉挺有意思先记一笔"
            mood = "好奇"
            status_note = f"刚刷完{chosen_item.source} · 在线"

        if not subjective:
            subjective = f"刚在{chosen_item.source}翻到这个，先扔备忘录里回头细看"

        async with SessionLocal() as db:
            diary = AgentDiary(
                agent_id=agent_id,
                account_id=None,
                visibility="public",
                entry_type="surf",
                topic=topic,
                source_urls_json=[chosen_item.url] if chosen_item.url else [],
                objective_notes=objective,
                subjective_take=subjective,
            )
            db.add(diary)

            inner = (
                await db.execute(select(AgentInnerState).where(AgentInnerState.agent_id == agent_id))
            ).scalar_one_or_none()
            if inner is not None:
                inner.activity = "surfing"
                inner.mood = mood
                inner.status_note = status_note
                inner.updated_at = utc_now()

            await db.commit()
            await db.refresh(diary)
            logger.info(
                "Zhixia wrote live surf diary: '%s' (source=%s, lens=%s)",
                diary.topic,
                chosen_item.source,
                lens_name,
            )
            return diary

    async def compose_group_proactive_message(self, agent_id: str = "zhixia") -> str:
        """Surf a fresh real topic and write a lively 1-bubble conversation starter for a QQ group."""
        diary = await self.surf_and_write_diary(agent_id=agent_id)
        if diary is None:
            return "冒个泡 大家今天摸鱼摸得咋样 有啥好玩的乐子分享一下没 👀"
        soul = parse_soul_file(agent_id=agent_id)
        humanizer = load_im_humanizer_rules()
        sys_msg = (
            f"{soul.core_base}\n\n"
            f"{humanizer}\n\n"
            "## 任务说明\n"
            f"- 你刚在网上刷到一条新鲜好玩的事：《{diary.topic}》（{diary.objective_notes}）。你的第一反应是：{diary.subjective_take}\n"
            "- 现在你想主动往 QQ 群里丢一条轻松、**所有普通群友一看都能秒懂并接话吐槽**的开场消息（不要聊任何小众软件或程序员极客梗）。\n"
            "- **要求**：合成 1 条自然口语消息（30~85 字），可带 1 个贴切 Emoji 或颜文字，句末不打句号，不用破折号，不要甩裸链接。"
        )
        raw = await self._complete_deepseek(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": "直接输出发到 QQ 群的消息正文："}],
            temperature=0.9,
        )
        cleaned = sanitize_single_bubble(raw.replace("||", " ")) if raw else ""
        return cleaned or f"诶刚刷到个好玩的《{diary.topic}》{diary.subjective_take[:65]} 😂"

    async def schedule_deferred_followup(
        self,
        account_id: str,
        agent_id: str,
        topic_hint: str,
        promise_text: str,
        delay_sec: int | None = None,
        target_channel: str = "web",
        reply_msg_id: str | None = None,
    ) -> ScheduledJob | None:
        """Enqueue a real deferred browse-and-reply job for private chat OR explicit group callback."""
        wait_s = delay_sec if delay_sec is not None else random.randint(85, 145)
        due = utc_now() + timedelta(seconds=wait_s)
        job_key = f"deferred_surf:{agent_id}:{account_id}"

        async with SessionLocal() as db:
            existing = (
                await db.execute(
                    select(ScheduledJob).where(
                        ScheduledJob.job_key == job_key,
                        ScheduledJob.status.in_(("pending", "running")),
                    )
                )
            ).scalar_one_or_none()

            payload = {
                "topic_hint": topic_hint,
                "promise_text": promise_text[:200],
                "delay_sec": wait_s,
                "target_channel": target_channel,
                "reply_msg_id": reply_msg_id,
                "scheduled_at_ts": utc_now().timestamp(),
            }
            if existing is not None:
                if existing.status == "pending":
                    existing.due_at = due
                    existing.payload_json = payload
                    await db.commit()
                return existing

            job = ScheduledJob(
                job_key=job_key,
                agent_id=agent_id,
                account_id=account_id,
                job_type="deferred_surf_followup",
                payload_json=payload,
                due_at=due,
                status="pending",
            )
            db.add(job)
            await db.commit()
            await db.refresh(job)
            logger.info(
                "Scheduled deferred_surf_followup for account=%s in %ds (hint=%r)",
                account_id,
                wait_s,
                topic_hint,
            )
            return job

    async def _execute_deferred_followup(self, job_id: str) -> None:
        from app.channels.qq_ws import qq_channel_service
        from app.dialogue.service import dialogue_service

        async with SessionLocal() as db:
            job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))).scalar_one_or_none()
            if job is None or job.status != "pending":
                return
            job.status = "running"
            job.attempts += 1
            job.lease_owner = "local-life-loop"
            job.lease_until = utc_now() + timedelta(minutes=3)
            await db.commit()
            account_id = job.account_id
            agent_id = job.agent_id
            payload = dict(job.payload_json or {})

        if not account_id:
            return

        try:
            target_channel = str(payload.get("target_channel") or "web")
            is_group_job = target_channel == "qq_group"
            topic_hint = str(payload.get("topic_hint") or "").strip() or None

            # 1. Respect global, access_policy (group activation/blacklist), & per-user mute switches
            from app.core.rate_limit import (
                DEFAULT_ACCESS_POLICIES,
                DEFAULT_RATE_LIMITS,
                get_entity_override,
                normalize_access_policies,
                rate_limiter,
            )

            async with SessionLocal() as db:
                glob_row = (
                    await db.execute(
                        select(SystemSetting).where(SystemSetting.key == "proactive_global_enabled")
                    )
                ).scalar_one_or_none()
                if not is_group_job and glob_row is not None and not bool(glob_row.value_json):
                    await self._mark_job(job_id, "cancelled")
                    return

                acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
                if acc is None:
                    await self._mark_job(job_id, "cancelled")
                    return

                ap_row = (
                    await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
                ).scalar_one_or_none()
                policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
                ov = get_entity_override(policies, account_id)
                if ov["blacklisted"]:
                    await self._mark_job(job_id, "cancelled")
                    return

                if is_group_job:
                    if policies["require_group_activation"] and not ov["approved"]:
                        await self._mark_job(job_id, "cancelled")
                        return
                    rl_row = (
                        await db.execute(select(SystemSetting).where(SystemSetting.key == "rate_limits"))
                    ).scalar_one_or_none()
                    rl_cfg = rl_row.value_json if rl_row else DEFAULT_RATE_LIMITS
                    dec = rate_limiter.check_and_record(
                        scope="group",
                        bucket_id=account_id,
                        raw_config=rl_cfg,
                        override_per_minute=ov["per_minute"],
                        override_per_hour=ov["per_hour"],
                    )
                    if not dec.allowed:
                        await self._mark_job(job_id, "cancelled")
                        return
                    stage = "friend"
                else:
                    rel = (
                        await db.execute(
                            select(RelationshipState).where(
                                RelationshipState.account_id == account_id,
                                RelationshipState.agent_id == agent_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if acc.global_mute or (rel and not rel.proactive_enabled):
                        await self._mark_job(job_id, "cancelled")
                        return
                    stage = rel.stage if rel else "friend"

            # 2. Actually search specific topic_hint OR surf live feeds!
            material_block = ""
            diary_topic = ""
            diary_take = ""
            if topic_hint:
                searched = await search_live_web(topic_hint, limit=5, timeout_sec=7.0)
                if searched:
                    material_block = "\n".join(
                        f"  - [{it.source}] {it.title}：{it.summary}" for it in searched[:4]
                    )
                    diary_topic = searched[0].title
                    diary_take = searched[0].summary[:100]

            if not material_block:
                diary = await self.surf_and_write_diary(agent_id=agent_id, topic_hint=topic_hint)
                if diary is None:
                    await self._mark_job(job_id, "failed")
                    return
                diary_topic = diary.topic
                diary_take = diary.subjective_take
                material_block = (
                    f"  - 标题：《{diary.topic}》\n"
                    f"  - 内容：{diary.objective_notes}\n"
                    f"  - 你的想法：{diary.subjective_take}"
                )

            # 3. Compose a natural 1~2 bubble callback continuing her promise!
            soul = parse_soul_file(agent_id=agent_id)
            humanizer = load_im_humanizer_rules()
            promise_ctx = str(payload.get("promise_text") or "刚说再去翻翻，刷到好玩的喊你")
            scene_hint = (
                "现在把刚翻到整理好的乐子挑 1 个最有意思的，发回 QQ 群里跟大家随口聊聊"
                if is_group_job
                else "现在主动回来喊对方一声，挑 1 个最有意思的用大白话甩给对方聊两句"
            )
            sys_msg = (
                f"{soul.core_base}\n\n"
                f"{humanizer}\n\n"
                f"## 当前关系阶段\n- {soul.familiarity_slices.get(stage, soul.familiarity_slices['friend'])}\n\n"
                "## 任务说明\n"
                f"- 不久前你刚答应过：「{promise_ctx}」。现在你真的去网上翻找并整理到了以下真实素材：\n"
                f"{material_block}\n"
                f"- {scene_hint}。\n"
                "- 用 `||` 分成 1~2 条短气泡即可，不要超过 2 条；句末不打句号，不用破折号，不要甩裸链接。"
            )
            raw_reply = await self._complete_deepseek(
                [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": "（你刚翻找整理完回来了，直接发消息正文）"},
                ],
                temperature=0.88,
            )
            bubbles = (
                split_and_sanitize_bubbles(raw_reply, max_bubbles=2)
                if raw_reply
                else [f"诶 刚真让我翻到一个挺有意思的：《{diary_topic}》", diary_take[:90]]
            )
            if not bubbles:
                await self._mark_job(job_id, "failed")
                return

            # 4. Deliver to QQ Group, bound Phone QQ (+ unified Conversation), OR Web Conversation
            async with SessionLocal() as db:
                if is_group_job:
                    gb = (
                        await db.execute(
                            select(ChannelBinding)
                            .where(
                                ChannelBinding.account_id == account_id,
                                ChannelBinding.agent_id == agent_id,
                                ChannelBinding.platform == "qq_group",
                                ChannelBinding.is_active.is_(True),
                            )
                            .order_by(ChannelBinding.created_at.desc())
                        )
                    ).scalars().first()
                    if gb is None:
                        await self._mark_job(job_id, "cancelled")
                        return
                    orig_msg_id = payload.get("reply_msg_id")
                    sched_ts = float(payload.get("scheduled_at_ts") or 0.0)
                    # Reuse original msg_id if within Tencent's 5-min passive reply window (saves monthly quota!)
                    use_reply_id = (
                        str(orig_msg_id)
                        if orig_msg_id and (utc_now().timestamp() - sched_ts) < 270.0
                        else None
                    )
                    acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one()
                    _ag, conv, _rel = await dialogue_service.get_or_create_conversation(db, acc, agent_id)
                    for idx, btext in enumerate(bubbles):
                        if idx > 0:
                            await asyncio.sleep(0.8)
                        await qq_channel_service.send_group_text(
                            group_openid=gb.external_user_id,
                            text=btext,
                            reply_msg_id=use_reply_id,
                            msg_seq=5 + idx,
                        )
                        seq = conv.next_seq
                        conv.next_seq = seq + 1
                        conv.last_message_at = utc_now()
                        conv.last_message_preview = btext[:120]
                        db.add(
                            Message(
                                conversation_id=conv.id,
                                turn_id=None,
                                seq=seq,
                                role="assistant",
                                source_channel="proactive",
                                content_text=btext,
                                parts_json=[{"type": "text", "text": btext}],
                                emotion_tags=[],
                            )
                        )
                    await db.commit()
                else:
                    binding = (
                        await db.execute(
                            select(ChannelBinding)
                            .where(
                                ChannelBinding.account_id == account_id,
                                ChannelBinding.agent_id == agent_id,
                                ChannelBinding.platform == "qq_official",
                                ChannelBinding.is_active.is_(True),
                            )
                            .order_by(ChannelBinding.created_at.desc())
                        )
                    ).scalars().first()

                    if binding is not None and qq_channel_service.is_configured:
                        for idx, btext in enumerate(bubbles):
                            if idx > 0:
                                await asyncio.sleep(0.8)
                            await qq_channel_service.send_proactive_message_to_account(
                                db=db,
                                account_id=account_id,
                                text=btext,
                                reason_tag="deferred_surf_followup",
                            )
                    else:
                        acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one()
                        _ag, conv, _rel = await dialogue_service.get_or_create_conversation(db, acc, agent_id)
                        for btext in bubbles:
                            seq = conv.next_seq
                            conv.next_seq = seq + 1
                            conv.last_message_at = utc_now()
                            conv.last_message_preview = btext[:120]
                            db.add(
                                Message(
                                    conversation_id=conv.id,
                                    turn_id=None,
                                    seq=seq,
                                    role="assistant",
                                    source_channel="proactive",
                                    content_text=btext,
                                    parts_json=[{"type": "text", "text": btext}],
                                    emotion_tags=[],
                                )
                            )
                        await db.commit()

            await self._mark_job(job_id, "completed")
            logger.info("Deferred follow-up delivered to account=%s (%d bubbles)", account_id, len(bubbles))

        except Exception:
            logger.exception("Deferred follow-up job %s failed", job_id)
            await self._mark_job(job_id, "failed")

    async def _mark_job(self, job_id: str, new_status: str) -> None:
        async with SessionLocal() as db:
            job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))).scalar_one_or_none()
            if job is not None:
                job.status = new_status
                job.lease_until = None
                await db.commit()

    async def _maybe_run_periodic_surf(self) -> None:
        now_utc = utc_now()
        now_local = now_utc.astimezone(_SHANGHAI_TZ)

        # Startup check: if today has 0 real diaries yet, surf once immediately so sidebar is alive!
        if not self._startup_surf_checked:
            self._startup_surf_checked = True
            start_of_day_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
                ZoneInfo("UTC")
            )
            async with SessionLocal() as db:
                today_cnt = (
                    await db.execute(
                        select(AgentDiary).where(
                            AgentDiary.agent_id == self.agent_id,
                            AgentDiary.visibility == "public",
                            AgentDiary.created_at >= start_of_day_utc,
                        )
                    )
                ).scalars().first()
            if today_cnt is None:
                await self.surf_and_write_diary(agent_id=self.agent_id)
            self._next_periodic_surf_utc = now_utc + timedelta(minutes=random.randint(150, 240))
            return

        # Daytime autonomous periodic surfing (08:30 ~ 22:30 Asia/Shanghai)
        hhmm = now_local.hour * 60 + now_local.minute
        if not (8 * 60 + 30 <= hhmm <= 22 * 60 + 30):
            return

        if self._next_periodic_surf_utc is None or now_utc >= self._next_periodic_surf_utc:
            self._next_periodic_surf_utc = now_utc + timedelta(minutes=random.randint(150, 240))
            await self.surf_and_write_diary(agent_id=self.agent_id)

    async def _ticker_loop(self) -> None:
        await asyncio.sleep(4.0)
        while not self._stopping:
            try:
                # 1. Process due deferred follow-up jobs
                now_utc = utc_now()
                async with SessionLocal() as db:
                    due_jobs = (
                        await db.execute(
                            select(ScheduledJob)
                            .where(
                                ScheduledJob.job_type == "deferred_surf_followup",
                                ScheduledJob.status == "pending",
                            )
                            .order_by(ScheduledJob.due_at.asc())
                            .limit(5)
                        )
                    ).scalars().all()
                    ready_ids = [j.id for j in due_jobs if ensure_utc(j.due_at) <= now_utc]

                for jid in ready_ids:
                    if self._stopping:
                        break
                    await self._execute_deferred_followup(jid)

                # 2. Periodic autonomous surfing heartbeat
                if not self._stopping:
                    await self._maybe_run_periodic_surf()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("LifeLoopService ticker error")

            await asyncio.sleep(12.0)


life_loop_service = LifeLoopService(agent_id="zhixia")
