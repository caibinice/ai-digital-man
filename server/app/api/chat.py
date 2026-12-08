from __future__ import annotations

import base64
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.media import save_image_bytes
from app.core.security import AuthContext, ensure_utc, get_current_auth
from app.dialogue.events import stream_hub
from app.dialogue.service import dialogue_service
from app.models.entities import (
    Agent,
    AgentInnerState,
    Conversation,
    Message,
    RelationshipState,
    Turn,
)

router = APIRouter(prefix="/api/v1", tags=["chat"])


class CreateTurnRequest(BaseModel):
    client_msg_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    text: str = Field(default="", max_length=4000)
    image_urls: list[str] = Field(default_factory=list, max_length=3)


class UploadImageRequest(BaseModel):
    data_url: str = Field(..., min_length=20, max_length=12_000_000)
    filename: str = Field(default="", max_length=160)


def _serialize_msg(m: Message) -> dict[str, Any]:
    return {
        "id": m.id,
        "turn_id": m.turn_id,
        "seq": m.seq,
        "role": m.role,
        "source_channel": m.source_channel,
        "content_text": m.content_text,
        "parts": m.parts_json,
        "created_at": ensure_utc(m.created_at).isoformat(),
    }


@router.get("/agents")
async def list_agents(
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    agents = (await db.execute(select(Agent).order_by(Agent.sort_order.asc()))).scalars().all()
    inners = {
        row.agent_id: row
        for row in (await db.execute(select(AgentInnerState))).scalars().all()
    }
    convs = {
        row.agent_id: row
        for row in (
            await db.execute(
                select(Conversation).where(Conversation.account_id == auth.account.id)
            )
        )
        .scalars()
        .all()
    }
    rels = {
        row.agent_id: row
        for row in (
            await db.execute(
                select(RelationshipState).where(RelationshipState.account_id == auth.account.id)
            )
        )
        .scalars()
        .all()
    }

    items: list[dict[str, Any]] = []
    for ag in agents:
        inner = inners.get(ag.id)
        conv = convs.get(ag.id)
        rel = rels.get(ag.id)
        items.append(
            {
                "id": ag.id,
                "display_name": ag.display_name,
                "subtitle": ag.subtitle,
                "persona_line": ag.persona_line,
                "avatar_url": ag.avatar_url,
                "status_mode": ag.status_mode,
                "presence": {
                    "activity": inner.activity if inner else "idle",
                    "mood": inner.mood if inner else "松弛",
                    "energy": inner.energy if inner else 85,
                    "status_note": inner.status_note if inner else "在线",
                }
                if ag.status_mode == "online"
                else None,
                "relationship": {
                    "stage": rel.stage,
                    "familiarity": rel.familiarity,
                    "proactive_enabled": rel.proactive_enabled,
                    "light_care_enabled": rel.light_care_enabled,
                    "mute_note": rel.mute_note,
                }
                if rel
                else None,
                "last_message_preview": conv.last_message_preview if conv else "",
                "last_message_at": conv.last_message_at.isoformat()
                if (conv and conv.last_message_at)
                else None,
            }
        )

    return {"agents": items}


@router.get("/conversations/{agent_id}/messages")
async def get_conversation_messages(
    agent_id: str,
    before_seq: int | None = Query(default=None, ge=1),
    limit: int = Query(default=30, ge=1, le=100),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    agent, conv, rel = await dialogue_service.get_or_create_conversation(db, auth.account, agent_id)
    inner = (
        await db.execute(select(AgentInnerState).where(AgentInnerState.agent_id == agent_id))
    ).scalar_one_or_none()

    stmt = select(Message).where(
        Message.conversation_id == conv.id,
        Message.is_retracted.is_(False),
    )
    if before_seq is not None:
        stmt = stmt.where(Message.seq < before_seq)

    rows = (await db.execute(stmt.order_by(Message.seq.desc()).limit(limit + 1))).scalars().all()
    has_more = len(rows) > limit
    page_rows = list(reversed(rows[:limit]))

    return {
        "conversation_id": conv.id,
        "agent": {
            "id": agent.id,
            "display_name": agent.display_name,
            "subtitle": agent.subtitle,
            "avatar_url": agent.avatar_url,
        },
        "presence": {
            "activity": inner.activity if inner else "idle",
            "mood": inner.mood if inner else "松弛",
            "energy": inner.energy if inner else 85,
            "status_note": inner.status_note if inner else "在线",
        },
        "relationship": {
            "stage": rel.stage,
            "familiarity": rel.familiarity,
            "proactive_enabled": rel.proactive_enabled,
            "light_care_enabled": rel.light_care_enabled,
            "mute_note": rel.mute_note,
        },
        "has_more": has_more,
        "messages": [_serialize_msg(m) for m in page_rows],
    }


@router.post("/uploads/image")
async def upload_chat_image(
    payload: UploadImageRequest,
    _auth: AuthContext = Depends(get_current_auth),
) -> dict[str, Any]:
    raw_url = payload.data_url.strip()
    if "," not in raw_url or not raw_url.startswith("data:image/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_IMAGE", "message": "图片格式不正确，仅支持 JPG/PNG/WebP/GIF"},
        )
    header, b64_body = raw_url.split(",", 1)
    mime = header[5:].split(";", 1)[0].strip().lower()
    try:
        raw_bytes = base64.b64decode(b64_body, validate=True)
        rel_url, saved_mime = save_image_bytes(raw_bytes, content_type=mime, filename=payload.filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_IMAGE", "message": str(exc)},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_IMAGE", "message": "图片解码失败"},
        ) from exc
    return {"ok": True, "url": rel_url, "mime": saved_mime}


@router.post("/conversations/{agent_id}/turns", status_code=status.HTTP_202_ACCEPTED)
async def create_turn(
    agent_id: str,
    payload: CreateTurnRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    turn, user_msg = await dialogue_service.submit_turn(
        db=db,
        account=auth.account,
        agent_id=agent_id,
        client_msg_id=payload.client_msg_id,
        user_text=payload.text,
        image_urls=payload.image_urls,
    )
    return {
        "turn_id": turn.id,
        "status": turn.status,
        "user_message": _serialize_msg(user_msg),
        "stream_url": f"/api/v1/turns/{turn.id}/stream",
    }


@router.get("/turns/{turn_id}/stream")
async def stream_turn(
    turn_id: str,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    turn = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one_or_none()
    if turn is None or (turn.account_id != auth.account.id and auth.account.role != "admin"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TURN_NOT_FOUND", "message": "未找到对应对话流"},
        )

    last_event_id = 0
    raw_last_id = request.headers.get("last-event-id")
    if raw_last_id and raw_last_id.isdigit():
        last_event_id = int(raw_last_id)

    if not stream_hub.has_turn(turn_id):
        # Turn finished earlier and buffer aged out -> emit final snapshot from DB
        asst_msgs = (
            await db.execute(
                select(Message)
                .where(Message.turn_id == turn_id, Message.role == "assistant")
                .order_by(Message.seq.asc())
            )
        ).scalars().all()

        async def _snapshot_gen():
            for idx, m in enumerate(asst_msgs):
                ev_data = json.dumps(
                    {"bubble_index": idx, "message": _serialize_msg(m)}, ensure_ascii=False
                )
                yield f"id: {idx + 1}\nevent: bubble.completed\ndata: {ev_data}\n\n"
            term_ev = f"turn.{turn.status}" if turn.status in ("completed", "cancelled", "failed") else "turn.completed"
            done_data = json.dumps({"turn_id": turn_id, "presence": "idle"}, ensure_ascii=False)
            yield f"id: {len(asst_msgs) + 1}\nevent: {term_ev}\ndata: {done_data}\n\n"

        return StreamingResponse(
            _snapshot_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return StreamingResponse(
        stream_hub.subscribe(turn_id, last_event_id=last_event_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/turns/{turn_id}/cancel")
async def cancel_turn_endpoint(
    turn_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    turn = await dialogue_service.cancel_turn(db, auth.account.id, turn_id)
    return {"turn_id": turn.id, "status": turn.status}
