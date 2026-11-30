"""Scan workflow endpoints.

POST /api/scans                 Step 1 + 2: website URL, scanning level, subdomains, reCAPTCHA token
                                (+ optional name/phone/email: the report is then e-mailed when ready)
GET  /api/scans/{id}            Step 3: progress, then the summary statistics (needs X-Scan-Token)
POST /api/scans/{id}/unlock     name, email, phone → verification e-mail (needs X-Scan-Token)
"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import get_db, session_scope
from backend.db.models import CaptchaVerification
from backend.schemas import ScanCreateRequest, UnlockRequest
from backend.services import auth_service as auth
from backend.services import scan_store as ss
from backend.services.activity_log import record_email
from backend.services.email_service import (VERIFY_SUBJECT, EmailNotConfiguredError, EmailSendError,
                                            send_verification_email)
from backend.services.public_views import host_of, status_view
from backend.services.rate_limiter import DAY, HOUR, hashed, limiter
from backend.services.recaptcha_service import CaptchaError, provider as captcha_provider, verify_captcha
from backend.services.scan_manager import scan_manager
from backend.services.scan_store import ScanStatus
from backend.utils.url_security import UnsafeURLError, validate_target_url

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["scans"])


# ---------------------------------------------------------------- helpers shared with other routers
def client_ip(request: Request) -> str:
    # Behind nginx, uvicorn/gunicorn already resolve the client address from X-Forwarded-For
    # (only when the proxy runs on 127.0.0.1, so the header cannot be forged from outside).
    return request.client.host if request.client else "unknown"


def user_agent(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:512]


def too_many(message: str = "Too many requests. Please try again later.") -> HTTPException:
    return HTTPException(status_code=429, detail=message)


def rate_limit(request: Request, action: str, limit: int, window: int = HOUR) -> None:
    """Per client IP and action; raises 429 when the limit is reached."""
    if not limiter.take(f"{action}:ip:{client_ip(request)}", limit, window):
        raise too_many()


def field_errors(errors: list[dict], code: int = 422) -> JSONResponse:
    detail = "Validation failed" if code == 422 else errors[0]["message"]
    return JSONResponse(status_code=code, content={"detail": detail, "errors": errors})


def public_base_url(request: Request) -> str:
    return (settings.public_base_url or str(request.base_url)).rstrip("/")


def _record_captcha(ip: str, success: bool, error: str = "") -> None:
    if not (settings.recaptcha_enabled and settings.recaptcha_site_key):
        return
    try:
        with session_scope() as db:
            db.add(CaptchaVerification(provider=captcha_provider(), success=success, ip_address=ip,
                                       error_codes=[error] if error else None))
    except Exception:  # pragma: no cover - logging only
        logger.exception("Could not record CAPTCHA result")


# ---------------------------------------------------------------- subdomain validation
async def validate_subdomains(main_url: str, raw_subs: list[str]) -> tuple[list[str], list[dict]]:
    """Each subdomain must be a public host under the main website's domain. Returns (start URLs, errors)."""
    if len(raw_subs) > settings.max_subdomains:
        return [], [{"field": "subdomains", "message": f"Enter at most {settings.max_subdomains} subdomains."}]
    main_host = (urlsplit(main_url).hostname or "").lower()
    base = ss.base_domain(main_host)
    urls, errors, seen = [], [], set()
    for i, raw in enumerate(raw_subs):
        url = raw if "://" in raw else "https://" + raw
        host = (urlsplit(url).hostname or "").lower()
        field = f"subdomains.{i}"
        if not host or " " in raw.strip():
            errors.append({"field": field, "message": f"Enter a valid subdomain, e.g. blog.{base}."})
        elif host in (main_host, base, "www." + base):
            errors.append({"field": field, "message": f"This is the main website – enter a subdomain such as blog.{base}."})
        elif not host.endswith("." + base):
            errors.append({"field": field, "message": f"{host} does not belong to the main domain {base}."})
        elif host in seen:
            errors.append({"field": field, "message": "This subdomain has already been added."})
        else:
            try:
                urls.append(await asyncio.to_thread(validate_target_url, url))
                seen.add(host)
            except UnsafeURLError as exc:
                errors.append({"field": field, "message": f"Subdomain not allowed: {exc}"})
    return urls, errors


# ---------------------------------------------------------------- endpoints
@router.post("/scans", status_code=status.HTTP_202_ACCEPTED, summary="Start a scan (Step 1 details + Step 2 CAPTCHA)")
async def create_scan(payload: ScanCreateRequest, request: Request):
    ip = client_ip(request)
    if not limiter.take(f"scan:ip:{ip}", settings.rate_limit_scans_per_ip_hour, HOUR):
        logger.warning("Scan request refused: IP limit reached for %s", ip)
        raise too_many("Too many scan requests from your network. Please try again in an hour.")
    try:
        await verify_captcha(payload.captcha_token, ip)
        _record_captcha(ip, True)
    except CaptchaError as exc:
        _record_captcha(ip, False, str(exc))
        return field_errors([{"field": "captcha", "message": str(exc)}], 400)
    try:
        main = await asyncio.to_thread(validate_target_url, payload.website_url)
    except UnsafeURLError as exc:
        return field_errors([{"field": "website_url", "message": f"URL not allowed: {exc}"}])
    subs, errors = await validate_subdomains(main, payload.subdomains)
    if errors:
        return field_errors(errors)
    hosts = [(urlsplit(u).hostname or "").lower() for u in subs]

    email_key = f"scan:email:{hashed(str(payload.email))}" if payload.email else None
    if email_key and not limiter.allowed(email_key, settings.rate_limit_scans_per_email_day, DAY):
        logger.warning("Scan request refused: e-mail limit reached (%s)", main)
        raise too_many("Too many scan requests for this e-mail address today. Please try again tomorrow.")

    site_key = f"scan:site:{ss.base_folder_name(ss.site_identity(main))}"
    plan = scan_manager.plan(main, force=payload.force_rescan, scan_level=payload.scan_level, subdomain_hosts=hosts)
    if plan == "new":
        if not limiter.allowed(site_key, settings.rate_limit_new_scans_per_site_hour, HOUR):
            logger.warning("Scan request refused: %s was scanned less than an hour ago", main)
            raise too_many("This website was scanned less than an hour ago. Please try again later.")
        if not limiter.allowed("scan:new:all", settings.rate_limit_new_scans_per_day, DAY):
            logger.error("Scan request refused: daily limit of %d new scans reached",
                         settings.rate_limit_new_scans_per_day)
            raise too_many("The daily scan capacity has been reached. Please try again tomorrow.")

    session = None
    with session_scope() as db:
        found = auth.session_user(db, request.cookies.get(auth.SESSION_COOKIE))
        session = found[0].id if found else None

    result = await scan_manager.submit(
        website_name=ss.base_domain(host_of(main)), website_url=payload.website_url,
        user_name=payload.user_name or "", phone=payload.phone or "", email=str(payload.email or ""),
        force=payload.force_rescan, scan_level=payload.scan_level, subdomains=subs, client_ip=ip,
        user_agent=user_agent(request), captcha_passed=True, user_id=session)
    if email_key:
        limiter.hit(email_key)
    if not result.reused and not result.already_running:
        limiter.hit(site_key)
        limiter.hit("scan:new:all")
    return {"scan_id": result.scan_uid, "access_token": auth.scan_access_token(result.scan_uid),
            "status": ss.STATUS_LABEL[result.status], "reused": result.reused,
            "already_running": result.already_running, "message": result.message,
            "website_url": result.website_url, "scan_level": payload.scan_level, "subdomains": result.subdomains}


def _scan_or_404(db: Session, scan_id: str, token: str | None):
    scan = ss.find_scan(db, scan_id) if auth.check_scan_access(scan_id, token) else None
    if scan is None:
        raise HTTPException(status_code=404, detail="Scan not found.")
    return scan


@router.get("/scans/{scan_id}", summary="Scan progress and, when completed, the summary statistics")
def scan_status(scan_id: str, x_scan_token: str | None = Header(default=None), db: Session = Depends(get_db)):
    return status_view(db, _scan_or_404(db, scan_id, x_scan_token))


@router.post("/scans/{scan_id}/unlock", summary="Request access to the detailed report (sends a verification e-mail)")
async def unlock_report(scan_id: str, payload: UnlockRequest, request: Request,
                        x_scan_token: str | None = Header(default=None)):
    with session_scope() as db:
        scan = _scan_or_404(db, scan_id, x_scan_token)
        if scan.status != ScanStatus.COMPLETED:
            raise HTTPException(status_code=409, detail="The report is not ready yet.")
        website_url, scan_pk = scan.website.url, scan.id
    rate_limit(request, "unlock", 10)
    email = str(payload.email).lower()
    scan_manager.record_unlock(scan_id, user_name=payload.user_name, email=email, phone=payload.phone)

    # Already signed in with the same address: no new e-mail needed.
    with session_scope() as db:
        found = auth.session_user(db, request.cookies.get(auth.SESSION_COOKIE))
        if found and found[0].email == email:
            scan_manager.mark_verified(scan_id, email, payload.user_name)
            return {"verified": True, "redirect": settings.frontend_url("dashboard.html")}
        user = auth.find_user(db, email)
        token = auth.verification_token(db, email, user_id=user.id if user else None, scan_id=scan_pk,
                                        ip=client_ip(request))
        user_id = user.id if user else None
    link = f"{public_base_url(request)}/api/auth/verify?token={token}"
    try:
        await send_verification_email(email, link, user_name=payload.user_name, website_url=website_url,
                                      hours=settings.verification_link_hours)
        record_email("verification", email, VERIFY_SUBJECT, status="sent", scan_pk=scan_pk, user_id=user_id)
    except EmailNotConfiguredError as exc:
        logger.error("Verification e-mail not sent for %s: %s", scan_id, exc)
        record_email("verification", email, VERIFY_SUBJECT, status="failed", error=str(exc), scan_pk=scan_pk)
        raise HTTPException(status_code=503, detail="Email delivery is not configured. Please contact the site administrator.")
    except EmailSendError as exc:
        logger.error("Verification e-mail failed for %s: %s", scan_id, exc)
        record_email("verification", email, VERIFY_SUBJECT, status="failed", error=str(exc), scan_pk=scan_pk)
        raise HTTPException(status_code=502, detail="The verification email could not be sent. Please try again later.")
    return {"message": f"We've sent a verification link to {email}.", "expires_in_hours": settings.verification_link_hours}
