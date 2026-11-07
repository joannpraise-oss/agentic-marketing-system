import math
import os
import threading
import time
from collections import deque
from typing import Callable

from fastapi import Depends, Request

from core.auth import CurrentUser, current_user
from core.errors import RateLimitedError

WINDOW_SECONDS = 60
DEFAULT_LIMITS = {"generate": 10, "upload": 20, "analyze": 10}  # requests per minute, per IP and per user
MAX_KEYS = 10_000  # past this, keys with no recent hits are swept


def limit_per_minute(name: str) -> int:
    return int(os.getenv(f"RATE_LIMIT_{name.upper()}_PER_MIN", DEFAULT_LIMITS[name]))


class SlidingWindowLimiter:
    """In memory: counts reset on deploy and aren't shared between instances (fine on one Railway instance)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: float = WINDOW_SECONDS) -> None:
        """Count one request for `key`, or raise RateLimitedError if it already made `limit` in the window."""
        with self._lock:
            now = self._clock()
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window:
                hits.popleft()
            if len(hits) >= limit:
                raise RateLimitedError(max(1, math.ceil(hits[0] + window - now)))
            hits.append(now)
            if len(self._hits) > MAX_KEYS:
                self._sweep(now, window)

    def _sweep(self, now: float, window: float) -> None:
        for key in [k for k, hits in self._hits.items() if not hits or hits[-1] <= now - window]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


def client_ip(request: Request) -> str:
    # Railway's proxy appends the address it saw to X-Forwarded-For. Anything before that came
    # from the client and can be made up, so only the last entry is trusted.
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.split(",")[-1].strip()
    if last:
        return last
    return request.client.host if request.client else "unknown"


def rate_limit(name: str):
    """Dependency for a signed-in endpoint: limits `name` per IP and per user, and returns the user."""

    def dependency(request: Request, user: CurrentUser = Depends(current_user)) -> CurrentUser:
        limit = limit_per_minute(name)
        limiter.hit(f"{name}:ip:{client_ip(request)}", limit)
        limiter.hit(f"{name}:user:{user.id}", limit)
        return user

    return dependency
