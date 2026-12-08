from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import DEFAULT_ACCESS_POLICIES, DEFAULT_RATE_LIMITS
from app.core.security import hash_password, utc_now
from app.models.entities import (
    Account,
    Agent,
    AgentInnerState,
    PersonaVersion,
    SystemSetting,
)
from app.persona.loader import parse_soul_file


async def seed_initial_data(db: AsyncSession) -> None:
    """Idempotently bootstrap admin account, Zhixia SOUL v1.2.0, placeholder roster cards, and settings."""
    # 1. Bootstrap admin account
    admin_stmt = select(Account).where(Account.username == settings.bootstrap_admin_username)
    admin = (await db.execute(admin_stmt)).scalar_one_or_none()
    if admin is None and settings.bootstrap_admin_password:
        admin = Account(
            username=settings.bootstrap_admin_username,
            password_hash=hash_password(settings.bootstrap_admin_password),
            display_name="管理员",
            role="admin",
            timezone="Asia/Shanghai",
            quiet_hours_json={"start": "22:30", "end": "08:30"},
            global_mute=False,
            is_active=True,
        )
        db.add(admin)

    # 2. Parse & sync Lin Zhixia SOUL.md
    soul = parse_soul_file(agent_id="zhixia")
    zhixia = (await db.execute(select(Agent).where(Agent.id == "zhixia"))).scalar_one_or_none()
    avatar_path = "/avatars/zhixia/zhixia-avatar-2-summer-sky.jpg"
    if zhixia is None:
        zhixia = Agent(
            id="zhixia",
            display_name=soul.display_name,
            subtitle="21岁 · 独立造物与日常观察",
            persona_line=soul.persona_line,
            avatar_url=avatar_path,
            status_mode="online",
            sort_order=1,
            qq_app_id=settings.qq_bot_app_id or None,
            voice_profile_json={"engine": "pending_p2"},
            avatar_3d_json={"format": "vrm_pending_p3"},
        )
        db.add(zhixia)
    else:
        zhixia.display_name = soul.display_name
        zhixia.avatar_url = avatar_path
        zhixia.status_mode = "online"
        if settings.qq_bot_app_id and not zhixia.qq_app_id:
            zhixia.qq_app_id = settings.qq_bot_app_id

    # Upsert active PersonaVersion for zhixia
    pv_stmt = select(PersonaVersion).where(
        PersonaVersion.agent_id == "zhixia",
        PersonaVersion.version == soul.version,
    )
    pv = (await db.execute(pv_stmt)).scalar_one_or_none()
    serialized_examples = {
        tag: [{"label": v.label, "text": v.text} for v in variants]
        for tag, variants in soul.examples.items()
    }
    if pv is None:
        # Deactivate older versions if any
        old_pvs = (
            await db.execute(select(PersonaVersion).where(PersonaVersion.agent_id == "zhixia"))
        ).scalars().all()
        for old in old_pvs:
            old.is_active = False

        pv = PersonaVersion(
            agent_id="zhixia",
            version=soul.version,
            soul_hash=soul.soul_hash,
            raw_markdown=soul.raw_markdown,
            core_slice=soul.core_base,
            familiarity_slices_json=soul.familiarity_slices,
            examples_json=serialized_examples,
            diary_slice=soul.diary_slice,
            is_active=True,
        )
        db.add(pv)
    elif pv.soul_hash != soul.soul_hash:
        pv.soul_hash = soul.soul_hash
        pv.raw_markdown = soul.raw_markdown
        pv.core_slice = soul.core_base
        pv.familiarity_slices_json = soul.familiarity_slices
        pv.examples_json = serialized_examples
        pv.diary_slice = soul.diary_slice
        pv.is_active = True

    inner = (
        await db.execute(select(AgentInnerState).where(AgentInnerState.agent_id == "zhixia"))
    ).scalar_one_or_none()
    if inner is None:
        db.add(
            AgentInnerState(
                agent_id="zhixia",
                activity="idle",
                mood="松弛",
                energy=88,
                status_note="在线 · 桌边瞎逛中",
                public_curiosities_json=soul.seed_curiosities,
            )
        )
    else:
        inner.public_curiosities_json = soul.seed_curiosities

    # 3. Seed 2 locked "coming_soon" companion slots to verify multi-persona roster UI & isolation
    placeholders = [
        ("shenyu", "沈屿", "建筑设计 · 夜航与黑胶（筹备中）", "female_oriented", 2),
        ("luoyan", "洛言", "独立调香 · 旧书与植物志（筹备中）", "female_oriented", 3),
    ]
    for pid, pname, psub, pline, porder in placeholders:
        existing = (await db.execute(select(Agent).where(Agent.id == pid))).scalar_one_or_none()
        if existing is None:
            db.add(
                Agent(
                    id=pid,
                    display_name=pname,
                    subtitle=psub,
                    persona_line=pline,
                    avatar_url="",
                    status_mode="coming_soon",
                    sort_order=porder,
                )
            )

    # 4. System settings defaults
    defaults = {
        "proactive_global_enabled": True,
        "active_provider": settings.default_model_provider,
        "active_model": settings.deepseek_model,
        "rate_limits": DEFAULT_RATE_LIMITS,
        "access_policies": DEFAULT_ACCESS_POLICIES,
    }
    now = utc_now()
    for k, v in defaults.items():
        s = (await db.execute(select(SystemSetting).where(SystemSetting.key == k))).scalar_one_or_none()
        if s is None:
            db.add(SystemSetting(key=k, value_json=v, updated_at=now))

    await db.commit()
