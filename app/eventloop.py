"""Platforma özgü asyncio olay döngüsü uyumluluğu (psycopg async için gerekli)."""

import asyncio
import selectors
import sys


def configure_event_loop_policy() -> None:
    """Windows'ta psycopg async ile uyumlu Selector olay döngüsü politikasını ayarlar."""
    if sys.platform == "win32":
        policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy is not None:
            asyncio.set_event_loop_policy(policy())


def loop_factory() -> asyncio.AbstractEventLoop:
    """Uvicorn için Windows'ta Selector, diğer platformlarda varsayılan döngüyü döndürür."""
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop(selectors.SelectSelector())
    return asyncio.new_event_loop()
