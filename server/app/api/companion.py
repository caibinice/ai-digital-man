from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.qq_ws import qq_channel_service
from app.core.db import get_db
from app.core.security import AuthContext, ensure_utc, get_current_auth, utc_now
from app.dialogue.service import dialogue_service
from app.models.entities import (
    AgentDiary,
    AgentInnerState,
    ChannelBinding,
    MemoryFact,
    PendingHook,
)

router = APIRouter(prefix="/api/v1/companion", tags=["companion"])


class UpdatePreferencesRequest(BaseModel):
    proactive_enabled: bool | None = None
    light_care_enabled: bool | None = None
    global_mute: bool | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None


@router.get("/{agent_id}/sidebar")
async def get_companion_sidebar(
    agent_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    agent, _conv, rel = await dialogue_service.get_or_create_conversation(db, auth.account, agent_id)
    inner = (
        await db.execute(select(AgentInnerState).where(AgentInnerState.agent_id == agent_id))
    ).scalar_one_or_none()

    # Strictly return ONLY public diaries of this agent!
    diaries = (
        await db.execute(
            select(AgentDiary)
            .where(AgentDiary.agent_id == agent_id, AgentDiary.visibility == "public")
            .order_by(AgentDiary.created_at.desc())
            .limit(10)
        )
    ).scalars().all()

    # Strictly return ONLY active USER_FACT / SHARED_EPISODE belonging to (auth.account.id, agent_id)
    facts = (
        await db.execute(
            select(MemoryFact)
            .where(
                MemoryFact.agent_id == agent_id,
                MemoryFact.account_id == auth.account.id,
                MemoryFact.status == "active",
            )
            .order_by(MemoryFact.created_at.desc())
            .limit(20)
        )
    ).scalars().all()

    hooks = (
        await db.execute(
            select(PendingHook)
            .where(
                PendingHook.agent_id == agent_id,
                PendingHook.account_id == auth.account.id,
                PendingHook.status == "pending",
            )
            .order_by(PendingHook.created_at.desc())
            .limit(10)
        )
    ).scalars().all()

    qq_binding = (
        await db.execute(
            select(ChannelBinding)
            .where(
                ChannelBinding.account_id == auth.account.id,
                ChannelBinding.agent_id == agent_id,
                ChannelBinding.platform == "qq_official",
                ChannelBinding.is_active.is_(True),
            )
            .order_by(ChannelBinding.created_at.desc())
        )
    ).scalars().first()
    is_qq_agent = agent_id == qq_channel_service.agent_id
    masked_openid = None
    if qq_binding:
        ext_id = qq_binding.external_user_id
        masked_openid = f"{ext_id[:6]}...{ext_id[-4:]}" if len(ext_id) > 10 else ext_id

    return {
        "agent": {
            "id": agent.id,
            "display_name": agent.display_name,
            "subtitle": agent.subtitle,
            "avatar_url": agent.avatar_url,
        },
        "inner_state": {
            "activity": inner.activity if inner else "idle",
            "mood": inner.mood if inner else "松弛",
            "energy": inner.energy if inner else 85,
            "status_note": inner.status_note if inner else "在线",
            "curiosities": inner.public_curiosities_json if inner else [],
        },
        "relationship": {
            "stage": rel.stage,
            "familiarity": rel.familiarity,
            "proactive_enabled": rel.proactive_enabled,
            "light_care_enabled": rel.light_care_enabled,
            "mute_note": rel.mute_note,
            "portrait_reflection": rel.portrait_reflection,
        },
        "account_prefs": {
            "timezone": auth.account.timezone,
            "quiet_hours": auth.account.quiet_hours_json,
            "global_mute": auth.account.global_mute,
        },
        "qq_binding": {
            "configured": qq_channel_service.is_configured if is_qq_agent else False,
            "bot_online": qq_channel_service.connected if is_qq_agent else False,
            "bot_username": qq_channel_service.bot_username or agent.display_name,
            "app_id": qq_channel_service.app_id if is_qq_agent else None,
            "bound": qq_binding is not None,
            "external_user_id_masked": masked_openid,
            "bound_at": ensure_utc(qq_binding.created_at).isoformat() if qq_binding else None,
        },
        "public_diaries": [
            {
                "id": d.id,
                "topic": d.topic,
                "objective_notes": d.objective_notes,
                "subjective_take": d.subjective_take,
                "created_at": ensure_utc(d.created_at).isoformat(),
            }
            for d in diaries
        ],
        "memories": [
            {
                "id": f.id,
                "scope": f.scope,
                "subject": f.subject,
                "predicate": f.predicate,
                "value": f.value,
                "created_at": ensure_utc(f.created_at).isoformat(),
            }
            for f in facts
        ],
        "pending_hooks": [
            {
                "id": h.id,
                "kind": h.kind,
                "summary": h.summary,
                "due_at": ensure_utc(h.due_at).isoformat() if h.due_at else None,
            }
            for h in hooks
        ],
    }


@router.post("/{agent_id}/qq-bind-code")
async def create_qq_bind_code(
    agent_id: str,
    auth: AuthContext = Depends(get_current_auth),
) -> dict[str, Any]:
    if agent_id != qq_channel_service.agent_id or not qq_channel_service.is_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "QQ_BOT_NOT_AVAILABLE", "message": "当前角色暂未配置独立 QQ 机器人"},
        )
    issued = qq_channel_service.issue_bind_code(
        account_id=auth.account.id,
        username=auth.account.username,
    )
    return {
        "ok": True,
        "bot_online": qq_channel_service.connected,
        "bot_username": qq_channel_service.bot_username or "林知夏",
        **issued,
    }


@router.patch("/{agent_id}/preferences")
async def update_companion_preferences(
    agent_id: str,
    payload: UpdatePreferencesRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _agent, _conv, rel = await dialogue_service.get_or_create_conversation(db, auth.account, agent_id)

    if payload.proactive_enabled is not None:
        rel.proactive_enabled = payload.proactive_enabled
        if payload.proactive_enabled:
            rel.mute_note = None
        elif not rel.mute_note:
            rel.mute_note = "用户手动暂停了主动消息"

    if payload.light_care_enabled is not None:
        rel.light_care_enabled = payload.light_care_enabled

    if payload.global_mute is not None:
        auth.account.global_mute = payload.global_mute

    if payload.quiet_start or payload.quiet_end:
        cur_q = dict(auth.account.quiet_hours_json or {"start": "22:30", "end": "08:30"})
        if payload.quiet_start:
            cur_q["start"] = payload.quiet_start
        if payload.quiet_end:
            cur_q["end"] = payload.quiet_end
        auth.account.quiet_hours_json = cur_q

    rel.updated_at = utc_now()
    await db.commit()
    return {
        "ok": True,
        "relationship": {
            "stage": rel.stage,
            "familiarity": rel.familiarity,
            "proactive_enabled": rel.proactive_enabled,
            "light_care_enabled": rel.light_care_enabled,
            "mute_note": rel.mute_note,
        },
        "account_prefs": {
            "quiet_hours": auth.account.quiet_hours_json,
            "global_mute": auth.account.global_mute,
        },
    }
