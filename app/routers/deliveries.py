"""İletim listesi, replay ve elle tekrar deneme endpointleri."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models import CapturedRequest
from app.schemas import DeliveryOut, DeliveryPage
from app.services import deliveries as delivery_service

router = APIRouter(prefix="/api", tags=["deliveries"])


@router.post("/requests/{request_id}/replay", response_model=DeliveryOut, status_code=201)
async def replay_request(
    request_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> DeliveryOut:
    """Yakalanan bir isteği hedefine yeniden iletmek üzere kuyruğa ekler."""
    try:
        delivery = await delivery_service.replay_request(session, request_id)
    except delivery_service.RequestNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except delivery_service.NoDestinationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    out = DeliveryOut.model_validate(delivery)
    request = await session.get(CapturedRequest, request_id)
    out.request_method = request.method if request is not None else None
    return out


@router.get("/deliveries", response_model=DeliveryPage)
async def list_deliveries(
    status: str | None = Query(default=None),
    inbox_slug: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> DeliveryPage:
    """İletimleri durum ve kutu filtresiyle sayfalı listeler."""
    items, total = await delivery_service.list_deliveries(
        session, status=status, inbox_slug=inbox_slug, limit=limit, offset=offset
    )
    return DeliveryPage(
        items=[DeliveryOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/deliveries/{delivery_id}/retry-now", response_model=DeliveryOut)
async def retry_delivery_now(
    delivery_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> DeliveryOut:
    """Dead-letter durumundaki bir iletimi hemen denemek üzere kuyruğa alır."""
    try:
        delivery = await delivery_service.retry_now(session, delivery_id)
    except delivery_service.DeliveryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except delivery_service.DeliveryNotRetryableError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    out = DeliveryOut.model_validate(delivery)
    request = await session.get(CapturedRequest, delivery.request_id)
    out.request_method = request.method if request is not None else None
    return out
