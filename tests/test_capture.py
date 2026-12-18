"""Yakalama servisi testleri: kayıt, doğrulama, gövde limiti ve listeleme."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CapturedRequest, Delivery, Inbox
from app.services.capture import (
    InboxInactiveError,
    PayloadTooLargeError,
    capture_request,
    clear_captured_requests,
    list_captured_requests,
    read_limited_body,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


async def _capture(session: AsyncSession, inbox: Inbox, **overrides: object):
    """Testler için varsayılan alanlarla capture_request çağırır."""
    params: dict[str, object] = {
        "method": "POST",
        "headers": {"Content-Type": "application/json", "X-Test": "1"},
        "query": "a=1&b=2",
        "body": b'{"hello":"world"}',
        "source_ip": "1.2.3.4",
        "now": T0,
    }
    params.update(overrides)
    return await capture_request(session, inbox, **params)  # type: ignore[arg-type]


async def test_capture_saves_request_fields(session: AsyncSession, make_inbox) -> None:
    """Gelen isteğin tüm alanları veritabanına doğru kaydedilir."""
    inbox = await make_inbox()
    result = await _capture(session, inbox)

    stored = await session.get(CapturedRequest, result.request.id)
    assert stored is not None
    assert stored.inbox_id == inbox.id
    assert stored.method == "POST"
    assert stored.headers["content-type"] == "application/json"
    assert stored.headers["x-test"] == "1"
    assert stored.query == "a=1&b=2"
    assert stored.body == '{"hello":"world"}'
    assert stored.body_size == 17
    assert stored.content_type == "application/json"
    assert stored.source_ip == "1.2.3.4"
    assert stored.received_at == T0
    assert result.delivery is None


async def test_capture_creates_pending_delivery_when_destination_set(
    session: AsyncSession, make_inbox
) -> None:
    """Hedef adresi olan kutuya gelen istek için bekleyen iletim oluşturulur."""
    inbox = await make_inbox(destination_url="https://example.com/hook")
    result = await _capture(session, inbox)

    assert result.delivery is not None
    stored = await session.get(Delivery, result.delivery.id)
    assert stored is not None
    assert stored.status == "pending"
    assert stored.attempts == 0
    assert stored.destination_url == "https://example.com/hook"
    assert stored.request_id == result.request.id
    assert stored.next_attempt_at == T0


async def test_capture_without_destination_creates_no_delivery(
    session: AsyncSession, make_inbox
) -> None:
    """Hedef adresi olmayan kutuda iletim kaydı oluşmaz."""
    inbox = await make_inbox()
    await _capture(session, inbox)
    count = await session.scalar(select(func.count()).select_from(Delivery))
    assert count == 0


async def test_capture_body_limit_exceeded_raises(session: AsyncSession, make_inbox) -> None:
    """Limit aşan gövde reddedilir ve hiçbir kayıt oluşmaz."""
    inbox = await make_inbox()
    with pytest.raises(PayloadTooLargeError):
        await _capture(session, inbox, body=b"x" * 11, max_body_bytes=10)

    count = await session.scalar(select(func.count()).select_from(CapturedRequest))
    assert count == 0


async def test_capture_body_at_exact_limit_is_accepted(session: AsyncSession, make_inbox) -> None:
    """Limitin tamamına eşit gövde kabul edilir."""
    inbox = await make_inbox()
    result = await _capture(session, inbox, body=b"x" * 10, max_body_bytes=10)
    assert result.request.body_size == 10


async def test_capture_binary_body_with_nul_bytes_is_stored(session: AsyncSession, make_inbox) -> None:
    """NUL baytı içeren ikili gövde veritabanı hatasına yol açmadan kaydedilir."""
    inbox = await make_inbox()
    result = await _capture(session, inbox, body=b"\x00abc\x00", headers={"Content-Type": "application/octet-stream"})
    assert result.request.body_size == 5
    assert "\x00" not in result.request.body
    assert "abc" in result.request.body


async def test_capture_inactive_inbox_raises(session: AsyncSession, make_inbox) -> None:
    """Pasif kutuya gelen istek reddedilir."""
    inbox = await make_inbox()
    inbox.active = False
    await session.commit()
    with pytest.raises(InboxInactiveError):
        await _capture(session, inbox)


async def test_read_limited_body_rejects_large_content_length() -> None:
    """Content-Length limiti aşıyorsa gövde okunmadan hata verilir."""

    async def _stream() -> AsyncIterator[bytes]:
        """Örnek gövde akışı üretir."""
        yield b"abc"

    with pytest.raises(PayloadTooLargeError):
        await read_limited_body(_stream(), content_length=11, max_body_bytes=10)


async def test_read_limited_body_rejects_stream_over_limit() -> None:
    """Content-Length olmasa da parça toplamı limiti aşınca hata verilir."""

    async def _stream() -> AsyncIterator[bytes]:
        """Limiti aşan parçalı gövde akışı üretir."""
        yield b"12345"
        yield b"678901"

    with pytest.raises(PayloadTooLargeError):
        await read_limited_body(_stream(), content_length=None, max_body_bytes=10)


async def test_read_limited_body_reads_within_limit() -> None:
    """Limit içindeki parçalı gövde birleştirilerek döner."""

    async def _stream() -> AsyncIterator[bytes]:
        """Limit içindeki parçalı gövde akışı üretir."""
        yield b"hello"
        yield b" world"

    body = await read_limited_body(_stream(), content_length=11, max_body_bytes=11)
    assert body == b"hello world"


async def test_list_and_clear_requests_with_pagination(session: AsyncSession, make_inbox) -> None:
    """İstekler yeniden eskiye sayfalanır ve temizleme tümünü siler."""
    inbox = await make_inbox()
    for i in range(5):
        await _capture(session, inbox, body=f'{{"i":{i}}}'.encode(), now=T0 + timedelta(seconds=i))

    first_page, total = await list_captured_requests(session, inbox.id, limit=2, offset=0)
    second_page, _ = await list_captured_requests(session, inbox.id, limit=2, offset=2)
    assert total == 5
    assert [item.body for item in first_page] == ['{"i":4}', '{"i":3}']
    assert [item.body for item in second_page] == ['{"i":2}', '{"i":1}']

    deleted = await clear_captured_requests(session, inbox.id)
    assert deleted == 5
    _, remaining = await list_captured_requests(session, inbox.id)
    assert remaining == 0


async def test_clear_requests_keeps_other_inbox(session: AsyncSession, make_inbox) -> None:
    """Temizleme yalnızca hedef kutunun isteklerini siler."""
    first = await make_inbox(name="Bir")
    second = await make_inbox(name="İki")
    await _capture(session, first)
    await _capture(session, second)

    await clear_captured_requests(session, first.id)
    _, first_total = await list_captured_requests(session, first.id)
    _, second_total = await list_captured_requests(session, second.id)
    assert first_total == 0
    assert second_total == 1
