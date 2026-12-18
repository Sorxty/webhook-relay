"""Inbox ve yakalanan istek yönetimi için REST endpointleri."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models import CapturedRequest
from app.schemas import (
    CapturedRequestOut,
    CapturedRequestPage,
    DeliverySummary,
    InboxCreate,
    InboxDetail,
    InboxOut,
    InboxUpdate,
)
from app.services import capture as capture_service
from app.services import inboxes as inbox_service

router = APIRouter(prefix="/api/inboxes", tags=["inboxes"])


@router.post("", response_model=InboxDetail, status_code=201)
async def create_inbox(
    payload: InboxCreate, session: AsyncSession = Depends(get_session)
) -> InboxDetail:
    """Yeni bir kutu oluşturur."""
    inbox = await inbox_service.create_inbox(
        session,
        name=payload.name,
        destination_url=payload.destination_url,
        secret=payload.secret,
        expires_at=payload.expires_at,
    )
    return InboxDetail.model_validate(inbox)


@router.get("", response_model=list[InboxOut])
async def list_inboxes(session: AsyncSession = Depends(get_session)) -> list[InboxOut]:
    """Tüm kutuları listeler."""
    inboxes = await inbox_service.list_inboxes(session)
    return [InboxOut.model_validate(inbox) for inbox in inboxes]


@router.get("/{slug}", response_model=InboxDetail)
async def get_inbox(slug: str, session: AsyncSession = Depends(get_session)) -> InboxDetail:
    """Slug ile kutu detayını döndürür."""
    inbox = await inbox_service.get_inbox_by_slug(session, slug)
    if inbox is None:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")
    return InboxDetail.model_validate(inbox)


@router.patch("/id/{inbox_id}", response_model=InboxDetail)
async def update_inbox(
    inbox_id: uuid.UUID, payload: InboxUpdate, session: AsyncSession = Depends(get_session)
) -> InboxDetail:
    """Kutunun ad, hedef, secret, aktiflik veya son kullanma alanlarını günceller."""
    fields = payload.model_fields_set
    inbox = await inbox_service.update_inbox(
        session,
        inbox_id,
        name=payload.name,
        destination_url=payload.destination_url,
        secret=payload.secret,
        active=payload.active,
        expires_at=payload.expires_at,
        update_destination_url="destination_url" in fields,
        update_expires_at="expires_at" in fields,
    )
    if inbox is None:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")
    return InboxDetail.model_validate(inbox)


@router.delete("/id/{inbox_id}", status_code=204)
async def delete_inbox(
    inbox_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Response:
    """Kutuyu ve bağlı kayıtlarını siler."""
    deleted = await inbox_service.delete_inbox(session, inbox_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")
    return Response(status_code=204)


def _to_request_out(item: CapturedRequest) -> CapturedRequestOut:
    """Yakalanan isteği en güncel iletim özetiyle birlikte şemaya dönüştürür."""
    out = CapturedRequestOut.model_validate(item)
    if item.deliveries:
        latest = max(item.deliveries, key=lambda delivery: delivery.created_at)
        out.delivery = DeliverySummary.model_validate(latest)
    return out


@router.get("/{slug}/requests", response_model=CapturedRequestPage)
async def list_requests(
    slug: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> CapturedRequestPage:
    """Kutudaki yakalanan istekleri sayfalı olarak döndürür."""
    inbox = await inbox_service.get_inbox_by_slug(session, slug)
    if inbox is None:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")
    items, total = await capture_service.list_captured_requests(
        session, inbox.id, limit=limit, offset=offset
    )
    return CapturedRequestPage(
        items=[_to_request_out(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.delete("/{slug}/requests")
async def clear_requests(slug: str, session: AsyncSession = Depends(get_session)) -> dict[str, int]:
    """Kutudaki tüm yakalanan istekleri temizler."""
    inbox = await inbox_service.get_inbox_by_slug(session, slug)
    if inbox is None:
        raise HTTPException(status_code=404, detail="Kutu bulunamadı")
    deleted = await capture_service.clear_captured_requests(session, inbox.id)
    return {"deleted": deleted}
