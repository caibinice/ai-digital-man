from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class StreamEvent:
    id: int
    event: str
    data: dict[str, Any]

    def to_sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False)
        return f"id: {self.id}\nevent: {self.event}\ndata: {payload}\n\n"


@dataclass
class _TurnBuffer:
    events: list[StreamEvent] = field(default_factory=list)
    done: bool = False
    finished_at: float | None = None
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)


class TurnStreamHub:
    """In-process SSE event hub with ordered replay support for Last-Event-ID."""

    def __init__(self) -> None:
        self._buffers: dict[str, _TurnBuffer] = {}

    def ensure_turn(self, turn_id: str) -> None:
        self._cleanup_expired()
        if turn_id not in self._buffers:
            self._buffers[turn_id] = _TurnBuffer()

    async def publish(self, turn_id: str, event_name: str, data: dict[str, Any], terminal: bool = False) -> None:
        self.ensure_turn(turn_id)
        buf = self._buffers[turn_id]
        async with buf.cond:
            next_id = len(buf.events) + 1
            buf.events.append(StreamEvent(id=next_id, event=event_name, data=data))
            if terminal:
                buf.done = True
                buf.finished_at = time.monotonic()
            buf.cond.notify_all()

    def has_turn(self, turn_id: str) -> bool:
        return turn_id in self._buffers

    async def subscribe(self, turn_id: str, last_event_id: int = 0) -> AsyncIterator[str]:
        buf = self._buffers.get(turn_id)
        if buf is None:
            return

        cursor = max(0, last_event_id)
        while True:
            async with buf.cond:
                while cursor >= len(buf.events) and not buf.done:
                    try:
                        await asyncio.wait_for(buf.cond.wait(), timeout=15.0)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue

                pending = buf.events[cursor:]
                cursor = len(buf.events)
                is_done = buf.done

            for ev in pending:
                yield ev.to_sse()

            if is_done and cursor >= len(buf.events):
                break

    def _cleanup_expired(self) -> None:
        now = time.monotonic()
        stale = [
            tid
            for tid, b in self._buffers.items()
            if b.done and b.finished_at is not None and (now - b.finished_at) > 300.0
        ]
        for tid in stale:
            self._buffers.pop(tid, None)


stream_hub = TurnStreamHub()
