"""UI configuration and service health endpoints (used by the scan page)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter

from backend.config import settings
from backend.schemas import SCAN_LEVELS
from backend.services.ollama_service import OllamaClient, OllamaUnavailableError
from backend.services.recaptcha_service import provider as captcha_provider

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/config", summary="Public UI configuration (branding, limits, engine aliases)")
def ui_config() -> dict:
    aliases = settings.engine_alias_map
    return {
        "app_name": settings.app_name,
        "brand_company_name": settings.brand_company_name,
        "brand_logo_path": settings.brand_logo_path,
        "max_pages_per_site": settings.max_pages_per_site,
        "max_crawl_depth": settings.max_crawl_depth,
        "max_subdomains": settings.max_subdomains,
        "scan_levels": [{**lv, "recommended": lv["id"] == "AA"} for lv in SCAN_LEVELS],
        "default_level": settings.default_scan_level,
        # Only the engine product names – the underlying engine names are never shown to users.
        "engines": [{"id": aliases[n]["id"], "name": aliases[n]["name"]} for n in settings.engines if n in aliases],
        "recaptcha": {"enabled": settings.recaptcha_enabled, "site_key": settings.recaptcha_site_key,
                      "provider": captcha_provider()},
    }


@router.get("/health", summary="Service health (no internal paths are exposed)")
async def health() -> dict:
    node_ok = False
    try:
        proc = await asyncio.create_subprocess_exec(settings.node_binary, "--version",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        node_ok = proc.returncode == 0 and bool(out.strip())
    except Exception:
        pass
    result = {
        "status": "ok",
        "browser": bool(settings.resolved_chrome_path()),
        "engine_runtime": node_ok and (settings.node_engines_dir / "node_modules").exists(),
        "email": settings.email_provider.lower() != "none",
    }
    if settings.ai_enabled:  # OLLAMA_STATUS=off: Ollama is not part of the service, so it is not reported
        try:
            await OllamaClient().health()
            result["ai"] = True
        except OllamaUnavailableError:
            result["ai"] = False
        result["ai_required"] = settings.ai_required
    return result
