"""Scan records in the database + report files on disk.

Report files stay on disk:  OUTPUT_DIR/<website.site_key>/scan_NNN/...
Everything else (websites, scans, subdomains, engine runs, findings, files, contacts) is in the database.
This replaces the former file_history.json store.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import session_scope, utcnow
from backend.db.models import EngineRef, Scan, ScanEngineRun, Website
from backend.utils.text import slugify


class ScanStatus:
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    ACTIVE = (QUEUED, RUNNING)
    ALL = (QUEUED, RUNNING, COMPLETED, FAILED, CANCELLED)


class EngineStatus:
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


# API status labels (the scan pages show these words)
STATUS_LABEL = {"queued": "Started", "running": "In Progress", "completed": "Completed", "failed": "Failed",
                "cancelled": "Cancelled"}


def new_scan_uid() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(4)


# ---------------------------------------------------------------- website identity & folders
def site_identity(normalized_url: str) -> str:
    """Identity used for duplicate detection: normalised URL without a trailing slash on paths."""
    parts = urlsplit(normalized_url)
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    ident = f"{parts.scheme}://{parts.netloc}{path}"
    if parts.query:
        ident += "?" + parts.query
    return ident


def base_folder_name(identity: str) -> str:
    """'https://example.com/' -> 'example_com'; 'https://example.com/shop' -> 'example_com_shop'."""
    parts = urlsplit(identity)
    host = (parts.hostname or "site")
    if parts.port:
        host += f"_{parts.port}"
    tail = (parts.path or "/").strip("/")
    if parts.query:
        tail += "_" + parts.query
    name = slugify(host if not tail else f"{host}_{tail}", max_len=90)
    return name or "site"


def base_domain(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def output_root() -> Path:
    root = settings.output_dir
    root.mkdir(parents=True, exist_ok=True)
    return root


def site_dir(website: Website) -> Path:
    return output_root() / (website.output_folder or website.site_key)


def resolve(folder: Path, relative: Optional[str]) -> Optional[Path]:
    """Absolute path for a stored relative path, only if it is an existing file inside OUTPUT_DIR."""
    if not relative:
        return None
    p = (folder / relative).resolve()
    try:
        p.relative_to(output_root().resolve())
    except ValueError:
        return None
    return p if p.is_file() else None


def allocate_scan_folder(folder: Path) -> str:
    """Create the next scan_NNN folder."""
    folder.mkdir(parents=True, exist_ok=True)
    existing = [int(p.name.split("_")[1]) for p in folder.glob("scan_*")
                if p.is_dir() and p.name.split("_")[1].isdigit()]
    n = max(existing, default=0) + 1
    while True:
        name = f"scan_{n:03d}"
        try:
            (folder / name).mkdir()
            return name
        except FileExistsError:
            n += 1


# One lock per website inside this process; MySQL row locks (SELECT … FOR UPDATE) protect across processes.
_site_locks: dict[str, threading.Lock] = {}
_site_locks_guard = threading.Lock()


@contextmanager
def site_lock(identity: str) -> Iterator[None]:
    with _site_locks_guard:
        lock = _site_locks.setdefault(identity, threading.Lock())
    with lock:
        yield


def find_website(db: Session, normalized_url: str) -> Optional[Website]:
    identity = site_identity(normalized_url)
    base = base_folder_name(identity)
    keys = [base, f"{base}_{hashlib.sha1(identity.encode()).hexdigest()[:8]}"]
    for w in db.scalars(select(Website).where(Website.site_key.in_(keys))):
        if w.normalized_url == identity:
            return w
    return None


def get_or_create_website(db: Session, normalized_url: str, original_url: str, name: str) -> Website:
    """Website row for this URL (locked FOR UPDATE). A different site with a colliding folder name gets a
    hashed suffix, exactly like the former file-based store, so existing output folders keep working."""
    identity = site_identity(normalized_url)
    base = base_folder_name(identity)
    keys = [base, f"{base}_{hashlib.sha1(identity.encode()).hexdigest()[:8]}"]
    taken = {w.site_key: w for w in db.scalars(select(Website).where(Website.site_key.in_(keys)).with_for_update())}
    for key in keys:
        w = taken.get(key)
        if w is not None and w.normalized_url == identity:
            return w
    key = next((k for k in keys if k not in taken), keys[-1])
    host = (urlsplit(identity).hostname or "").lower()
    w = Website(site_key=key, url=original_url[:2048], normalized_url=identity[:2048], host=host,
                base_domain=base_domain(host), name=name[:255], output_folder=key)
    db.add(w)
    db.flush()
    return w


# ---------------------------------------------------------------- engines
@lru_cache
def _engine_ids_cached(url: str) -> tuple[tuple[str, int], ...]:   # keyed by DB url (tests switch databases)
    with session_scope() as db:
        return tuple((e.code, e.id) for e in db.scalars(select(EngineRef)))


def engine_ids() -> dict[str, int]:
    return dict(_engine_ids_cached(settings.database_url))


def engine_codes() -> dict[int, str]:
    return {v: k for k, v in engine_ids().items()}


# ---------------------------------------------------------------- queries
def find_scan(db: Session, scan_uid: str, include_deleted: bool = False) -> Optional[Scan]:
    q = select(Scan).where(Scan.scan_uid == scan_uid)
    if not include_deleted:
        q = q.where(Scan.deleted_at.is_(None))
    return db.scalar(q)


def report_source(db: Session, scan: Scan) -> Scan:
    """The scan that owns the report files / engine runs (a reused scan points at its source)."""
    seen = set()
    s = scan
    while s.reused_from_id and s.reused_from_id not in seen:
        seen.add(s.id)
        src = db.get(Scan, s.reused_from_id)
        if src is None:
            break
        s = src
    return s


def subdomain_hosts(scan: Scan) -> list[str]:
    return sorted(s.host for s in scan.subdomains)


def _same_options(scan: Scan, level: str, hosts: list[str]) -> bool:
    return scan.scan_level == level and subdomain_hosts(scan) == sorted(hosts)


def find_active(db: Session, website: Website, level: str, hosts: list[str]) -> Optional[Scan]:
    q = (select(Scan).where(Scan.website_id == website.id, Scan.status.in_(ScanStatus.ACTIVE),
                            Scan.reused_from_id.is_(None), Scan.waiting_for_id.is_(None), Scan.deleted_at.is_(None))
         .order_by(Scan.id.desc()))
    return next((s for s in db.scalars(q) if _same_options(s, level, hosts)), None)


def find_reusable(db: Session, website: Website, level: str, hosts: list[str]) -> Optional[Scan]:
    """Latest original completed scan (same level and subdomains) whose PDF still exists."""
    from backend.db.models import ReportFile
    q = (select(Scan).where(Scan.website_id == website.id, Scan.status == ScanStatus.COMPLETED,
                            Scan.reused_from_id.is_(None), Scan.waiting_for_id.is_(None), Scan.deleted_at.is_(None))
         .order_by(Scan.id.desc()))
    folder = site_dir(website)
    for s in db.scalars(q):
        if not _same_options(s, level, hosts):
            continue
        pdf = db.scalar(select(ReportFile).where(ReportFile.scan_id == s.id, ReportFile.file_type == "consolidated_pdf"))
        if pdf and resolve(folder, pdf.file_path):
            return s
    return None


# ---------------------------------------------------------------- short updates used by the scan pipeline
def set_scan(scan_uid: str, **fields) -> None:
    with session_scope() as db:
        db.execute(update(Scan).where(Scan.scan_uid == scan_uid).values(updated_at=utcnow(), **fields))


def set_engine(scan_uid: str, engine_code: str, **fields) -> None:
    eid = engine_ids().get(engine_code)
    if eid is None:
        return
    with session_scope() as db:
        sid = db.scalar(select(Scan.id).where(Scan.scan_uid == scan_uid))
        if sid is not None:
            db.execute(update(ScanEngineRun).where(ScanEngineRun.scan_id == sid, ScanEngineRun.engine_id == eid)
                       .values(**fields))
