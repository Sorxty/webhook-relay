"""Inbox (kutu) iş mantığı: oluşturma, listeleme, güncelleme, silme ve süre temizliği."""

import secrets
import string
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Inbox

SLUG_ALPHABET = string.ascii_lowercase + string.digits
SLUG_LENGTH = 8


def utcnow() -> datetime:
    """UTC saat dilimli şimdiki zamanı döndürür."""
    return datetime.now(timezone.utc)


def generate_slug() -> str:
    """8 karakterlik benzersiz kutu adresi (slug) üretir."""
    return "".join(secrets.choice(SLUG_ALPHABET) for _ in range(SLUG_LENGTH))


def generate_secret() -> str:
    """Kutu için rastgele imza anahtarı üretir."""
    return secrets.token_urlsafe(32)


async def _unique_slug(session: AsyncSession) -> str:
    """Veritabanında çakışmayan bir slug üretir."""
    for _ in range(10):
        slug = generate_slug()
        existing = await session.scalar(select(Inbox.id).where(Inbox.slug == slug))
        if existing is None:
            return slug
    raise RuntimeError("Benzersiz slug üretilemedi")


async def create_inbox(
    session: AsyncSession,
    *,
    name: str,
    destination_url: str | None = None,
    secret: str | None = None,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> Inbox:
    """Yeni kutu oluşturur, slug ve secret üretir."""
    current = now or utcnow()
    ttl = timedelta(days=get_settings().inbox_ttl_days)
    inbox = Inbox(
        slug=await _unique_slug(session),
        name=name,
        active=True,
        destination_url=destination_url or None,
        secret=secret or generate_secret(),
        created_at=current,
        expires_at=expires_at or current + ttl,
    )
    session.add(inbox)
    await session.commit()
    await session.refresh(inbox)
    return inbox


async def list_inboxes(session: AsyncSession) -> list[Inbox]:
    """Tüm kutuları yeniden eskiye sıralı döndürür."""
    result = await session.scalars(select(Inbox).order_by(Inbox.created_at.desc()))
    return list(result)


async def get_inbox_by_slug(session: AsyncSession, slug: str) -> Inbox | None:
    """Slug ile kutu bulur; yoksa None döner."""
    return await session.scalar(select(Inbox).where(Inbox.slug == slug))


async def get_inbox_by_id(session: AsyncSession, inbox_id: uuid.UUID) -> Inbox | None:
    """UUID ile kutu bulur; yoksa None döner."""
    return await session.get(Inbox, inbox_id)


async def update_inbox(
    session: AsyncSession,
    inbox_id: uuid.UUID,
    *,
    name: str | None = None,
    destination_url: str | None = None,
    secret: str | None = None,
    active: bool | None = None,
    expires_at: datetime | None = None,
    update_destination_url: bool = False,
    update_expires_at: bool = False,
) -> Inbox | None:
    """Kutunun verilen alanlarını günceller; kutu yoksa None döner."""
    inbox = await session.get(Inbox, inbox_id)
    if inbox is None:
        return None
    if name is not None:
        inbox.name = name
    if update_destination_url:
        inbox.destination_url = destination_url or None
    if secret is not None:
        inbox.secret = secret
    if active is not None:
        inbox.active = active
    if update_expires_at:
        inbox.expires_at = expires_at
    await session.commit()
    await session.refresh(inbox)
    return inbox


async def delete_inbox(session: AsyncSession, inbox_id: uuid.UUID) -> bool:
    """Kutuyu ve bağlı kayıtlarını siler; silindiyse True döner."""
    result = await session.execute(delete(Inbox).where(Inbox.id == inbox_id))
    await session.commit()
    return bool(result.rowcount)


async def cleanup_expired_inboxes(session: AsyncSession, now: datetime | None = None) -> int:
    """Son kullanma tarihi geçmiş kutuları siler ve silinen sayısını döndürür."""
    current = now or utcnow()
    result = await session.execute(
        delete(Inbox).where(Inbox.expires_at.is_not(None), Inbox.expires_at < current)
    )
    await session.commit()
    return int(result.rowcount or 0)
