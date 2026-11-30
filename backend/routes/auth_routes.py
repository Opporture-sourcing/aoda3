"""Sign-in, session, profile and "my reports" endpoints.

POST  /api/auth/login                   email + password → session cookie (super admin → /super-admin)
POST  /api/auth/logout                  sign out (revokes the session)
POST  /api/auth/forgot-password         e-mail a password-reset link (same answer for unknown e-mails)
POST  /api/auth/reset-password          token + new password
GET   /api/auth/verify?token=…          verification / sign-in / invite link → session cookie → dashboard
POST  /api/auth/login-link              e-mail a sign-in link (only if the address has reports)
GET   /api/me                           signed-in user
PATCH /api/me                           update name / e-mail / phone
POST  /api/me/password                  change (or first set) the password
GET   /api/me/dashboard                 the user's dashboard: scan totals, scanned websites, recent scans
GET   /api/me/reports                   the user's reports (summary + downloadable files)
GET   /api/me/reports/{scan_id}/files/{file_id}   download one report file
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import get_db, iso, session_scope, utcnow
from backend.db.models import LoginAttempt, ReportDownload, Scan, ScanContact, User
from backend.routes.deps import Current, current_user, user_view
from backend.routes.scan_routes import client_ip, public_base_url, rate_limit, user_agent
from backend.schemas import (ChangePasswordRequest, ForgotPasswordRequest, LoginLinkRequest, LoginRequest,
                             ProfileUpdateRequest, ResetPasswordRequest)
from backend.services import auth_service as auth
from backend.services.activity_log import audit, record_email
from backend.services.email_service import (LOGIN_SUBJECT, EmailNotConfiguredError, EmailSendError,
                                            send_password_reset_email, send_verification_email, RESET_SUBJECT)
from backend.services.passwords import DUMMY_HASH, hash_password, password_problem, verify_password
from backend.services.public_views import find_file, issues_of, report_view
from backend.services.scan_manager import scan_manager
from backend.utils.branding import scrub_bytes

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["auth"])
_background: set[asyncio.Task] = set()

GENERIC_LOGIN_MESSAGE = "If this email has reports, a sign-in link is on its way."
GENERIC_RESET_MESSAGE = "If an account exists for this email, a password-reset link is on its way."
BAD_LOGIN = "The email or password is incorrect."


def _secure_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or settings.public_base_url.startswith("https://")


def _set_session_cookie(response: Response, request: Request, raw: str) -> None:
    response.set_cookie(auth.SESSION_COOKIE, raw, max_age=settings.session_days * 86400, httponly=True,
                        samesite="lax", secure=_secure_cookie(request), path="/")


def home_for(user: User) -> str:
    return "/super-admin" if user.role == "super_admin" else "/dashboard"     # users: My reports


# ---------------------------------------------------------------- password sign-in
@router.post("/auth/login", summary="Sign in with email and password")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    rate_limit(request, "login", 20)
    email, ip, ua = str(payload.email).lower(), client_ip(request), user_agent(request)
    user = auth.find_user(db, email)
    now = utcnow()

    def fail(reason: str, status_code: int = 401, message: str = BAD_LOGIN):
        db.add(LoginAttempt(user_id=user.id if user else None, email=email, success=False, failure_reason=reason,
                            ip_address=ip, user_agent=ua))
        db.commit()
        raise HTTPException(status_code=status_code, detail=message)

    if user is None:
        verify_password(payload.password, DUMMY_HASH)          # same timing as a real check
        fail("unknown_email")
    if user.locked_until and user.locked_until > now:
        fail("locked", 423, "Too many failed sign-ins. Please try again in a few minutes or reset your password.")
    if not verify_password(payload.password, user.password_hash):
        user.failed_login_count += 1
        if user.failed_login_count >= settings.login_max_failed_attempts:
            user.locked_until, user.failed_login_count = now + timedelta(minutes=settings.login_lock_minutes), 0
        fail("wrong_password")
    if user.status == "inactive":
        fail("inactive", 403, "This account has been deactivated. Please contact the administrator.")

    user.failed_login_count, user.locked_until = 0, None
    user.last_login_at, user.last_login_ip = now, ip
    auth.mark_email_verified(user)        # knowing the password set via an e-mailed link proves the address
    raw = auth.create_session(db, user, ip, ua)
    db.add(LoginAttempt(user_id=user.id, email=email, success=True, ip_address=ip, user_agent=ua))
    response = JSONResponse({"user": user_view(user), "redirect": home_for(user)})
    _set_session_cookie(response, request, raw)
    return response


@router.post("/auth/logout", summary="Sign out")
def logout(request: Request, db: Session = Depends(get_db)):
    auth.revoke_session(db, request.cookies.get(auth.SESSION_COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@router.post("/auth/forgot-password", summary="E-mail a password-reset link")
async def forgot_password(payload: ForgotPasswordRequest, request: Request):
    rate_limit(request, "reset", 5)
    email = str(payload.email).lower()
    with session_scope() as db:
        user = auth.find_user(db, email)
        token = None
        if user is not None and user.status != "inactive":
            token = auth.issue_token(db, email=email, purpose="password_reset", user_id=user.id,
                                     ttl_seconds=settings.password_reset_hours * 3600, ip=client_ip(request))
            name, uid = user.full_name, user.id
    if token:                                       # same answer either way – no account enumeration
        link = settings.frontend_url(f"reset-password?token={token}")
        try:
            await send_password_reset_email(email, link, user_name=name, hours=settings.password_reset_hours)
            record_email("password_reset", email, RESET_SUBJECT, status="sent", user_id=uid)
        except (EmailNotConfiguredError, EmailSendError) as exc:
            logger.error("Password-reset e-mail to %s failed: %s", email, exc)
            record_email("password_reset", email, RESET_SUBJECT, status="failed", error=str(exc), user_id=uid)
    return {"message": GENERIC_RESET_MESSAGE}


@router.post("/auth/reset-password", summary="Set a new password with a reset or invite token")
def reset_password(payload: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    rate_limit(request, "reset", 10)
    problem = password_problem(payload.new_password)
    if problem:
        return JSONResponse(status_code=422, content={"detail": "Validation failed",
                                                      "errors": [{"field": "new_password", "message": problem}]})
    try:
        tok = auth.consume_token(db, payload.token, ("password_reset", "invite"))
    except auth.TokenError as exc:
        raise HTTPException(status_code=400, detail={"invalid": "This link is not valid.",
                                                     "expired": "This link has expired. Please request a new one.",
                                                     "used": "This link has already been used."}[exc.reason])
    user = db.get(User, tok.user_id) if tok.user_id else auth.find_user(db, tok.email)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=400, detail="This link is not valid.")
    user.password_hash, user.password_changed_at = hash_password(payload.new_password), utcnow()
    user.failed_login_count, user.locked_until = 0, None
    auth.mark_email_verified(user)
    auth.revoke_user_sessions(db, user.id)
    audit(db, "auth.password_reset", "user", user.public_id, actor_id=user.id, ip=client_ip(request))
    return {"message": "Your password has been set. You can now sign in."}


# ---------------------------------------------------------------- e-mail links (report flow)
@router.get("/auth/verify", include_in_schema=False)
async def verify(token: str, request: Request):
    with session_scope() as db:
        try:
            tok = auth.consume_token(db, token, ("verify_email", "sign_in_link"))
        except auth.TokenError as exc:
            reason = exc.reason
            tok = None
        if tok is None:
            return RedirectResponse(settings.frontend_url(f"dashboard.html?auth={reason}"), status_code=303)
        user = auth.get_or_create_user(db, tok.email)
        if user.status == "inactive":
            return RedirectResponse(settings.frontend_url("dashboard.html?auth=inactive"), status_code=303)
        auth.mark_email_verified(user)
        user.last_login_at, user.last_login_ip = utcnow(), client_ip(request)
        raw = auth.create_session(db, user, client_ip(request), user_agent(request))
        db.add(LoginAttempt(user_id=user.id, email=user.email, success=True, ip_address=client_ip(request),
                            user_agent=user_agent(request)))
        scan_uid = db.scalar(select(Scan.scan_uid).where(Scan.id == tok.scan_id)) if tok.scan_id else None
        email, name = user.email, user.full_name
    if scan_uid:
        scan_manager.mark_verified(scan_uid, email, name)
        if settings.email_reports_on_verify:
            task = asyncio.create_task(scan_manager.send_reports_email(scan_uid, email, name))
            _background.add(task)
            task.add_done_callback(_background.discard)
    response = RedirectResponse(settings.frontend_url("dashboard.html?auth=verified"), status_code=303)
    _set_session_cookie(response, request, raw)
    return response


@router.post("/auth/login-link", summary="E-mail a sign-in link to a returning user")
async def login_link(payload: LoginLinkRequest, request: Request):
    rate_limit(request, "login", 5)
    email = str(payload.email).lower()
    if scan_manager.has_reports(email):          # same answer either way – no account enumeration
        with session_scope() as db:
            user = auth.find_user(db, email)
            raw = auth.verification_token(db, email, user_id=user.id if user else None, login=True,
                                          ip=client_ip(request))
        link = f"{public_base_url(request)}/api/auth/verify?token={raw}"
        try:
            await send_verification_email(email, link, hours=settings.verification_link_hours, login=True)
            record_email("sign_in_link", email, LOGIN_SUBJECT, status="sent")
        except (EmailNotConfiguredError, EmailSendError) as exc:
            logger.error("Sign-in e-mail to %s failed: %s", email, exc)
            record_email("sign_in_link", email, LOGIN_SUBJECT, status="failed", error=str(exc))
    return {"message": GENERIC_LOGIN_MESSAGE}


# ---------------------------------------------------------------- profile
@router.get("/me", summary="Signed-in user")
def me(cur: Current = Depends(current_user)):
    # user_name kept for the original dashboard page
    return {**user_view(cur.user), "user_name": cur.user.full_name, "redirect": home_for(cur.user)}


@router.patch("/me", summary="Update my name, e-mail or phone")
def update_me(payload: ProfileUpdateRequest, request: Request, cur: Current = Depends(current_user),
              db: Session = Depends(get_db)):
    user = db.get(User, cur.user.id)
    old = {"full_name": user.full_name, "email": user.email, "phone": user.phone}
    if payload.email and str(payload.email).lower() != user.email:
        other = auth.find_user(db, str(payload.email), include_deleted=True)
        if other is not None and other.id != user.id:
            return JSONResponse(status_code=409, content={"detail": "Validation failed", "errors": [
                {"field": "email", "message": "Another account already uses this email address."}]})
        user.email = str(payload.email).lower()
    if payload.full_name is not None:
        user.full_name = payload.full_name
    if payload.phone is not None:
        user.phone = payload.phone or None
    new = {"full_name": user.full_name, "email": user.email, "phone": user.phone}
    if new != old:
        audit(db, "user.profile_update", "user", user.public_id, actor_id=user.id, old=old, new=new,
              ip=client_ip(request))
    return {"user": user_view(user), "message": "Your profile has been saved."}


@router.post("/me/password", summary="Change my password (current password required once one is set)")
def change_password(payload: ChangePasswordRequest, request: Request, cur: Current = Depends(current_user),
                    db: Session = Depends(get_db)):
    user = db.get(User, cur.user.id)
    errors = []
    if user.password_hash and not verify_password(payload.current_password, user.password_hash):
        errors.append({"field": "current_password", "message": "The current password is incorrect."})
    problem = password_problem(payload.new_password)
    if problem:
        errors.append({"field": "new_password", "message": problem})
    elif user.password_hash and verify_password(payload.new_password, user.password_hash):
        errors.append({"field": "new_password", "message": "Choose a password different from the current one."})
    if errors:
        return JSONResponse(status_code=422, content={"detail": "Validation failed", "errors": errors})
    user.password_hash, user.password_changed_at = hash_password(payload.new_password), utcnow()
    auth.revoke_user_sessions(db, user.id, except_session_id=cur.session.id)   # sign out other devices
    audit(db, "auth.password_change", "user", user.public_id, actor_id=user.id, ip=client_ip(request))
    return {"message": "Your password has been changed."}


# ---------------------------------------------------------------- my dashboard
RECENT_SCANS = 10


def user_scans(db: Session, user: User) -> list[Scan]:
    """Scans that belong to this user, newest first: started while signed in, or verified with their e-mail.

    A scan started by someone else with this e-mail address (requester_email set, owner taken from the address)
    only counts once the address has been verified for it."""
    verified = (select(ScanContact.scan_id)
                .where(ScanContact.email == auth.normalize_email(user.email), ScanContact.verified_at.is_not(None)))
    started_signed_in = (Scan.user_id == user.id) & Scan.requester_email.is_(None)
    q = (select(Scan).where(Scan.deleted_at.is_(None), or_(started_signed_in, Scan.id.in_(verified)))
         .order_by(Scan.queued_at.desc(), Scan.id.desc()))
    return list(db.scalars(q))


def _scan_row(scan: Scan, report_ids: set[int]) -> dict:
    done = scan.status == "completed"
    return {"scan_id": scan.scan_uid, "website_url": scan.website.url, "host": scan.website.host,
            "scan_level": scan.scan_level, "status": scan.status, "progress": scan.progress,
            "started_at": iso(scan.queued_at), "completed_at": iso(scan.completed_at),
            "pages_scanned": scan.pages_scanned if done else None, "issues": issues_of(scan) if done else None,
            "has_report": scan.id in report_ids, "reused": bool(scan.reused_from_id)}


@router.get("/me/dashboard", summary="My dashboard: scan totals, scanned websites and recent scans")
def my_dashboard(cur: Current = Depends(current_user), db: Session = Depends(get_db)):
    scans = user_scans(db, cur.user)
    report_ids = set(scan_manager.report_scan_ids(db, cur.user.email))
    completed = [s for s in scans if s.status == "completed"]
    # A re-sent report has the same results as the scan it came from: count each report's figures once.
    unique: dict[int, Scan] = {}
    for s in completed:
        unique.setdefault(s.reused_from_id or s.id, s)

    sites: dict[int, dict] = {}
    for s in scans:   # newest first, so the first scan seen per website is its latest
        w = sites.get(s.website_id)
        if w is None:
            w = sites[s.website_id] = {"website_url": s.website.url, "host": s.website.host, "scans": 0, "completed": 0,
                                       "fresh": 0, "reused": 0, "last_scan_at": iso(s.queued_at),
                                       "last_status": s.status, "latest": None, "report_scan_id": None}
        w["scans"] += 1
        w["reused" if s.reused_from_id else "fresh"] += 1
        if w["report_scan_id"] is None and s.id in report_ids:   # newest report the user can download
            w["report_scan_id"] = s.scan_uid
        if s.status == "completed":
            w["completed"] += 1
            if w["latest"] is None:
                w["latest"] = {"scan_id": s.scan_uid, "completed_at": iso(s.completed_at), "scan_level": s.scan_level,
                               "pages_scanned": s.pages_scanned, "issues": issues_of(s),
                               "has_report": s.id in report_ids}

    return {
        "totals": {
            "scans": len(scans),
            "completed": len(completed),
            "in_progress": sum(s.status in ("queued", "running") for s in scans),
            "failed": sum(s.status in ("failed", "cancelled") for s in scans),
            "reused": sum(bool(s.reused_from_id) for s in scans),
            "websites": len(sites),
            "reports": len(report_ids),
            "pages": sum(s.pages_scanned for s in unique.values()),
            "issues": sum(s.issues_total for s in unique.values()),
            "critical": sum(s.issues_critical for s in unique.values()),
        },
        "websites": list(sites.values()),
        "recent_scans": [_scan_row(s, report_ids) for s in scans[:RECENT_SCANS]],
    }


# ---------------------------------------------------------------- my reports
@router.get("/me/reports", summary="Reports the signed-in user can access")
def my_reports(cur: Current = Depends(current_user), db: Session = Depends(get_db)):
    ids = scan_manager.report_scan_ids(db, cur.user.email)
    scans = {s.id: s for s in db.scalars(select(Scan).where(Scan.id.in_(ids)))} if ids else {}
    return {"reports": [report_view(db, scans[i]) for i in ids if i in scans]}


@router.get("/me/reports/{scan_id}/files/{file_id}", summary="Download a report file")
def download(scan_id: str, file_id: str, request: Request, cur: Current = Depends(current_user),
             db: Session = Depends(get_db)):
    for sid in scan_manager.report_scan_ids(db, cur.user.email):
        scan = db.get(Scan, sid)
        if scan.scan_uid == scan_id:
            f = find_file(db, scan, file_id)
            if f:
                db.add(ReportDownload(report_file_id=f["row_id"], user_id=cur.user.id, ip_address=client_ip(request),
                                      user_agent=user_agent(request)))
                return file_response(f)
    raise HTTPException(status_code=404, detail="File not found.")


def file_response(f: dict) -> Response:
    if f["type"] == "md":   # older reports may still name the underlying engines
        return Response(scrub_bytes(f["path"].read_bytes()), media_type=f["media_type"],
                        headers={"Content-Disposition": f'attachment; filename="{f["download"]}"'})
    return FileResponse(f["path"], media_type=f["media_type"], filename=f["download"])
