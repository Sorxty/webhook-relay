"""İletim kuyruğu, imzalı webhook gönderimi, retry ve dead-letter iş mantığı."""

import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.logging_config import get_logger
from app.models import CapturedRequest, Delivery, DeliveryAttempt, Inbox
from app.services.capture import HOP_BY_HOP_HEADERS
from app.signatures import SIGNATURE_HEADER, build_signature_header

logger = get_logger()

# İlk denemeden sonraki bekleme süreleri (saniye): 5s, 30s, 2m, 10m, 1h, 6h, 24h
RETRY_DELAYS_SECONDS: tuple[int, ...] = (5, 30, 120, 600, 3600, 21600, 86400)
MAX_ATTEMPTS = len(RETRY_DELAYS_SECONDS) + 1  # toplam 8 deneme

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_SUCCEEDED = "succeeded"
STATUS_DEAD_LETTER = "dead_letter"

# İletilen istekte hedefe taşınmayacak header'lar
EXCLUDED_FORWARD_HEADERS = HOP_BY_HOP_HEADERS | {
    "host",
    "content-length",
    "accept-encoding",
    SIGNATURE_HEADER.lower(),
}


class DeliveryError(Exception):
    """İletim işlemlerinde oluşan hataların taban sınıfı."""


class RequestNotFoundError(DeliveryError):
    """İletim için istenen yakalanan istek bulunamadı."""


class NoDestinationError(DeliveryError):
    """Kutuda hedef adres tanımlı değil."""


class DeliveryNotFoundError(DeliveryError):
    """İletim kaydı bulunamadı."""


class DeliveryNotRetryableError(DeliveryError):
    """İletim dead_letter durumunda olmadığı için elle tekrar denenemez."""


def utcnow() -> datetime:
    """UTC saat dilimli şimdiki zamanı döndürür."""
    return datetime.now(timezone.utc)


def delay_after_attempt(attempt_number: int) -> int | None:
    """Başarısız denemeden sonra beklenecek saniyeyi; son denemede None döndürür."""
    if attempt_number >= MAX_ATTEMPTS:
        return None
    return RETRY_DELAYS_SECONDS[attempt_number - 1]


def classify_status(status_code: int) -> str:
    """HTTP durum kodunu 'success', 'permanent' veya 'transient' olarak sınıflandırır."""
    if 200 <= status_code < 300:
        return "success"
    if 400 <= status_code < 500:
        return "permanent"
    return "transient"


def build_outbound_headers(
    request_headers: dict[str, str], secret: str, body: bytes, timestamp: int
) -> dict[str, str]:
    """Hedefe gönderilecek header'ları ve imza header'ını üretir."""
    headers = {
        key: value
        for key, value in request_headers.items()
        if key.lower() not in EXCLUDED_FORWARD_HEADERS
    }
    _, signature_value = build_signature_header(secret, body, timestamp)
    headers[SIGNATURE_HEADER] = signature_value
    return headers


async def create_delivery(
    session: AsyncSession, request: CapturedRequest, inbox: Inbox, now: datetime | None = None
) -> Delivery:
    """İstek için hemen denenecek yeni bir iletim kaydı oluşturur."""
    if not inbox.destination_url:
        raise NoDestinationError("Kutuda destination_url tanımlı değil")
    current = now or utcnow()
    delivery = Delivery(
        request_id=request.id,
        inbox_id=inbox.id,
        destination_url=inbox.destination_url,
        status=STATUS_PENDING,
        attempts=0,
        next_attempt_at=current,
        created_at=current,
        updated_at=current,
    )
    session.add(delivery)
    await session.commit()
    await session.refresh(delivery)
    return delivery


async def replay_request(
    session: AsyncSession, request_id: uuid.UUID, now: datetime | None = None
) -> Delivery:
    """Yakalanan bir isteği yeniden iletmek üzere kuyruğa ekler."""
    request = await session.get(CapturedRequest, request_id)
    if request is None:
        raise RequestNotFoundError(f"İstek bulunamadı: {request_id}")
    inbox = await session.get(Inbox, request.inbox_id)
    if inbox is None:
        raise RequestNotFoundError(f"İsteğin kutusu bulunamadı: {request.inbox_id}")
    return await create_delivery(session, request, inbox, now=now)


def _delivery_to_out(delivery: Delivery) -> dict[str, object]:
    """Delivery ORM nesnesini istek yöntemiyle birlikte sözlüğe çevirir."""
    return {
        "id": delivery.id,
        "request_id": delivery.request_id,
        "inbox_id": delivery.inbox_id,
        "destination_url": delivery.destination_url,
        "status": delivery.status,
        "attempts": delivery.attempts,
        "last_status_code": delivery.last_status_code,
        "last_error": delivery.last_error,
        "duration_ms": delivery.duration_ms,
        "next_attempt_at": delivery.next_attempt_at,
        "created_at": delivery.created_at,
        "updated_at": delivery.updated_at,
        "request_method": delivery.request.method if delivery.request is not None else None,
    }


async def list_deliveries(
    session: AsyncSession,
    *,
    status: str | None = None,
    inbox_slug: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, object]], int]:
    """İletimleri filtreli ve sayfalı olarak döndürür."""
    conditions = []
    if status:
        conditions.append(Delivery.status == status)
    base = select(Delivery)
    count_stmt = select(func.count()).select_from(Delivery)
    if inbox_slug:
        base = base.join(Inbox, Inbox.id == Delivery.inbox_id)
        count_stmt = count_stmt.join(Inbox, Inbox.id == Delivery.inbox_id)
        conditions.append(Inbox.slug == inbox_slug)
    for condition in conditions:
        base = base.where(condition)
        count_stmt = count_stmt.where(condition)

    total = int(await session.scalar(count_stmt) or 0)
    stmt = (
        base.options(selectinload(Delivery.request))
        .order_by(Delivery.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    deliveries = list(await session.scalars(stmt))
    return [_delivery_to_out(item) for item in deliveries], total


async def retry_now(
    session: AsyncSession, delivery_id: uuid.UUID, now: datetime | None = None
) -> Delivery:
    """Dead-letter durumundaki iletimi sıfır deneme sayacıyla hemen kuyruğa alır."""
    delivery = await session.get(Delivery, delivery_id)
    if delivery is None:
        raise DeliveryNotFoundError(f"İletim bulunamadı: {delivery_id}")
    if delivery.status != STATUS_DEAD_LETTER:
        raise DeliveryNotRetryableError("Yalnızca dead_letter durumundaki iletimler tekrar denenebilir")
    current = now or utcnow()
    delivery.status = STATUS_PENDING
    delivery.attempts = 0
    delivery.next_attempt_at = current
    delivery.updated_at = current
    await session.commit()
    await session.refresh(delivery)
    return delivery


async def claim_next_delivery(session: AsyncSession, now: datetime | None = None) -> Delivery | None:
    """Zamanı gelmiş ilk bekleyen iletimi SKIP LOCKED ile sahiplenir."""
    current = now or utcnow()
    stmt = (
        select(Delivery)
        .where(Delivery.status == STATUS_PENDING, Delivery.next_attempt_at <= current)
        .order_by(Delivery.next_attempt_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    delivery = await session.scalar(stmt)
    if delivery is None:
        # Kilit denemesi boş döndüyse transaction'ı kapat; rollback yüklü nesneleri expire eder.
        await session.commit()
        return None
    delivery.status = STATUS_PROCESSING
    delivery.updated_at = current
    await session.commit()
    return delivery


async def requeue_stale_deliveries(
    session: AsyncSession, now: datetime | None = None, stale_seconds: int | None = None
) -> int:
    """İşçi çökmesi nedeniyle processing'de kalan eski iletimleri yeniden kuyruğa alır."""
    current = now or utcnow()
    threshold_seconds = get_settings().stale_processing_seconds if stale_seconds is None else stale_seconds
    threshold = current - timedelta(seconds=threshold_seconds)
    result = await session.execute(
        update(Delivery)
        .where(Delivery.status == STATUS_PROCESSING, Delivery.updated_at < threshold)
        .values(status=STATUS_PENDING, next_attempt_at=current, updated_at=current)
    )
    await session.commit()
    return int(result.rowcount or 0)


async def deliver(
    session: AsyncSession,
    delivery: Delivery,
    client: httpx.AsyncClient,
    now: datetime | None = None,
) -> Delivery:
    """Sahiplenilmiş bir iletimi imzalı olarak gönderir ve sonucu kaydeder."""
    current = now or utcnow()
    settings = get_settings()
    request = await session.get(CapturedRequest, delivery.request_id)
    inbox = await session.get(Inbox, delivery.inbox_id)
    if request is None or inbox is None:
        raise DeliveryError("İletimin isteği veya kutusu bulunamadı")

    secret = inbox.secret or ""
    body_bytes = request.body.encode("utf-8")
    timestamp = int(current.timestamp())
    headers = build_outbound_headers(request.headers, secret, body_bytes, timestamp)
    attempt_number = delivery.attempts + 1
    correlation_id = str(uuid.uuid4())
    log = logger.bind(
        correlation_id=correlation_id,
        delivery_id=str(delivery.id),
        request_id=str(request.id),
        inbox_slug=inbox.slug,
        attempt=attempt_number,
    )
    log.info("delivery_attempt_started", destination_url=delivery.destination_url)

    status_code: int | None = None
    error: str | None = None
    started = time.perf_counter()
    try:
        response = await client.request(
            request.method,
            delivery.destination_url,
            content=body_bytes,
            headers=headers,
            timeout=settings.webhook_timeout_seconds,
        )
        status_code = response.status_code
        outcome = classify_status(status_code)
        if outcome != "success":
            error = f"HTTP {status_code}"
    except httpx.TimeoutException as exc:
        outcome = "transient"
        error = f"timeout: {type(exc).__name__}"
    except httpx.HTTPError as exc:
        outcome = "transient"
        error = f"request error: {type(exc).__name__}: {exc}"
    duration_ms = int((time.perf_counter() - started) * 1000)

    attempt = DeliveryAttempt(
        delivery_id=delivery.id,
        attempt_number=attempt_number,
        correlation_id=correlation_id,
        status_code=status_code,
        error=error,
        duration_ms=duration_ms,
        success=outcome == "success",
        attempted_at=current,
    )
    session.add(attempt)

    delivery.attempts = attempt_number
    delivery.last_status_code = status_code
    delivery.last_error = error
    delivery.duration_ms = duration_ms
    delivery.updated_at = current

    if outcome == "success":
        delivery.status = STATUS_SUCCEEDED
        delivery.next_attempt_at = None
    elif outcome == "permanent":
        delivery.status = STATUS_DEAD_LETTER
        delivery.next_attempt_at = None
    else:
        delay = delay_after_attempt(attempt_number)
        if delay is None:
            delivery.status = STATUS_DEAD_LETTER
            delivery.next_attempt_at = None
        else:
            delivery.status = STATUS_PENDING
            delivery.next_attempt_at = current + timedelta(seconds=delay)

    await session.commit()
    await session.refresh(delivery)

    log.info(
        "delivery_attempt_finished",
        outcome=outcome,
        delivery_status=delivery.status,
        status_code=status_code,
        duration_ms=duration_ms,
        error=error,
        next_attempt_at=delivery.next_attempt_at.isoformat() if delivery.next_attempt_at else None,
    )
    return delivery


async def process_next_delivery(
    session: AsyncSession, client: httpx.AsyncClient, now: datetime | None = None
) -> Delivery | None:
    """Kuyruktaki sıradaki uygun iletimi sahiplenir ve gönderir; iş yoksa None döner."""
    delivery = await claim_next_delivery(session, now=now)
    if delivery is None:
        return None
    return await deliver(session, delivery, client, now=now)
