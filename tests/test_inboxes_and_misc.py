"""Kutu servisi, süre temizliği, rate limit ve worker bakım testleri."""

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CapturedRequest, Delivery
from app.rate_limit import RateLimiter
from app.services.capture import capture_request
from app.services.deliveries import claim_next_delivery, requeue_stale_deliveries
from app.services.inboxes import (
    cleanup_expired_inboxes,
    create_inbox,
    delete_inbox,
    generate_slug,
    get_inbox_by_slug,
    list_inboxes,
    update_inbox,
)
from app.worker import run_maintenance

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


async def test_create_inbox_generates_slug_and_secret(session: AsyncSession) -> None:
    """Kutu oluştururken 8 karakterlik slug, secret ve son kullanma tarihi atanır."""
    inbox = await create_inbox(session, name="Sipariş Webhook", now=T0)
    assert len(inbox.slug) == 8
    assert inbox.slug.isalnum()
    assert inbox.active is True
    assert inbox.secret is not None and len(inbox.secret) >= 32
    assert inbox.destination_url is None
    assert inbox.created_at == T0
    assert inbox.expires_at == T0 + timedelta(days=7)


async def test_create_inbox_uses_explicit_values(session: AsyncSession) -> None:
    """Açıkça verilen hedef, secret ve son kullanma tarihi korunur."""
    expires = T0 + timedelta(hours=2)
    inbox = await create_inbox(
        session,
        name="Özel",
        destination_url="https://example.com/hook",
        secret="kullanici-secret-123",
        expires_at=expires,
        now=T0,
    )
    assert inbox.destination_url == "https://example.com/hook"
    assert inbox.secret == "kullanici-secret-123"
    assert inbox.expires_at == expires


def test_generate_slug_length_and_charset() -> None:
    """Slug üretici 8 karakterlik küçük harf/rakam üretir ve tekrar etmez."""
    slugs = {generate_slug() for _ in range(50)}
    assert all(len(slug) == 8 and slug.isalnum() and slug.islower() for slug in slugs)
    assert len(slugs) > 1


async def test_slug_collision_is_resolved(session: AsyncSession, monkeypatch) -> None:
    """İlk üretilen slug çakışırsa ikinci aday kullanılır."""
    existing = await create_inbox(session, name="Mevcut", now=T0)
    candidates = iter([existing.slug, "yeni1234"])
    monkeypatch.setattr("app.services.inboxes.generate_slug", lambda: next(candidates))
    inbox = await create_inbox(session, name="Yeni", now=T0)
    assert inbox.slug == "yeni1234"


async def test_list_get_update_delete_inbox(session: AsyncSession) -> None:
    """Kutu listeleme, slug ile bulma, güncelleme ve silme doğru çalışır."""
    first = await create_inbox(session, name="Bir", now=T0)
    second = await create_inbox(session, name="İki", now=T0 + timedelta(seconds=1))

    listed = await list_inboxes(session)
    assert [item.id for item in listed] == [second.id, first.id]

    found = await get_inbox_by_slug(session, first.slug)
    assert found is not None and found.id == first.id
    assert await get_inbox_by_slug(session, "yokboyle") is None

    updated = await update_inbox(
        session,
        first.id,
        name="Güncel",
        destination_url="https://example.com/new",
        update_destination_url=True,
        active=False,
    )
    assert updated is not None
    assert updated.name == "Güncel"
    assert updated.destination_url == "https://example.com/new"
    assert updated.active is False

    cleared = await update_inbox(session, first.id, destination_url=None, update_destination_url=True)
    assert cleared is not None and cleared.destination_url is None
    assert await update_inbox(session, uuid.uuid4(), name="Yok") is None

    assert await delete_inbox(session, first.id) is True
    assert await delete_inbox(session, first.id) is False
    assert await get_inbox_by_slug(session, first.slug) is None


async def test_delete_inbox_cascades_requests_and_deliveries(
    session: AsyncSession, make_inbox
) -> None:
    """Kutu silinince bağlı istek ve iletim kayıtları da silinir."""
    inbox = await make_inbox(destination_url="https://example.com/hook")
    await capture_request(
        session, inbox, method="POST", headers={}, query="", body=b"{}", source_ip="1.1.1.1", now=T0
    )
    assert await delete_inbox(session, inbox.id) is True
    request_count = await session.scalar(select(func.count()).select_from(CapturedRequest))
    delivery_count = await session.scalar(select(func.count()).select_from(Delivery))
    assert request_count == 0
    assert delivery_count == 0


async def test_cleanup_expired_inboxes_deletes_only_expired(
    session: AsyncSession, make_inbox
) -> None:
    """Yalnızca expires_at değeri geçmiş kutular silinir."""
    expired = await make_inbox(name="Süresi Dolmuş", expires_at=T0 - timedelta(seconds=1))
    active = await make_inbox(name="Aktif", expires_at=T0 + timedelta(hours=1))
    no_expiry = await make_inbox(name="Süresiz")
    no_expiry.expires_at = None
    await session.commit()

    deleted = await cleanup_expired_inboxes(session, now=T0)
    assert deleted == 1

    remaining = {inbox.id for inbox in await list_inboxes(session)}
    assert expired.id not in remaining
    assert active.id in remaining
    assert no_expiry.id in remaining


async def test_worker_maintenance_cleans_expired_and_requeues_stale(
    session: AsyncSession, make_inbox
) -> None:
    """Worker bakımı süresi geçmiş kutuyu siler ve takılı processing iletimi kuyruğa alır."""
    now = datetime.now(timezone.utc)
    expired = await make_inbox(name="Eski", expires_at=now - timedelta(hours=1))
    kept = await make_inbox(
        name="Yeni", destination_url="https://example.com/hook", expires_at=now + timedelta(hours=1)
    )

    await capture_request(
        session, kept, method="POST", headers={}, query="", body=b"{}", source_ip="1.1.1.1", now=now
    )
    claimed = await claim_next_delivery(session, now=now)
    assert claimed is not None and claimed.status == "processing"
    # İşçi çökmüş gibi kaydı eskimiş say
    await session.execute(
        update(Delivery)
        .where(Delivery.id == claimed.id)
        .values(updated_at=now - timedelta(minutes=10))
    )
    await session.commit()

    deleted, requeued = await run_maintenance(session)
    assert deleted == 1
    assert requeued == 1
    assert await get_inbox_by_slug(session, expired.slug) is None

    reclaimed = await claim_next_delivery(session, now=datetime.now(timezone.utc) + timedelta(seconds=1))
    assert reclaimed is not None and reclaimed.id == claimed.id


async def test_rate_limiter_allows_20_per_second_per_ip() -> None:
    """Aynı IP için saniyede 20 istek geçer, 21. istek reddedilir; diğer IP etkilenmez."""
    now = [100.0]

    def clock() -> float:
        """Test için ilerletilebilir saat döndürür."""
        return now[0]

    limiter = RateLimiter(limit=20, window_seconds=1.0, clock=clock)
    results = [await limiter.allow("1.2.3.4") for _ in range(20)]
    assert all(results)
    assert await limiter.allow("1.2.3.4") is False
    assert await limiter.allow("5.6.7.8") is True

    # Pencere kayınca yeniden izin verilir
    now[0] += 1.01
    assert await limiter.allow("1.2.3.4") is True

    await limiter.reset()
    assert await limiter.allow("1.2.3.4") is True


async def test_requeue_stale_only_old_processing(session: AsyncSession, make_inbox) -> None:
    """Çok eski processing kaydı yeniden kuyruğa alınır, yeni olan alınmaz."""
    inbox = await make_inbox(destination_url="https://example.com/hook")
    old = await capture_request(
        session, inbox, method="POST", headers={}, query="", body=b"{}", source_ip="1.1.1.1", now=T0
    )
    new = await capture_request(
        session,
        inbox,
        method="POST",
        headers={},
        query="",
        body=b"{}",
        source_ip="1.1.1.2",
        now=T0 + timedelta(hours=1),
    )
    assert old.delivery is not None and new.delivery is not None
    await session.execute(
        update(Delivery)
        .where(Delivery.id.in_([old.delivery.id, new.delivery.id]))
        .values(status="processing")
    )
    await session.execute(
        update(Delivery).where(Delivery.id == old.delivery.id).values(updated_at=T0)
    )
    await session.execute(
        update(Delivery)
        .where(Delivery.id == new.delivery.id)
        .values(updated_at=T0 + timedelta(hours=1))
    )
    await session.commit()

    requeued = await requeue_stale_deliveries(
        session, now=T0 + timedelta(hours=1, seconds=5), stale_seconds=120
    )
    assert requeued == 1
