"""Authentication helpers backed by the database.

* E-mail links (verify address / sign-in link / password reset / invite) – random one-time tokens; only their
  SHA-256 hash is stored in ``auth_tokens``. Each token works once and expires.
* Sessions – random token in the HttpOnly ``aoda_session`` cookie; its hash is stored in ``user_sessions``.
  Signing out, changing the password or deactivating the user revokes sessions.
* Scan access token – HMAC of the scan id (no storage): only the browser that started a scan can poll/unlock it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import timedelta
from functools import lru_cache
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import utcnow
from backend.db.models import AuthToken, User, UserSession

logger = logging.getLogger(__name__)

SESSION_COOKIE = "aoda_session"


class TokenError(ValueError):
    """reason: "invalid" | "expired" | "used"."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@lru_cache
def _secret() -> bytes:
    if settings.secret_key:
        return settings.secret_key.encode()
    logger.warning("SECRET_KEY is not set – using a temporary key. Scan links stop working after a restart. "
                   "Set SECRET_KEY in .env for production.")
    return secrets.token_bytes(32)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(data: bytes) -> str:
    return _b64(hmac.new(_secret(), data, hashlib.sha256).digest())


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- signed stateless tokens (generic)
def create_token(purpose: str, ttl_seconds: int, **claims) -> str:
    payload = {"p": purpose, "exp": int(time.time()) + ttl_seconds, "n": secrets.token_urlsafe(12), **claims}
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return f"{_b64(body)}.{_sign(body)}"


def read_token(token: str, purpose: str) -> dict:
    try:
        body_b64, sig = token.split(".", 1)
        body = _unb64(body_b64)
    except (ValueError, TypeError):
        raise TokenError("invalid") from None
    if not hmac.compare_digest(sig, _sign(body)):
        raise TokenError("invalid")
    try:
        payload = json.loads(body)
    except ValueError:
        raise TokenError("invalid") from None
    if payload.get("p") != purpose:
        raise TokenError("invalid")
    if int(payload.get("exp", 0)) < time.time():
        raise TokenError("expired")
    return payload


# ---------------------------------------------------------------- users
def normalize_email(email: str) -> str:
    return email.strip().lower()


def find_user(db: Session, email: str, include_deleted: bool = False) -> Optional[User]:
    q = select(User).where(User.email == normalize_email(email))
    if not include_deleted:
        q = q.where(User.deleted_at.is_(None))
    return db.scalar(q)


def get_or_create_user(db: Session, email: str, full_name: str = "", phone: str = "") -> User:
    """User for an e-mail address from the scan/unlock form (created as 'pending' without a password)."""
    user = find_user(db, email, include_deleted=True)
    if user is None:
        user = User(public_id=str(uuid.uuid4()), email=normalize_email(email),
                    full_name=(full_name or normalize_email(email).split("@")[0])[:120], phone=phone or None,
                    role="user", status="pending")
        db.add(user)
        db.flush()
    elif user.deleted_at is not None:      # a deleted user asks again: restore as a pending account
        user.deleted_at, user.status = None, "pending"
    if full_name and user.full_name != full_name and not user.password_hash:
        user.full_name = full_name[:120]
    if phone and not user.phone:
        user.phone = phone
    return user


def mark_email_verified(user: User) -> None:
    user.email_verified_at = user.email_verified_at or utcnow()
    if user.status == "pending":
        user.status = "active"


# ---------------------------------------------------------------- one-time e-mail tokens
def issue_token(db: Session, *, email: str, purpose: str, ttl_seconds: int, user_id: Optional[int] = None,
                scan_id: Optional[int] = None, ip: Optional[str] = None) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(AuthToken(email=normalize_email(email), purpose=purpose, token_hash=hash_token(raw), user_id=user_id,
                     scan_id=scan_id, ip_address=ip, expires_at=utcnow() + timedelta(seconds=ttl_seconds)))
    db.flush()
    return raw


def consume_token(db: Session, raw: str, purposes: tuple[str, ...]) -> AuthToken:
    """Validate a one-time token and mark it used. Raises TokenError(invalid|expired|used)."""
    if not raw or len(raw) > 200:
        raise TokenError("invalid")
    tok = db.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(raw)).with_for_update())
    if tok is None or tok.purpose not in purposes:
        raise TokenError("invalid")
    if tok.used_at is not None:
        raise TokenError("used")
    if tok.expires_at < utcnow():
        raise TokenError("expired")
    tok.used_at = utcnow()
    return tok


def verification_token(db: Session, email: str, *, user_id: Optional[int] = None, scan_id: Optional[int] = None,
                       login: bool = False, ip: Optional[str] = None) -> str:
    return issue_token(db, email=email, purpose="sign_in_link" if login else "verify_email",
                       ttl_seconds=settings.verification_link_hours * 3600, user_id=user_id, scan_id=scan_id, ip=ip)


# ---------------------------------------------------------------- sessions
def create_session(db: Session, user: User, ip: Optional[str] = None, user_agent: Optional[str] = None) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(UserSession(user_id=user.id, token_hash=hash_token(raw), ip_address=ip,
                       user_agent=(user_agent or "")[:512] or None,
                       expires_at=utcnow() + timedelta(days=settings.session_days), last_seen_at=utcnow()))
    db.flush()
    return raw


def session_user(db: Session, raw: Optional[str]) -> Optional[tuple[User, UserSession]]:
    """Signed-in user for a session cookie, or None (expired, revoked, user inactive or deleted)."""
    if not raw or len(raw) > 200:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(raw)))
    now = utcnow()
    if sess is None or sess.revoked_at is not None or sess.expires_at < now:
        return None
    user = db.get(User, sess.user_id)
    if user is None or user.deleted_at is not None or user.status == "inactive":
        return None
    if sess.last_seen_at is None or (now - sess.last_seen_at).total_seconds() > 300:
        sess.last_seen_at = now
    return user, sess


def revoke_session(db: Session, raw: Optional[str]) -> None:
    if raw:
        db.execute(update(UserSession).where(UserSession.token_hash == hash_token(raw),
                                             UserSession.revoked_at.is_(None)).values(revoked_at=utcnow()))


def revoke_user_sessions(db: Session, user_id: int, except_session_id: Optional[int] = None) -> None:
    q = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if except_session_id is not None:
        q = q.where(UserSession.id != except_session_id)
    db.execute(q.values(revoked_at=utcnow()))


# ---------------------------------------------------------------- scan access tokens
def scan_access_token(scan_id: str) -> str:
    return _sign(f"scan:{scan_id}".encode())


def check_scan_access(scan_id: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(token, scan_access_token(scan_id))
