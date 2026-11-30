"""FastAPI dependencies: the signed-in user and the super-admin guard."""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from backend.db.database import get_db, iso
from backend.db.models import User, UserSession
from backend.services import auth_service as auth


@dataclass
class Current:
    user: User
    session: UserSession


def current_user(request: Request, db: Session = Depends(get_db)) -> Current:
    found = auth.session_user(db, request.cookies.get(auth.SESSION_COOKIE))
    if not found:
        raise HTTPException(status_code=401, detail="Not signed in.")
    return Current(*found)


def super_admin(cur: Current = Depends(current_user)) -> Current:
    if cur.user.role != "super_admin":
        raise HTTPException(status_code=403, detail="Super admin access required.")
    return cur


def user_view(u: User) -> dict:
    """User as returned by /api/me and the admin API (never the password hash)."""
    return {"id": u.public_id, "full_name": u.full_name, "email": u.email, "phone": u.phone, "role": u.role,
            "status": u.status, "has_password": bool(u.password_hash), "email_verified": bool(u.email_verified_at),
            "last_login_at": iso(u.last_login_at), "created_at": iso(u.created_at)}
