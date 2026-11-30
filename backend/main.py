"""AODA Shield – FastAPI application entry point.

Run from the project root:
    uvicorn backend.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.config import settings
from backend.logging_config import configure_logging
from backend.db.database import check_connection, session_scope
from backend.routes import admin_routes, auth_routes, scan_routes, system_routes
from backend.services.egress_proxy import get_egress_proxy, shutdown_egress_proxy
from backend.services.recaptcha_service import captcha_config_problem
from backend.services.scan_manager import scan_manager

logger = logging.getLogger("aoda_shield")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    check_connection()                    # clear error when DATABASE_URL is wrong or the tables are missing
    with session_scope() as db:
        admin_routes.apply_settings(db)   # settings changed by a super admin override .env
    recovered = scan_manager.recover_interrupted()
    if recovered:
        logger.warning("Marked %d interrupted scan(s) as Failed", recovered)
    await get_egress_proxy()
    problem = captcha_config_problem()
    if problem:
        (logger.error if settings.is_production else logger.warning)("Human verification: %s", problem)
    if settings.is_production and "null" in settings.cors_origin_list:
        logger.error('CORS_ORIGINS contains "null"; it is ignored in production (any sandboxed page sends it)')
    logger.info("AODA Shield started (engines: %s; AI: %s)", ", ".join(settings.engines),
                f"Ollama {settings.ollama_model} at {settings.ollama_base_url}" if settings.ai_enabled
                else "off (OLLAMA_STATUS=off)")
    yield
    await scan_manager.shutdown()
    await shutdown_egress_proxy()


app = FastAPI(
    title="AODA Shield API",
    description="Website accessibility auditing platform – scan, user and super-admin API.",
    version="1.0.0",
    lifespan=lifespan,
)

_cors = [o for o in settings.cors_origin_list if not (settings.is_production and o == "null")]
if _cors:
    app.add_middleware(CORSMiddleware, allow_origins=_cors, allow_methods=["GET", "POST", "PATCH", "DELETE"],
                       allow_headers=["Content-Type", "X-Scan-Token"], allow_credentials=True)

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else ""


def request_origin_allowed(request: Request) -> bool:
    """True when a state-changing API request comes from this site or a configured trusted origin.

    Browsers always send the Origin header on POST (Referer is the fallback for old browsers). Requests
    without either header are refused as well. This blocks other websites from using the API through a
    visitor's browser; scripts can fake the header, which is why captcha and rate limits also apply.
    """
    origin = (request.headers.get("origin") or "").strip().lower()
    if not origin:
        origin = _origin_of(request.headers.get("referer") or "")
    if not origin:
        return False
    if origin == "null":
        return not settings.is_production and "null" in settings.cors_origin_list
    return origin == _origin_of(str(request.base_url)) or origin in settings.trusted_origin_list


@app.middleware("http")
async def origin_check(request: Request, call_next):
    if request.method in _UNSAFE_METHODS and request.url.path.startswith("/api/") \
            and not request_origin_allowed(request):
        logger.warning("Refused %s %s from origin %r (client %s)", request.method, request.url.path,
                       request.headers.get("origin") or request.headers.get("referer"),
                       request.client.host if request.client else "unknown")
        return JSONResponse(status_code=403, content={"detail": "Requests are only accepted from the AODA Shield website."})
    return await call_next(request)


_CAPTCHA_SRC = {"recaptcha": ("https://www.google.com/recaptcha/ https://www.gstatic.com/recaptcha/",
                              "https://www.google.com/recaptcha/ https://recaptcha.google.com/recaptcha/"),
                "turnstile": ("https://challenges.cloudflare.com", "https://challenges.cloudflare.com")}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    # "same-origin" (not "no-referrer"): with no-referrer, browsers send "Origin: null" even on same-origin
    # POST requests, which the origin check above would refuse. Nothing is sent to other websites.
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
        script_src, frame_src = _CAPTCHA_SRC.get(settings.captcha_provider.strip().lower(), _CAPTCHA_SRC["recaptcha"])
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https://www.gstatic.com; style-src 'self'; "
            f"script-src 'self' {script_src}; frame-src 'self' {frame_src}; connect-src 'self' {script_src}; "
            "object-src 'none'; base-uri 'none'; form-action 'self'")
    return response


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    errors = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err.get("loc", []) if p != "body")
        message = err.get("msg", "Invalid value")
        # Pydantic prefixes custom messages with "Value error, " – users should not see that.
        message = message.removeprefix("Value error, ").removeprefix("Assertion failed, ")
        if not field and ":" in message:          # model-level check: "email: this field is required"
            field, message = (part.strip() for part in message.split(":", 1))
        errors.append({"field": field, "message": message[:1].upper() + message[1:]})
    return JSONResponse(status_code=422, content={"detail": "Validation failed", "errors": errors})


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


app.include_router(scan_routes.router)
app.include_router(auth_routes.router)
app.include_router(system_routes.router)
app.include_router(admin_routes.router)

# Frontend (served last so /api routes take precedence).
app.mount("/", StaticFiles(directory=str(settings.frontend_dir), html=True), name="frontend")
