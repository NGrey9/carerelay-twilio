"""Real-time WebSocket broadcast hub for the Live Operator Dashboard."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import WebSocket


class DashboardHub:
    """Tracks connected dashboard WebSocket clients and broadcasts live call telemetry."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast a structured JSON telemetry event to all connected dashboards."""
        async with self._lock:
            targets = list(self._connections)
        if not targets:
            return

        payload = {"type": event_type, "data": data}
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)

        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)
