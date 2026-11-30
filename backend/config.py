"""Central configuration for AODA Shield.

All settings are read from environment variables (or a ``.env`` file in the project root).
Nothing secret is hard-coded; see ``.env.example`` for the full list.
"""
from __future__ import annotations

import shutil
from functools import lru_cache
import re
from pathlib import Path
from typing import List, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ALL_ENGINES = [
    "axe_core",
    "ibm_accessibility",
    "siteimprove_alfa",
    "pa11y",
    "sa11y",
    "lighthouse",
    "accessibility_insights",
]

# Product names of the seven engines. These are the ONLY engine names used in the UI, API responses,
# progress messages, reports, report file names and e-mails – the underlying open-source project names
# are never shown (see backend/utils/branding.py). ENGINE_ALIASES in .env can still override them.
ENGINE_BRANDS = {
    "axe_core": "Sentinel",
    "ibm_accessibility": "Bastion",
    "siteimprove_alfa": "Polaris",
    "pa11y": "Pathfinder",
    "sa11y": "Beacon",
    "lighthouse": "Atlas",
    "accessibility_insights": "Insight",
}

# Version shown for each engine in reports and the admin pages (Invinci product versions). The real version of
# the underlying open-source tool is kept only in the database (scan_engine_runs.engine_version) and logs,
# because it would identify the tool. Override with ENGINE_VERSIONS, e.g. "axe_core=Invinci-S1.1".
ENGINE_VERSIONS = {
    "axe_core": "Invinci-S1.0",
    "ibm_accessibility": "Invinci-B1.0",
    "siteimprove_alfa": "Invinci-P1.0",
    "pa11y": "Invinci-PF1.0",
    "sa11y": "Invinci-BC1.0",
    "lighthouse": "Invinci-A1.0",
    "accessibility_insights": "Invinci-I1.0",
}


def _pairs(text: str) -> dict:
    """"a=b,c=d" -> {"a": "b", "c": "d"} (empty keys or values are ignored)."""
    out = {}
    for part in text.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            if key.strip() and value.strip():
                out[key.strip()] = value.strip()
    return out


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Application -------------------------------------------------------------------------
    app_name: str = "AODA Shield"
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = ""  # comma-separated; empty = same-origin only
    app_host: str = "127.0.0.1"  # bind address used by start.sh (gunicorn)
    app_port: int = 8000  # bind port used by start.sh (gunicorn)

    # --- Database ----------------------------------------------------------------------------
    # MySQL 8 / MariaDB (XAMPP works), e.g. mysql+pymysql://aoda:PASSWORD@127.0.0.1:3306/aoda_shield?charset=utf8mb4
    # Create the tables once with backend/database/aoda_shield.sql. (Tests use sqlite.)
    # Either set DATABASE_URL, or leave it empty and set DB_HOST / DB_PORT / DB_USERNAME / DB_PASSWORD / DB_NAME –
    # the URL is then built from those (DATABASE_URL wins when both are set).
    database_url: str = ""
    db_host: str = ""
    db_port: int = 3306
    db_username: str = ""
    db_password: str = ""
    db_name: str = ""
    db_pool_size: int = 5
    db_echo: bool = False  # log every SQL statement (debugging only)

    # --- Paths -------------------------------------------------------------------------------
    output_dir: Path = PROJECT_ROOT / "output"
    data_dir: Path = PROJECT_ROOT / "data"  # logs
    frontend_dir: Path = PROJECT_ROOT / "frontend"
    node_engines_dir: Path = PROJECT_ROOT / "node_engines"

    # --- Branding (logo is configurable so the client logo can be dropped in later) ----------
    brand_logo_path: str = "assets/invinci-logo.png"  # relative to frontend/ (used by UI, PDF cover)
    brand_mark_path: str = "assets/invinci-mark.png"  # square brand mark (favicon, compact uses)
    brand_company_name: str = "Invinci"
    brand_primary_color: str = "#015181"  # Invinci brand book: primary blue
    brand_accent_color: str = "#f68b1f"  # Invinci brand book: orange (decorative accents only)

    # --- Runtime binaries --------------------------------------------------------------------
    node_binary: str = Field(default="node")
    chrome_path: str = Field(default="")  # empty = auto-detect
    chrome_no_sandbox: bool = False  # only needed when running as root (e.g. in Docker)

    # --- Crawl / scan limits -----------------------------------------------------------------
    max_pages_per_site: int = 10
    max_crawl_depth: int = 2
    browser_timeout_seconds: int = 45
    scan_timeout_seconds: int = 3600
    engine_timeout_seconds: int = 900
    retry_attempts: int = 2
    max_concurrent_scans: int = 1
    respect_robots_txt: bool = True
    enabled_engines: str = ",".join(ALL_ENGINES)

    # --- Security ----------------------------------------------------------------------------
    egress_allowed_ports: str = "80,443,8080,8443"
    allow_private_targets: bool = False  # NEVER enable in production; used only by tests
    # Origins (scheme://host[:port]) allowed to send POST requests to /api, in addition to the site itself
    # (the Host the request was sent to), PUBLIC_BASE_URL and CORS_ORIGINS. Browsers always send the Origin
    # header on POST, so a request from any other website is refused. Comma-separated.
    allowed_origins: str = ""

    # --- Rate limits (stored in the rate_limit_hits table, so they survive a restart) ------------
    rate_limit_scans_per_ip_hour: int = 5  # scan requests from one IP address per hour
    rate_limit_scans_per_email_day: int = 3  # scan requests for one e-mail address per 24 hours
    rate_limit_new_scans_per_site_hour: int = 1  # new (not reused) scans of one website per hour
    rate_limit_new_scans_per_day: int = 50  # new scans of all websites together per 24 hours (0 = no limit)

    # --- Scan options (Step 1 of the scan wizard) ----------------------------------------------
    max_subdomains: int = 5  # subdomains of the main website allowed in one scan
    default_scan_level: str = "AA"  # A | AA | AAA

    # --- Sign-in with password ------------------------------------------------------------------
    login_max_failed_attempts: int = 5  # failed passwords before the account is locked for a while
    login_lock_minutes: int = 15
    password_reset_hours: int = 2

    # --- Reports -------------------------------------------------------------------------------
    # The latest completed report of a website is reused (and re-sent) until a manual rescan.
    report_max_instances_per_issue: int = 25

    # --- Scan workflow (client MoM 17–18 Nov 2026) --------------------------------------------
    # Optional override of the engine product names (ENGINE_BRANDS), e.g. "axe_core=Sentinel,pa11y=Pathfinder".
    # Engines not listed keep their standard product name.
    engine_aliases: str = ""
    # Optional override of the engine versions shown in reports (ENGINE_VERSIONS), e.g. "axe_core=Invinci-S1.1".
    engine_versions: str = ""

    # --- Human verification ------------------------------------------------------------------
    # Provider: "recaptcha" (Google reCAPTCHA v2 checkbox) or "turnstile" (Cloudflare Turnstile).
    # The RECAPTCHA_* settings hold the keys of whichever provider is selected.
    captcha_provider: str = "recaptcha"
    recaptcha_enabled: bool = False
    recaptcha_site_key: str = ""
    recaptcha_secret_key: str = ""

    # --- Report access: e-mail verification + session ------------------------------------------
    secret_key: str = ""  # signs verification links, sessions and scan tokens – REQUIRED in production
    # Public address of the BACKEND (used in e-mail links), including any path prefix of the reverse proxy,
    # e.g. https://aoda.itsac.in/backend when nginx serves the API at /backend/api. Empty = request host.
    public_base_url: str = ""
    # Public address of the FRONTEND folder, used to redirect to dashboard.html after an e-mail link,
    # e.g. https://aoda.itsac.in/frontend. Empty = the frontend is served by this app at "/".
    frontend_base_url: str = ""
    verification_link_hours: int = 24
    session_days: int = 7
    email_reports_on_verify: bool = False  # also e-mail the report files after the address is verified

    # --- Ollama / AI -------------------------------------------------------------------------
    # on  = AI consolidation with Ollama (AI_REQUIRED decides what happens when Ollama fails)
    # off = Ollama is never called; reports are consolidated deterministically and do not mention AI
    ollama_status: str = "on"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b-instruct"
    ollama_timeout_seconds: int = 300
    ollama_temperature: float = 0.1
    ollama_batch_size: int = 12
    # Context window (tokens) requested from Ollama. Ollama's own default (often 4096) is too small for a
    # batch of issue types: the prompt is silently truncated. 0 = use the server's default.
    ollama_num_ctx: int = 16384
    # If true, a scan fails (with engine reports retained) when Ollama is unavailable.
    # If false, a deterministic consolidated report is produced and clearly labelled as such.
    ai_required: bool = True

    # --- AI report writer (OpenAI) ------------------------------------------------------------
    # After the seven engine reports, an OpenAI model writes the final consolidated report
    # (backend/services/openai_report.py). Without OPENAI_API_KEY the deterministic report is used.
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_seconds: int = 300
    openai_temperature: float = 0.2          # set to -1 for models that do not accept a temperature
    openai_max_output_tokens: int = 16000
    # Upper limit for the findings sent to the model (characters of JSON); larger scans are summarised.
    openai_max_input_chars: int = 180000

    # --- Email -------------------------------------------------------------------------------
    email_provider: str = "smtp"  # smtp | sendgrid | none
    email_from: str = ""
    email_from_name: str = "AODA Shield"
    # CC recipients added to every report e-mail (comma-separated). Managed only on the backend.
    email_cc: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True  # STARTTLS
    smtp_use_ssl: bool = False  # implicit TLS (port 465)
    smtp_timeout_seconds: int = 30
    # Above this total size the Markdown reports are attached as one zip (PDF always separate).
    email_max_attachments_mb: int = 15
    sendgrid_api_key: str = ""

    @field_validator("output_dir", "data_dir", "frontend_dir", "node_engines_dir", mode="after")
    @classmethod
    def _absolute(cls, v: Path) -> Path:
        return v if v.is_absolute() else (PROJECT_ROOT / v).resolve()

    # ---- derived helpers ----------------------------------------------------------------------
    @model_validator(mode="after")
    def _database_url_from_parts(self) -> "Settings":
        if not self.database_url.strip() and self.db_host and self.db_name:
            from sqlalchemy.engine import URL   # escapes special characters in the user name / password
            self.database_url = URL.create(
                "mysql+pymysql", username=self.db_username or None, password=self.db_password or None,
                host=self.db_host, port=self.db_port, database=self.db_name, query={"charset": "utf8mb4"},
            ).render_as_string(hide_password=False)
        return self

    @property
    def engines(self) -> List[str]:
        requested = [e.strip() for e in self.enabled_engines.split(",") if e.strip()]
        return [e for e in ALL_ENGINES if e in requested]

    @property
    def allowed_ports(self) -> set[int]:
        return {int(p) for p in self.egress_allowed_ports.split(",") if p.strip().isdigit()}

    @property
    def email_cc_list(self) -> List[str]:
        out: List[str] = []
        for item in self.email_cc.replace(";", ",").split(","):
            item = item.strip()
            if item and "@" in item and item.lower() not in (x.lower() for x in out):
                out.append(item)
        return out

    @property
    def engine_alias_map(self) -> dict:
        """engine name -> {"id": "engine_<n>", "name": <product name>, "slug": <file-name part>,
        "version": <product version>} (stable ids; the real engine names and versions are never exposed)."""
        custom, versions = _pairs(self.engine_aliases), _pairs(self.engine_versions)
        out = {}
        for i, name in enumerate(ALL_ENGINES, start=1):
            display = custom.get(name, ENGINE_BRANDS[name])
            slug = re.sub(r"[^a-z0-9]+", "_", display.lower()).strip("_") or f"engine_{i}"
            out[name] = {"id": f"engine_{i}", "name": display, "slug": slug,
                         "version": versions.get(name, ENGINE_VERSIONS[name])}
        return out

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def frontend_url(self, page: str) -> str:
        """URL of a frontend page (e.g. "dashboard.html?auth=verified") for redirects."""
        return f"{self.frontend_base_url.strip().rstrip('/')}/{page.lstrip('/')}"

    @property
    def ai_enabled(self) -> bool:
        return self.ollama_status.strip().lower() not in ("off", "false", "0", "no", "disabled")

    @property
    def openai_enabled(self) -> bool:
        return bool(self.openai_api_key.strip())

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in ("production", "prod")

    @property
    def trusted_origin_list(self) -> List[str]:
        """Origins allowed to send POST requests (besides the requested host itself)."""
        origins = [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]
        origins += [o.rstrip("/") for o in self.cors_origin_list]
        if self.public_base_url.strip():
            from urllib.parse import urlsplit
            parts = urlsplit(self.public_base_url.strip())
            if parts.scheme and parts.netloc:
                origins.append(f"{parts.scheme}://{parts.netloc}")
        return list(dict.fromkeys(o.lower() for o in origins))

    def resolved_chrome_path(self) -> Optional[str]:
        if self.chrome_path:
            return self.chrome_path
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                return found
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
