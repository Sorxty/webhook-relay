"""Pytest fixture'ları: test veritabanı, oturum ve yardımcı fabrikalar."""

from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.eventloop import configure_event_loop_policy
from app.models import Base, Inbox
from app.services import inboxes as inbox_service

configure_event_loop_policy()

# Test veritabanı adresi: TEST_DATABASE_URL yoksa DATABASE_URL kullanılır
TEST_DATABASE_URL = get_settings().test_database_url or get_settings().database_url


@pytest_asyncio.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    """Test veritabanında tabloları oluşturur ve test sonunda temizler."""
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Her testten önce tabloları boşaltan oturum fabrikası sağlar."""
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE TABLE inbox, captured_request, delivery, delivery_attempt CASCADE")
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory


@pytest_asyncio.fixture
async def session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Servis testleri için tek bir async oturum sağlar."""
    async with session_factory() as db_session:
        yield db_session


@pytest.fixture
def make_inbox(
    session: AsyncSession,
) -> Callable[..., Awaitable[Inbox]]:
    """Testlerde kutu oluşturmak için kısayol fabrikası döndürür."""

    async def _make_inbox(**kwargs: object) -> Inbox:
        """Verilen alanlarla kutu oluşturur."""
        name = str(kwargs.pop("name", "Test Kutusu"))
        return await inbox_service.create_inbox(session, name=name, **kwargs)  # type: ignore[arg-type]

    return _make_inbox
