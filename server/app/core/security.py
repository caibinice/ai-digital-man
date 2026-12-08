from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.models.entities import Account, AuthSession

_ph = PasswordHasher()


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def hash_password(plain_password: str) -> str:
    return _ph.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, plain_password)
    except (VerifyMismatchError, Exception):
        return False


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def check_origin_header(request: Request) -> None:
    """Verify Origin header on mutating endpoints when present."""
    origin = request.headers.get("origin")
    if not origin:
        return
    host = request.headers.get("host", "")
    expected_http = f"http://{host}"
    expected_https = f"https://{host}"
    if origin not in (*settings.allowed_origins, expected_http, expected_https):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "INVALID_ORIGIN", "message": "跨域来源未获授权"},
        )


@dataclass(slots=True)
class AuthContext:
    account: Account
    session: AuthSession


async def create_login_session(
    db: AsyncSession,
    response: Response,
    account: Account,
    request: Request,
    remember_me: bool = True,
) -> tuple[AuthSession, str]:
    raw_token = secrets.token_urlsafe(36)
    csrf_secret = secrets.token_urlsafe(24)
    now = utc_now()
    ttl_days = settings.session_ttl_days if remember_me else 1
    expires_at = now + timedelta(days=ttl_days)

    auth_sess = AuthSession(
        account_id=account.id,
        token_hash=hash_session_token(raw_token),
        csrf_secret=csrf_secret,
        user_agent=(request.headers.get("user-agent") or "")[:500],
        ip_addr=(request.client.host if request.client else "")[:64],
        expires_at=expires_at,
        last_seen_at=now,
    )
    db.add(auth_sess)
    await db.commit()
    await db.refresh(auth_sess)

    max_age = ttl_days * 86400 if remember_me else None
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )
    return auth_sess, csrf_secret


def clear_login_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
    )


async def get_current_auth(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthContext:
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHENTICATED", "message": "尚未登录或会话已过期"},
        )

    token_hash = hash_session_token(raw_token)
    stmt = (
        select(AuthSession, Account)
        .join(Account, Account.id == AuthSession.account_id)
        .where(AuthSession.token_hash == token_hash)
    )
    row = (await db.execute(stmt)).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_SESSION", "message": "无效的登录会话"},
        )

    auth_sess, account = row
    now = utc_now()
    if auth_sess.revoked_at is not None or ensure_utc(auth_sess.expires_at) <= now or not account.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "SESSION_EXPIRED", "message": "登录已过期，请重新登录"},
        )

    # Sliding 30-day renewal once every 24h so users stay logged in seamlessly
    if (now - ensure_utc(auth_sess.last_seen_at)) > timedelta(hours=24):
        auth_sess.last_seen_at = now
        auth_sess.expires_at = now + timedelta(days=settings.session_ttl_days)
        await db.commit()
        response.set_cookie(
            key=settings.session_cookie_name,
            value=raw_token,
            max_age=settings.session_ttl_days * 86400,
            httponly=True,
            samesite="lax",
            secure=settings.is_production,
            path="/",
        )

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        check_origin_header(request)
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_header or not secrets.compare_digest(csrf_header, auth_sess.csrf_secret):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "CSRF_MISMATCH", "message": "安全令牌校验未通过，请刷新页面重试"},
            )

    return AuthContext(account=account, session=auth_sess)


async def require_admin(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    if auth.account.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ADMIN_REQUIRED", "message": "需要管理员权限"},
        )
    return auth
