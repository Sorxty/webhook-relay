"""Yeni yakalanan istekleri canlı ileten WebSocket endpointi."""

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.db import get_session_factory
from app.live import hub
from app.services import inboxes as inbox_service

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/inboxes/{slug}")
async def inbox_websocket(websocket: WebSocket, slug: str) -> None:
    """Kutunun yeni isteklerine abone olur ve gelen mesajları canlı gönderir."""
    await websocket.accept()
    async with get_session_factory()() as session:
        inbox = await inbox_service.get_inbox_by_slug(session, slug)
    if inbox is None:
        await websocket.send_json({"type": "error", "detail": "Kutu bulunamadı"})
        await websocket.close(code=4404)
        return

    await hub.subscribe(slug, websocket)
    try:
        await websocket.send_json({"type": "subscribed", "slug": slug})
        while True:
            message = await websocket.receive_text()
            if message == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unsubscribe(slug, websocket)
