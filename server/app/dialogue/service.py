"""统一对话编排服务（Web / QQ 私聊 / QQ 群聊共用同一认知与状态内核）。

核心职责：
- 维护每对 `(account_id, agent_id)` 唯一连续会话，并在并发抢话（Barge-in）与静默旁听写入时通过会话锁保证 `seq` 严格递增；
- 执行准入与风控门控（黑名单、群激活码、私聊白名单、按实体覆盖的滑动窗口限流）；
- 组装多模态对话上下文：折叠连续 `qq_group_ambient` 群旁听闲聊、统计近 6 轮口头禅冷却、追踪近几轮发图冷却、转码图片供 Vision 识图；
- 驱动 `ZhixiaAgentGraph` 生成回复，经 `sanitizer` 拆分多气泡后落库并通过 SSE `stream_hub` 实时广播到 Web 与 QQ 通道。
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.media import image_url_to_data_uri
from app.core.rate_limit import (
    DEFAULT_ACCESS_POLICIES,
    DEFAULT_RATE_LIMITS,
    get_entity_override,
    normalize_access_policies,
    rate_limiter,
)
from app.core.security import ensure_utc, utc_now
from app.dialogue.agent_graph import ZhixiaAgentGraph
from app.dialogue.events import stream_hub
from app.models.entities import (
    Account,
    Agent,
    AgentDiary,
    AgentInnerState,
    Conversation,
    MemoryFact,
    Message,
    PendingHook,
    RelationshipState,
    SystemSetting,
    Turn,
)
from app.persona.loader import parse_soul_file
from app.persona.sanitizer import sanitize_single_bubble, split_and_sanitize_bubbles
from app.persona.selector import (
    SelectionContext,
    assemble_system_prompt,
    estimate_tokens,
    select_positive_examples,
)
from app.providers.base import ChatModelProvider
from app.providers.deepseek import DeepSeekProvider
from app.providers.mock import DeterministicMockProvider

logger = logging.getLogger(__name__)

_MUTE_TRIGGER_RE = re.compile(r"(先别.{0,6}(找我|发消息|打扰|吵)|别主动.{0,6}(找我|发)|最近忙疯了.{0,6}别)")
_UNMUTE_TRIGGER_RE = re.compile(r"(恢复主动|可以主动找我|忙完了.{0,6}(正常找|发消息)|解除勿扰)")
_CLICHE_WATCHLIST: tuple[str, ...] = (
    "笑死",
    "牛啊",
    "牛X",
    "离谱",
    "绝了",
    "上头",
    "破防",
    "最浪",
    "具象化",
    "打开方式",
    "拉满",
    "拿捏",
)


class DialogueService:
    def __init__(self) -> None:
        self.deepseek_provider = DeepSeekProvider()
        self.mock_provider = DeterministicMockProvider()
        self.agent_graph = ZhixiaAgentGraph(self.deepseek_provider)
        self._conv_locks: dict[str, asyncio.Lock] = {}
        self._active_tasks: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._seen_ambient_ids: list[str] = []
        self._seen_ambient_set: set[str] = set()
        self.inter_bubble_delay_sec: float = 0.6

    def _get_lock(self, conversation_id: str) -> asyncio.Lock:
        if conversation_id not in self._conv_locks:
            self._conv_locks[conversation_id] = asyncio.Lock()
        return self._conv_locks[conversation_id]

    async def get_active_provider_and_model(self, db: AsyncSession) -> tuple[ChatModelProvider, str]:
        prov_row = (
            await db.execute(select(SystemSetting).where(SystemSetting.key == "active_provider"))
        ).scalar_one_or_none()
        model_row = (
            await db.execute(select(SystemSetting).where(SystemSetting.key == "active_model"))
        ).scalar_one_or_none()

        prov_name = str(prov_row.value_json) if prov_row else settings.default_model_provider
        model_id = str(model_row.value_json) if model_row else settings.deepseek_model

        if prov_name == "deepseek" and settings.deepseek_api_key:
            return self.deepseek_provider, model_id
        return self.mock_provider, "mock-zhixia-v1"

    async def get_or_create_conversation(
        self,
        db: AsyncSession,
        account: Account,
        agent_id: str,
    ) -> tuple[Agent, Conversation, RelationshipState]:
        agent = (await db.execute(select(Agent).where(Agent.id == agent_id))).scalar_one_or_none()
        if agent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "AGENT_NOT_FOUND", "message": f"角色 '{agent_id}' 不存在"},
            )
        if agent.status_mode != "online":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "AGENT_NOT_OPEN", "message": f"角色「{agent.display_name}」尚在筹备中，敬请期待"},
            )

        conv = (
            await db.execute(
                select(Conversation).where(
                    Conversation.account_id == account.id,
                    Conversation.agent_id == agent_id,
                )
            )
        ).scalar_one_or_none()
        if conv is None:
            conv = Conversation(account_id=account.id, agent_id=agent_id, next_seq=1)
            db.add(conv)
            try:
                await db.commit()
                await db.refresh(conv)
            except IntegrityError:
                await db.rollback()
                conv = (
                    await db.execute(
                        select(Conversation).where(
                            Conversation.account_id == account.id,
                            Conversation.agent_id == agent_id,
                        )
                    )
                ).scalar_one()

        rel = (
            await db.execute(
                select(RelationshipState).where(
                    RelationshipState.account_id == account.id,
                    RelationshipState.agent_id == agent_id,
                )
            )
        ).scalar_one_or_none()
        if rel is None:
            initial_stage = "friend" if account.role == "admin" else "acquaintance"
            initial_fam = 55 if account.role == "admin" else 15
            rel = RelationshipState(
                account_id=account.id,
                agent_id=agent_id,
                familiarity=initial_fam,
                stage=initial_stage,
                proactive_enabled=True,
                light_care_enabled=True,
            )
            db.add(rel)
            await db.commit()
            await db.refresh(rel)

        return agent, conv, rel

    async def cancel_turn(self, db: AsyncSession, account_id: str, turn_id: str) -> Turn:
        turn = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one_or_none()
        if turn is None or turn.account_id != account_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "TURN_NOT_FOUND", "message": "未找到对应对话回合"},
            )

        active = self._active_tasks.get(turn.conversation_id)
        if active and active[0] == turn_id and not active[1].done():
            active[1].cancel()
            try:
                await asyncio.wait_for(active[1], timeout=1.5)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass

        await db.refresh(turn)
        return turn

    async def record_ambient_group_message(
        self,
        account_id: str,
        agent_id: str,
        speaker_label: str,
        content_text: str,
        qq_msg_id: str | None = None,
    ) -> bool:
        """Silently persist a non-@ group message into Conversation history (0 LLM cost, 0 rate-limit burn)."""
        clean_text = content_text.strip()[:240]
        if not clean_text:
            return False

        if qq_msg_id:
            if qq_msg_id in self._seen_ambient_set:
                return False
            self._seen_ambient_set.add(qq_msg_id)
            self._seen_ambient_ids.append(qq_msg_id)
            if len(self._seen_ambient_ids) > 500:
                oldest = self._seen_ambient_ids.pop(0)
                self._seen_ambient_set.discard(oldest)

        async with SessionLocal() as db:
            acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
            if acc is None or acc.role != "group":
                return False

            ap_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
            ).scalar_one_or_none()
            policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
            ov = get_entity_override(policies, acc.id)
            if ov["blacklisted"]:
                return False
            if policies["require_group_activation"] and not ov["approved"]:
                return False

            _ag, conv, _rel = await self.get_or_create_conversation(db, acc, agent_id)
            conv_id = conv.id

        tagged = f"[{speaker_label}]: {clean_text}"
        part: dict[str, Any] = {"type": "text", "text": tagged}
        if qq_msg_id:
            part["qq_msg_id"] = qq_msg_id

        async with self._get_lock(conv_id):
            async with SessionLocal() as db:
                conv = (
                    await db.execute(select(Conversation).where(Conversation.id == conv_id))
                ).scalar_one()
                seq = conv.next_seq
                conv.next_seq = seq + 1
                conv.last_message_at = utc_now()
                db.add(
                    Message(
                        conversation_id=conv.id,
                        turn_id=None,
                        seq=seq,
                        role="user",
                        source_channel="qq_group_ambient",
                        content_text=tagged,
                        parts_json=[part],
                        emotion_tags=[],
                    )
                )
                await db.commit()
        return True

    async def submit_turn(
        self,
        db: AsyncSession,
        account: Account,
        agent_id: str,
        client_msg_id: str,
        user_text: str,
        source_channel: str = "web",
        image_urls: list[str] | None = None,
    ) -> tuple[Turn, Message]:
        cleaned_input = user_text.strip()
        clean_images = [u.strip() for u in (image_urls or []) if u and u.strip()][:3]
        if not cleaned_input and not clean_images:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "EMPTY_MESSAGE", "message": "发送内容不能为空"},
            )

        _agent, conv, _rel = await self.get_or_create_conversation(db, account, agent_id)

        # 1. Idempotent retry check BEFORE interrupting active turn!
        existing_turn = (
            await db.execute(
                select(Turn).where(
                    Turn.conversation_id == conv.id,
                    Turn.client_msg_id == client_msg_id,
                )
            )
        ).scalar_one_or_none()
        if existing_turn is not None:
            existing_msg = (
                await db.execute(select(Message).where(Message.id == existing_turn.user_message_id))
            ).scalar_one()
            return existing_turn, existing_msg

        # 1.4. Access policy checks: blacklist + group activation / private whitelist (ZERO LLM cost!)
        ap_row = (
            await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
        ).scalar_one_or_none()
        policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
        entity_ov = get_entity_override(policies, account.id)
        rl_scope = "group" if (account.role == "group" or source_channel == "qq_group") else "private"

        if entity_ov["blacklisted"] and account.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "ACCOUNT_BLACKLISTED",
                    "message": "当前账号或群聊已被管理员暂停对话权限",
                    "scope": rl_scope,
                },
            )

        if (
            rl_scope == "group"
            and policies["require_group_activation"]
            and not entity_ov["approved"]
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "GROUP_NOT_ACTIVATED",
                    "message": "该 QQ 群尚未通过激活码授权",
                    "scope": "group",
                },
            )

        if (
            rl_scope == "private"
            and source_channel == "qq_official"
            and policies["require_private_whitelist"]
            and account.role != "admin"
            and not entity_ov["approved"]
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "PRIVATE_NOT_APPROVED",
                    "message": "当前 QQ 好友尚未绑定或获得准入授权",
                    "scope": "private",
                },
            )

        # 1.5. Per-minute & per-hour sliding-window rate limit (per-entity override -> global default)
        if settings.app_env.lower() != "test":
            rl_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "rate_limits"))
            ).scalar_one_or_none()
            rl_cfg = rl_row.value_json if rl_row else DEFAULT_RATE_LIMITS
            decision = rate_limiter.check_and_record(
                scope=rl_scope,
                bucket_id=account.id,
                raw_config=rl_cfg,
                is_admin=(account.role == "admin"),
                override_per_minute=entity_ov["per_minute"],
                override_per_hour=entity_ov["per_hour"],
            )
            if not decision.allowed:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "RATE_LIMITED",
                        "message": decision.message,
                        "scope": decision.scope,
                        "window": decision.window,
                        "retry_after_sec": decision.retry_after_sec,
                        "should_send_soft_notice": decision.should_send_soft_notice,
                    },
                )

        # 2. Interrupt any in-flight previous turn on this conversation cleanly first
        active = self._active_tasks.get(conv.id)
        if active and not active[1].done():
            active[1].cancel()
            try:
                await asyncio.wait_for(active[1], timeout=1.5)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass

        async with self._get_lock(conv.id):
            await db.refresh(conv)
            rel = (
                await db.execute(
                    select(RelationshipState).where(
                        RelationshipState.account_id == account.id,
                        RelationshipState.agent_id == agent_id,
                    )
                )
            ).scalar_one()

            was_muted_before_this_msg = not rel.proactive_enabled
            prior_mute_note = rel.mute_note

            now = utc_now()
            rel.unanswered_proactive_count = 0
            rel.last_user_msg_at = now
            rel.updated_at = now

            if _MUTE_TRIGGER_RE.search(cleaned_input):
                rel.proactive_enabled = False
                rel.mute_note = "用户说忙让先别主动打扰，正假装自闭中"
            elif _UNMUTE_TRIGGER_RE.search(cleaned_input):
                rel.proactive_enabled = True
                rel.mute_note = None

            user_seq = conv.next_seq
            conv.next_seq = user_seq + 1
            conv.last_message_at = now
            conv.last_message_preview = (cleaned_input or "[图片]")[:120]

            provider, model_id = await self.get_active_provider_and_model(db)
            soul = parse_soul_file(agent_id=agent_id)

            msg_parts: list[dict[str, Any]] = []
            if cleaned_input:
                msg_parts.append({"type": "text", "text": cleaned_input})
            for img_u in clean_images:
                msg_parts.append({"type": "image", "url": img_u})

            user_msg = Message(
                conversation_id=conv.id,
                turn_id=None,
                seq=user_seq,
                role="user",
                source_channel=source_channel,
                content_text=cleaned_input,
                parts_json=msg_parts,
                emotion_tags=[],
            )
            db.add(user_msg)
            await db.flush()

            turn = Turn(
                conversation_id=conv.id,
                account_id=account.id,
                agent_id=agent_id,
                client_msg_id=client_msg_id,
                user_message_id=user_msg.id,
                status="running",
                persona_version=soul.version,
                provider_name=provider.provider_name,
                model_id=model_id,
                prompt_debug_json={},
            )
            db.add(turn)
            await db.flush()
            user_msg.turn_id = turn.id
            await db.commit()
            await db.refresh(turn)
            await db.refresh(user_msg)

            stream_hub.ensure_turn(turn.id)
            raw_reply_msg_id: str | None = None
            if client_msg_id.startswith("qqg:"):
                raw_reply_msg_id = client_msg_id[4:]
            elif client_msg_id.startswith("qq:"):
                raw_reply_msg_id = client_msg_id[3:]

            task = asyncio.create_task(
                self._run_turn_generation(
                    turn_id=turn.id,
                    conversation_id=conv.id,
                    account_id=account.id,
                    agent_id=agent_id,
                    user_msg_seq=user_seq,
                    user_text=cleaned_input,
                    user_tz=account.timezone,
                    was_muted_before_turn=was_muted_before_this_msg,
                    prior_mute_note=prior_mute_note,
                    source_channel=source_channel,
                    reply_msg_id=raw_reply_msg_id,
                    image_urls=clean_images,
                )
            )
            self._active_tasks[conv.id] = (turn.id, task)
            return turn, user_msg

    async def _build_turn_context(
        self,
        db: AsyncSession,
        conversation: Conversation,
        rel: RelationshipState,
        agent_id: str,
        account_id: str,
        user_msg_seq: int,
        user_text: str,
        user_tz: str,
        was_muted_before_turn: bool,
        prior_mute_note: str | None,
        provider_name: str = "deepseek",
        is_group_chat: bool = False,
        image_urls: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        soul = parse_soul_file(agent_id=agent_id)
        inner = (
            await db.execute(select(AgentInnerState).where(AgentInnerState.agent_id == agent_id))
        ).scalar_one_or_none()

        try:
            tz = ZoneInfo(user_tz)
        except Exception:
            tz = ZoneInfo("Asia/Shanghai")
        local_now = datetime.now(tz)
        now_str = local_now.strftime("%Y-%m-%d %H:%M (%A)")
        start_of_day_utc = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
            ZoneInfo("UTC")
        )

        diaries_stmt = (
            select(AgentDiary)
            .where(
                AgentDiary.agent_id == agent_id,
                (AgentDiary.visibility == "public")
                if is_group_chat
                else ((AgentDiary.visibility == "public") | (AgentDiary.account_id == account_id)),
                AgentDiary.created_at >= start_of_day_utc,
            )
            .order_by(AgentDiary.created_at.desc())
            .limit(3)
        )
        diaries = (await db.execute(diaries_stmt)).scalars().all()
        diary_lines = [f"《{d.topic}》：{d.subjective_take or d.objective_notes}" for d in diaries]
        live_search_lines: list[str] = []
        live_search_meta: dict[str, Any] | None = None

        if is_group_chat:
            hooks = []
            hook_lines = []
            facts_stmt = (
                select(MemoryFact)
                .where(
                    MemoryFact.agent_id == agent_id,
                    MemoryFact.status == "active",
                    MemoryFact.account_id.is_(None),
                    MemoryFact.scope.in_(("SELF_LORE", "SELF_DISCOVERY")),
                )
                .order_by(MemoryFact.created_at.desc())
                .limit(6)
            )
            facts = (await db.execute(facts_stmt)).scalars().all()
        else:
            hooks_stmt = (
                select(PendingHook)
                .where(
                    PendingHook.account_id == account_id,
                    PendingHook.agent_id == agent_id,
                    PendingHook.status == "pending",
                )
                .order_by(PendingHook.created_at.desc())
                .limit(5)
            )
            hooks = (await db.execute(hooks_stmt)).scalars().all()
            hook_lines = [h.summary for h in hooks]

            facts_stmt = (
                select(MemoryFact)
                .where(
                    MemoryFact.agent_id == agent_id,
                    MemoryFact.status == "active",
                    (MemoryFact.account_id == account_id)
                    | (
                        MemoryFact.account_id.is_(None)
                        & MemoryFact.scope.in_(("SELF_LORE", "SELF_DISCOVERY"))
                    ),
                )
                .order_by(MemoryFact.created_at.desc())
                .limit(8)
            )
            facts = (await db.execute(facts_stmt)).scalars().all()
        fact_lines = [f"[{f.scope}] {f.subject} · {f.predicate}：{f.value}" for f in facts]

        sel_ctx = SelectionContext(
            familiarity_stage=rel.stage,
            has_today_diary=bool(diary_lines),
            has_live_search=bool(live_search_lines),
            pending_hooks_count=len(hook_lines),
            is_currently_muted=was_muted_before_turn,
        )
        selected_examples = select_positive_examples(user_text, soul.examples, sel_ctx, max_examples=2)

        effective_proactive = False if was_muted_before_turn else rel.proactive_enabled
        effective_mute_note = prior_mute_note if was_muted_before_turn else rel.mute_note

        hist_stmt = (
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.seq > conversation.summary_upto_seq,
                Message.seq < user_msg_seq,
                Message.is_retracted.is_(False),
            )
            .order_by(Message.seq.asc())
        )
        hist_msgs = (await db.execute(hist_stmt)).scalars().all()

        # Dynamic anti-cliche frequency control: ban any watched cliche used in the last 6 assistant bubbles!
        recent_asst_texts = [m.content_text for m in hist_msgs if m.role == "assistant"][-6:]
        recent_joined = " ".join(recent_asst_texts)
        banned_cliches = [c for c in _CLICHE_WATCHLIST if c.lower() in recent_joined.lower()]

        sys_prompt = assemble_system_prompt(
            soul=soul,
            familiarity_stage=rel.stage,
            selected_examples=selected_examples,
            now_local_str=now_str,
            mood=inner.mood if inner else "松弛",
            energy=inner.energy if inner else 85,
            status_note=inner.status_note if inner else "在线",
            proactive_enabled=effective_proactive,
            mute_note=effective_mute_note,
            rolling_summary=conversation.rolling_summary,
            today_diaries=diary_lines or None,
            live_search_results=live_search_lines or None,
            memory_facts=fact_lines or None,
            pending_hooks=hook_lines or None,
            is_group_chat=is_group_chat,
            banned_cliches=banned_cliches or None,
        )

        turn_groups: list[list[Message]] = []
        current_key: str | None = None
        for m in hist_msgs:
            grp_key = "ambient" if m.source_channel == "qq_group_ambient" else (m.turn_id or f"msg:{m.id}")
            if grp_key != current_key or not turn_groups:
                turn_groups.append([m])
                current_key = grp_key
            else:
                turn_groups[-1].append(m)

        kept_groups: list[list[Message]] = []
        budget_used = 0
        for grp in reversed(turn_groups[-14:]):
            # Cap any single ambient chatter burst to its latest 16 lines so it never crowds out past turns
            trimmed_grp = grp[-16:] if (grp and grp[0].source_channel == "qq_group_ambient") else grp
            grp_text = " ".join(x.content_text for x in trimmed_grp)
            grp_tokens = estimate_tokens(grp_text)
            if kept_groups and (budget_used + grp_tokens) > 2200:
                break
            kept_groups.append(trimmed_grp)
            budget_used += grp_tokens
        kept_groups.reverse()

        assembled: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        debug_assembled: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]

        def _append_user_msg(text_body: str) -> None:
            if not text_body:
                return
            if len(assembled) > 1 and assembled[-1]["role"] == "user" and isinstance(assembled[-1]["content"], str):
                assembled[-1]["content"] = f"{assembled[-1]['content']}\n\n{text_body}"
                debug_assembled[-1]["content"] = f"{debug_assembled[-1]['content']}\n\n{text_body}"
            else:
                row = {"role": "user", "content": text_body}
                assembled.append(dict(row))
                debug_assembled.append(dict(row))

        for grp in kept_groups:
            if grp and grp[0].source_channel == "qq_group_ambient":
                ambient_lines = [x.content_text for x in grp if x.content_text]
                if ambient_lines:
                    _append_user_msg("（群里刚才大家在聊，没艾特你）：\n" + "\n".join(ambient_lines))
                continue

            user_parts = []
            for x in grp:
                if x.role == "user":
                    t = x.content_text
                    imgs = [p.get("url") for p in (x.parts_json or []) if isinstance(p, dict) and p.get("type") == "image"]
                    if imgs:
                        t = f"{t} [附带{len(imgs)}张图片]".strip()
                    if t:
                        user_parts.append(t)
            asst_parts = [x.content_text for x in grp if x.role == "assistant"]
            if user_parts:
                _append_user_msg("\n".join(user_parts))
            if asst_parts:
                a_row = {"role": "assistant", "content": " || ".join(asst_parts)}
                assembled.append(dict(a_row))
                debug_assembled.append(dict(a_row))

        # If trailing history is an ambient user block, attach it cleanly right above the current @ prompt
        trailing_ambient_prefix = ""
        if len(assembled) > 1 and assembled[-1]["role"] == "user" and isinstance(assembled[-1]["content"], str):
            trailing_ambient_prefix = assembled.pop()["content"]
            debug_assembled.pop()

        effective_user_text = (
            f"{trailing_ambient_prefix}\n\n{user_text}"
            if (trailing_ambient_prefix and user_text)
            else (trailing_ambient_prefix or user_text)
        )

        if image_urls:
            content_blocks: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": effective_user_text
                    or "（对方发来一张图片，请仔细看图并用你自己的自然口吻评价、吐槽或接话）",
                }
            ]
            for iu in image_urls:
                data_uri = image_url_to_data_uri(iu)
                if data_uri:
                    content_blocks.append({"type": "image_url", "image_url": {"url": data_uri}})
            if len(content_blocks) > 1:
                assembled.append({"role": "user", "content": content_blocks})
                debug_assembled.append(
                    {
                        "role": "user",
                        "content": f"{effective_user_text} " + " ".join(f"[图片:{iu}]" for iu in image_urls),
                    }
                )
            else:
                fallback_row = {"role": "user", "content": effective_user_text or "[图片]"}
                assembled.append(fallback_row)
                debug_assembled.append(dict(fallback_row))
        else:
            cur_row = {"role": "user", "content": effective_user_text}
            assembled.append(cur_row)
            debug_assembled.append(dict(cur_row))

        # Track how many assistant turns ago Zhixia last sent an image (for stochastic visual cooldown)
        recent_image_turns_ago: int | None = None
        asst_turn_idx = 0
        for grp in reversed(kept_groups):
            if any(x.role == "assistant" for x in grp):
                asst_turn_idx += 1
                has_asst_img = any(
                    x.role == "assistant"
                    and any(isinstance(p, dict) and p.get("type") == "image" for p in (x.parts_json or []))
                    for x in grp
                )
                if has_asst_img:
                    recent_image_turns_ago = asst_turn_idx
                    break

        debug_meta = {
            "familiarity_stage": rel.stage,
            "selected_tags": [{"tag": e.tag, "label": e.label} for e in selected_examples],
            "has_today_diary": bool(diary_lines),
            "has_images": bool(image_urls),
            "recent_image_turns_ago": recent_image_turns_ago,
            "live_search": live_search_meta,
            "memory_fact_ids": [f.id for f in facts],
            "kept_history_turns": len(kept_groups),
            "estimated_prompt_tokens": sum(
                estimate_tokens(str(m["content"])) for m in debug_assembled
            ),
            "assembled_messages": debug_assembled,
        }
        return assembled, debug_meta

    async def _commit_assistant_bubble(
        self,
        db: AsyncSession,
        conversation_id: str,
        turn_id: str,
        bubble_index: int,
        raw_segment: str,
        source_channel: str = "web",
        extra_parts: list[dict[str, Any]] | None = None,
    ) -> Message | None:
        cleaned = sanitize_single_bubble(raw_segment)
        if not cleaned:
            return None

        parts: list[dict[str, Any]] = [{"type": "text", "text": cleaned}]
        if extra_parts:
            parts.extend(extra_parts)

        async with self._get_lock(conversation_id):
            conv = (
                await db.execute(select(Conversation).where(Conversation.id == conversation_id))
            ).scalar_one()
            seq = conv.next_seq
            conv.next_seq = seq + 1
            conv.last_message_at = utc_now()
            conv.last_message_preview = cleaned[:120]

            msg = Message(
                conversation_id=conversation_id,
                turn_id=turn_id,
                seq=seq,
                role="assistant",
                source_channel=source_channel,
                content_text=cleaned,
                parts_json=parts,
                emotion_tags=[],
            )
            db.add(msg)
            await db.commit()
            await db.refresh(msg)

        await stream_hub.publish(
            turn_id,
            "bubble.completed",
            {
                "bubble_index": bubble_index,
                "message": {
                    "id": msg.id,
                    "turn_id": turn_id,
                    "seq": msg.seq,
                    "role": "assistant",
                    "source_channel": msg.source_channel,
                    "content_text": msg.content_text,
                    "parts": msg.parts_json,
                    "created_at": ensure_utc(msg.created_at).isoformat(),
                },
            },
        )
        return msg

    async def _run_turn_generation(
        self,
        turn_id: str,
        conversation_id: str,
        account_id: str,
        agent_id: str,
        user_msg_seq: int,
        user_text: str,
        user_tz: str,
        was_muted_before_turn: bool,
        prior_mute_note: str | None,
        source_channel: str = "web",
        reply_msg_id: str | None = None,
        image_urls: list[str] | None = None,
    ) -> None:
        raw_full_output = ""
        committed_bubbles: list[str] = []
        agent_tool_traces: list[dict[str, Any]] = []
        input_tokens = 0
        output_tokens = 0
        ttft_ms: int | None = None
        debug_meta: dict[str, Any] = {}

        try:
            await stream_hub.publish(
                turn_id,
                "turn.started",
                {"turn_id": turn_id, "presence": "thinking"},
            )

            async with SessionLocal() as db:
                conv = (
                    await db.execute(select(Conversation).where(Conversation.id == conversation_id))
                ).scalar_one()
                rel = (
                    await db.execute(
                        select(RelationshipState).where(
                            RelationshipState.account_id == account_id,
                            RelationshipState.agent_id == agent_id,
                        )
                    )
                ).scalar_one()
                provider, model_id = await self.get_active_provider_and_model(db)
                assembled_messages, debug_meta = await self._build_turn_context(
                    db=db,
                    conversation=conv,
                    rel=rel,
                    agent_id=agent_id,
                    account_id=account_id,
                    user_msg_seq=user_msg_seq,
                    user_text=user_text,
                    user_tz=user_tz,
                    was_muted_before_turn=was_muted_before_turn,
                    prior_mute_note=prior_mute_note,
                    provider_name=provider.provider_name,
                    is_group_chat=(source_channel == "qq_group"),
                    image_urls=image_urls,
                )

                is_group_chat = source_channel == "qq_group"
                max_b = 3

                if provider.provider_name == "deepseek" and settings.app_env.lower() != "test":
                    # Real LangGraph + DeepSeek native Function Calling ReAct loop!
                    async def _on_graph_status(status_label: str) -> None:
                        await stream_hub.publish(
                            turn_id,
                            "presence.changed",
                            {"presence": status_label},
                        )

                    graph_state = await self.agent_graph.run(
                        messages=assembled_messages,
                        model_id=model_id,
                        account_id=account_id,
                        agent_id=agent_id,
                        source_channel=source_channel,
                        is_group_chat=is_group_chat,
                        reply_msg_id=reply_msg_id,
                        on_status=_on_graph_status,
                        recent_image_turns_ago=debug_meta.get("recent_image_turns_ago"),
                    )
                    raw_full_output = graph_state["final_text"]
                    agent_tool_traces = list(graph_state["tool_traces"])
                    source_parts = [
                        {
                            "type": "source",
                            "title": s["title"],
                            "url": s["url"],
                            "source": s["source"],
                        }
                        for s in (graph_state.get("sources") or [])[:3]
                    ]
                    image_parts = [
                        {
                            "type": "image",
                            "url": im["local_url"],
                            "source_url": im.get("source_url", ""),
                            "caption": im.get("caption", ""),
                        }
                        for im in (graph_state.get("reply_images") or [])[:2]
                        if im.get("local_url")
                    ]
                    input_tokens = graph_state["total_input_tokens"]
                    output_tokens = graph_state["total_output_tokens"]
                    ttft_ms = graph_state["first_ttft_ms"]

                    segments = split_and_sanitize_bubbles(raw_full_output, max_bubbles=max_b)
                    if not segments and image_parts:
                        segments = ["图给你抓回来啦 👀"]
                    for b_idx, seg in enumerate(segments):
                        if b_idx > 0:
                            await stream_hub.publish(
                                turn_id, "presence.changed", {"presence": "typing"}
                            )
                            await asyncio.sleep(self.inter_bubble_delay_sec)
                        await stream_hub.publish(
                            turn_id,
                            "bubble.started",
                            {"bubble_index": b_idx, "presence": "typing"},
                        )
                        await stream_hub.publish(
                            turn_id,
                            "bubble.delta",
                            {"bubble_index": b_idx, "delta": seg},
                        )
                        is_last_seg = b_idx == (len(segments) - 1)
                        tail_parts = [*image_parts, *source_parts] if is_last_seg else []
                        msg = await self._commit_assistant_bubble(
                            db,
                            conversation_id,
                            turn_id,
                            b_idx,
                            seg,
                            source_channel,
                            extra_parts=tail_parts or None,
                        )
                        if msg:
                            committed_bubbles.append(msg.content_text)
                else:
                    bubble_index = 0
                    bubble_open = False
                    current_bubble_raw = ""
                    stream_tail = ""

                    async for piece in provider.stream_chat(assembled_messages, model_id=model_id):
                        if piece.ttft_ms is not None and ttft_ms is None:
                            ttft_ms = piece.ttft_ms
                        if piece.input_tokens:
                            input_tokens = piece.input_tokens
                        if piece.output_tokens:
                            output_tokens = piece.output_tokens
                        if not piece.delta:
                            continue

                        raw_full_output += piece.delta
                        stream_tail += piece.delta

                        while "||" in stream_tail and bubble_index < (max_b - 1):
                            before_sep, stream_tail = stream_tail.split("||", 1)
                            if before_sep:
                                current_bubble_raw += before_sep
                                if not bubble_open:
                                    bubble_open = True
                                    await stream_hub.publish(
                                        turn_id,
                                        "bubble.started",
                                        {"bubble_index": bubble_index, "presence": "typing"},
                                    )
                                await stream_hub.publish(
                                    turn_id,
                                    "bubble.delta",
                                    {
                                        "bubble_index": bubble_index,
                                        "delta": before_sep.replace("——", "，"),
                                    },
                                )

                            if current_bubble_raw.strip():
                                msg = await self._commit_assistant_bubble(
                                    db, conversation_id, turn_id, bubble_index, current_bubble_raw, source_channel
                                )
                                current_bubble_raw = ""
                                bubble_open = False
                                if msg:
                                    committed_bubbles.append(msg.content_text)
                                    bubble_index += 1
                                    await stream_hub.publish(
                                        turn_id,
                                        "presence.changed",
                                        {"presence": "typing"},
                                    )
                                    await asyncio.sleep(self.inter_bubble_delay_sec)
                            else:
                                current_bubble_raw = ""

                        if bubble_index >= (max_b - 1) and "||" in stream_tail:
                            stream_tail = stream_tail.replace("||", " ")

                        if stream_tail.endswith(("|", "—", "-")):
                            emit_now = stream_tail[:-1]
                            stream_tail = stream_tail[-1:]
                        else:
                            emit_now = stream_tail
                            stream_tail = ""

                        if emit_now:
                            current_bubble_raw += emit_now
                            if not bubble_open:
                                bubble_open = True
                                await stream_hub.publish(
                                    turn_id,
                                    "bubble.started",
                                    {"bubble_index": bubble_index, "presence": "typing"},
                                )
                            await stream_hub.publish(
                                turn_id,
                                "bubble.delta",
                                {
                                    "bubble_index": bubble_index,
                                    "delta": emit_now.replace("——", "，"),
                                },
                            )

                    # Flush trailing tail at EOF
                    current_bubble_raw += stream_tail
                    if current_bubble_raw.strip():
                        if bubble_index == 0 and "\n\n" in current_bubble_raw and len(current_bubble_raw) > 28:
                            extra_segments = split_and_sanitize_bubbles(current_bubble_raw, max_bubbles=max_b)
                            for idx, seg in enumerate(extra_segments):
                                if idx > 0:
                                    await stream_hub.publish(
                                        turn_id, "presence.changed", {"presence": "typing"}
                                    )
                                    await asyncio.sleep(self.inter_bubble_delay_sec)
                                    await stream_hub.publish(
                                        turn_id,
                                        "bubble.started",
                                        {"bubble_index": bubble_index, "presence": "typing"},
                                    )
                                msg = await self._commit_assistant_bubble(
                                    db, conversation_id, turn_id, bubble_index, seg, source_channel
                                )
                                if msg:
                                    committed_bubbles.append(msg.content_text)
                                    bubble_index += 1
                        else:
                            if not bubble_open:
                                await stream_hub.publish(
                                    turn_id,
                                    "bubble.started",
                                    {"bubble_index": bubble_index, "presence": "typing"},
                                )
                            msg = await self._commit_assistant_bubble(
                                db, conversation_id, turn_id, bubble_index, current_bubble_raw, source_channel
                            )
                            if msg:
                                committed_bubbles.append(msg.content_text)

                if input_tokens == 0:
                    input_tokens = int(debug_meta.get("estimated_prompt_tokens", 0))
                if output_tokens == 0:
                    output_tokens = estimate_tokens(raw_full_output)

                turn_row = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one()
                turn_row.status = "completed"
                turn_row.input_tokens = input_tokens
                turn_row.output_tokens = output_tokens
                turn_row.ttft_ms = ttft_ms
                turn_row.completed_at = utc_now()
                turn_row.prompt_debug_json = {
                    **debug_meta,
                    "agent_trace": agent_tool_traces,
                    "raw_output": raw_full_output,
                    "sanitized_bubbles": committed_bubbles,
                    "ttft_ms": ttft_ms,
                }

                # Organic familiarity progression
                rel_latest = (
                    await db.execute(
                        select(RelationshipState).where(
                            RelationshipState.account_id == account_id,
                            RelationshipState.agent_id == agent_id,
                        )
                    )
                ).scalar_one()
                rel_latest.familiarity = min(100, rel_latest.familiarity + 2)
                if rel_latest.stage == "acquaintance" and rel_latest.familiarity >= 35:
                    rel_latest.stage = "friend"
                elif rel_latest.stage == "friend" and rel_latest.familiarity >= 85:
                    rel_latest.stage = "confidant"

                await db.commit()

            await stream_hub.publish(
                turn_id,
                "turn.completed",
                {
                    "turn_id": turn_id,
                    "presence": "idle",
                    "bubble_count": len(committed_bubbles),
                    "ttft_ms": ttft_ms,
                },
                terminal=True,
            )

        except asyncio.CancelledError:
            # Rule 2 of Effective History: keep ONLY already-persisted bubbles; discard unfinished draft!
            async with SessionLocal() as db:
                turn_row = (
                    await db.execute(select(Turn).where(Turn.id == turn_id))
                ).scalar_one_or_none()
                if turn_row is not None:
                    turn_row.status = "cancelled"
                    turn_row.completed_at = utc_now()
                    turn_row.ttft_ms = ttft_ms
                    turn_row.prompt_debug_json = {
                        **debug_meta,
                        "raw_output": raw_full_output,
                        "sanitized_bubbles": committed_bubbles,
                        "discarded_draft": True,
                        "ttft_ms": ttft_ms,
                    }
                    await db.commit()

            await stream_hub.publish(
                turn_id,
                "turn.cancelled",
                {
                    "turn_id": turn_id,
                    "presence": "idle",
                    "committed_bubble_count": len(committed_bubbles),
                },
                terminal=True,
            )
            raise

        except Exception as exc:
            logger.exception("Turn generation failed for turn_id=%s", turn_id)
            async with SessionLocal() as db:
                turn_row = (
                    await db.execute(select(Turn).where(Turn.id == turn_id))
                ).scalar_one_or_none()
                if turn_row is not None:
                    turn_row.status = "failed"
                    turn_row.error_message = str(exc)[:500]
                    turn_row.completed_at = utc_now()
                    turn_row.prompt_debug_json = {
                        **debug_meta,
                        "raw_output": raw_full_output,
                        "sanitized_bubbles": committed_bubbles,
                        "error": str(exc)[:500],
                    }
                    await db.commit()

            await stream_hub.publish(
                turn_id,
                "turn.failed",
                {
                    "turn_id": turn_id,
                    "presence": "idle",
                    "message": str(exc)[:240],
                },
                terminal=True,
            )

        finally:
            active = self._active_tasks.get(conversation_id)
            if active and active[0] == turn_id:
                self._active_tasks.pop(conversation_id, None)


dialogue_service = DialogueService()
