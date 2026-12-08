from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from app.providers.base import ModelProbeResult, StreamPiece


class DeterministicMockProvider:
    """Zero-network streaming mock provider for pytest and offline local fallback."""

    provider_name = "mock"

    def __init__(self, chunk_delay_sec: float = 0.015) -> None:
        self.chunk_delay_sec = chunk_delay_sec

    async def probe(self, model_id: str = "mock-zhixia-v1") -> ModelProbeResult:
        return ModelProbeResult(
            ok=True,
            provider=self.provider_name,
            configured_model=model_id,
            available_models=["mock-zhixia-v1"],
            message="离线确定性模拟引擎已就绪",
        )

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        model_id: str = "mock-zhixia-v1",
        temperature: float = 0.8,
    ) -> AsyncIterator[StreamPiece]:
        last_user = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        sys_prompt = next((m["content"] for m in messages if m.get("role") == "system"), "")

        if "苏州" in last_user and ("常州" in last_user or "不对" in last_user or "嘴瓢" in last_user):
            reply = "哦。苏州上班不是常州，记错了 (；′⌒`)"
        elif "先别" in last_user and ("找我" in last_user or "发" in last_user):
            reply = "哦。。。那你忙吧（自闭去了）"
        elif "特别状态提示" in sys_prompt and "假装自闭中" in sys_prompt:
            reply = "哼，不是说忙嘛 || 我自闭了，勿扰（除非哄两句）"
        elif "八千" in last_user or "微单" in last_user or "想买" in last_user:
            reply = "等会儿，不是八千块不八千块的 || 周末？天天？早起？你自己信吗"
        elif "日志" in last_user or "累" in last_user or "烦" in last_user:
            if "acquaintance" in sys_prompt:
                reply = "盯这么久眼睛早看花了，先合上电脑歇会儿吧"
            else:
                reply = "死盯这么久脑子早木了，越看越漏 || 先不管了 聊个屁工作"
        elif "看啥" in last_user or "在干嘛" in last_user:
            if "今天还没记新的冲浪随笔" in sys_prompt:
                reply = "刚泡了杯水在桌面瞎逛呢 || 还没刷到啥特别有意思的帖子，你今天忙啥呢"
            else:
                reply = "看人修一台八十年代的老收音机 || 修到最后又把那个发涩的旧旋钮装回去了。。。这话太戳我了"
        else:
            reply = f"收到啦，刚听你说「{last_user[:18]}」 || 咱慢慢聊呗"

        step = 6
        first = True
        for i in range(0, len(reply), step):
            piece = reply[i : i + step]
            await asyncio.sleep(self.chunk_delay_sec)
            yield StreamPiece(delta=piece, ttft_ms=18 if first else None)
            first = False

        yield StreamPiece(
            delta="",
            input_tokens=max(32, sum(len(m.get("content", "")) for m in messages) // 2),
            output_tokens=max(8, len(reply) // 2),
        )
