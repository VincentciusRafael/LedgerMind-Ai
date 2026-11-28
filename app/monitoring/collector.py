"""Real-time Agent Monitor telemetry collector and bounded SSE broadcaster."""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any

from app.schemas.api import MonitorTimelineEvent


class MonitorCollector:
    """Thread/async-safe in-memory telemetry buffer + non-blocking SSE fan-out."""

    def __init__(self, max_timeline_events: int = 200) -> None:
        self.timeline: deque[MonitorTimelineEvent] = deque(maxlen=max_timeline_events)
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._seq = 0
        self.active_run_id: uuid.UUID | None = None
        self.active_workflow: str | None = None
        self.active_state: str = "Idle"
        self.active_tool: str | None = None
        self.queue_depth: int = 0

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    async def broadcast_event(self, payload: dict[str, Any]) -> int:
        self._seq += 1
        event_id = str(self._seq)
        now = datetime.now(UTC)

        if payload.get("workflow_state"):
            self.active_state = str(payload["workflow_state"])
        if "tool_name" in payload:
            self.active_tool = payload["tool_name"]

        evt = MonitorTimelineEvent(
            event_id=event_id,
            timestamp=now,
            event_type=str(payload.get("event_type", "system.info")),
            run_id=payload.get("run_id"),
            workflow_state=payload.get("workflow_state"),
            tool_name=payload.get("tool_name"),
            message=str(payload.get("message", "")),
            severity=str(payload.get("severity", "INFO")),
        )
        self.timeline.appendleft(evt)

        wire_frame = {
            "id": event_id,
            "event": evt.event_type,
            "data": evt.model_dump(mode="json"),
        }

        delivered = 0
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(wire_frame)
                delivered += 1
            except (asyncio.QueueFull, RuntimeError):
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)
        return delivered

    def set_idle(self) -> None:
        self.active_run_id = None
        self.active_workflow = None
        self.active_state = "Idle"
        self.active_tool = None

    def get_recent_timeline(self, limit: int = 50) -> list[MonitorTimelineEvent]:
        return list(self.timeline)[:limit]
