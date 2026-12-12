import asyncio
import copy
import threading
import time
from concurrent.futures import Future
from typing import Awaitable, Callable, Literal, TypeVar

T = TypeVar("T")


class TTLCache:
    def __init__(self, ttl_seconds: float = 900, max_entries: int = 512):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._values: dict[tuple, tuple[float, object]] = {}
        self._pending: dict[tuple, Future] = {}
        self._lock = threading.RLock()

    async def get_or_fetch(self, provider: Literal["tour_api", "seoul_events", "kma_weather"], key: tuple, fetch: Callable[[], Awaitable[T]]) -> T:
        if provider not in {"tour_api", "seoul_events", "kma_weather"}:
            raise ValueError("공공 API만 캐시할 수 있습니다.")
        cache_key = (provider, *key)
        with self._lock:
            now = time.monotonic()
            entry = self._values.get(cache_key)
            if entry is not None:
                if entry[0] > now:
                    return copy.deepcopy(entry[1])
                del self._values[cache_key]
            owner = cache_key not in self._pending
            if owner:
                self._pending[cache_key] = Future()
            pending = self._pending[cache_key]
        if not owner:
            return copy.deepcopy(await asyncio.shield(asyncio.wrap_future(pending)))
        try:
            result = await fetch()
            with self._lock:
                now = time.monotonic()
                if len(self._values) >= self.max_entries:
                    self._values = {key: entry for key, entry in self._values.items() if entry[0] > now}
                if len(self._values) >= self.max_entries:
                    self._values.pop(next(iter(self._values)))
                self._values[cache_key] = (now + self.ttl_seconds, copy.deepcopy(result))
            pending.set_result(copy.deepcopy(result))
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._lock:
                self._pending.pop(cache_key, None)


PUBLIC_CACHE = TTLCache(max_entries=2048)
