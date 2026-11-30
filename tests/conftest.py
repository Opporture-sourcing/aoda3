"""Test configuration: isolate data/output directories before the backend is imported."""
import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="aoda_test_"))
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_TMP / 'aoda_test.db'}",
    "DATA_DIR": str(_TMP / "data"),
    "OUTPUT_DIR": str(_TMP / "output"),
    "EMAIL_PROVIDER": "none",
    "AI_REQUIRED": "false",
    "OPENAI_API_KEY": "",          # never call the real OpenAI API from the tests
    "OLLAMA_STATUS": "on",
    "RESPECT_ROBOTS_TXT": "false",
    "RECAPTCHA_ENABLED": "false",
    "SECRET_KEY": "test-secret-key",
    "ENGINE_ALIASES": "",
    "PUBLIC_BASE_URL": "",
    "FRONTEND_BASE_URL": "",
    "EMAIL_REPORTS_ON_VERIFY": "false",
    "APP_ENV": "development",
    "CORS_ORIGINS": "",
    "ALLOWED_ORIGINS": "",
    "CAPTCHA_PROVIDER": "recaptcha",
    # Generous limits for the workflow tests; the rate-limit tests lower them with monkeypatch.
    "RATE_LIMIT_SCANS_PER_IP_HOUR": "1000",
    "RATE_LIMIT_SCANS_PER_EMAIL_DAY": "1000",
    "RATE_LIMIT_NEW_SCANS_PER_SITE_HOUR": "1000",
    "RATE_LIMIT_NEW_SCANS_PER_DAY": "1000",
})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from backend.db.database import create_all_for_tests  # noqa: E402
from backend.engines.base import Finding  # noqa: E402

create_all_for_tests()   # tables from the ORM models + reference data (engines, WCAG criteria, settings)


@pytest.fixture
def tmp_root() -> Path:
    return _TMP


def make_finding(**kw) -> Finding:
    base = dict(engine="axe_core", rule_id="image-alt", title="Images must have alternate text",
                description="desc", severity="critical", original_severity="violations:critical",
                severity_source="engine", wcag=["1.1.1"], page_url="https://example.com/",
                html='<img src="a.png">', selector="img", xpath="/html[1]/body[1]/img[1]",
                evidence="Element has no alt attribute", remediation="Add alt", help_url="", needs_review=False)
    base.update(kw)
    return Finding(**base)
