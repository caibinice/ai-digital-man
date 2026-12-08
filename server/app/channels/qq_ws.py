"""腾讯 QQ 官方机器人 WebSocket 网关与 OpenAPI v2 通道适配器。

职责概览：
1. 维护持久 WebSocket 连接（鉴权、心跳、断线重连、`op=7` 无缝 Resume、全量事件可观测日志）；
2. 统一承接私聊（`C2C_MESSAGE_CREATE`）与群聊（同时兼容 `GROUP_AT_MESSAGE_CREATE` 与全量 `GROUP_MESSAGE_CREATE`）：
   - 全量群消息中，非 `@机器人` 的闲聊静默记录为 `qq_group_ambient` 上下文（零 LLM 成本、零限流占用）；
   - `@机器人` 消息经由 `DialogueService` 走统一认知/人格流水线，并按 `msg_id` 顺序回复 1~3 条文本气泡 + 最多 2 张富媒体图片；
3. 富媒体发图采用本地 Base64 `file_data` 优先上传（免疫第三方图床防盗链），失败时自动回退公网 `url`；
4. 所有发往腾讯国内接口的 HTTP / WS 请求显式禁用系统代理（`trust_env=False` / `proxy=None`），避免本机代理干扰。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
import websockets
from fastapi import HTTPException

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.media import download_remote_image, read_upload_bytes
from app.core.rate_limit import DEFAULT_ACCESS_POLICIES, normalize_access_policies
from app.core.security import ensure_utc, hash_password, utc_now
from app.dialogue.events import stream_hub
from app.dialogue.service import dialogue_service
from app.models.entities import (
    Account,
    ChannelBinding,
    Conversation,
    Message,
    OutboxDelivery,
    RelationshipState,
    SystemSetting,
)

logger = logging.getLogger(__name__)

QQ_TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
QQ_API_BASE = "https://api.sgroup.qq.com"
INTENT_GROUP_AND_C2C = 1 << 25  # 33554432

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_AT_TAG_RE = re.compile(r"<@!?\d+>\s*")
_BIND_CMD_RE = re.compile(r"^(?:/bind|绑定)\s*([0-9]{6})$", re.IGNORECASE)
_GROUP_ACTIVATE_RE = re.compile(r"^(?:/activate|激活|绑定)\s*([0-9]{6})$", re.IGNORECASE)


@dataclass(slots=True)
class PendingBindCode:
    code: str
    account_id: str
    username: str
    agent_id: str
    expires_mono: float


@dataclass(slots=True)
class PendingGroupActivationCode:
    code: str
    label: str
    agent_id: str
    expires_mono: float


def _soften_slang_for_retry(text: str) -> str:
    rep = text
    for src, dst in (
        ("牛X", "牛啊"),
        ("牛x", "牛啊"),
        ("tm", "真是"),
        ("TM", "真是"),
        ("聊个屁", "哪还聊啥"),
        ("搞个毛", "搞啥呀"),
        ("傻bug", "怪bug"),
    ):
        rep = rep.replace(src, dst)
    return rep


class QQOfficialChannelService:
    """Persistent WebSocket gateway & C2C OpenAPI v2 adapter for Lin Zhixia's Official QQ Bot."""

    def __init__(self, agent_id: str = "zhixia") -> None:
        self.agent_id = agent_id
        self.app_id = settings.qq_bot_app_id
        self.app_secret = settings.qq_bot_app_secret

        self._access_token: str = ""
        self._token_expires_mono: float = 0.0
        self._token_lock = asyncio.Lock()

        self._runner_task: asyncio.Task[None] | None = None
        self._stopping = False

        self.connected: bool = False
        self.bot_id: str | None = None
        self.bot_username: str | None = None
        self.session_id: str | None = None
        self.last_seq: int | None = None
        self.online_since: datetime | None = None
        self.last_heartbeat_at: datetime | None = None
        self.last_event_at: datetime | None = None
        self.last_event_type: str | None = None
        self._recent_events: list[dict[str, Any]] = []
        self.last_error: str | None = None

        self._bind_codes: dict[str, PendingBindCode] = {}
        self._group_codes: dict[str, PendingGroupActivationCode] = {}
        self._unapproved_notice_at: dict[str, float] = {}
        # group_openid -> (latest_qq_msg_id, received_mono, next_msg_seq)
        self._recent_group_msg: dict[str, tuple[str, float, int]] = {}

    @property
    def is_configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def get_status_snapshot(self) -> dict[str, Any]:
        return {
            "configured": self.is_configured,
            "app_id": self.app_id or None,
            "agent_id": self.agent_id,
            "connected": self.connected,
            "bot_id": self.bot_id,
            "bot_username": self.bot_username,
            "session_id": self.session_id[:10] + "..." if self.session_id else None,
            "online_since": ensure_utc(self.online_since).isoformat() if self.online_since else None,
            "last_heartbeat_at": ensure_utc(self.last_heartbeat_at).isoformat()
            if self.last_heartbeat_at
            else None,
            "last_event_at": ensure_utc(self.last_event_at).isoformat() if self.last_event_at else None,
            "last_event_type": self.last_event_type,
            "recent_events": self._recent_events[-10:],
            "last_error": self.last_error,
        }

    def issue_bind_code(self, account_id: str, username: str, ttl_sec: int = 600) -> dict[str, Any]:
        now_m = time.monotonic()
        expired = [k for k, v in self._bind_codes.items() if v.expires_mono <= now_m]
        for k in expired:
            self._bind_codes.pop(k, None)

        # Reuse existing active code for this account if still fresh
        for item in self._bind_codes.values():
            if item.account_id == account_id and (item.expires_mono - now_m) > 60:
                return {
                    "code": item.code,
                    "command": f"绑定 {item.code}",
                    "expires_in_sec": int(item.expires_mono - now_m),
                }

        code = f"{secrets.randbelow(900000) + 100000}"
        self._bind_codes[code] = PendingBindCode(
            code=code,
            account_id=account_id,
            username=username,
            agent_id=self.agent_id,
            expires_mono=now_m + ttl_sec,
        )
        return {
            "code": code,
            "command": f"绑定 {code}",
            "expires_in_sec": ttl_sec,
        }

    def issue_group_activation_code(self, label: str = "", ttl_sec: int = 600) -> dict[str, Any]:
        now_m = time.monotonic()
        expired = [k for k, v in self._group_codes.items() if v.expires_mono <= now_m]
        for k in expired:
            self._group_codes.pop(k, None)

        code = f"{secrets.randbelow(900000) + 100000}"
        clean_label = label.strip()[:40]
        self._group_codes[code] = PendingGroupActivationCode(
            code=code,
            label=clean_label,
            agent_id=self.agent_id,
            expires_mono=now_m + ttl_sec,
        )
        return {
            "code": code,
            "command": f"激活 {code}",
            "label": clean_label,
            "expires_in_sec": ttl_sec,
        }

    def _should_send_unapproved_notice(self, key: str, cooldown_sec: float = 300.0) -> bool:
        now_m = time.monotonic()
        last = self._unapproved_notice_at.get(key, 0.0)
        if (now_m - last) >= cooldown_sec:
            self._unapproved_notice_at[key] = now_m
            return True
        return False

    async def get_access_token(self, force_refresh: bool = False) -> str:
        async with self._token_lock:
            now_m = time.monotonic()
            if not force_refresh and self._access_token and now_m < self._token_expires_mono:
                return self._access_token

            async with httpx.AsyncClient(trust_env=False, timeout=12.0) as client:
                resp = await client.post(
                    QQ_TOKEN_URL,
                    json={"appId": self.app_id, "clientSecret": self.app_secret},
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"QQ Token HTTP {resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                tok = str(data.get("access_token") or "")
                exp = int(data.get("expires_in") or 7200)
                if not tok:
                    raise RuntimeError(f"QQ Token 响应缺失 access_token: {data}")
                self._access_token = tok
                self._token_expires_mono = now_m + max(60, exp - 120)
                return tok

    async def start(self) -> None:
        if not self.is_configured or self._runner_task is not None:
            return
        self._stopping = False
        self._runner_task = asyncio.create_task(self._connection_supervisor(), name="qq-ws-gateway")

    async def stop(self) -> None:
        self._stopping = True
        self.connected = False
        if self._runner_task and not self._runner_task.done():
            self._runner_task.cancel()
            try:
                await asyncio.wait_for(self._runner_task, timeout=2.5)
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass
        self._runner_task = None

    async def _connection_supervisor(self) -> None:
        backoff = 2.0
        while not self._stopping:
            try:
                token = await self.get_access_token()
                async with httpx.AsyncClient(trust_env=False, timeout=10.0) as client:
                    gw_resp = await client.get(
                        f"{QQ_API_BASE}/gateway/bot",
                        headers={"Authorization": f"QQBot {token}"},
                    )
                    gw_resp.raise_for_status()
                    wss_url = str(gw_resp.json()["url"])

                await self._run_single_ws_session(wss_url, token)
                backoff = 2.0
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)[:240]
                logger.warning("QQ WebSocket disconnected (%s), retrying in %.1fs...", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 1.8)

    async def _run_single_ws_session(self, wss_url: str, token: str) -> None:
        hb_task: asyncio.Task[None] | None = None
        try:
            async with websockets.connect(
                wss_url,
                proxy=None,
                ping_interval=25,
                ping_timeout=20,
                max_size=2 * 1024 * 1024,
            ) as ws:
                hello_raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
                hello = json.loads(hello_raw)
                if hello.get("op") != 10:
                    raise RuntimeError(f"Expected op=10 Hello, got: {hello}")

                hb_interval_sec = float(hello["d"]["heartbeat_interval"]) / 1000.0

                if self.session_id and self.last_seq is not None:
                    await ws.send(
                        json.dumps(
                            {
                                "op": 6,
                                "d": {
                                    "token": f"QQBot {token}",
                                    "session_id": self.session_id,
                                    "seq": self.last_seq,
                                },
                            }
                        )
                    )
                else:
                    await ws.send(
                        json.dumps(
                            {
                                "op": 2,
                                "d": {
                                    "token": f"QQBot {token}",
                                    "intents": INTENT_GROUP_AND_C2C,
                                    "shard": [0, 1],
                                    "properties": {
                                        "$os": "windows",
                                        "$browser": "ai-digital-man",
                                        "$device": "ai-digital-man",
                                    },
                                },
                            }
                        )
                    )

                async def _heartbeat_loop() -> None:
                    while not self._stopping:
                        await asyncio.sleep(hb_interval_sec)
                        await ws.send(json.dumps({"op": 1, "d": self.last_seq}))
                        self.last_heartbeat_at = utc_now()

                hb_task = asyncio.create_task(_heartbeat_loop())

                async for raw_msg in ws:
                    pkt = json.loads(raw_msg)
                    op = pkt.get("op")
                    seq = pkt.get("s")
                    if seq is not None:
                        self.last_seq = int(seq)

                    if op == 11:
                        self.last_heartbeat_at = utc_now()
                    elif op == 7:
                        logger.info("QQ Gateway requested Reconnect (op=7)")
                        break
                    elif op == 9:
                        logger.warning("QQ Gateway Invalid Session (op=9), resetting session_id")
                        self.session_id = None
                        self.last_seq = None
                        await asyncio.sleep(2.0)
                        break
                    elif op == 0:
                        ev_type = str(pkt.get("t") or "")
                        ev_data = pkt.get("d") or {}
                        self.last_event_at = utc_now()
                        self.last_event_type = ev_type
                        ev_group = str(ev_data.get("group_openid") or ev_data.get("group_id") or "")
                        ev_summary = {
                            "at": ensure_utc(self.last_event_at).isoformat(),
                            "type": ev_type,
                            "group": ev_group[:8] if ev_group else None,
                            "keys": sorted(list(ev_data.keys()))[:8] if isinstance(ev_data, dict) else [],
                        }
                        self._recent_events.append(ev_summary)
                        if len(self._recent_events) > 20:
                            self._recent_events = self._recent_events[-20:]

                        def _spawn_handler(coro: Any, label: str) -> None:
                            t = asyncio.create_task(coro)

                            def _on_done(fut: asyncio.Task[Any]) -> None:
                                if fut.cancelled():
                                    return
                                exc = fut.exception()
                                if exc is not None:
                                    logger.error(
                                        "QQ event handler %s failed: %s",
                                        label,
                                        exc,
                                        exc_info=(type(exc), exc, exc.__traceback__),
                                    )

                            t.add_done_callback(_on_done)

                        if ev_type == "READY":
                            self.session_id = str(ev_data.get("session_id") or "")
                            user_info = ev_data.get("user") or {}
                            self.bot_id = str(user_info.get("id") or "")
                            self.bot_username = str(user_info.get("username") or "林知夏")
                            self.connected = True
                            self.online_since = utc_now()
                            self.last_error = None
                            logger.info(
                                "QQ Official Bot ONLINE: %s (bot_id=%s, session=%s)",
                                self.bot_username,
                                self.bot_id,
                                self.session_id[:10],
                            )
                        elif ev_type == "RESUMED":
                            self.connected = True
                            self.last_error = None
                            logger.info("QQ Official Bot session RESUMED")
                        elif ev_type == "C2C_MESSAGE_CREATE":
                            _spawn_handler(self._handle_c2c_message(ev_data), ev_type)
                        elif ev_type == "GROUP_AT_MESSAGE_CREATE":
                            _spawn_handler(self._handle_group_at_message(ev_data, is_full_group_event=False), ev_type)
                        elif ev_type == "GROUP_MESSAGE_CREATE":
                            _spawn_handler(self._handle_group_at_message(ev_data, is_full_group_event=True), ev_type)
                        elif ev_type == "GROUP_ADD_ROBOT":
                            logger.info("QQ Gateway event GROUP_ADD_ROBOT group=%s..", ev_group[:8])
                            _spawn_handler(self._handle_group_add_robot(ev_data), ev_type)
                        elif ev_type == "FRIEND_ADD":
                            logger.info("QQ Gateway event FRIEND_ADD")
                            _spawn_handler(self._handle_friend_add(ev_data), ev_type)
                        elif ev_type in ("C2C_MSG_REJECT", "C2C_MSG_RECEIVE"):
                            logger.info("QQ Gateway event %s", ev_type)
                            _spawn_handler(
                                self._handle_proactive_permission_toggle(ev_type, ev_data), ev_type
                            )
                        else:
                            logger.warning(
                                "QQ Gateway unhandled event t=%s group=%s.. data=%s",
                                ev_type,
                                ev_group[:8],
                                str(ev_data)[:240],
                            )
        finally:
            self.connected = False
            if hb_task and not hb_task.done():
                hb_task.cancel()

    async def send_c2c_text(
        self,
        user_openid: str,
        text: str,
        reply_msg_id: str | None = None,
        event_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """Send a C2C text bubble with automatic 304003 URL stripping, slang fallback, and timeout-unknown safety."""
        url = f"{QQ_API_BASE}/v2/users/{user_openid}/messages"
        return await self._send_openapi_text(
            url=url,
            target_label=f"openid={user_openid}",
            text=text,
            reply_msg_id=reply_msg_id,
            event_id=event_id,
            msg_seq=msg_seq,
        )

    async def send_group_text(
        self,
        group_openid: str,
        text: str,
        reply_msg_id: str | None = None,
        event_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """Send a QQ Group text bubble via OpenAPI v2 with URL stripping, slang fallback, and timeout safety."""
        url = f"{QQ_API_BASE}/v2/groups/{group_openid}/messages"
        return await self._send_openapi_text(
            url=url,
            target_label=f"group={group_openid}",
            text=text,
            reply_msg_id=reply_msg_id,
            event_id=event_id,
            msg_seq=msg_seq,
        )

    async def send_c2c_image(
        self,
        user_openid: str,
        local_image_url: str,
        source_url: str | None = None,
        reply_msg_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """Upload & send a rich-media image bubble (msg_type=7) to a QQ private C2C chat."""
        return await self._send_openapi_image(
            files_url=f"{QQ_API_BASE}/v2/users/{user_openid}/files",
            msg_url=f"{QQ_API_BASE}/v2/users/{user_openid}/messages",
            target_label=f"openid={user_openid}",
            local_image_url=local_image_url,
            source_url=source_url,
            reply_msg_id=reply_msg_id,
            msg_seq=msg_seq,
        )

    async def send_group_image(
        self,
        group_openid: str,
        local_image_url: str,
        source_url: str | None = None,
        reply_msg_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """Upload & send a rich-media image bubble (msg_type=7) to a QQ group chat."""
        return await self._send_openapi_image(
            files_url=f"{QQ_API_BASE}/v2/groups/{group_openid}/files",
            msg_url=f"{QQ_API_BASE}/v2/groups/{group_openid}/messages",
            target_label=f"group={group_openid}",
            local_image_url=local_image_url,
            source_url=source_url,
            reply_msg_id=reply_msg_id,
            msg_seq=msg_seq,
        )

    async def _send_openapi_image(
        self,
        files_url: str,
        msg_url: str,
        target_label: str,
        local_image_url: str,
        source_url: str | None = None,
        reply_msg_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """Upload image via file_data (base64, immune to hotlink Referer blocks) with URL fallback, then send msg_type=7."""
        token = await self.get_access_token()
        headers = {"Authorization": f"QQBot {token}", "Content-Type": "application/json"}

        upload_payloads: list[dict[str, Any]] = []
        local_data = read_upload_bytes(local_image_url)
        if local_data is not None:
            raw_bytes, _fname, _mime = local_data
            if len(raw_bytes) <= 4_800_000:
                upload_payloads.append(
                    {
                        "file_type": 1,
                        "file_data": base64.b64encode(raw_bytes).decode("ascii"),
                        "srv_send_msg": False,
                    }
                )
        if source_url and source_url.startswith(("http://", "https://")):
            upload_payloads.append(
                {
                    "file_type": 1,
                    "url": source_url,
                    "srv_send_msg": False,
                }
            )

        if not upload_payloads:
            return {"status": "failed", "error_code": "NO_IMAGE_PAYLOAD"}

        file_info = ""
        last_err = ""
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=20.0) as client:
                for up_body in upload_payloads:
                    up_resp = await client.post(files_url, headers=headers, json=up_body)
                    if up_resp.status_code == 401:
                        token = await self.get_access_token(force_refresh=True)
                        headers["Authorization"] = f"QQBot {token}"
                        up_resp = await client.post(files_url, headers=headers, json=up_body)
                    if up_resp.status_code == 200:
                        file_info = str((up_resp.json() or {}).get("file_info") or "")
                        if file_info:
                            break
                    last_err = f"HTTP {up_resp.status_code}: {up_resp.text[:160]}"

                if not file_info:
                    logger.warning("QQ image upload failed (%s): %s", target_label, last_err)
                    return {"status": "rejected", "error_code": "UPLOAD_FAILED", "detail": last_err}

                send_body: dict[str, Any] = {
                    "msg_type": 7,
                    "msg_seq": msg_seq,
                    "media": {"file_info": file_info},
                }
                if reply_msg_id:
                    send_body["msg_id"] = reply_msg_id

                send_resp = await client.post(msg_url, headers=headers, json=send_body)
                if send_resp.status_code == 200:
                    return {"status": "accepted", "data": send_resp.json()}
                logger.warning(
                    "QQ image send rejected (%s) HTTP %s: %s",
                    target_label,
                    send_resp.status_code,
                    send_resp.text[:180],
                )
                return {"status": "rejected", "error_code": str(send_resp.status_code)}
        except Exception as exc:
            logger.warning("QQ image send error (%s): %s", target_label, exc)
            return {"status": "failed", "error_code": "NETWORK_ERROR"}

    async def _send_openapi_text(
        self,
        url: str,
        target_label: str,
        text: str,
        reply_msg_id: str | None = None,
        event_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        token = await self.get_access_token()

        async def _post_once(content: str, seq_num: int, tok: str) -> httpx.Response:
            body: dict[str, Any] = {
                "content": content,
                "msg_type": 0,
                "msg_seq": seq_num,
            }
            if reply_msg_id:
                body["msg_id"] = reply_msg_id
            elif event_id:
                body["event_id"] = event_id

            async with httpx.AsyncClient(trust_env=False, timeout=12.0) as client:
                return await client.post(
                    url,
                    headers={
                        "Authorization": f"QQBot {tok}",
                        "X-Union-Appid": self.app_id,
                        "Content-Type": "application/json",
                    },
                    json=body,
                )

        try:
            resp = await _post_once(text, msg_seq, token)
            if resp.status_code == 401:
                token = await self.get_access_token(force_refresh=True)
                resp = await _post_once(text, msg_seq + 10, token)

            if resp.status_code in (200, 201, 202):
                return {"status": "accepted", "data": resp.json()}

            err_json: dict[str, Any] = {}
            try:
                err_json = resp.json()
            except Exception:
                pass
            err_code = int(err_json.get("err_code") or err_json.get("code") or 0)
            err_msg = str(err_json.get("message") or resp.text)

            # 1. Tencent 304003 URL_NOT_ALLOWED fallback: strip raw URLs and send once
            if (err_code == 304003 or "url" in err_msg.lower()) and _URL_RE.search(text):
                stripped = _URL_RE.sub("（链接已收进站内匣子）", text).strip()
                retry_resp = await _post_once(stripped, msg_seq + 20, token)
                if retry_resp.status_code in (200, 201, 202):
                    return {"status": "accepted_url_stripped", "data": retry_resp.json()}

            # 2. Mild playful slang content-audit fallback
            softened = _soften_slang_for_retry(text)
            if softened != text:
                retry_resp = await _post_once(softened, msg_seq + 30, token)
                if retry_resp.status_code in (200, 201, 202):
                    return {"status": "accepted_softened", "data": retry_resp.json()}

            logger.warning("QQ send rejected for %s (%s %s): %s", target_label, resp.status_code, err_code, err_msg)
            return {
                "status": "rejected",
                "error_code": str(err_code or resp.status_code),
                "message": err_msg[:240],
            }

        except httpx.TimeoutException:
            # Strict rule: NEVER blindly retry on timeout! Mark as unknown to prevent duplicate spam.
            logger.warning("QQ send timed out for %s; marked as unknown (no retry)", target_label)
            return {"status": "unknown", "error_code": "TIMEOUT_UNKNOWN", "message": "请求腾讯接口超时，未盲目重发"}
        except Exception as exc:
            logger.exception("QQ C2C send error")
            return {"status": "failed", "error_code": "SEND_EXCEPTION", "message": str(exc)[:240]}

    async def _resolve_or_create_qq_account(
        self,
        user_openid: str,
    ) -> tuple[str, str]:
        """Return (account_id, binding_id) for this QQ user_openid, creating an isolated account if unbound."""
        from sqlalchemy import select

        async with SessionLocal() as db:
            binding = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.platform == "qq_official",
                        ChannelBinding.app_id == self.app_id,
                        ChannelBinding.external_user_id == user_openid,
                    )
                )
            ).scalar_one_or_none()

            if binding is not None:
                acc = (
                    await db.execute(select(Account).where(Account.id == binding.account_id))
                ).scalar_one()
                return acc.id, binding.id

            short_tag = user_openid.replace("-", "").lower()[:8]
            uname = f"qq_{short_tag}"
            existing_acc = (
                await db.execute(select(Account).where(Account.username == uname))
            ).scalar_one_or_none()
            if existing_acc is not None:
                uname = f"qq_{short_tag}_{secrets.token_hex(2)}"

            acc = Account(
                username=uname,
                password_hash=hash_password(secrets.token_urlsafe(24)),
                display_name=f"QQ好友_{short_tag[:4]}",
                role="member",
                timezone="Asia/Shanghai",
                quiet_hours_json={"start": "22:30", "end": "08:30"},
                global_mute=False,
                is_active=True,
            )
            db.add(acc)
            await db.flush()

            binding = ChannelBinding(
                account_id=acc.id,
                agent_id=self.agent_id,
                platform="qq_official",
                app_id=self.app_id,
                external_user_id=user_openid,
                is_active=True,
            )
            db.add(binding)
            await db.commit()
            await db.refresh(acc)
            await db.refresh(binding)

            await dialogue_service.get_or_create_conversation(db, acc, self.agent_id)
            return acc.id, binding.id

    async def _try_consume_bind_code(self, user_openid: str, content: str, qq_msg_id: str) -> bool:
        m = _BIND_CMD_RE.match(content.strip())
        if not m:
            return False

        code = m.group(1)
        pending = self._bind_codes.get(code)
        if pending is None or time.monotonic() > pending.expires_mono:
            self._bind_codes.pop(code, None)
            await self.send_c2c_text(
                user_openid,
                "这个绑定码好像过期或者输错啦 去网页右侧「默契开关」重新点一下生成就行",
                reply_msg_id=qq_msg_id,
                msg_seq=1,
            )
            return True

        from sqlalchemy import select

        self._bind_codes.pop(code, None)
        async with SessionLocal() as db:
            target_acc = (
                await db.execute(select(Account).where(Account.id == pending.account_id))
            ).scalar_one_or_none()
            if target_acc is None:
                return True

            old_bindings = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.account_id == target_acc.id,
                        ChannelBinding.agent_id == self.agent_id,
                        ChannelBinding.platform == "qq_official",
                        ChannelBinding.external_user_id != user_openid,
                        ChannelBinding.is_active.is_(True),
                    )
                )
            ).scalars().all()
            for ob in old_bindings:
                ob.is_active = False

            binding = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.platform == "qq_official",
                        ChannelBinding.app_id == self.app_id,
                        ChannelBinding.external_user_id == user_openid,
                    )
                )
            ).scalar_one_or_none()

            _ag, target_conv, _rel = await dialogue_service.get_or_create_conversation(
                db, target_acc, self.agent_id
            )
            old_temp_account_id: str | None = None

            if binding is None:
                binding = ChannelBinding(
                    account_id=target_acc.id,
                    agent_id=self.agent_id,
                    platform="qq_official",
                    app_id=self.app_id,
                    external_user_id=user_openid,
                    is_active=True,
                )
                db.add(binding)
            else:
                if binding.account_id != target_acc.id:
                    old_temp_account_id = binding.account_id
                binding.account_id = target_acc.id
                binding.is_active = True

            # Merge any pre-bind QQ messages from auto-created qq_* guest account into target_conv
            if old_temp_account_id:
                from app.models.entities import Turn

                old_acc = (
                    await db.execute(select(Account).where(Account.id == old_temp_account_id))
                ).scalar_one_or_none()
                if old_acc and old_acc.username.startswith("qq_"):
                    old_conv = (
                        await db.execute(
                            select(Conversation).where(
                                Conversation.account_id == old_acc.id,
                                Conversation.agent_id == self.agent_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if old_conv and old_conv.id != target_conv.id:
                        old_msgs = (
                            await db.execute(
                                select(Message)
                                .where(Message.conversation_id == old_conv.id)
                                .order_by(Message.seq.asc())
                            )
                        ).scalars().all()
                        for om in old_msgs:
                            om.conversation_id = target_conv.id
                            om.seq = target_conv.next_seq
                            target_conv.next_seq += 1
                            target_conv.last_message_at = om.created_at
                            target_conv.last_message_preview = om.content_text[:120]
                        old_turns = (
                            await db.execute(
                                select(Turn).where(Turn.conversation_id == old_conv.id)
                            )
                        ).scalars().all()
                        for ot in old_turns:
                            ot.conversation_id = target_conv.id
                            ot.account_id = target_acc.id
                    old_acc.is_active = False

            # Auto-approve this account in access_policies when linked via valid bind code
            ap_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
            ).scalar_one_or_none()
            policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
            ov = dict((policies.get("overrides") or {}).get(target_acc.id) or {})
            ov["approved"] = True
            policies["overrides"][target_acc.id] = ov
            if ap_row is None:
                db.add(SystemSetting(key="access_policies", value_json=policies, updated_at=utc_now()))
            else:
                ap_row.value_json = policies
                ap_row.updated_at = utc_now()

            await db.commit()

        await self.send_c2c_text(
            user_openid,
            f"对上暗号啦 已经跟你的网页账号 @{pending.username} 绑一块儿了 以后两边随时接着聊",
            reply_msg_id=qq_msg_id,
            msg_seq=1,
        )
        return True

    async def _extract_qq_image_urls(self, data: dict[str, Any]) -> list[str]:
        attachments = data.get("attachments") or []
        saved_urls: list[str] = []
        for att in attachments:
            if len(saved_urls) >= 2:
                break
            if not isinstance(att, dict):
                continue
            ct = str(att.get("content_type") or "").lower()
            fname = str(att.get("filename") or "")
            url = str(att.get("url") or "").strip()
            is_non_image = ct.startswith(("audio/", "video/", "application/"))
            is_img = (
                ct.startswith("image/")
                or ct == "image"
                or fname.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
                or (not is_non_image and ("multimedia.nt.qq.com" in url or "gchat.qpic.cn" in url))
            )
            if url and is_img:
                rel_url = await download_remote_image(url, content_type=ct or None, filename=fname or None)
                if rel_url:
                    saved_urls.append(rel_url)
        return saved_urls

    async def _handle_c2c_message(self, data: dict[str, Any]) -> None:
        qq_msg_id = str(data.get("id") or "")
        author = data.get("author") or {}
        user_openid = str(author.get("user_openid") or author.get("id") or "")
        content = str(data.get("content") or "").strip()

        if not user_openid or not qq_msg_id:
            return
        image_urls = await self._extract_qq_image_urls(data)
        logger.info(
            "QQ C2C received openid=%s.. text=%r images=%d",
            user_openid[:8],
            content[:60],
            len(image_urls),
        )
        if not content and not image_urls:
            await self.send_c2c_text(
                user_openid,
                "刚发的是语音或文件吗 我现在已经能看懂文字和图片啦 语音等后面再解锁",
                reply_msg_id=qq_msg_id,
                msg_seq=1,
            )
            return

        # 1. Check 6-digit Web account binding command first
        if content and await self._try_consume_bind_code(user_openid, content, qq_msg_id):
            return

        # 2. Normal conversation turn routed through the unified DialogueService!
        from sqlalchemy import select

        account_id, _binding_id = await self._resolve_or_create_qq_account(user_openid)
        try:
            async with SessionLocal() as db:
                account = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one()
                turn, _user_msg = await dialogue_service.submit_turn(
                    db=db,
                    account=account,
                    agent_id=self.agent_id,
                    client_msg_id=f"qq:{qq_msg_id}",
                    user_text=content,
                    source_channel="qq_official",
                    image_urls=image_urls,
                )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            err_code = str(detail.get("code") or "")
            if exc.status_code == 403:
                if err_code == "PRIVATE_NOT_APPROVED" and self._should_send_unapproved_notice(
                    f"c2c:{user_openid}"
                ):
                    await self.send_c2c_text(
                        user_openid=user_openid,
                        text="目前开启了好友白名单模式 请在网页端生成 6 位绑定暗号发「绑定 XXXXXX」给我，或让管理员在后台批准就能聊啦",
                        reply_msg_id=qq_msg_id,
                        msg_seq=1,
                    )
                # ACCOUNT_BLACKLISTED -> strictly silent drop (0 LLM cost, 0 QQ reply)
                return
            if exc.status_code == 429:
                if detail.get("should_send_soft_notice"):
                    await self.send_c2c_text(
                        user_openid=user_openid,
                        text="歇会儿歇会儿 打字手都酸了 过一分钟再找我唠",
                        reply_msg_id=qq_msg_id,
                        msg_seq=1,
                    )
                return
            raise

        # Subscribe to TurnStreamHub and deliver each sanitized bubble (1..3) as it completes!
        seq_counter = 1
        async for sse_chunk in stream_hub.subscribe(turn.id, last_event_id=0):
            ev_name = ""
            ev_payload = ""
            for line in sse_chunk.splitlines():
                if line.startswith("event:"):
                    ev_name = line[6:].strip()
                elif line.startswith("data:"):
                    ev_payload = line[5:].strip()

            if ev_name == "bubble.completed" and ev_payload and seq_counter <= 5:
                parsed = json.loads(ev_payload)
                msg_obj = parsed.get("message") or {}
                bubble_text = str(msg_obj.get("content_text") or "").strip()
                if bubble_text and seq_counter <= 3:
                    await self.send_c2c_text(
                        user_openid=user_openid,
                        text=bubble_text,
                        reply_msg_id=qq_msg_id,
                        msg_seq=seq_counter,
                    )
                    seq_counter += 1
                for part in (msg_obj.get("parts") or []):
                    if seq_counter > 5:
                        break
                    if isinstance(part, dict) and part.get("type") == "image" and part.get("url"):
                        await asyncio.sleep(0.35)
                        await self.send_c2c_image(
                            user_openid=user_openid,
                            local_image_url=str(part["url"]),
                            source_url=str(part.get("source_url") or "") or None,
                            reply_msg_id=qq_msg_id,
                            msg_seq=seq_counter,
                        )
                        seq_counter += 1
            elif ev_name == "turn.failed" and seq_counter == 1:
                await self.send_c2c_text(
                    user_openid=user_openid,
                    text="哎呀刚才网抽风卡了一下 你再说一遍我马上接",
                    reply_msg_id=qq_msg_id,
                    msg_seq=1,
                )
                seq_counter += 1

    async def _resolve_or_create_qq_group_account(self, group_openid: str) -> tuple[str, str]:
        """Create/load an isolated room-level Account + Conversation for a QQ Group (never mixes with DMs)."""
        from sqlalchemy import select

        async with SessionLocal() as db:
            binding = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.platform == "qq_group",
                        ChannelBinding.app_id == self.app_id,
                        ChannelBinding.external_user_id == group_openid,
                    )
                )
            ).scalar_one_or_none()
            if binding is not None:
                return binding.account_id, binding.id

            short_tag = group_openid.replace("-", "").lower()[:8]
            uname = f"qq_group_{short_tag}"
            existing_acc = (
                await db.execute(select(Account).where(Account.username == uname))
            ).scalar_one_or_none()
            if existing_acc is not None:
                uname = f"qq_group_{short_tag}_{secrets.token_hex(2)}"

            acc = Account(
                username=uname,
                password_hash=hash_password(secrets.token_urlsafe(24)),
                display_name=f"QQ群_{short_tag[:4]}",
                role="group",
                timezone="Asia/Shanghai",
                quiet_hours_json={"start": "22:30", "end": "08:30"},
                global_mute=True,
                is_active=True,
            )
            db.add(acc)
            await db.flush()

            binding = ChannelBinding(
                account_id=acc.id,
                agent_id=self.agent_id,
                platform="qq_group",
                app_id=self.app_id,
                external_user_id=group_openid,
                is_active=True,
            )
            db.add(binding)
            await db.commit()
            await db.refresh(acc)
            await db.refresh(binding)

            _ag, _conv, rel = await dialogue_service.get_or_create_conversation(db, acc, self.agent_id)
            rel.stage = "friend"
            rel.familiarity = 50
            rel.proactive_enabled = False
            rel.light_care_enabled = False
            await db.commit()
            return acc.id, binding.id

    async def _resolve_group_speaker_label(
        self, member_openid: str, member_nickname: str | None = None
    ) -> str:
        from sqlalchemy import select

        clean_nick = (member_nickname or "").strip()[:24]
        if clean_nick:
            return clean_nick
        if not member_openid:
            return "群友"
        async with SessionLocal() as db:
            binding = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.platform == "qq_official",
                        ChannelBinding.app_id == self.app_id,
                        ChannelBinding.external_user_id == member_openid,
                        ChannelBinding.is_active.is_(True),
                    )
                )
            ).scalars().first()
            if binding is not None:
                acc = (
                    await db.execute(select(Account).where(Account.id == binding.account_id))
                ).scalar_one_or_none()
                if acc is not None:
                    return acc.display_name or f"@{acc.username}"
        return f"群友_{member_openid[:4]}"

    async def _try_consume_group_activation_code(
        self, group_openid: str, content: str, qq_msg_id: str
    ) -> bool:
        m = _GROUP_ACTIVATE_RE.match(content.strip())
        if not m:
            return False

        code = m.group(1)
        pending = self._group_codes.get(code)
        if pending is None or time.monotonic() > pending.expires_mono:
            self._group_codes.pop(code, None)
            await self.send_group_text(
                group_openid=group_openid,
                text="这个群激活码好像过期或输错啦 让管理员去后台重新生成一下就行",
                reply_msg_id=qq_msg_id,
                msg_seq=1,
            )
            return True

        from sqlalchemy import select

        self._group_codes.pop(code, None)
        group_acc_id, _ = await self._resolve_or_create_qq_group_account(group_openid)
        async with SessionLocal() as db:
            group_acc = (
                await db.execute(select(Account).where(Account.id == group_acc_id))
            ).scalar_one()
            if pending.label:
                group_acc.display_name = pending.label

            ap_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
            ).scalar_one_or_none()
            policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
            ov = dict((policies.get("overrides") or {}).get(group_acc_id) or {})
            ov["approved"] = True
            ov["blacklisted"] = False
            if pending.label:
                ov["note"] = pending.label
            policies["overrides"][group_acc_id] = ov
            if ap_row is None:
                db.add(SystemSetting(key="access_policies", value_json=policies, updated_at=utc_now()))
            else:
                ap_row.value_json = policies
                ap_row.updated_at = utc_now()
            await db.commit()

        await self.send_group_text(
            group_openid=group_openid,
            text="暗号对上啦 这个群已解锁聊天权限 以后大家想聊新鲜事或者吐槽直接艾特我就行",
            reply_msg_id=qq_msg_id,
            msg_seq=1,
        )
        return True

    def _is_bot_mentioned_in_group_msg(self, data: dict[str, Any], raw_content: str) -> bool:
        """Detect whether a GROUP_MESSAGE_CREATE event explicitly @-mentions this bot."""
        bot_id = str(self.bot_id or "").strip()
        bot_name = str(self.bot_username or "林知夏").strip()
        mentions = data.get("mentions") or []
        for m in mentions:
            if not isinstance(m, dict):
                continue
            if m.get("bot") is True:
                if not bot_id or not m.get("id") or str(m.get("id")) == bot_id:
                    return True
            if bot_id and str(m.get("id") or "") == bot_id:
                return True
            m_name = str(m.get("username") or m.get("member_nickname") or "").strip()
            if bot_name and m_name == bot_name:
                return True
        if bot_id and (f"<@!{bot_id}>" in raw_content or f"<@{bot_id}>" in raw_content):
            return True
        if bot_name and f"@{bot_name}" in raw_content:
            return True
        return False

    async def _find_existing_qq_group_account(self, group_openid: str) -> str | None:
        from sqlalchemy import select

        async with SessionLocal() as db:
            binding = (
                await db.execute(
                    select(ChannelBinding).where(
                        ChannelBinding.platform == "qq_group",
                        ChannelBinding.app_id == self.app_id,
                        ChannelBinding.external_user_id == group_openid,
                        ChannelBinding.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            return binding.account_id if binding is not None else None

    async def _handle_group_at_message(
        self, data: dict[str, Any], is_full_group_event: bool = False
    ) -> None:
        qq_msg_id = str(data.get("id") or "")
        group_openid = str(data.get("group_openid") or data.get("group_id") or "")
        author = data.get("author") or {}
        if author.get("bot") is True:
            return
        member_openid = str(author.get("member_openid") or author.get("id") or "")
        member_nickname = str(author.get("member_nickname") or author.get("username") or "").strip() or None
        raw_content = str(data.get("content") or "")

        if not group_openid or not qq_msg_id:
            return
        self._recent_group_msg[group_openid] = (qq_msg_id, time.monotonic(), 8)

        if is_full_group_event and not self._is_bot_mentioned_in_group_msg(data, raw_content):
            ambient_text = _AT_TAG_RE.sub("", raw_content).strip()
            has_img = any(
                isinstance(a, dict)
                and (
                    str(a.get("content_type") or "").lower().startswith("image/")
                    or str(a.get("filename") or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
                )
                for a in (data.get("attachments") or [])
            )
            if has_img:
                ambient_text = f"{ambient_text} [图片]".strip() if ambient_text else "[发了一张图片]"

            recorded = False
            if ambient_text:
                existing_group_acc_id = await self._find_existing_qq_group_account(group_openid)
                if existing_group_acc_id:
                    speaker_label = await self._resolve_group_speaker_label(
                        member_openid, member_nickname=member_nickname
                    )
                    recorded = await dialogue_service.record_ambient_group_message(
                        account_id=existing_group_acc_id,
                        agent_id=self.agent_id,
                        speaker_label=speaker_label,
                        content_text=ambient_text,
                        qq_msg_id=qq_msg_id,
                    )
            logger.info(
                "QQ GROUP_MESSAGE_CREATE (ambient recorded=%s) group=%s.. nick=%r text=%r",
                recorded,
                group_openid[:8],
                member_nickname or member_openid[:4],
                ambient_text[:50],
            )
            return

        # Strip <@!bot_id> / leading @林知夏 mention tags cleanly
        content = _AT_TAG_RE.sub("", raw_content).strip()
        bot_name = str(self.bot_username or "林知夏").strip()
        if bot_name and content.startswith(f"@{bot_name}"):
            content = content[len(bot_name) + 1 :].strip()

        image_urls = await self._extract_qq_image_urls(data)
        logger.info(
            "QQ %s received group=%s.. member=%s(%s..) text=%r images=%d",
            "GROUP_MSG(@)" if is_full_group_event else "GROUP_AT",
            group_openid[:8],
            member_nickname or "?",
            member_openid[:8],
            content[:60],
            len(image_urls),
        )
        if not content and not image_urls:
            await self.send_group_text(
                group_openid=group_openid,
                text="光艾特我又不说话 是想看我冒个泡吗 👀",
                reply_msg_id=qq_msg_id,
                msg_seq=1,
            )
            return

        # 1. Check 6-digit Group Activation Code BEFORE access policy check!
        if content and await self._try_consume_group_activation_code(group_openid, content, qq_msg_id):
            return

        from sqlalchemy import select

        group_acc_id, _ = await self._resolve_or_create_qq_group_account(group_openid)
        speaker_label = await self._resolve_group_speaker_label(member_openid, member_nickname=member_nickname)
        tagged_input = f"[{speaker_label}]: {content}" if content else f"[{speaker_label}] 发来一张图片"

        try:
            async with SessionLocal() as db:
                group_acc = (
                    await db.execute(select(Account).where(Account.id == group_acc_id))
                ).scalar_one()
                turn, _user_msg = await dialogue_service.submit_turn(
                    db=db,
                    account=group_acc,
                    agent_id=self.agent_id,
                    client_msg_id=f"qqg:{qq_msg_id}",
                    user_text=tagged_input,
                    source_channel="qq_group",
                    image_urls=image_urls,
                )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            err_code = str(detail.get("code") or "")
            if exc.status_code == 403:
                if err_code == "GROUP_NOT_ACTIVATED" and self._should_send_unapproved_notice(
                    f"group:{group_openid}"
                ):
                    await self.send_group_text(
                        group_openid=group_openid,
                        text="这个群还没解锁聊天权限呢 请管理员去后台生成 6 位群激活码 艾特我发「激活 XXXXXX」就能开聊啦",
                        reply_msg_id=qq_msg_id,
                        msg_seq=1,
                    )
                # ACCOUNT_BLACKLISTED -> strictly silent drop (0 LLM cost, 0 QQ reply)
                return
            if exc.status_code == 429:
                if detail.get("should_send_soft_notice"):
                    await self.send_group_text(
                        group_openid=group_openid,
                        text="你们艾特太猛啦 我cpu要冒烟了 歇会儿再接茬",
                        reply_msg_id=qq_msg_id,
                        msg_seq=1,
                    )
                return
            raise

        seq_counter = 1
        async for sse_chunk in stream_hub.subscribe(turn.id, last_event_id=0):
            ev_name = ""
            ev_payload = ""
            for line in sse_chunk.splitlines():
                if line.startswith("event:"):
                    ev_name = line[6:].strip()
                elif line.startswith("data:"):
                    ev_payload = line[5:].strip()

            # Allow up to 3 text bubbles + up to 2 rich-media image bubbles (within Tencent's 5 passive reply cap)
            if ev_name == "bubble.completed" and ev_payload and seq_counter <= 5:
                parsed = json.loads(ev_payload)
                msg_obj = parsed.get("message") or {}
                bubble_text = str(msg_obj.get("content_text") or "").strip()
                if bubble_text and seq_counter <= 3:
                    await self.send_group_text(
                        group_openid=group_openid,
                        text=bubble_text,
                        reply_msg_id=qq_msg_id,
                        msg_seq=seq_counter,
                    )
                    seq_counter += 1
                for part in (msg_obj.get("parts") or []):
                    if seq_counter > 5:
                        break
                    if isinstance(part, dict) and part.get("type") == "image" and part.get("url"):
                        await asyncio.sleep(0.35)
                        await self.send_group_image(
                            group_openid=group_openid,
                            local_image_url=str(part["url"]),
                            source_url=str(part.get("source_url") or "") or None,
                            reply_msg_id=qq_msg_id,
                            msg_seq=seq_counter,
                        )
                        seq_counter += 1
            elif ev_name == "turn.failed" and seq_counter == 1:
                await self.send_group_text(
                    group_openid=group_openid,
                    text="哎呀刚才网抽风卡了一下 你们再艾特我一次我马上接",
                    reply_msg_id=qq_msg_id,
                    msg_seq=1,
                )
                seq_counter += 1

    async def _handle_group_add_robot(self, data: dict[str, Any]) -> None:
        from sqlalchemy import select

        group_openid = str(data.get("group_openid") or "")
        event_id = str(data.get("id") or "")
        if not group_openid:
            return
        group_acc_id, _ = await self._resolve_or_create_qq_group_account(group_openid)
        async with SessionLocal() as db:
            ap_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
            ).scalar_one_or_none()
            policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
            ov = (policies.get("overrides") or {}).get(group_acc_id) or {}
            need_act = policies["require_group_activation"] and not bool(ov.get("approved"))

        greeting = (
            "嗨 我是林知夏 这个群还没解锁聊天权限 请管理员去后台生成 6 位群激活码 艾特我发「激活 XXXXXX」就能开聊啦"
            if need_act
            else "嗨 大家好呀 我是林知夏 群里想聊新鲜事或者吐槽直接艾特我就行"
        )
        await self.send_group_text(
            group_openid=group_openid,
            text=greeting,
            event_id=event_id or None,
            msg_seq=1,
        )

    async def _handle_friend_add(self, data: dict[str, Any]) -> None:
        author = data.get("author") or {}
        user_openid = str(
            data.get("openid") or author.get("user_openid") or author.get("id") or ""
        )
        event_id = str(data.get("id") or "")
        if not user_openid:
            return
        await self._resolve_or_create_qq_account(user_openid)
        await self.send_c2c_text(
            user_openid=user_openid,
            text="嗨 加上好友啦 我是林知夏 平时瞎逛看到好玩的或者你有啥想吐槽的随时找我唠",
            event_id=event_id or None,
            msg_seq=1,
        )

    async def _handle_proactive_permission_toggle(self, ev_type: str, data: dict[str, Any]) -> None:
        from sqlalchemy import select

        author = data.get("author") or {}
        user_openid = str(
            data.get("openid") or author.get("user_openid") or author.get("id") or ""
        )
        if not user_openid:
            return
        account_id, _ = await self._resolve_or_create_qq_account(user_openid)
        async with SessionLocal() as db:
            rel = (
                await db.execute(
                    select(RelationshipState).where(
                        RelationshipState.account_id == account_id,
                        RelationshipState.agent_id == self.agent_id,
                    )
                )
            ).scalar_one_or_none()
            if rel:
                if ev_type == "C2C_MSG_REJECT":
                    rel.proactive_enabled = False
                    rel.mute_note = "用户在 QQ 设置里关闭了接收主动消息"
                else:
                    rel.proactive_enabled = True
                    rel.mute_note = None
                rel.updated_at = utc_now()
                await db.commit()

    async def send_proactive_message_to_account(
        self,
        db: Any,
        account_id: str,
        text: str,
        reason_tag: str = "surf_share",
    ) -> dict[str, Any]:
        """Send a window-free proactive QQ message AND persist it into the single Conversation (anti-Aurabot #446)."""
        from sqlalchemy import select

        glob_row = (
            await db.execute(
                select(SystemSetting).where(SystemSetting.key == "proactive_global_enabled")
            )
        ).scalar_one_or_none()
        if glob_row is not None and not bool(glob_row.value_json):
            return {"ok": False, "status": "suppressed", "reason": "PROACTIVE_GLOBAL_DISABLED"}

        acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
        if acc is None or acc.global_mute:
            return {"ok": False, "status": "suppressed", "reason": "ACCOUNT_GLOBAL_MUTE"}

        rel = (
            await db.execute(
                select(RelationshipState).where(
                    RelationshipState.account_id == account_id,
                    RelationshipState.agent_id == self.agent_id,
                )
            )
        ).scalar_one_or_none()
        if rel and not rel.proactive_enabled and reason_tag != "explicit_reminder":
            return {"ok": False, "status": "suppressed", "reason": "CHARACTER_PROACTIVE_DISABLED"}
        if rel and reason_tag == "light_care" and not rel.light_care_enabled:
            return {"ok": False, "status": "suppressed", "reason": "LIGHT_CARE_DISABLED"}

        binding = (
            await db.execute(
                select(ChannelBinding)
                .where(
                    ChannelBinding.account_id == account_id,
                    ChannelBinding.agent_id == self.agent_id,
                    ChannelBinding.platform == "qq_official",
                    ChannelBinding.is_active.is_(True),
                )
                .order_by(ChannelBinding.created_at.desc())
            )
        ).scalars().first()
        if binding is None:
            return {"ok": False, "status": "no_binding", "reason": "该账号尚未绑定 QQ 好友"}

        # Send pure proactive C2C message (NO reply_msg_id!)
        send_res = await self.send_c2c_text(
            user_openid=binding.external_user_id,
            text=text,
            reply_msg_id=None,
            msg_seq=1,
        )

        delivery_status = str(send_res.get("status", "failed"))
        delivery = OutboxDelivery(
            dedupe_key=f"proactive:{uuid.uuid4().hex}",
            account_id=account_id,
            agent_id=self.agent_id,
            channel_binding_id=binding.id,
            reason_tag=reason_tag,
            source_ids_json=[],
            channel="qq_official",
            content_text=text,
            status="accepted" if delivery_status.startswith("accepted") else delivery_status,
            error_code=send_res.get("error_code"),
        )
        db.add(delivery)

        # Persist into the user's unique continuous conversation so follow-up replies have full context!
        if delivery_status.startswith("accepted"):
            _ag, conv, _r = await dialogue_service.get_or_create_conversation(db, acc, self.agent_id)
            seq = conv.next_seq
            conv.next_seq = seq + 1
            conv.last_message_at = utc_now()
            conv.last_message_preview = text[:120]
            db.add(
                Message(
                    conversation_id=conv.id,
                    turn_id=None,
                    seq=seq,
                    role="assistant",
                    source_channel="proactive",
                    content_text=text,
                    parts_json=[{"type": "text", "text": text}],
                    emotion_tags=[],
                )
            )
            if rel:
                rel.unanswered_proactive_count += 1
                rel.last_proactive_at = utc_now()

        await db.commit()
        return {
            "ok": delivery_status.startswith("accepted"),
            "used_reply_window": False,
            **send_res,
        }

    async def send_proactive_message_to_group(
        self,
        db: Any,
        account_id: str,
        text: str,
        reason_tag: str = "group_proactive",
    ) -> dict[str, Any]:
        """Send a proactive message to an activated QQ group and persist it into the group's Conversation."""
        from sqlalchemy import select

        from app.core.rate_limit import get_entity_override

        acc = (await db.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
        if acc is None or acc.role != "group":
            return {"ok": False, "status": "not_found", "reason": "未找到对应的 QQ 群账号"}

        ap_row = (
            await db.execute(select(SystemSetting).where(SystemSetting.key == "access_policies"))
        ).scalar_one_or_none()
        policies = normalize_access_policies(ap_row.value_json if ap_row else DEFAULT_ACCESS_POLICIES)
        ov = get_entity_override(policies, account_id)
        if ov["blacklisted"]:
            return {"ok": False, "status": "suppressed", "reason": "该群已被拉黑，禁止发送消息"}
        if policies["require_group_activation"] and not ov["approved"]:
            return {"ok": False, "status": "suppressed", "reason": "该群尚未激活授权"}

        binding = (
            await db.execute(
                select(ChannelBinding)
                .where(
                    ChannelBinding.account_id == account_id,
                    ChannelBinding.agent_id == self.agent_id,
                    ChannelBinding.platform == "qq_group",
                    ChannelBinding.is_active.is_(True),
                )
                .order_by(ChannelBinding.created_at.desc())
            )
        ).scalars().first()
        if binding is None:
            return {"ok": False, "status": "no_binding", "reason": "未找到该群的 QQ 渠道绑定"}

        # Check if this group has a recent (< 4.5 min) @ mention msg_id we can reuse
        # (avoids Tencent 40034105 group-proactive restriction on personal-verified bots!)
        use_reply_id: str | None = None
        use_seq = 1
        rec = self._recent_group_msg.get(binding.external_user_id)
        if rec and (time.monotonic() - rec[1]) < 270.0:
            use_reply_id = rec[0]
            use_seq = rec[2]
            self._recent_group_msg[binding.external_user_id] = (rec[0], rec[1], rec[2] + 1)
        else:
            from app.models.entities import Turn

            recent_turn = (
                await db.execute(
                    select(Turn)
                    .where(
                        Turn.account_id == account_id,
                        Turn.client_msg_id.like("qqg:%"),
                    )
                    .order_by(Turn.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if recent_turn is not None:
                age_sec = (utc_now() - ensure_utc(recent_turn.created_at)).total_seconds()
                if 0 <= age_sec < 270.0:
                    use_reply_id = recent_turn.client_msg_id[4:]
                    use_seq = 10
                    self._recent_group_msg[binding.external_user_id] = (
                        use_reply_id,
                        time.monotonic() - age_sec,
                        11,
                    )

        send_res = await self.send_group_text(
            group_openid=binding.external_user_id,
            text=text,
            reply_msg_id=use_reply_id,
            msg_seq=use_seq,
        )
        delivery_status = str(send_res.get("status", "failed"))
        if not delivery_status.startswith("accepted") and str(send_res.get("error_code")) == "40034105":
            send_res["message"] = (
                "腾讯个人认证机器人暂无「群无触发主动消息」权限（40034105）。"
                "请先在群里 @林知夏 随便说一句，4.5 分钟内再点本按钮即可自动走被动追发通道发进群！"
            )
        delivery = OutboxDelivery(
            dedupe_key=f"group_proactive:{uuid.uuid4().hex}",
            account_id=account_id,
            agent_id=self.agent_id,
            channel_binding_id=binding.id,
            reason_tag=reason_tag,
            source_ids_json=[],
            channel="qq_group",
            content_text=text,
            status="accepted" if delivery_status.startswith("accepted") else delivery_status,
            error_code=send_res.get("error_code"),
        )
        db.add(delivery)

        if delivery_status.startswith("accepted"):
            _ag, conv, _r = await dialogue_service.get_or_create_conversation(db, acc, self.agent_id)
            seq = conv.next_seq
            conv.next_seq = seq + 1
            conv.last_message_at = utc_now()
            conv.last_message_preview = text[:120]
            db.add(
                Message(
                    conversation_id=conv.id,
                    turn_id=None,
                    seq=seq,
                    role="assistant",
                    source_channel="proactive",
                    content_text=text,
                    parts_json=[{"type": "text", "text": text}],
                    emotion_tags=[],
                )
            )

        await db.commit()
        return {
            "ok": delivery_status.startswith("accepted"),
            "used_reply_window": False,
            **send_res,
        }


qq_channel_service = QQOfficialChannelService(agent_id="zhixia")
