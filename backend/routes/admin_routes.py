"""Super-admin API (every endpoint requires a signed-in super admin).

User management only covers normal users (role "user"): super admins are never listed, shown, edited or deleted
here, and users cannot be added from the admin panel (they sign up through the scan wizard; super admins are
created with tools/create_admin.py).

GET    /api/admin/dashboard?days=30                 KPIs (+ change vs previous period), scans per day, status split,
                                                    issues by severity, engine health, recent scans and users
GET    /api/admin/users                             list (search, status, pagination) + totals – normal users only
GET    /api/admin/users/{id}                        details, recent scans, sign-in history
PATCH  /api/admin/users/{id}                        edit name / e-mail / phone / status
DELETE /api/admin/users/{id}                        delete (soft – their scans and reports are kept)
POST   /api/admin/users/{id}/send-reset             e-mail a password-reset link
GET    /api/admin/scans                             list (search, status, level, pagination) + totals
GET    /api/admin/scans/{scan_id}                   details: subdomains, engines, files, contacts, top issues
GET    /api/admin/scans/{scan_id}/issues            consolidated issue types (paginated)
POST   /api/admin/scans/{scan_id}/cancel            stop a queued / running scan
POST   /api/admin/scans/{scan_id}/rescan            start a fresh scan with the same options
DELETE /api/admin/scans/{scan_id}                   delete (soft)
GET    /api/admin/scans/{scan_id}/files/{file_id}   download a report file
GET    /api/admin/settings                          editable settings (effective values)
PATCH  /api/admin/settings                          change settings
GET    /api/admin/audit-logs                        admin / security actions
GET    /api/admin/emails                            e-mails sent by the system
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import get_db, iso, session_scope, utcnow
from backend.db.models import (AuditLog, EmailLog, EngineRef, IssueType, IssueTypeWcag, LoginAttempt, ReportDownload,
                               Scan, ScanContact, ScanEngineRun, ScanSubdomain, SystemSetting, User, Website)
from backend.routes.auth_routes import file_response
from backend.routes.deps import Current, super_admin, user_view
from backend.routes.scan_routes import client_ip, user_agent
from backend.schemas import LEVEL_LABELS, AdminUserUpdate, SettingsUpdate
from backend.services import auth_service as auth
from backend.services import scan_store as ss
from backend.services.activity_log import audit, record_email
from backend.services.email_service import (RESET_SUBJECT, EmailNotConfiguredError, EmailSendError,
                                            send_password_reset_email)
from backend.services.public_views import find_file, public_files, report_files
from backend.services.scan_manager import scan_manager
from backend.services.scan_store import ScanStatus

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["super admin"], dependencies=[Depends(super_admin)])



def _errors(status_code: int, *errors: dict) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": errors[0]["message"] if status_code != 422
                                                          else "Validation failed", "errors": list(errors)})


def _page(page: int, page_size: int) -> tuple[int, int]:
    page_size = max(1, min(page_size, 100))
    return max(1, page), page_size


def _paged(db: Session, q, page: int, page_size: int):
    total = db.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0
    rows = list(db.execute(q.limit(page_size).offset((page - 1) * page_size)))
    return total, rows


def _pct_change(cur: int, prev: int) -> Optional[int]:
    if prev == 0:
        return None if cur == 0 else 100
    return round((cur - prev) * 100 / prev)


# ===================================================================================== dashboard
@router.get("/dashboard", summary="Super-admin dashboard data")
def dashboard(days: int = Query(30, description="7, 30 or 90"), db: Session = Depends(get_db)):
    if days not in (7, 30, 90):
        return _errors(422, {"field": "days", "message": "Choose 7, 30 or 90 days."})
    now = utcnow()
    start, prev_start = now - timedelta(days=days), now - timedelta(days=2 * days)
    live = Scan.deleted_at.is_(None)

    def scans_between(a, b, *extra) -> int:
        return db.scalar(select(func.count()).select_from(Scan).where(live, Scan.created_at >= a, Scan.created_at < b,
                                                                      *extra)) or 0

    def count(model, col, a, b, *extra) -> int:
        return db.scalar(select(func.count()).select_from(model).where(col >= a, col < b, *extra)) or 0

    def distinct_signins(a, b) -> int:
        return db.scalar(select(func.count(func.distinct(LoginAttempt.user_id))).where(
            LoginAttempt.success.is_(True), LoginAttempt.created_at >= a, LoginAttempt.created_at < b)) or 0

    def kpi(key, label, cur, prev, up_is_good=True, **extra):
        return {"key": key, "label": label, "value": cur, "previous": prev, "change_pct": _pct_change(cur, prev),
                "up_is_good": up_is_good, **extra}

    total, total_p = scans_between(start, now), scans_between(prev_start, start)
    done, done_p = (scans_between(start, now, Scan.status == ScanStatus.COMPLETED),
                    scans_between(prev_start, start, Scan.status == ScanStatus.COMPLETED))
    failed, failed_p = (scans_between(start, now, Scan.status == ScanStatus.FAILED),
                        scans_between(prev_start, start, Scan.status == ScanStatus.FAILED))
    signed, signed_p = distinct_signins(start, now), distinct_signins(prev_start, start)
    new_users = count(User, User.created_at, start, now, User.deleted_at.is_(None))
    new_users_p = count(User, User.created_at, prev_start, start, User.deleted_at.is_(None))
    registered = db.scalar(select(func.count()).select_from(User).where(User.deleted_at.is_(None))) or 0
    mails = count(EmailLog, EmailLog.created_at, start, now, EmailLog.status == "sent")
    mails_p = count(EmailLog, EmailLog.created_at, prev_start, start, EmailLog.status == "sent")
    kpis = [
        kpi("total_scans", "Total scans", total, total_p),
        kpi("reports_generated", "Reports generated", done, done_p),
        kpi("users_signed_in", "Users signed in", signed, signed_p),
        kpi("registered_users", "Registered users", registered, registered - new_users, new_in_period=new_users,
            new_previous_period=new_users_p),
        kpi("emails_sent", "Emails sent", mails, mails_p),
        kpi("failed_scans", "Failed scans", failed, failed_p, up_is_good=False,
            failure_rate_pct=round(failed * 100 / total, 1) if total else 0.0),
    ]

    # scans per day (every day of the period, zero-filled)
    day = func.date(Scan.created_at)
    per_day = {str(d): (n, f) for d, n, f in db.execute(
        select(day, func.count(), func.sum(case((Scan.status == ScanStatus.FAILED, 1), else_=0)))
        .where(live, Scan.created_at >= start).group_by(day))}
    daily = []
    for i in range(days - 1, -1, -1):
        d = (now - timedelta(days=i)).date().isoformat()
        n, f = per_day.get(d, (0, 0))
        daily.append({"date": d, "scans": int(n or 0), "failed": int(f or 0)})

    status_split = {s: 0 for s in ScanStatus.ALL}
    for st, n in db.execute(select(Scan.status, func.count()).where(live, Scan.created_at >= start)
                            .group_by(Scan.status)):
        status_split[st] = n
    status_split["active_now"] = db.scalar(select(func.count()).select_from(Scan).where(
        live, Scan.status.in_(ScanStatus.ACTIVE))) or 0

    sev_row = db.execute(select(func.coalesce(func.sum(Scan.issues_critical), 0),
                                func.coalesce(func.sum(Scan.issues_serious), 0),
                                func.coalesce(func.sum(Scan.issues_moderate), 0),
                                func.coalesce(func.sum(Scan.issues_minor), 0),
                                func.coalesce(func.sum(Scan.needs_review), 0))
                         .where(live, Scan.status == ScanStatus.COMPLETED, Scan.reused_from_id.is_(None),
                                Scan.completed_at >= start)).one()
    severity = dict(zip(("critical", "serious", "moderate", "minor", "needs_review"), map(int, sev_row)))

    health = []
    for e in db.scalars(select(EngineRef).order_by(EngineRef.sort_order)):
        runs, ok, avg_ms = db.execute(
            select(func.count(), func.sum(case((ScanEngineRun.status == "completed", 1), else_=0)),
                   func.avg(case((ScanEngineRun.status == "completed", ScanEngineRun.duration_ms), else_=None)))
            .where(ScanEngineRun.engine_id == e.id, ScanEngineRun.finished_at >= start)).one()
        health.append({"engine": settings.engine_alias_map.get(e.code, {}).get("name", e.display_name),
                       "runs": runs, "completed": int(ok or 0),
                       "success_rate_pct": round(int(ok or 0) * 100 / runs, 1) if runs else None,
                       "avg_duration_s": round(float(avg_ms) / 1000, 1) if avg_ms else None})

    recent = list(db.scalars(select(Scan).where(live).order_by(Scan.created_at.desc(), Scan.id.desc()).limit(7)))
    users = list(db.scalars(select(User).where(User.deleted_at.is_(None), User.role == "user")
                            .order_by(User.last_login_at.is_(None), User.last_login_at.desc()).limit(6)))
    counts = _scan_counts_by_user(db, [u.id for u in users])
    return {"days": days, "generated_at": iso(now), "kpis": kpis, "scans_per_day": daily, "status_split": status_split,
            "issues_by_severity": severity, "engine_health": health,
            "recent_scans": [_scan_row(db, s) for s in recent],
            "recent_users": [{**user_view(u), "scans": counts.get(u.id, 0)} for u in users]}


# ===================================================================================== users
def _scan_counts_by_user(db: Session, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    return dict(db.execute(select(Scan.user_id, func.count()).where(Scan.user_id.in_(ids), Scan.deleted_at.is_(None))
                           .group_by(Scan.user_id)).all())


def _user_or_404(db: Session, public_id: str) -> User:
    u = db.scalar(select(User).where(User.public_id == public_id, User.deleted_at.is_(None), User.role == "user"))
    if u is None:                                    # super admins are not managed here
        raise HTTPException(status_code=404, detail="User not found.")
    return u


@router.get("/users", summary="List users")
def list_users(search: str = "", status: Optional[Literal["pending", "active", "inactive"]] = None, page: int = 1,
               page_size: int = Query(20, le=100), db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    managed = (User.deleted_at.is_(None), User.role == "user")      # super admins are never listed
    q = select(User).where(*managed)
    if search.strip():
        like = f"%{search.strip().lower()}%"
        q = q.where(or_(func.lower(User.full_name).like(like), User.email.like(like), User.phone.like(like)))
    if status:
        q = q.where(User.status == status)
    total, rows = _paged(db, q.order_by(User.created_at.desc(), User.id.desc()), page, page_size)
    users = [r[0] for r in rows]
    scans = _scan_counts_by_user(db, [u.id for u in users])
    totals = dict(db.execute(select(User.status, func.count()).where(*managed).group_by(User.status)).all())
    return {"items": [{**user_view(u), "scans": scans.get(u.id, 0)} for u in users],
            "page": page, "page_size": page_size, "total": total,
            "totals": {"all": sum(totals.values()), "active": totals.get("active", 0), "pending": totals.get("pending", 0),
                       "inactive": totals.get("inactive", 0)}}


@router.get("/users/{user_id}", summary="User details")
def get_user(user_id: str, db: Session = Depends(get_db)):
    u = _user_or_404(db, user_id)
    scans = list(db.scalars(select(Scan).where(Scan.user_id == u.id, Scan.deleted_at.is_(None))
                            .order_by(Scan.created_at.desc()).limit(20)))
    logins = list(db.scalars(select(LoginAttempt).where(LoginAttempt.user_id == u.id)
                             .order_by(LoginAttempt.created_at.desc()).limit(20)))
    return {"user": {**user_view(u), "scans": _scan_counts_by_user(db, [u.id]).get(u.id, 0)},
            "recent_scans": [_scan_row(db, s) for s in scans],
            "sign_ins": [{"at": iso(a.created_at), "success": a.success, "reason": a.failure_reason,
                          "ip_address": a.ip_address} for a in logins]}


@router.patch("/users/{user_id}", summary="Edit a user")
def update_user(user_id: str, payload: AdminUserUpdate, request: Request, cur: Current = Depends(super_admin),
                db: Session = Depends(get_db)):
    u = _user_or_404(db, user_id)
    is_self = u.id == cur.user.id
    if is_self and payload.status and payload.status != u.status:
        return _errors(403, {"field": "status", "message": "You can't change your own status."})
    old = {"full_name": u.full_name, "email": u.email, "phone": u.phone, "role": u.role, "status": u.status}
    if payload.email and str(payload.email).lower() != u.email:
        other = auth.find_user(db, str(payload.email), include_deleted=True)
        if other is not None and other.id != u.id:
            return _errors(409, {"field": "email", "message": "A user with this email address already exists."})
        u.email = str(payload.email).lower()
    for field in ("full_name", "status"):
        value = getattr(payload, field)
        if value is not None:
            setattr(u, field, value)
    if payload.phone is not None:
        u.phone = payload.phone or None
    if u.status == "inactive" and old["status"] != "inactive":
        auth.revoke_user_sessions(db, u.id)              # deactivated users are signed out everywhere
    new = {"full_name": u.full_name, "email": u.email, "phone": u.phone, "role": u.role, "status": u.status}
    changed = {k: v for k, v in new.items() if old[k] != v}
    if changed:
        action = ("user.deactivate" if changed.get("status") == "inactive" else
                  "user.activate" if changed.get("status") == "active" else "user.update")
        audit(db, action, "user", u.public_id, actor_id=cur.user.id, old={k: old[k] for k in changed}, new=changed,
              ip=client_ip(request), user_agent=user_agent(request))
    return {"user": {**user_view(u), "scans": _scan_counts_by_user(db, [u.id]).get(u.id, 0)},
            "message": f"{u.full_name} has been updated."}


@router.delete("/users/{user_id}", summary="Delete a user (their scans and reports are kept)")
def delete_user(user_id: str, request: Request, cur: Current = Depends(super_admin), db: Session = Depends(get_db)):
    u = _user_or_404(db, user_id)
    if u.id == cur.user.id:
        return _errors(403, {"field": "user", "message": "You can't delete your own account."})
    u.deleted_at, u.status = utcnow(), "inactive"
    auth.revoke_user_sessions(db, u.id)
    audit(db, "user.delete", "user", u.public_id, actor_id=cur.user.id, old={"email": u.email, "role": u.role},
          ip=client_ip(request), user_agent=user_agent(request))
    return {"message": f"{u.full_name} has been deleted."}


@router.post("/users/{user_id}/send-reset", summary="E-mail a password-reset link to a user")
async def send_reset(user_id: str, request: Request, cur: Current = Depends(super_admin)):
    with session_scope() as db:
        u = _user_or_404(db, user_id)
        raw = auth.issue_token(db, email=u.email, purpose="password_reset", user_id=u.id,
                               ttl_seconds=settings.password_reset_hours * 3600, ip=client_ip(request))
        audit(db, "user.send_reset", "user", u.public_id, actor_id=cur.user.id, ip=client_ip(request))
        email, name, uid = u.email, u.full_name, u.id
    try:
        await send_password_reset_email(email, settings.frontend_url(f"reset-password?token={raw}"), user_name=name,
                                        hours=settings.password_reset_hours)
        record_email("password_reset", email, RESET_SUBJECT, status="sent", user_id=uid)
    except (EmailNotConfiguredError, EmailSendError) as exc:
        record_email("password_reset", email, RESET_SUBJECT, status="failed", error=str(exc), user_id=uid)
        raise HTTPException(status_code=502, detail="The email could not be sent. Check the email settings.")
    return {"message": f"A password-reset link has been sent to {email}."}


# ===================================================================================== scans
def _scan_row(db: Session, s: Scan) -> dict:
    return {"scan_id": s.scan_uid, "website": s.website.host, "website_url": s.website.url,
            "subdomains": [d.host for d in s.subdomains], "scan_level": s.scan_level,
            "scan_level_label": LEVEL_LABELS.get(s.scan_level, s.scan_level),
            "requested_by": s.requester_email or (s.user.email if s.user else None), "requester_name": s.requester_name,
            "status": s.status, "progress": s.progress, "current_stage": s.current_stage,
            "pages_scanned": s.pages_scanned, "issues_total": s.issues_total if s.status == ScanStatus.COMPLETED else None,
            "reused": bool(s.reused_from_id), "error_message": s.error_message,
            "created_at": iso(s.created_at), "completed_at": iso(s.completed_at)}


def website_scan_stats(db: Session, website_ids: set[int]) -> dict[int, dict]:
    """website id -> {"website_scans": scans of that website (fresh + re-sent reports),
    "website_requesters": different people (e-mail, or the signed-in account) who scanned it}."""
    if not website_ids:
        return {}
    who = func.coalesce(Scan.requester_email, User.email)
    rows = db.execute(select(Scan.website_id, func.count(Scan.id), func.count(func.distinct(who)))
                      .outerjoin(User, User.id == Scan.user_id)
                      .where(Scan.website_id.in_(website_ids), Scan.deleted_at.is_(None))
                      .group_by(Scan.website_id)).all()
    return {w: {"website_scans": n, "website_requesters": p} for w, n, p in rows}


def _scan_or_404(db: Session, scan_uid: str) -> Scan:
    s = ss.find_scan(db, scan_uid)
    if s is None:
        raise HTTPException(status_code=404, detail="Scan not found.")
    return s


@router.get("/scans", summary="List scans")
def list_scans(search: str = "", status: Optional[Literal["queued", "running", "completed", "failed", "cancelled",
                                                           "active"]] = None,
               level: Optional[Literal["A", "AA", "AAA"]] = None, page: int = 1, page_size: int = Query(20, le=100),
               db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    q = select(Scan).join(Website, Website.id == Scan.website_id).where(Scan.deleted_at.is_(None))
    if search.strip():
        like = f"%{search.strip().lower()}%"
        sub_match = select(ScanSubdomain.scan_id).where(ScanSubdomain.host.like(like))
        q = q.where(or_(Website.host.like(like), Website.url.like(like), Scan.scan_uid.like(like),
                        Scan.requester_email.like(like), Scan.id.in_(sub_match)))
    if status == "active":
        q = q.where(Scan.status.in_(ScanStatus.ACTIVE))
    elif status:
        q = q.where(Scan.status == status)
    if level:
        q = q.where(Scan.scan_level == level)
    total, rows = _paged(db, q.order_by(Scan.created_at.desc(), Scan.id.desc()), page, page_size)
    totals = dict(db.execute(select(Scan.status, func.count()).where(Scan.deleted_at.is_(None))
                             .group_by(Scan.status)).all())
    stats = website_scan_stats(db, {r[0].website_id for r in rows})
    items = [{**_scan_row(db, r[0]), **stats.get(r[0].website_id, {"website_scans": 0, "website_requesters": 0})}
             for r in rows]
    return {"items": items, "page": page, "page_size": page_size, "total": total,
            "totals": {"all": sum(totals.values()), "completed": totals.get("completed", 0),
                       "active": totals.get("queued", 0) + totals.get("running", 0),
                       "failed": totals.get("failed", 0), "cancelled": totals.get("cancelled", 0)}}


@router.get("/scans/{scan_id}", summary="Scan details")
def get_scan(scan_id: str, db: Session = Depends(get_db)):
    s = _scan_or_404(db, scan_id)
    source = ss.report_source(db, s)
    codes, aliases = ss.engine_codes(), settings.engine_alias_map
    runs = list(db.scalars(select(ScanEngineRun).where(ScanEngineRun.scan_id == source.id)
                           .order_by(ScanEngineRun.engine_id)))
    top = list(db.scalars(select(IssueType).where(IssueType.scan_id == source.id, IssueType.needs_review.is_(False))
                          .order_by(IssueType.sort_order).limit(10)))
    contacts = list(db.scalars(select(ScanContact).where(ScanContact.scan_id == s.id)))
    return {
        **_scan_row(db, s),
        "engines_completed": s.engines_completed, "engines_total": s.engines_total,
        "issues": {"total": s.issues_total, "critical": s.issues_critical, "serious": s.issues_serious,
                   "moderate": s.issues_moderate, "minor": s.issues_minor, "needs_review": s.needs_review},
        "issue_types": s.issue_types, "wcag_criteria": s.wcag_criteria, "ai_status": s.ai_status,
        "email_status": s.email_status, "email_error": s.email_error, "client_ip": s.client_ip,
        "reused_from": db.scalar(select(Scan.scan_uid).where(Scan.id == s.reused_from_id)) if s.reused_from_id else None,
        "subdomain_details": [{"host": d.host, "url": d.url, "status": d.status, "pages_scanned": d.pages_scanned,
                               "error_message": d.error_message} for d in s.subdomains],
        "engines": [{"name": aliases.get(codes.get(r.engine_id, ""), {}).get("name", "Engine"), "status": r.status,
                     "version": aliases.get(codes.get(r.engine_id, ""), {}).get("version"), "pages_scanned": r.pages_scanned, "pages_failed": r.pages_failed,
                     "issue_count": r.issue_count, "needs_review_count": r.needs_review_count,
                     "duration_s": round(r.duration_ms / 1000, 1) if r.duration_ms else None,
                     "error_message": r.error_message} for r in runs],
        "files": public_files(report_files(db, s)) if s.status == ScanStatus.COMPLETED else [],
        "contacts": [{"email": c.email, "name": c.full_name, "phone": c.phone, "requested_at": iso(c.requested_at),
                      "verified_at": iso(c.verified_at)} for c in contacts],
        "top_issues": [_issue_row(db, t) for t in top],
        "started_at": iso(s.started_at), "queued_at": iso(s.queued_at),
    }


def _issue_row(db: Session, t: IssueType) -> dict:
    criteria = list(db.scalars(select(IssueTypeWcag.criterion).where(IssueTypeWcag.issue_type_id == t.id)))
    return {"id": t.id, "title": t.ai_title or t.title, "severity": t.severity, "wcag": criteria,
            "wcag_level": t.wcag_level, "instances": t.instance_count, "pages": t.page_count,
            "detected_by_engines": t.engines_count, "needs_review": t.needs_review}


@router.get("/scans/{scan_id}/issues", summary="Consolidated issue types of a scan")
def scan_issues(scan_id: str, severity: Optional[Literal["critical", "serious", "moderate", "minor"]] = None,
                needs_review: Optional[bool] = None, page: int = 1, page_size: int = Query(50, le=100),
                db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    source = ss.report_source(db, _scan_or_404(db, scan_id))
    q = select(IssueType).where(IssueType.scan_id == source.id)
    if severity:
        q = q.where(IssueType.severity == severity)
    if needs_review is not None:
        q = q.where(IssueType.needs_review.is_(needs_review))
    total, rows = _paged(db, q.order_by(IssueType.sort_order), page, page_size)
    return {"items": [_issue_row(db, r[0]) for r in rows], "page": page, "page_size": page_size, "total": total}


@router.post("/scans/{scan_id}/cancel", summary="Cancel a queued or running scan")
def cancel_scan(scan_id: str, request: Request, cur: Current = Depends(super_admin)):
    with session_scope() as db:
        s = _scan_or_404(db, scan_id)
        site = s.website.host
    if not scan_manager.cancel(scan_id, cur.user.id):
        return _errors(409, {"field": "scan", "message": "Only queued or running scans can be cancelled."})
    with session_scope() as db:
        audit(db, "scan.cancel", "scan", scan_id, actor_id=cur.user.id, ip=client_ip(request))
    return {"message": f"The scan of {site} has been cancelled."}


@router.post("/scans/{scan_id}/rescan", status_code=202, summary="Start a fresh scan with the same options")
async def rescan(scan_id: str, request: Request, cur: Current = Depends(super_admin)):
    with session_scope() as db:
        s = _scan_or_404(db, scan_id)
        if s.status in ScanStatus.ACTIVE:
            return _errors(409, {"field": "scan", "message": "This scan is still running."})
    result = await scan_manager.rescan(scan_id, cur.user.id)
    with session_scope() as db:
        audit(db, "scan.rescan", "scan", scan_id, actor_id=cur.user.id, new={"new_scan_id": result.scan_uid},
              ip=client_ip(request))
    return {"scan_id": result.scan_uid, "status": result.status, "already_running": result.already_running,
            "message": result.message if result.already_running else "A new scan has been queued."}


@router.delete("/scans/{scan_id}", summary="Delete a scan (soft delete)")
def delete_scan(scan_id: str, request: Request, cur: Current = Depends(super_admin)):
    with session_scope() as db:
        s = _scan_or_404(db, scan_id)
        active, site = s.status in ScanStatus.ACTIVE, s.website.host
    if active:
        scan_manager.cancel(scan_id, cur.user.id)
    with session_scope() as db:
        s = _scan_or_404(db, scan_id)
        s.deleted_at = utcnow()
        audit(db, "scan.delete", "scan", scan_id, actor_id=cur.user.id, old={"website": site, "status": s.status},
              ip=client_ip(request))
    return {"message": f"The scan of {site} has been deleted."}


@router.get("/scans/{scan_id}/files/{file_id}", summary="Download a report file")
def admin_download(scan_id: str, file_id: str, request: Request, cur: Current = Depends(super_admin),
                   db: Session = Depends(get_db)):
    s = _scan_or_404(db, scan_id)
    f = find_file(db, s, file_id) if s.status == ScanStatus.COMPLETED else None
    if f is None:
        raise HTTPException(status_code=404, detail="File not found.")
    db.add(ReportDownload(report_file_id=f["row_id"], user_id=cur.user.id, ip_address=client_ip(request),
                          user_agent=user_agent(request)))
    return file_response(f)


# ===================================================================================== settings
# setting key -> (attribute of backend.config.settings, converter for that attribute)
SETTING_TARGETS: dict[str, tuple[str, Any]] = {
    "max_pages_per_site": ("max_pages_per_site", int),
    "max_crawl_depth": ("max_crawl_depth", int),
    "max_subdomains": ("max_subdomains", int),
    "default_scan_level": ("default_scan_level", str),
    "captcha_enabled": ("recaptcha_enabled", bool),
    "rate_scans_per_ip_hour": ("rate_limit_scans_per_ip_hour", int),
    "rate_scans_per_email_day": ("rate_limit_scans_per_email_day", int),
    "rate_scans_per_site_hour": ("rate_limit_new_scans_per_site_hour", int),
    "rate_scans_per_day_total": ("rate_limit_new_scans_per_day", int),
    "verification_link_hours": ("verification_link_hours", int),
    "session_days": ("session_days", int),
    "email_cc": ("email_cc", lambda v: ",".join(v)),
}
LIMITS = {"max_pages_per_site": (1, 200), "max_crawl_depth": (0, 5), "max_subdomains": (0, 20),
          "rate_scans_per_ip_hour": (0, 1000), "rate_scans_per_email_day": (0, 1000),
          "rate_scans_per_site_hour": (0, 100), "rate_scans_per_day_total": (0, 100000),
          "verification_link_hours": (1, 168), "session_days": (1, 90)}


def effective_value(key: str, stored: Any) -> Any:
    target = SETTING_TARGETS.get(key)
    if target is None:
        return stored
    value = getattr(settings, target[0])
    return settings.email_cc_list if key == "email_cc" else value


def apply_settings(db: Session) -> None:
    """Apply settings that a super admin changed (rows with updated_by) on top of .env. Called at startup."""
    for row in db.scalars(select(SystemSetting).where(SystemSetting.updated_by.is_not(None))):
        target = SETTING_TARGETS.get(row.setting_key)
        if target:
            try:
                setattr(settings, target[0], target[1](row.setting_value))
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid setting %s=%r", row.setting_key, row.setting_value)


def _validate_setting(row: SystemSetting, value: Any) -> tuple[Any, str]:
    t = row.value_type
    if t == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return None, "Enter a whole number."
        lo, hi = LIMITS.get(row.setting_key, (0, 10 ** 9))
        if not lo <= value <= hi:
            return None, f"Enter a value between {lo} and {hi}."
    elif t == "bool" and not isinstance(value, bool):
        return None, "Enter true or false."
    elif t == "string":
        if not isinstance(value, str):
            return None, "Enter text."
        if row.setting_key == "default_scan_level" and value not in ("A", "AA", "AAA"):
            return None, "Choose A, AA or AAA."
    elif t == "list":
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            return None, "Enter a list of email addresses."
        if row.setting_key == "email_cc" and any("@" not in x for x in value):
            return None, "Enter valid email addresses."
    if row.setting_key == "captcha_enabled" and value and not settings.recaptcha_site_key:
        return None, "Add RECAPTCHA_SITE_KEY and RECAPTCHA_SECRET_KEY to .env before enabling the CAPTCHA."
    return value, ""


@router.get("/settings", summary="Editable system settings")
def get_settings(db: Session = Depends(get_db)):
    rows = list(db.scalars(select(SystemSetting).order_by(SystemSetting.setting_key)))
    return {"items": [{"key": r.setting_key, "value": effective_value(r.setting_key, r.setting_value),
                       "type": r.value_type, "description": r.description,
                       "changed_by_admin": r.updated_by is not None, "updated_at": iso(r.updated_at)} for r in rows]}


@router.patch("/settings", summary="Change system settings")
def update_settings(payload: SettingsUpdate, request: Request, cur: Current = Depends(super_admin),
                    db: Session = Depends(get_db)):
    rows = {r.setting_key: r for r in db.scalars(select(SystemSetting))}
    errors, changes = [], {}
    for key, value in payload.values.items():
        row = rows.get(key)
        if row is None:
            errors.append({"field": key, "message": "Unknown setting."})
            continue
        clean, problem = _validate_setting(row, value)
        if problem:
            errors.append({"field": key, "message": problem})
        else:
            changes[key] = clean
    if errors:
        return _errors(422, *errors)
    old = {k: effective_value(k, rows[k].setting_value) for k in changes}
    for key, value in changes.items():
        rows[key].setting_value, rows[key].updated_by = value, cur.user.id
        target = SETTING_TARGETS.get(key)
        if target:
            setattr(settings, target[0], target[1](value))
    if changes:
        audit(db, "settings.update", "setting", ",".join(changes)[:64], actor_id=cur.user.id, old=old, new=changes,
              ip=client_ip(request))
    return {"message": "Settings saved.", **get_settings(db)}


# ===================================================================================== logs
@router.get("/audit-logs", summary="Admin and security actions")
def audit_logs(action: str = "", entity_type: Optional[str] = None, page: int = 1,
               page_size: int = Query(50, le=100), db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.like(f"{action}%"))
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)
    total, rows = _paged(db, q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()), page, page_size)
    actors = {u.id: u for u in db.scalars(select(User).where(User.id.in_({r[0].actor_user_id for r in rows} - {None})))}
    return {"items": [{"id": a.id, "at": iso(a.created_at), "action": a.action, "entity_type": a.entity_type,
                       "entity_id": a.entity_id, "actor": actors[a.actor_user_id].email if a.actor_user_id in actors else None,
                       "old": a.old_values, "new": a.new_values, "ip_address": a.ip_address}
                      for a in (r[0] for r in rows)],
            "page": page, "page_size": page_size, "total": total}


@router.get("/emails", summary="E-mails sent by the system")
def email_logs(status: Optional[Literal["queued", "sent", "failed"]] = None, email_type: Optional[str] = None,
               search: str = "", page: int = 1, page_size: int = Query(50, le=100), db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    q = select(EmailLog)
    if status:
        q = q.where(EmailLog.status == status)
    if email_type:
        q = q.where(EmailLog.email_type == email_type)
    if search.strip():
        q = q.where(EmailLog.to_email.like(f"%{search.strip().lower()}%"))
    total, rows = _paged(db, q.order_by(EmailLog.created_at.desc(), EmailLog.id.desc()), page, page_size)
    scan_uids = dict(db.execute(select(Scan.id, Scan.scan_uid).where(
        Scan.id.in_({r[0].scan_id for r in rows} - {None}))).all())
    return {"items": [{"id": m.id, "at": iso(m.created_at), "type": m.email_type, "to": m.to_email, "cc": m.cc_emails,
                       "subject": m.subject, "status": m.status, "error": m.error_message,
                       "scan_id": scan_uids.get(m.scan_id)} for m in (r[0] for r in rows)],
            "page": page, "page_size": page_size, "total": total}
