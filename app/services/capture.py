"""Gelen webhook isteklerini yakalama ve kaydetme iş mantığı."""

import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.models import CapturedRequest, Delivery, Inbox

HOP_BY_HOP_HEADERS = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"})


class CaptureError(Exception):
    """Yakalama sırasında oluşan hataların taban sınıfı."""


class PayloadTooLargeError(CaptureError):
    """İstek gövdesi izin verilen limiti aştığında fırlatılır."""


class InboxInactiveError(CaptureError):
    """Kutu pasif olduğunda fırlatılır."""


@dataclass
class CaptureResult:
    """Yakalanan istek ve varsa oluşturulan iletim kaydı."""

    request: CapturedRequest
    delivery: Delivery | None


def normalize_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Header adlarını küçük harfe çevirir; çoklu değerleri virgülle birleştirir."""
    normalized: dict[str, str] = {}
    for key, value in headers.items():
        lower = key.lower()
        if lower in normalized:
            normalized[lower] = f"{normalized[lower]}, {value}"
        else:
            normalized[lower] = value
    return normalized


def extract_content_type(headers: Mapping[str, str]) -> str | None:
    """Küçük harfli header sözlüğünden content-type değerini döndürür."""
    return headers.get("content-type")


def decode_body(body: bytes) -> str:
    """Gövdeyi UTF-8 metne çevirir; Postgres text alanının kabul etmediği NUL baytlarını değiştirir."""
    return body.decode("utf-8", errors="replace").replace("\x00", "\ufffd")


async def read_limited_body(
    stream: AsyncIterator[bytes], content_length: int | None, max_body_bytes: int
) -> bytes:
    """Gövdeyi parça parça okur; limit aşılırsa PayloadTooLargeError fırlatır."""
    if content_length is not None and content_length > max_body_bytes:
        raise PayloadTooLargeError(f"Gövde limiti aşıldı: {content_length} > {max_body_bytes}")
    chunks: list[bytes] = []
    total = 0
    async for chunk in stream:
        total += len(chunk)
        if total > max_body_bytes:
            raise PayloadTooLargeError(f"Gövde limiti aşıldı: > {max_body_bytes}")
        chunks.append(chunk)
    return b"".join(chunks)


async def capture_request(
    session: AsyncSession,
    inbox: Inbox,
    *,
    method: str,
    headers: Mapping[str, str],
    query: str,
    body: bytes,
    source_ip: str | None,
    max_body_bytes: int | None = None,
    now: datetime | None = None,
) -> CaptureResult:
    """Gelen isteği kaydeder; kutuya hedef tanımlıysa iletim işi oluşturur."""
    limit = get_settings().max_body_bytes if max_body_bytes is None else max_body_bytes
    if not inbox.active:
        raise InboxInactiveError("Kutu pasif")
    if len(body) > limit:
        raise PayloadTooLargeError(f"Gövde limiti aşıldı: {len(body)} > {limit}")

    current = now or datetime.now(timezone.utc)
    normalized = normalize_headers(headers)
    captured = CapturedRequest(
        inbox_id=inbox.id,
        method=method.upper(),
        headers=normalized,
        query=query,
        body=decode_body(body),
        body_size=len(body),
        content_type=extract_content_type(normalized),
        source_ip=source_ip,
        received_at=current,
    )
    session.add(captured)
    await session.flush()

    delivery: Delivery | None = None
    if inbox.destination_url:
        delivery = Delivery(
            request_id=captured.id,
            inbox_id=inbox.id,
            destination_url=inbox.destination_url,
            status="pending",
            attempts=0,
            next_attempt_at=current,
            created_at=current,
            updated_at=current,
        )
        session.add(delivery)

    await session.commit()
    await session.refresh(captured)
    if delivery is not None:
        await session.refresh(delivery)
    return CaptureResult(request=captured, delivery=delivery)


async def list_captured_requests(
    session: AsyncSession,
    inbox_id: uuid.UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CapturedRequest], int]:
    """Bir kutuya ait yakalanan istekleri yeniden eskiye sayfalı döndürür."""
    total = int(
        await session.scalar(
            select(func.count()).select_from(CapturedRequest).where(CapturedRequest.inbox_id == inbox_id)
        )
        or 0
    )
    stmt = (
        select(CapturedRequest)
        .options(selectinload(CapturedRequest.deliveries))
        .where(CapturedRequest.inbox_id == inbox_id)
        .order_by(CapturedRequest.received_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = list(await session.scalars(stmt))
    return items, total


async def clear_captured_requests(session: AsyncSession, inbox_id: uuid.UUID) -> int:
    """Bir kutunun tüm yakalanan isteklerini (ve iletimlerini) siler."""
    result = await session.execute(
        delete(CapturedRequest).where(CapturedRequest.inbox_id == inbox_id)
    )
    await session.commit()
    return int(result.rowcount or 0)
