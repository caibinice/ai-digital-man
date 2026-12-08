from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.channels.qq_ws import qq_channel_service
from app.core.config import settings
from app.core.db import get_db
from app.core.rate_limit import (
    DEFAULT_ACCESS_POLICIES,
    get_entity_override,
    normalize_access_policies,
    normalize_rate_limits,
    rate_limiter,
)
from app.core.security import AuthContext, ensure_utc, require_admin, utc_now
from app.dialogue.service import dialogue_service
from app.life_loop.surf_engine import life_loop_service
from app.models.entities import (
    Account,
    Agent,
    AgentDiary,
    ChannelBinding,
    Message,
    PersonaVersion,
    RelationshipState,
    ScheduledJob,
    SystemSetting,
    Turn,
)
from app.persona.loader import parse_soul_file
from app.persona.sanitizer import split_and_sanitize_bubbles
from app.persona.selector import (
    SelectionContext,
    assemble_system_prompt,
    estimate_tokens,
    select_positive_examples,
)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


class AdminSettingsPatch(BaseModel):
    proactive_global_enabled: bool | None = None
    active_provider: str | None = Field(default=None, pattern="^(deepseek|mock)$")
    active_model: str | None = None
    rate_limits: dict[str, Any] | None = None


class PreviewSliceRequest(BaseModel):
    user_text: str = Field(..., min_length=1, max_length=1000)
    familiarity_stage: str = Field(default="friend", pattern="^(acquaintance|friend|confidant)$")
    has_today_diary: bool = False
    pending_hooks_count: int = Field(default=0, ge=0, le=10)
    is_currently_muted: bool = False
    raw_reply_sample: str | None = None


class RelationshipStagePatch(BaseModel):
    agent_id: str = "zhixia"
    stage: str = Field(..., pattern="^(acquaintance|friend|confidant)$")
    familiarity: int | None = Field(default=None, ge=0, le=100)


class CreateSampleDiaryRequest(BaseModel):
    agent_id: str = "zhixia"
    topic: str = Field(..., min_length=1, max_length=160)
    objective_notes: str = Field(default="", max_length=2000)
    subjective_take: str = Field(..., min_length=1, max_length=2000)


class ProactiveQQTestRequest(BaseModel):
    account_id: str | None = None
    text: str = Field(
        default="刚瞎逛看到个挺有意思的帖子 突然想起来你这会儿应该还没睡吧",
        min_length=1,
        max_length=500,
    )


class LiveSurfRequest(BaseModel):
    agent_id: str = "zhixia"
    topic_hint: str | None = Field(default=None, max_length=80)


class GroupActivationCodeRequest(BaseModel):
    label: str = Field(default="", max_length=40)


class AccessPoliciesSwitchPatch(BaseModel):
    require_group_activation: bool | None = None
    require_private_whitelist: bool | None = None


class EntityPolicyPatch(BaseModel):
    approved: bool | None = None
    blacklisted: bool | None = None
    blacklist_reason: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=80)
    per_minute: int | None = Field(default=None, ge=0, le=10000)
    per_hour: int | None = Field(default=None, ge=0, le=50000)
    group_proactive_enabled: bool | None = None


class GroupProactivePushRequest(BaseModel):
    account_id: str = Field(..., min_length=1)
    text: str = Field(default="", max_length=500)
    auto_generate: bool = False


@router.get("/overview")
async def admin_overview(
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings_rows = {
        r.key: r.value_json for r in (await db.execute(select(SystemSetting))).scalars().all()
    }
    users_count = int((await db.execute(select(func.count(Account.id)))).scalar() or 0)
    turns_count = int((await db.execute(select(func.count(Turn.id)))).scalar() or 0)
    messages_count = int((await db.execute(select(func.count(Message.id)))).scalar() or 0)
    tok_row = (
        await db.execute(
            select(
                func.coalesce(func.sum(Turn.input_tokens), 0),
                func.coalesce(func.sum(Turn.output_tokens), 0),
            )
        )
    ).one()
    pending_jobs = int(
        (
            await db.execute(
                select(func.count(ScheduledJob.id)).where(
                    ScheduledJob.status.in_(("pending", "running"))
                )
            )
        ).scalar()
        or 0
    )
    qq_bindings_count = int(
        (
            await db.execute(
                select(func.count(ChannelBinding.id)).where(
                    ChannelBinding.platform == "qq_official",
                    ChannelBinding.is_active.is_(True),
                )
            )
        ).scalar()
        or 0
    )
    qq_groups_count = int(
        (
            await db.execute(
                select(func.count(ChannelBinding.id)).where(
                    ChannelBinding.platform == "qq_group",
                    ChannelBinding.is_active.is_(True),
                )
            )
        ).scalar()
        or 0
    )

    active_model = str(settings_rows.get("active_model", settings.deepseek_model))
    probe = dialogue_service.deepseek_provider.last_probe
    if probe is None:
        probe = await dialogue_service.deepseek_provider.probe(active_model)

    return {
        "database_dialect": db.bind.dialect.name if db.bind else "unknown",
        "settings": {
            "proactive_global_enabled": bool(settings_rows.get("proactive_global_enabled", True)),
            "active_provider": str(
                settings_rows.get("active_provider", settings.default_model_provider)
            ),
            "active_model": active_model,
            "qq_bot_configured": bool(settings.qq_bot_app_id and settings.qq_bot_app_secret),
            "qq_bot_app_id": settings.qq_bot_app_id or None,
            "rate_limits": normalize_rate_limits(settings_rows.get("rate_limits")),
            "deepseek_search_enabled": bool(settings.deepseek_api_key),
        },
        "rate_limit_stats": rate_limiter.get_stats(),
        "qq_gateway": qq_channel_service.get_status_snapshot(),
        "deepseek_probe": {
            "ok": probe.ok,
            "configured_model": probe.configured_model,
            "available_models": probe.available_models,
            "message": probe.message,
        },
        "metrics": {
            "users_count": users_count,
            "turns_count": turns_count,
            "messages_count": messages_count,
            "total_input_tokens": int(tok_row[0]),
            "total_output_tokens": int(tok_row[1]),
            "pending_jobs_count": pending_jobs,
            "qq_bindings_count": qq_bindings_count,
            "qq_groups_count": qq_groups_count,
        },
    }


@router.post("/probe-model")
async def trigger_model_probe(
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    model_row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == "active_model"))
    ).scalar_one_or_none()
    model_id = str(model_row.value_json) if model_row else settings.deepseek_model
    probe = await dialogue_service.deepseek_provider.probe(model_id)
    return {
        "ok": probe.ok,
        "configured_model": probe.configured_model,
        "available_models": probe.available_models,
        "message": probe.message,
    }


@router.patch("/settings")
async def patch_admin_settings(
    payload: AdminSettingsPatch,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    now = utc_now()
    updates: dict[str, Any] = {}
    if payload.proactive_global_enabled is not None:
        updates["proactive_global_enabled"] = payload.proactive_global_enabled
    if payload.active_provider is not None:
        updates["active_provider"] = payload.active_provider
    if payload.active_model is not None:
        updates["active_model"] = payload.active_model.strip()
    if payload.rate_limits is not None:
        updates["rate_limits"] = normalize_rate_limits(payload.rate_limits)

    for k, val in updates.items():
        row = (await db.execute(select(SystemSetting).where(SystemSetting.key == k))).scalar_one_or_none()
        if row is None:
            db.add(SystemSetting(key=k, value_json=val, updated_at=now))
        else:
            row.value_json = val
            row.updated_at = now
            flag_modified(row, "value_json")
    await db.commit()

    if "active_model" in updates:
        await dialogue_service.deepseek_provider.probe(str(updates["active_model"]))

    return {"ok": True, "updated": updates}


@router.get("/personas")
async def list_admin_personas(
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    agents = (await db.execute(select(Agent).order_by(Agent.sort_order.asc()))).scalars().all()
    pvs = (
        await db.execute(select(PersonaVersion).where(PersonaVersion.is_active.is_(True)))
    ).scalars().all()
    pv_map = {p.agent_id: p for p in pvs}

    result = []
    for ag in agents:
        pv = pv_map.get(ag.id)
        result.append(
            {
                "id": ag.id,
                "display_name": ag.display_name,
                "subtitle": ag.subtitle,
                "persona_line": ag.persona_line,
                "status_mode": ag.status_mode,
                "qq_app_id": ag.qq_app_id,
                "active_version": {
                    "version": pv.version,
                    "soul_hash": pv.soul_hash[:12],
                    "core_tokens_est": estimate_tokens(pv.core_slice),
                    "familiarity_stages": list(pv.familiarity_slices_json.keys()),
                    "example_tags": list(pv.examples_json.keys()),
                    "diary_tokens_est": estimate_tokens(pv.diary_slice),
                }
                if pv
                else None,
            }
        )
    return {"personas": result}


@router.post("/personas/{agent_id}/preview-slice")
async def preview_persona_slice(
    agent_id: str,
    payload: PreviewSliceRequest,
    _admin: AuthContext = Depends(require_admin),
) -> dict[str, Any]:
    try:
        soul = parse_soul_file(agent_id=agent_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "SOUL_NOT_FOUND", "message": str(exc)},
        ) from exc

    ctx = SelectionContext(
        familiarity_stage=payload.familiarity_stage,
        has_today_diary=payload.has_today_diary,
        pending_hooks_count=payload.pending_hooks_count,
        is_currently_muted=payload.is_currently_muted,
    )
    selected = select_positive_examples(payload.user_text, soul.examples, ctx, max_examples=2)
    now_str = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M (%A)")
    sample_diaries = (
        ["《修老收音机随笔》：看人修好后又把拧起来有点涩的旧旋钮装回去了，说新的手感不对"]
        if payload.has_today_diary
        else None
    )
    sample_hooks = (
        [f"待跟进事项 #{i + 1}" for i in range(payload.pending_hooks_count)]
        if payload.pending_hooks_count > 0
        else None
    )
    sys_prompt = assemble_system_prompt(
        soul=soul,
        familiarity_stage=payload.familiarity_stage,
        selected_examples=selected,
        now_local_str=now_str,
        proactive_enabled=not payload.is_currently_muted,
        mute_note="用户说忙让先别主动打扰，正假装自闭中" if payload.is_currently_muted else None,
        today_diaries=sample_diaries,
        pending_hooks=sample_hooks,
    )

    sanitized_preview = (
        split_and_sanitize_bubbles(payload.raw_reply_sample) if payload.raw_reply_sample else []
    )

    return {
        "agent_id": soul.agent_id,
        "version": soul.version,
        "familiarity_stage": payload.familiarity_stage,
        "selected_examples": [
            {"tag": s.tag, "label": s.label, "text": s.text} for s in selected
        ],
        "estimated_system_tokens": estimate_tokens(sys_prompt),
        "assembled_system_prompt": sys_prompt,
        "sanitized_bubbles_preview": sanitized_preview,
    }


@router.get("/turns")
async def list_admin_turns(
    limit: int = Query(default=30, ge=1, le=100),
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = (
        select(Turn, Account.username)
        .join(Account, Account.id == Turn.account_id)
        .order_by(Turn.created_at.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    items = []
    for t, uname in rows:
        dbg = t.prompt_debug_json or {}
        items.append(
            {
                "id": t.id,
                "username": uname,
                "agent_id": t.agent_id,
                "status": t.status,
                "provider_name": t.provider_name,
                "model_id": t.model_id,
                "familiarity_stage": dbg.get("familiarity_stage", "-"),
                "selected_tags": dbg.get("selected_tags", []),
                "bubble_count": len(dbg.get("sanitized_bubbles", [])),
                "input_tokens": t.input_tokens,
                "output_tokens": t.output_tokens,
                "ttft_ms": t.ttft_ms,
                "created_at": t.created_at.isoformat(),
            }
        )
    return {"turns": items}


@router.get("/turns/{turn_id}")
async def get_admin_turn_detail(
    turn_id: str,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    turn = (await db.execute(select(Turn).where(Turn.id == turn_id))).scalar_one_or_none()
    if turn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TURN_NOT_FOUND", "message": "未找到该回合"},
        )
    acc = (await db.execute(select(Account).where(Account.id == turn.account_id))).scalar_one_or_none()
    user_msg = (
        await db.execute(select(Message).where(Message.id == turn.user_message_id))
    ).scalar_one_or_none()
    return {
        "id": turn.id,
        "username": acc.username if acc else turn.account_id,
        "agent_id": turn.agent_id,
        "status": turn.status,
        "persona_version": turn.persona_version,
        "provider_name": turn.provider_name,
        "model_id": turn.model_id,
        "user_input": user_msg.content_text if user_msg else "",
        "input_tokens": turn.input_tokens,
        "output_tokens": turn.output_tokens,
        "ttft_ms": turn.ttft_ms,
        "error_message": turn.error_message,
        "created_at": turn.created_at.isoformat(),
        "completed_at": turn.completed_at.isoformat() if turn.completed_at else None,
        "debug": turn.prompt_debug_json,
    }


@router.get("/users")
async def list_admin_users(
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    accounts = (await db.execute(select(Account).order_by(Account.created_at.asc()))).scalars().all()
    rels = (
        await db.execute(select(RelationshipState).where(RelationshipState.agent_id == "zhixia"))
    ).scalars().all()
    rel_map = {r.account_id: r for r in rels}
    qq_binds = (
        await db.execute(
            select(ChannelBinding).where(
                ChannelBinding.platform.in_(("qq_official", "qq_group")),
                ChannelBinding.is_active.is_(True),
            )
        )
    ).scalars().all()
    qq_user_map = {b.account_id: b for b in qq_binds if b.platform == "qq_official"}
    qq_group_map = {b.account_id: b for b in qq_binds if b.platform == "qq_group"}

    turn_counts_rows = (
        await db.execute(select(Turn.account_id, func.count(Turn.id)).group_by(Turn.account_id))
    ).all()
    turn_count_map = {str(acc_id): int(cnt) for acc_id, cnt in turn_counts_rows}

    ap_row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
    ).scalar_one_or_none()
    policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)

    rl_row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == "rate_limits"))
    ).scalar_one_or_none()
    global_rl = normalize_rate_limits(rl_row.value_json if rl_row else None)

    def _mask(raw: str | None) -> str | None:
        if not raw:
            return None
        return f"{raw[:6]}...{raw[-4:]}" if len(raw) > 10 else raw

    users_list = []
    groups_list = []
    for acc in accounts:
        ov = get_entity_override(policies, acc.id)
        if acc.role == "group":
            gb = qq_group_map.get(acc.id)
            groups_list.append(
                {
                    "id": acc.id,
                    "username": acc.username,
                    "display_name": acc.display_name,
                    "group_openid": gb.external_user_id if gb else None,
                    "group_openid_masked": _mask(gb.external_user_id if gb else None),
                    "turns_count": turn_count_map.get(acc.id, 0),
                    "created_at": ensure_utc(acc.created_at).isoformat(),
                    "policy": ov,
                }
            )
        else:
            r = rel_map.get(acc.id)
            qb = qq_user_map.get(acc.id)
            users_list.append(
                {
                    "id": acc.id,
                    "username": acc.username,
                    "display_name": acc.display_name,
                    "role": acc.role,
                    "global_mute": acc.global_mute,
                    "qq_bound": qb is not None,
                    "qq_openid_masked": _mask(qb.external_user_id if qb else None),
                    "turns_count": turn_count_map.get(acc.id, 0),
                    "created_at": ensure_utc(acc.created_at).isoformat(),
                    "policy": ov,
                    "zhixia_relationship": {
                        "stage": r.stage,
                        "familiarity": r.familiarity,
                        "proactive_enabled": r.proactive_enabled,
                        "light_care_enabled": r.light_care_enabled,
                        "mute_note": r.mute_note,
                    }
                    if r
                    else None,
                }
            )
    return {
        "access_policies": {
            "require_group_activation": policies["require_group_activation"],
            "require_private_whitelist": policies["require_private_whitelist"],
        },
        "global_rate_limits": global_rl,
        "users": users_list,
        "groups": groups_list,
    }


@router.post("/qq/group-activation-code")
async def create_group_activation_code(
    payload: GroupActivationCodeRequest,
    _admin: AuthContext = Depends(require_admin),
) -> dict[str, Any]:
    issued = qq_channel_service.issue_group_activation_code(label=payload.label)
    return {
        "ok": True,
        "bot_online": qq_channel_service.connected,
        **issued,
    }


@router.patch("/access-policies")
async def patch_access_policy_switches(
    payload: AccessPoliciesSwitchPatch,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ap_row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
    ).scalar_one_or_none()
    policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
    if payload.require_group_activation is not None:
        policies["require_group_activation"] = payload.require_group_activation
    if payload.require_private_whitelist is not None:
        policies["require_private_whitelist"] = payload.require_private_whitelist

    now = utc_now()
    if ap_row is None:
        db.add(SystemSetting(key="access_policies", value_json=policies, updated_at=now))
    else:
        ap_row.value_json = policies
        ap_row.updated_at = now
        flag_modified(ap_row, "value_json")
    await db.commit()
    return {
        "ok": True,
        "access_policies": {
            "require_group_activation": policies["require_group_activation"],
            "require_private_whitelist": policies["require_private_whitelist"],
        },
    }


@router.patch("/entities/{account_id}/policy")
async def patch_entity_policy(
    account_id: str,
    payload: EntityPolicyPatch,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ENTITY_NOT_FOUND", "message": "未找到该用户或群聊"},
        )
    if acc.role == "admin" and payload.blacklisted is True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "CANNOT_BLACKLIST_ADMIN", "message": "不能拉黑管理员账号"},
        )

    ap_row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
    ).scalar_one_or_none()
    policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
    ov = dict(get_entity_override(policies, account_id))

    fields_set = payload.model_fields_set
    if "approved" in fields_set and payload.approved is not None:
        ov["approved"] = payload.approved
    if "blacklisted" in fields_set and payload.blacklisted is not None:
        ov["blacklisted"] = payload.blacklisted
        if not payload.blacklisted:
            ov["blacklist_reason"] = ""
    if "blacklist_reason" in fields_set and payload.blacklist_reason is not None:
        ov["blacklist_reason"] = payload.blacklist_reason.strip()[:120]
    if "note" in fields_set and payload.note is not None:
        clean_note = payload.note.strip()[:80]
        ov["note"] = clean_note
        if acc.role == "group" and clean_note:
            acc.display_name = clean_note
    if "per_minute" in fields_set:
        ov["per_minute"] = payload.per_minute
    if "per_hour" in fields_set:
        ov["per_hour"] = payload.per_hour
    if "group_proactive_enabled" in fields_set and payload.group_proactive_enabled is not None:
        ov["group_proactive_enabled"] = payload.group_proactive_enabled

    policies["overrides"][account_id] = ov
    now = utc_now()
    if ap_row is None:
        db.add(SystemSetting(key="access_policies", value_json=policies, updated_at=now))
    else:
        ap_row.value_json = policies
        ap_row.updated_at = now
        flag_modified(ap_row, "value_json")
    await db.commit()
    return {"ok": True, "account_id": account_id, "display_name": acc.display_name, "policy": ov}


@router.patch("/users/{account_id}/relationship")
async def update_user_relationship_stage(
    account_id: str,
    payload: RelationshipStagePatch,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "USER_NOT_FOUND", "message": "用户不存在"},
        )
    _ag, _conv, rel = await dialogue_service.get_or_create_conversation(db, acc, payload.agent_id)
    rel.stage = payload.stage
    if payload.familiarity is not None:
        rel.familiarity = payload.familiarity
    else:
        rel.familiarity = {"acquaintance": 15, "friend": 55, "confidant": 90}[payload.stage]
    rel.updated_at = utc_now()
    await db.commit()
    return {"ok": True, "stage": rel.stage, "familiarity": rel.familiarity}


@router.post("/diaries/sample", status_code=status.HTTP_201_CREATED)
async def create_public_sample_diary(
    payload: CreateSampleDiaryRequest,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    diary = AgentDiary(
        agent_id=payload.agent_id,
        account_id=None,
        visibility="public",
        entry_type="surf",
        topic=payload.topic.strip(),
        source_urls_json=[],
        objective_notes=payload.objective_notes.strip(),
        subjective_take=payload.subjective_take.strip(),
    )
    db.add(diary)
    await db.commit()
    await db.refresh(diary)
    return {"id": diary.id, "topic": diary.topic, "created_at": diary.created_at.isoformat()}


@router.delete("/diaries/{diary_id}")
async def delete_diary(
    diary_id: str,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    diary = (await db.execute(select(AgentDiary).where(AgentDiary.id == diary_id))).scalar_one_or_none()
    if diary:
        await db.delete(diary)
        await db.commit()
    return {"ok": True}


@router.post("/qq/test-proactive")
async def test_proactive_qq_push(
    payload: ProactiveQQTestRequest,
    admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    target_account_id = payload.account_id or admin.account.id
    res = await qq_channel_service.send_proactive_message_to_account(
        db=db,
        account_id=target_account_id,
        text=payload.text.strip(),
        reason_tag="surf_share",
    )
    return res


@router.post("/qq/group-proactive")
async def push_proactive_qq_group(
    payload: GroupProactivePushRequest,
    _admin: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    text = payload.text.strip()
    if payload.auto_generate or not text:
        text = await life_loop_service.compose_group_proactive_message(agent_id="zhixia")
    res = await qq_channel_service.send_proactive_message_to_group(
        db=db,
        account_id=payload.account_id,
        text=text,
        reason_tag="group_proactive",
    )
    return {"sent_text": text, **res}


@router.post("/life-loop/surf-now")
async def trigger_live_surf_now(
    payload: LiveSurfRequest,
    _admin: AuthContext = Depends(require_admin),
) -> dict[str, Any]:
    diary = await life_loop_service.surf_and_write_diary(
        agent_id=payload.agent_id,
        topic_hint=(payload.topic_hint or "").strip() or None,
    )
    if diary is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "SURF_FAILED", "message": "实时抓取未返回可用条目，请稍后重试"},
        )
    return {
        "ok": True,
        "diary": {
            "id": diary.id,
            "topic": diary.topic,
            "objective_notes": diary.objective_notes,
            "subjective_take": diary.subjective_take,
            "source_urls": diary.source_urls_json,
            "created_at": ensure_utc(diary.created_at).isoformat(),
        },
    }
