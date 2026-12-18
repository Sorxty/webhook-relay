"""Ayrı process olarak çalışan iletim işçisi: kuyruk döngüsü ve saatlik temizlik.

Çalıştırma: python -m app.worker
"""

import asyncio
import signal
import time

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.logging_config import configure_logging, get_logger
from app.services.deliveries import process_next_delivery, requeue_stale_deliveries
from app.services.inboxes import cleanup_expired_inboxes


async def run_maintenance(session: AsyncSession) -> tuple[int, int]:
    """Süresi geçmiş kutuları siler ve takılı kalan iletimleri yeniden kuyruğa alır."""
    deleted = await cleanup_expired_inboxes(session)
    requeued = await requeue_stale_deliveries(session)
    return deleted, requeued


async def run_worker() -> None:
    """Kuyruğu yoklar, iletimleri gönderir ve saatlik bakım işini çalıştırır."""
    configure_logging()
    log = get_logger()
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, AttributeError, ValueError):
            pass

    log.info("worker_started", poll_interval=settings.worker_poll_interval_seconds)
    next_cleanup = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(settings.webhook_timeout_seconds), follow_redirects=False
        ) as client:
            while not stop.is_set():
                async with session_factory() as session:
                    if time.monotonic() >= next_cleanup:
                        deleted, requeued = await run_maintenance(session)
                        log.info(
                            "maintenance_completed",
                            deleted_inboxes=deleted,
                            requeued_deliveries=requeued,
                        )
                        next_cleanup = time.monotonic() + settings.cleanup_interval_seconds
                    delivery = await process_next_delivery(session, client)
                if delivery is None:
                    try:
                        await asyncio.wait_for(
                            stop.wait(), timeout=settings.worker_poll_interval_seconds
                        )
                    except asyncio.TimeoutError:
                        pass
    finally:
        await engine.dispose()
        log.info("worker_stopped")


def main() -> None:
    """İşçiyi çalıştırır; Ctrl+C ile temiz kapanır."""
    from app.eventloop import configure_event_loop_policy

    configure_event_loop_policy()
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
