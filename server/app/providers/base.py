from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(slots=True)
class StreamPiece:
    delta: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    ttft_ms: int | None = None


@dataclass(slots=True)
class ModelProbeResult:
    ok: bool
    provider: str
    configured_model: str
    available_models: list[str] = field(default_factory=list)
    message: str = ""


class ChatModelProvider(Protocol):
    provider_name: str

    async def probe(self, model_id: str) -> ModelProbeResult: ...

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        model_id: str,
        temperature: float = 0.82,
    ) -> AsyncIterator[StreamPiece]: ...
