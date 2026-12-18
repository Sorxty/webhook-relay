"""Aynı süreçteki WebSocket abonelerine canlı yayın yapan bellek içi hub."""

import asyncio
from typing import Any

from fastapi import WebSocket


class LiveHub:
    """Slug bazında WebSocket bağlantılarını tutar ve mesajları yayınlar."""

    def __init__(self) -> None:
        """Boş bağlantı tablosuyla hub oluşturur."""
        self._connections: dict[str, set[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, slug: str, websocket: WebSocket) -> None:
        """WebSocket bağlantısını ilgili kutuya ekler."""
        async with self._lock:
            self._connections.setdefault(slug, set()).add(websocket)

    async def unsubscribe(self, slug: str, websocket: WebSocket) -> None:
        """WebSocket bağlantısını kutu aboneliklerinden çıkarır."""
        async with self._lock:
            sockets = self._connections.get(slug)
            if sockets is not None:
                sockets.discard(websocket)
                if not sockets:
                    self._connections.pop(slug, None)

    async def publish(self, slug: str, message: dict[str, Any]) -> None:
        """Mesajı kutunun tüm abonelerine gönderir; kopuk bağlantıları temizler."""
        async with self._lock:
            targets = list(self._connections.get(slug, set()))
        if not targets:
            return
        results = await asyncio.gather(
            *(socket.send_json(message) for socket in targets), return_exceptions=True
        )
        for socket, result in zip(targets, results):
            if isinstance(result, Exception):
                await self.unsubscribe(slug, socket)


hub = LiveHub()
