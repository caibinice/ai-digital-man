from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.security import (
    AuthContext,
    check_origin_header,
    clear_login_cookie,
    create_login_session,
    get_current_auth,
    hash_password,
    utc_now,
    verify_password,
)
from app.dialogue.service import dialogue_service
from app.models.entities import Account

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fff]{2,32}$")


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)
    display_name: str | None = Field(default=None, max_length=48)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = True


def _serialize_user(acc: Account) -> dict[str, Any]:
    return {
        "id": acc.id,
        "username": acc.username,
        "display_name": acc.display_name,
        "role": acc.role,
        "timezone": acc.timezone,
        "quiet_hours": acc.quiet_hours_json,
        "global_mute": acc.global_mute,
        "created_at": acc.created_at.isoformat(),
    }


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    check_origin_header(request)
    uname = payload.username.strip()
    if not _USERNAME_RE.match(uname):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_USERNAME", "message": "用户名需为 2~32 位字母、数字、中文或下划线"},
        )

    exists = (await db.execute(select(Account).where(Account.username == uname))).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "USERNAME_TAKEN", "message": "该用户名已被注册"},
        )

    account = Account(
        username=uname,
        password_hash=hash_password(payload.password),
        display_name=(payload.display_name or uname).strip(),
        role="member",
        timezone="Asia/Shanghai",
        quiet_hours_json={"start": "22:30", "end": "08:30"},
        global_mute=False,
        is_active=True,
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)

    # Initialize the unique conversation & acquaintance relationship with Zhixia
    await dialogue_service.get_or_create_conversation(db, account, "zhixia")
    _sess, csrf_secret = await create_login_session(db, response, account, request, remember_me=True)
    return {"user": _serialize_user(account), "csrf_token": csrf_secret}


@router.post("/login")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    check_origin_header(request)
    uname = payload.username.strip()
    account = (await db.execute(select(Account).where(Account.username == uname))).scalar_one_or_none()
    if account is None or not verify_password(payload.password, account.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_CREDENTIALS", "message": "用户名或密码不正确"},
        )
    if not account.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_DISABLED", "message": "该账号已被停用"},
        )

    await dialogue_service.get_or_create_conversation(db, account, "zhixia")
    _sess, csrf_secret = await create_login_session(
        db, response, account, request, remember_me=payload.remember_me
    )
    return {"user": _serialize_user(account), "csrf_token": csrf_secret}


@router.post("/logout")
async def logout(
    response: Response,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    auth.session.revoked_at = utc_now()
    await db.commit()
    clear_login_cookie(response)
    return {"ok": True}


@router.get("/me")
async def me(auth: AuthContext = Depends(get_current_auth)) -> dict[str, Any]:
    return {"user": _serialize_user(auth.account), "csrf_token": auth.session.csrf_secret}
