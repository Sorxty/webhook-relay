"""Gelen webhook isteklerini karşılayan ANY /hook/{slug} endpointi."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.live import hub
from app.rate_limit import RateLimiter
from app.schemas import CapturedRequestOut, DeliverySummary, HookAccepted
from app.services import capture as capture_service
from app.services import inboxes as inbox_service

router = APIRouter(tags=["hooks"])
rate_limiter = RateLimiter(limit=get_settings().rate_limit_per_second)

HOOK_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]


def get_source_ip(request: Request) -> str:
    """İstemci IP'sini X-Forwarded-For başlığından veya bağlantıdan alır."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.api_route("/hook/{slug}", methods=HOOK_METHODS)
async def capture_hook(
    slug: str, request: Request, session: AsyncSession = Depends(get_session)
) -> HookAccepted:
    """Kutuya gelen her HTTP isteğini kaydeder ve 200 döner."""
    settings = get_settings()
    source_ip = get_source_ip(request)
    if not await rate_limiter.allow(source_ip):
        raise HTTPException(
            status_code=429, detail="Çok fazla istek", headers={"Retry-After": "1"}
        )

    inbox = await inbox_service.get_inbox_by_slug(session, slug)
    if inbox is None or not inbox.active:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")

    content_length: int | None = None
    raw_length = request.headers.get("content-length")
    if raw_length is not None:
        try:
            content_length = int(raw_length)
        except ValueError:
            content_length = None

    try:
        body = await capture_service.read_limited_body(
            request.stream(), content_length, settings.max_body_bytes
        )
        result = await capture_service.capture_request(
            session,
            inbox,
            method=request.method,
            headers=dict(request.headers),
            query=request.url.query,
            body=body,
            source_ip=source_ip,
            max_body_bytes=settings.max_body_bytes,
        )
    except capture_service.PayloadTooLargeError:
        raise HTTPException(status_code=413, detail="Gövde limiti aşıldı (1 MB)")
    except capture_service.InboxInactiveError:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")

    # Yeni kayıt için ilişkiyi lazy-load etmeden doğrudan şema oluştur.
    out = CapturedRequestOut.model_validate(result.request)
    if result.delivery is not None:
        out.delivery = DeliverySummary.model_validate(result.delivery)
    await hub.publish(slug, {"type": "request", "request": out.model_dump(mode="json")})

    return HookAccepted(
        request_id=result.request.id,
        delivery_id=result.delivery.id if result.delivery is not None else None,
    )
