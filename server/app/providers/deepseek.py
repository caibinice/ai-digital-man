from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings
from app.providers.base import ModelProbeResult, StreamPiece

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ToolChatResult:
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    ttft_ms: int | None = None
    reasoning_content: str = ""


class DeepSeekProvider:
    provider_name = "deepseek"

    def __init__(self, base_url: str | None = None, api_key: str | None = None) -> None:
        self.base_url = (base_url or settings.deepseek_base_url).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.deepseek_api_key
        self._last_probe: ModelProbeResult | None = None

    @property
    def last_probe(self) -> ModelProbeResult | None:
        return self._last_probe

    async def probe(self, model_id: str | None = None) -> ModelProbeResult:
        target_model = model_id or settings.deepseek_model
        if not self.api_key:
            res = ModelProbeResult(
                ok=False,
                provider=self.provider_name,
                configured_model=target_model,
                message="未配置 DEEPSEEK_API_KEY，已自动回退至离线 Mock 模式",
            )
            self._last_probe = res
            return res

        try:
            async with httpx.AsyncClient(
                trust_env=False,
                timeout=httpx.Timeout(12.0, connect=6.0),
            ) as client:
                resp = await client.get(
                    f"{self.base_url}/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                if resp.status_code != 200:
                    res = ModelProbeResult(
                        ok=False,
                        provider=self.provider_name,
                        configured_model=target_model,
                        message=f"探测 /models 返回 HTTP {resp.status_code}: {resp.text[:160]}",
                    )
                    self._last_probe = res
                    return res

                payload = resp.json()
                models = [str(item.get("id")) for item in payload.get("data", []) if item.get("id")]
                if models and target_model not in models:
                    res = ModelProbeResult(
                        ok=False,
                        provider=self.provider_name,
                        configured_model=target_model,
                        available_models=models,
                        message=f"配置模型 '{target_model}' 不在账号可用列表中，可用模型：{', '.join(models)}",
                    )
                else:
                    res = ModelProbeResult(
                        ok=True,
                        provider=self.provider_name,
                        configured_model=target_model,
                        available_models=models,
                        message=f"DeepSeek 连通正常（当前模型：{target_model}）",
                    )
                self._last_probe = res
                return res
        except Exception as exc:
            res = ModelProbeResult(
                ok=False,
                provider=self.provider_name,
                configured_model=target_model,
                message=f"DeepSeek 连接异常：{exc}",
            )
            self._last_probe = res
            return res

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        model_id: str | None = None,
        temperature: float = 0.82,
        frequency_penalty: float = 0.35,
        presence_penalty: float = 0.25,
    ) -> AsyncIterator[StreamPiece]:
        target_model = model_id or settings.deepseek_model
        if not self.api_key:
            raise RuntimeError("DEEPSEEK_API_KEY 未配置")

        body: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 600,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if frequency_penalty:
            body["frequency_penalty"] = frequency_penalty
        if presence_penalty:
            body["presence_penalty"] = presence_penalty
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        started = time.perf_counter()
        first_token_seen = False

        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(60.0, connect=10.0),
        ) as client:
            for attempt in range(3):
                async with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=body,
                ) as resp:
                    if resp.status_code in (429, 502, 503, 504) and attempt < 2:
                        await resp.aread()
                        delay = 1.2 * (attempt + 1)
                        logger.warning(
                            "DeepSeek stream HTTP %s, retrying in %.1fs (attempt %d/3)...",
                            resp.status_code,
                            delay,
                            attempt + 1,
                        )
                        await asyncio.sleep(delay)
                        continue
                    if resp.status_code != 200:
                        err_bytes = await resp.aread()
                        err_text = err_bytes.decode("utf-8", errors="replace")[:300]
                        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {err_text}")

                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        usage = chunk.get("usage") or {}
                        in_tok = int(usage.get("prompt_tokens") or 0)
                        out_tok = int(usage.get("completion_tokens") or 0)

                        choices = chunk.get("choices") or []
                        delta_text = ""
                        if choices:
                            delta_obj = choices[0].get("delta") or {}
                            delta_text = str(delta_obj.get("content") or "")

                        ttft: int | None = None
                        if delta_text and not first_token_seen:
                            first_token_seen = True
                            ttft = int((time.perf_counter() - started) * 1000)

                        if delta_text or in_tok or out_tok:
                            yield StreamPiece(
                                delta=delta_text,
                                input_tokens=in_tok,
                                output_tokens=out_tok,
                                ttft_ms=ttft,
                            )
                    return

    async def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model_id: str | None = None,
        temperature: float = 0.82,
        max_tokens: int = 650,
        frequency_penalty: float = 0.35,
        presence_penalty: float = 0.25,
    ) -> ToolChatResult:
        """Function-calling chat completion with automatic HTTP 503/429/timeout retry."""
        target_model = model_id or settings.deepseek_model
        if not self.api_key:
            raise RuntimeError("DEEPSEEK_API_KEY 未配置")

        body: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if frequency_penalty:
            body["frequency_penalty"] = frequency_penalty
        if presence_penalty:
            body["presence_penalty"] = presence_penalty
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        started = time.perf_counter()

        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(45.0, connect=10.0),
        ) as client:
            last_err = ""
            for attempt in range(3):
                try:
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=body,
                    )
                    if resp.status_code in (429, 502, 503, 504) and attempt < 2:
                        last_err = f"DeepSeek HTTP {resp.status_code}: {resp.text[:220]}"
                        delay = 1.2 * (attempt + 1)
                        logger.warning(
                            "DeepSeek tool-chat HTTP %s, retrying in %.1fs (attempt %d/3)...",
                            resp.status_code,
                            delay,
                            attempt + 1,
                        )
                        await asyncio.sleep(delay)
                        continue
                    if resp.status_code != 200:
                        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {resp.text[:300]}")

                    data = resp.json()
                    usage = data.get("usage") or {}
                    choices = data.get("choices") or []
                    msg = (choices[0].get("message") or {}) if choices else {}
                    ttft_ms = int((time.perf_counter() - started) * 1000)
                    return ToolChatResult(
                        content=str(msg.get("content") or ""),
                        tool_calls=list(msg.get("tool_calls") or []),
                        input_tokens=int(usage.get("prompt_tokens") or 0),
                        output_tokens=int(usage.get("completion_tokens") or 0),
                        ttft_ms=ttft_ms,
                        reasoning_content=str(msg.get("reasoning_content") or ""),
                    )
                except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.RemoteProtocolError) as exc:
                    last_err = str(exc)
                    if attempt < 2:
                        await asyncio.sleep(1.2 * (attempt + 1))
                        continue
                    raise RuntimeError(f"DeepSeek 请求超时: {last_err}") from exc

            raise RuntimeError(last_err or "DeepSeek 服务暂时繁忙")
