"""FastAPI uygulama giriş noktası: router'lar, statik panel ve health endpointi."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.db import get_engine, get_session_factory
from app.eventloop import configure_event_loop_policy
from app.logging_config import configure_logging
from app.routers import deliveries, hooks, inboxes, ws
from app.schemas import HealthOut

configure_event_loop_policy()
STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Uygulama açılışında logları yapılandırır, kapanışta motoru kapatır."""
    configure_logging()
    yield
    await get_engine().dispose()


app = FastAPI(title="Webhook Relay", version="1.0.0", lifespan=lifespan)
app.include_router(inboxes.router)
app.include_router(hooks.router)
app.include_router(ws.router)
app.include_router(deliveries.router)


@app.get("/health", response_model=HealthOut)
async def health(response: Response) -> HealthOut:
    """Servisin ve veritabanı bağlantısının sağlık durumunu döndürür."""
    try:
        async with get_session_factory()() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        response.status_code = 503
        return HealthOut(status="degraded", database="unreachable")
    return HealthOut(status="ok", database="ok")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Beklenmeyen hatalarda 500 JSON yanıtı döndürür ve hatayı loglar."""
    _ = request, exc
    return JSONResponse(status_code=500, content={"detail": "Sunucu hatası"})


# Statik panel en sonda bağlanır; böylece /api, /hook, /ws ve /health yollarını gölgelemez.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
