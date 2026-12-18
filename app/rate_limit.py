"""IP başına saniyelik istek sınırı için bellek içi kayan pencere sayacı."""

import asyncio
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    """Anahtar (IP) başına pencere içindeki istek sayısını sınırlar."""

    def __init__(
        self,
        limit: int,
        window_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Limit, pencere süresi ve saat kaynağıyla sayaç oluşturur."""
        self.limit = limit
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def allow(self, key: str) -> bool:
        """Anahtar için isteğe izin verilip verilmeyeceğini döndürür."""
        async with self._lock:
            now = self._clock()
            cutoff = now - self.window_seconds
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    async def reset(self) -> None:
        """Tüm sayaçları temizler."""
        async with self._lock:
            self._hits.clear()
