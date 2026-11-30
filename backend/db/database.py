"""Database engine and sessions (SQLAlchemy 2.0, MySQL 8 / MariaDB in production, sqlite in tests).

Usage:
    with session_scope() as db:          # commits on success, rolls back on error
        db.add(obj)

    def endpoint(db: Session = Depends(get_db)): ...   # FastAPI dependency
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.config import settings

logger = logging.getLogger(__name__)

_engine: Optional[Engine] = None
_SessionLocal: Optional[sessionmaker] = None


class DatabaseNotConfiguredError(RuntimeError):
    pass


def utcnow() -> datetime:
    """Current UTC time without tzinfo (MySQL DATETIME columns store naive UTC)."""
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def iso(dt: Optional[datetime]) -> Optional[str]:
    """API format for stored (naive UTC) datetimes: 2026-11-26T09:05:47+00:00."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat(timespec="seconds")


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        url = settings.database_url.strip()
        if not url:
            raise DatabaseNotConfiguredError(
                "DATABASE_URL is not set. Example: mysql+pymysql://aoda:PASSWORD@127.0.0.1:3306/aoda_shield?charset=utf8mb4")
        kwargs: dict = {"echo": settings.db_echo, "future": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        else:
            # pre_ping + recycle: MySQL closes idle connections (wait_timeout); reconnect transparently.
            kwargs.update(pool_pre_ping=True, pool_recycle=1800, pool_size=settings.db_pool_size, max_overflow=10)
        _engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _sqlite_fk(dbapi_conn, _):  # sqlite enforces foreign keys only when asked
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        else:
            @event.listens_for(_engine, "connect")
            def _mysql_utc(dbapi_conn, _):  # CURRENT_TIMESTAMP defaults in UTC, like the backend
                cur = dbapi_conn.cursor()
                cur.execute("SET time_zone = '+00:00'")
                cur.close()
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False, future=True)
    return _engine


def SessionLocal() -> Session:  # noqa: N802 - factory, reads like a class
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed when the endpoint returns normally."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def create_all_for_tests() -> None:
    """Create every table from the ORM models (tests / local sqlite only – production uses aoda_shield.sql)."""
    from backend.db import models
    from backend.db.seed import seed_reference_data
    models.Base.metadata.create_all(get_engine())
    with session_scope() as db:
        seed_reference_data(db)


def check_connection() -> None:
    """Fail fast at startup with a clear message when the database is unreachable or not created."""
    from sqlalchemy import text
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
        try:
            conn.execute(text("SELECT COUNT(*) FROM engines"))
        except Exception as exc:  # tables missing
            raise DatabaseNotConfiguredError(
                "The database has no AODA Shield tables. Import backend/database/aoda_shield.sql first.") from exc


def reset_engine() -> None:
    """Forget the engine (tests switch DATABASE_URL)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
