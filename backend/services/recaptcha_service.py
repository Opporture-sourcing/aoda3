"""Human verification (server side): Google reCAPTCHA v2 or Cloudflare Turnstile.

CAPTCHA_PROVIDER selects the provider; RECAPTCHA_ENABLED / RECAPTCHA_SITE_KEY / RECAPTCHA_SECRET_KEY hold
its keys. Both providers use the same verification API (secret + response token + optional remote IP).
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from backend.config import settings

logger = logging.getLogger(__name__)
VERIFY_URL = "https://www.google.com/recaptcha/api/siteverify"
VERIFY_URLS = {
    "recaptcha": VERIFY_URL,
    "turnstile": "https://challenges.cloudflare.com/turnstile/v0/siteverify",
}
PROVIDER_NAMES = {"recaptcha": "Google reCAPTCHA", "turnstile": "Cloudflare Turnstile"}

# Public test keys of both providers: they accept every token, so they give no protection.
_TEST_SECRETS = {"6LeIxAcTAAAAAGG-vFI1TnRWxMZNFuojJ4WifJWe"}
_TEST_SECRET_PREFIXES = ("1x0000000000000000000000000000000", "2x0000000000000000000000000000000",
                         "3x0000000000000000000000000000000")


class CaptchaError(RuntimeError):
    pass


def provider() -> str:
    name = settings.captcha_provider.strip().lower()
    return name if name in VERIFY_URLS else "recaptcha"


def is_test_secret(secret: str) -> bool:
    return secret in _TEST_SECRETS or secret.startswith(_TEST_SECRET_PREFIXES)


def captcha_config_problem() -> Optional[str]:
    """Why the configured human verification does not protect the scan form (None when it does)."""
    if settings.captcha_provider.strip().lower() not in VERIFY_URLS:
        return f"CAPTCHA_PROVIDER '{settings.captcha_provider}' is unknown; use 'recaptcha' or 'turnstile'."
    if not settings.recaptcha_enabled:
        return "disabled (RECAPTCHA_ENABLED=false); anyone can submit scans with a script."
    if not settings.recaptcha_site_key or not settings.recaptcha_secret_key:
        return "RECAPTCHA_SITE_KEY / RECAPTCHA_SECRET_KEY are not set; scan requests will be refused."
    if is_test_secret(settings.recaptcha_secret_key):
        return ("a public TEST secret key is configured; it accepts every request"
                + (" and is refused in production." if settings.is_production else "."))
    return None


async def verify_captcha(token: str, remote_ip: Optional[str] = None,
                         transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
    """Raise CaptchaError unless the token is valid. No-op when RECAPTCHA_ENABLED=false."""
    if not settings.recaptcha_enabled:
        return
    secret = settings.recaptcha_secret_key
    if not secret or (settings.is_production and is_test_secret(secret)):
        raise CaptchaError("Human verification is not configured on the server.")
    if not token:
        raise CaptchaError("Please complete the human verification.")
    data = {"secret": secret, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    name = provider()
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport) as client:
            resp = await client.post(VERIFY_URLS[name], data=data)
        result = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("%s verification request failed: %s", PROVIDER_NAMES[name], exc)
        raise CaptchaError("Human verification could not be checked. Please try again.") from exc
    if not result.get("success"):
        logger.info("%s rejected: %s", PROVIDER_NAMES[name], result.get("error-codes"))
        raise CaptchaError("Human verification failed or expired. Please try again.")
