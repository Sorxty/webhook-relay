"""İletim servisi testleri: retry zamanlaması, 4xx/5xx davranışı, imza, kuyruk ve replay."""

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Delivery, DeliveryAttempt
from app.services.capture import capture_request
from app.services.deliveries import (
    MAX_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    DeliveryNotRetryableError,
    NoDestinationError,
    RequestNotFoundError,
    claim_next_delivery,
    classify_status,
    delay_after_attempt,
    list_deliveries,
    process_next_delivery,
    replay_request,
    requeue_stale_deliveries,
    retry_now,
)
from app.signatures import parse_signature_header, verify_signature

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
DESTINATION = "https://receiver.example.com/webhooks"


async def _setup_delivery(session: AsyncSession, make_inbox, **inbox_kwargs: object) -> Delivery:
    """Hedefi tanımlı kutu ve bekleyen bir iletim oluşturur."""
    inbox_kwargs.setdefault("destination_url", DESTINATION)
    inbox = await make_inbox(**inbox_kwargs)
    result = await capture_request(
        session,
        inbox,
        method="POST",
        headers={"Content-Type": "application/json", "X-Custom": "abc"},
        query="",
        body=b'{"order":42}',
        source_ip="10.0.0.1",
        now=T0,
    )
    assert result.delivery is not None
    return result.delivery


def _client(handler) -> httpx.AsyncClient:
    """Mock taşıma katmanıyla httpx istemcisi döndürür."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _attempts(session: AsyncSession, delivery_id) -> list[DeliveryAttempt]:
    """Bir iletimin deneme kayıtlarını sıralı döndürür."""
    result = await session.scalars(
        select(DeliveryAttempt)
        .where(DeliveryAttempt.delivery_id == delivery_id)
        .order_by(DeliveryAttempt.attempt_number)
    )
    return list(result)


def test_retry_policy_constants() -> None:
    """Retry gecikmeleri 5s, 30s, 2m, 10m, 1h, 6h, 24h ve toplam 8 denemedir."""
    assert RETRY_DELAYS_SECONDS == (5, 30, 120, 600, 3600, 21600, 86400)
    assert MAX_ATTEMPTS == 8
    assert [delay_after_attempt(n) for n in range(1, 8)] == [5, 30, 120, 600, 3600, 21600, 86400]
    assert delay_after_attempt(8) is None
    assert delay_after_attempt(9) is None


def test_status_classification() -> None:
    """2xx başarı, 4xx kalıcı, 5xx geçici hata olarak sınıflandırılır."""
    assert classify_status(200) == "success"
    assert classify_status(204) == "success"
    assert classify_status(299) == "success"
    assert classify_status(400) == "permanent"
    assert classify_status(404) == "permanent"
    assert classify_status(422) == "permanent"
    assert classify_status(500) == "transient"
    assert classify_status(503) == "transient"


async def test_5xx_retries_with_expected_schedule_until_dead_letter(
    session: AsyncSession, make_inbox
) -> None:
    """Sürekli 5xx dönen hedefte 8 deneme ve 7 bekleme süresi uygulanır, sonunda dead_letter olur."""
    delivery = await _setup_delivery(session, make_inbox)
    delivery_id = delivery.id
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        """Her isteğe 500 döner."""
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"error": "boom"})

    async with _client(handler) as client:
        current = T0
        processed = await process_next_delivery(session, client, now=current)
        assert processed is not None
        assert processed.status == "pending"
        assert processed.attempts == 1
        assert processed.last_status_code == 500
        assert processed.last_error == "HTTP 500"
        assert processed.next_attempt_at == T0 + timedelta(seconds=5)

        # Zamanı gelmeden işçi aynı iletimi almaz
        early = await process_next_delivery(session, client, now=T0 + timedelta(seconds=4))
        assert early is None

        for attempt_number in range(2, MAX_ATTEMPTS + 1):
            current = processed.next_attempt_at
            processed = await process_next_delivery(session, client, now=current)
            assert processed is not None
            assert processed.attempts == attempt_number
            if attempt_number < MAX_ATTEMPTS:
                expected_delay = RETRY_DELAYS_SECONDS[attempt_number - 1]
                assert processed.status == "pending"
                assert processed.next_attempt_at == current + timedelta(seconds=expected_delay)
            else:
                assert processed.status == "dead_letter"
                assert processed.next_attempt_at is None

    assert calls == 8
    assert delivery_id == processed.id
    assert processed.status == "dead_letter"
    assert processed.attempts == 8
    assert processed.last_status_code == 500
    assert processed.duration_ms is not None

    attempts = await _attempts(session, delivery_id)
    assert len(attempts) == 8
    assert [a.attempt_number for a in attempts] == list(range(1, 9))
    assert all(a.success is False for a in attempts)
    correlation_ids = {a.correlation_id for a in attempts}
    assert len(correlation_ids) == 8
    assert all(len(cid) == 36 for cid in correlation_ids)

    # Dead letter sonrası kuyruk boş kalır
    async with _client(handler) as client:
        assert await process_next_delivery(session, client, now=current + timedelta(days=2)) is None


async def test_5xx_then_success_marks_succeeded(session: AsyncSession, make_inbox) -> None:
    """Geçici hatadan sonra 2xx gelen iletim başarılı olur."""
    delivery = await _setup_delivery(session, make_inbox)
    delivery_id = delivery.id
    responses = [httpx.Response(503), httpx.Response(200, text="ok")]

    def handler(request: httpx.Request) -> httpx.Response:
        """Sırayla 503 ve 200 döner."""
        return responses.pop(0)

    async with _client(handler) as client:
        first = await process_next_delivery(session, client, now=T0)
        assert first is not None
        assert first.status == "pending"
        assert first.last_status_code == 503

        second = await process_next_delivery(session, client, now=first.next_attempt_at)
        assert second is not None
        assert second.status == "succeeded"
        assert second.attempts == 2
        assert second.last_status_code == 200
        assert second.last_error is None
        assert second.next_attempt_at is None

    assert second.id == delivery_id
    assert second.status == "succeeded"
    attempts = await _attempts(session, delivery_id)
    assert [(a.status_code, a.success) for a in attempts] == [(503, False), (200, True)]


async def test_4xx_is_permanent_and_goes_dead_letter_without_retry(
    session: AsyncSession, make_inbox
) -> None:
    """4xx yanıtı kalıcı hatadır: tek deneme sonrası dead_letter olur, tekrar denenmez."""
    delivery = await _setup_delivery(session, make_inbox)
    delivery_id = delivery.id
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        """Her isteğe 404 döner."""
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="not found")

    async with _client(handler) as client:
        processed = await process_next_delivery(session, client, now=T0)
        assert processed is not None
        assert processed.status == "dead_letter"
        assert processed.attempts == 1
        assert processed.last_status_code == 404
        assert processed.last_error == "HTTP 404"
        assert processed.next_attempt_at is None

        # İlerideki bir zamanda bile yeniden denenmez
        assert await process_next_delivery(session, client, now=T0 + timedelta(days=3)) is None

    assert calls == 1
    assert delivery_id == processed.id
    attempts = await _attempts(session, delivery_id)
    assert len(attempts) == 1
    assert attempts[0].success is False


@pytest.mark.parametrize("status_code", [400, 401, 403, 422, 429])
async def test_various_4xx_are_permanent(
    session: AsyncSession, make_inbox, status_code: int
) -> None:
    """Farklı 4xx kodları da kalıcı hata olarak dead_letter üretir."""
    await _setup_delivery(session, make_inbox)

    def handler(request: httpx.Request) -> httpx.Response:
        """İstenen 4xx kodunu döner."""
        return httpx.Response(status_code)

    async with _client(handler) as client:
        processed = await process_next_delivery(session, client, now=T0)
    assert processed is not None
    assert processed.status == "dead_letter"
    assert processed.attempts == 1
    assert processed.last_status_code == status_code


async def test_timeout_is_transient_and_retried(session: AsyncSession, make_inbox) -> None:
    """Zaman aşımı geçici hatadır; status kodu boş kalır ve retry planlanır."""
    delivery = await _setup_delivery(session, make_inbox)

    def handler(request: httpx.Request) -> httpx.Response:
        """İstek zaman aşımına uğrar."""
        raise httpx.ReadTimeout("zaman aşımı", request=request)

    async with _client(handler) as client:
        processed = await process_next_delivery(session, client, now=T0)
    assert processed is not None
    assert processed.status == "pending"
    assert processed.attempts == 1
    assert processed.last_status_code is None
    assert processed.last_error is not None
    assert processed.last_error.startswith("timeout")
    assert processed.next_attempt_at == T0 + timedelta(seconds=5)

    attempts = await _attempts(session, delivery.id)
    assert len(attempts) == 1
    assert attempts[0].status_code is None
    assert attempts[0].error is not None


async def test_timeout_on_last_attempt_goes_dead_letter(session: AsyncSession, make_inbox) -> None:
    """Sekizinci denemede de zaman aşımı olursa iletim dead_letter olur."""
    await _setup_delivery(session, make_inbox)

    def handler(request: httpx.Request) -> httpx.Response:
        """Her istekte bağlantı hatası fırlatır."""
        raise httpx.ConnectTimeout("zaman aşımı", request=request)

    async with _client(handler) as client:
        current = T0
        processed = None
        for _ in range(MAX_ATTEMPTS):
            processed = await process_next_delivery(session, client, now=current)
            assert processed is not None
            if processed.next_attempt_at is not None:
                current = processed.next_attempt_at
    assert processed is not None
    assert processed.status == "dead_letter"
    assert processed.attempts == 8


async def test_forwarding_signs_body_and_preserves_method_and_headers(
    session: AsyncSession, make_inbox
) -> None:
    """Hedefe giden istek aynı method/gövdeyle gider ve X-Relay-Signature doğrulanır."""
    inbox = await make_inbox(destination_url=DESTINATION, secret="test-secret-123")
    result = await capture_request(
        session,
        inbox,
        method="PUT",
        headers={"Content-Type": "application/json", "X-Custom": "abc", "Host": "localhost:8000"},
        query="",
        body=b'{"order":42}',
        source_ip="10.0.0.1",
        now=T0,
    )
    assert result.delivery is not None
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Giden isteği kaydeder ve 200 döner."""
        captured.append(request)
        return httpx.Response(200)

    async with _client(handler) as client:
        processed = await process_next_delivery(session, client, now=T0)

    assert processed is not None and processed.status == "succeeded"
    assert len(captured) == 1
    sent = captured[0]
    assert sent.method == "PUT"
    assert str(sent.url) == DESTINATION
    assert sent.content == b'{"order":42}'
    assert sent.headers["x-custom"] == "abc"
    assert sent.headers["content-type"] == "application/json"
    assert "x-relay-signature" in sent.headers

    header_value = sent.headers["x-relay-signature"]
    parsed = parse_signature_header(header_value)
    assert parsed is not None
    timestamp, _ = parsed
    assert timestamp == int(T0.timestamp())
    assert header_value.startswith(f"t={int(T0.timestamp())},v1=")
    assert verify_signature("test-secret-123", header_value, b'{"order":42}') is True
    assert verify_signature("yanlis-secret", header_value, b'{"order":42}') is False
    # Orijinal Host header'ı hedefe taşınmaz
    assert sent.headers["host"] == "receiver.example.com"


async def test_claim_next_delivery_marks_processing_and_skips_locked(
    session: AsyncSession, make_inbox
) -> None:
    """Sahiplenilen iletim processing olur ve ikinci çağrıda tekrar dönmez."""
    delivery = await _setup_delivery(session, make_inbox)

    claimed = await claim_next_delivery(session, now=T0)
    assert claimed is not None
    assert claimed.id == delivery.id
    assert claimed.status == "processing"

    assert await claim_next_delivery(session, now=T0) is None

    # Takılı kalan processing kaydı yeniden kuyruğa alınır
    requeued = await requeue_stale_deliveries(session, now=T0 + timedelta(minutes=5))
    assert requeued == 1
    reclaimed = await claim_next_delivery(session, now=T0 + timedelta(minutes=5))
    assert reclaimed is not None
    assert reclaimed.id == delivery.id
    assert reclaimed.attempts == 0


async def test_requeue_does_not_touch_fresh_processing(session: AsyncSession, make_inbox) -> None:
    """Yeni sahiplenilmiş processing kaydı henüz eskimediği için yeniden kuyruğa alınmaz."""
    await _setup_delivery(session, make_inbox)
    await claim_next_delivery(session, now=T0)
    assert await requeue_stale_deliveries(session, now=T0 + timedelta(seconds=30)) == 0


async def test_replay_request_creates_new_delivery(session: AsyncSession, make_inbox) -> None:
    """Replay, aynı istek için yeni bir bekleyen iletim oluşturur."""
    delivery = await _setup_delivery(session, make_inbox)
    request_id = delivery.request_id

    replayed = await replay_request(session, request_id, now=T0 + timedelta(minutes=1))
    assert replayed.id != delivery.id
    assert replayed.request_id == request_id
    assert replayed.status == "pending"
    assert replayed.attempts == 0
    assert replayed.destination_url == DESTINATION

    count = await session.scalar(select(func.count()).select_from(Delivery))
    assert count == 2


async def test_replay_request_errors(session: AsyncSession, make_inbox) -> None:
    """Olmayan istek ve hedefsiz kutu için replay uygun hata fırlatır."""
    with pytest.raises(RequestNotFoundError):
        await replay_request(session, uuid.uuid4())

    inbox = await make_inbox()
    result = await capture_request(
        session, inbox, method="POST", headers={}, query="", body=b"x", source_ip="1.1.1.1", now=T0
    )
    with pytest.raises(NoDestinationError):
        await replay_request(session, result.request.id)


async def test_retry_now_resets_dead_letter_delivery(session: AsyncSession, make_inbox) -> None:
    """retry_now dead_letter iletimi sıfır sayaçla hemen kuyruğa alır."""
    delivery = await _setup_delivery(session, make_inbox)

    def handler(request: httpx.Request) -> httpx.Response:
        """Kalıcı hata (400) döner."""
        return httpx.Response(400)

    async with _client(handler) as client:
        dead = await process_next_delivery(session, client, now=T0)
    assert dead is not None and dead.status == "dead_letter"

    retry_time = T0 + timedelta(hours=1)
    retried = await retry_now(session, delivery.id, now=retry_time)
    assert retried.status == "pending"
    assert retried.attempts == 0
    assert retried.next_attempt_at == retry_time
    assert retried.last_status_code == 400

    with pytest.raises(DeliveryNotRetryableError):
        await retry_now(session, delivery.id, now=retry_time)


async def test_list_deliveries_filters_by_status_and_inbox(
    session: AsyncSession, make_inbox
) -> None:
    """İletim listesi durum ve kutu slug'ına göre filtrelenir, method bilgisini içerir."""
    inbox = await make_inbox(destination_url=DESTINATION)
    other = await make_inbox(name="Diğer", destination_url=DESTINATION)
    for target in (inbox, other):
        await capture_request(
            session,
            target,
            method="POST",
            headers={},
            query="",
            body=b"{}",
            source_ip="1.1.1.1",
            now=T0,
        )
    items, total = await list_deliveries(session, status="pending", inbox_slug=inbox.slug)
    assert total == 1
    assert len(items) == 1
    assert items[0]["request_method"] == "POST"
    assert items[0]["inbox_id"] == inbox.id


async def test_delivery_isolation_between_inboxes(session: AsyncSession, make_inbox) -> None:
    """İki kutunun iletimleri yalnızca kendi hedeflerine gider."""
    first_inbox = await make_inbox(name="Bir", destination_url="https://one.example.com/hook")
    second_inbox = await make_inbox(name="İki", destination_url="https://two.example.com/hook")
    for target in (first_inbox, second_inbox):
        await capture_request(
            session, target, method="POST", headers={}, query="", body=b"{}", source_ip="1.1.1.1", now=T0
        )

    received_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Hedef URL'yi kaydeder ve 200 döner."""
        received_urls.append(str(request.url))
        return httpx.Response(200)

    async with _client(handler) as client:
        assert await process_next_delivery(session, client, now=T0) is not None
        assert await process_next_delivery(session, client, now=T0) is not None
        assert await process_next_delivery(session, client, now=T0) is None

    assert sorted(received_urls) == ["https://one.example.com/hook", "https://two.example.com/hook"]
    count = await session.scalar(
        select(func.count()).select_from(Delivery).where(Delivery.status == "succeeded")
    )
    assert count == 2
