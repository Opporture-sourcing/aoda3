"""Sliding-window rate limits stored in the ``rate_limit_hits`` table (they survive a restart and are shared by
every worker process). E-mail addresses and IPs are only stored as a hash inside the bucket key."""
from __future__ import annotations

import hashlib
import logging
import threading
from datetime import timedelta

from sqlalchemy import delete, func, select

from backend.db.database import session_scope, utcnow
from backend.db.models import RateLimitHit

logger = logging.getLogger(__name__)

HOUR = 3600
DAY = 86400
_KEEP = 2 * DAY  # rows older than the longest window are pruned


def hashed(value: str) -> str:
    """Short, non-reversible key for personal data such as e-mail addresses."""
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:24]


def _key(key: str) -> str:
    """Bucket keys may contain an IP address: hash the part after the action prefix."""
    action, _, rest = key.partition(":")
    kind, _, value = rest.partition(":")
    if kind in ("ip", "email") and value and len(value) != 24:
        return f"{action}:{kind}:{hashed(value)}"
    return key[:100]


class RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()   # check-and-record is atomic within the process
        self._writes = 0

    def _count(self, db, key: str, window: int) -> int:
        since = utcnow() - timedelta(seconds=window)
        return db.scalar(select(func.count()).select_from(RateLimitHit)
                         .where(RateLimitHit.bucket_key == key, RateLimitHit.created_at >= since)) or 0

    def _record(self, db, key: str) -> None:
        db.add(RateLimitHit(bucket_key=key, created_at=utcnow()))
        self._writes += 1
        if self._writes % 200 == 0:   # prune now and then
            db.execute(delete(RateLimitHit).where(RateLimitHit.created_at < utcnow() - timedelta(seconds=_KEEP)))

    def allowed(self, key: str, limit: int, window: int) -> bool:
        """True while fewer than ``limit`` hits were recorded in the last ``window`` seconds (0 = no limit)."""
        if limit <= 0:
            return True
        with session_scope() as db:
            return self._count(db, _key(key), window) < limit

    def hit(self, key: str) -> None:
        with self._lock, session_scope() as db:
            self._record(db, _key(key))

    def take(self, key: str, limit: int, window: int) -> bool:
        """Check and record in one step. Returns False (and records nothing) when the limit is reached."""
        if limit <= 0:
            return True
        k = _key(key)
        with self._lock, session_scope() as db:
            if self._count(db, k, window) >= limit:
                return False
            self._record(db, k)
            return True

    def clear(self) -> None:
        with self._lock, session_scope() as db:
            db.execute(delete(RateLimitHit))


limiter = RateLimiter()
