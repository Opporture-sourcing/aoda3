"""ORM models – one class per table of backend/database/aoda_shield.sql (keep both in sync).

All DATETIME columns hold naive UTC values (see database.utcnow).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Enum, ForeignKey, Integer, SmallInteger, String,
                        Text, UniqueConstraint, func)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.db.database import utcnow

# BIGINT UNSIGNED AUTO_INCREMENT in MySQL; sqlite only auto-increments "INTEGER PRIMARY KEY".
BigId = BigInteger().with_variant(Integer, "sqlite")
TinyId = SmallInteger().with_variant(Integer, "sqlite")

SEVERITY = Enum("critical", "serious", "moderate", "minor", name="severity")
LEVEL = Enum("A", "AA", "AAA", name="wcag_level")


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


def _now_col(onupdate: bool = False):
    return mapped_column(DateTime, nullable=False, default=utcnow, server_default=func.now(),
                         **({"onupdate": utcnow} if onupdate else {}))


# ===================================================================================== users & auth
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(254), unique=True, nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    password_hash: Mapped[Optional[str]] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(Enum("super_admin", "user", name="user_role"), nullable=False, default="user")
    status: Mapped[str] = mapped_column(Enum("pending", "active", "inactive", name="user_status"), nullable=False,
                                        default="pending")
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_login_ip: Mapped[Optional[str]] = mapped_column(String(45))
    failed_login_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime)
    password_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_by: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col(onupdate=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigId, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    user_agent: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = _now_col()
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    user: Mapped[User] = relationship()


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    purpose: Mapped[str] = mapped_column(
        Enum("verify_email", "sign_in_link", "password_reset", "invite", name="token_purpose"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    scan_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scans.id", ondelete="SET NULL"))
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    created_at: Mapped[datetime] = _now_col()
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(
        Enum("wrong_password", "unknown_email", "inactive", "locked", "not_verified", name="login_failure"))
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    user_agent: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = _now_col()


# ===================================================================================== reference data
class EngineRef(Base):
    __tablename__ = "engines"

    id: Mapped[int] = mapped_column(TinyId, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255))
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col(onupdate=True)


class WcagCriterion(Base):
    __tablename__ = "wcag_criteria"

    criterion: Mapped[str] = mapped_column(String(8), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    level: Mapped[str] = mapped_column(LEVEL, nullable=False)
    introduced_in: Mapped[str] = mapped_column(Enum("2.0", "2.1", "2.2", name="wcag_version"), nullable=False)
    aoda_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


# ===================================================================================== websites & scans
class Website(Base):
    __tablename__ = "websites"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    site_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    normalized_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    host: Mapped[str] = mapped_column(String(253), nullable=False)
    base_domain: Mapped[str] = mapped_column(String(253), nullable=False)
    name: Mapped[Optional[str]] = mapped_column(String(255))
    output_folder: Mapped[Optional[str]] = mapped_column(String(512))
    last_scan_id: Mapped[Optional[int]] = mapped_column(
        BigId, ForeignKey("scans.id", ondelete="SET NULL", use_alter=True, name="fk_websites_last_scan"))
    last_scanned_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col(onupdate=True)


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_uid: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    website_id: Mapped[int] = mapped_column(BigId, ForeignKey("websites.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    requester_name: Mapped[Optional[str]] = mapped_column(String(120))
    requester_email: Mapped[Optional[str]] = mapped_column(String(254))
    requester_phone: Mapped[Optional[str]] = mapped_column(String(32))
    scan_level: Mapped[str] = mapped_column(LEVEL, nullable=False, default="AA")
    force_rescan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reused_from_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scans.id", ondelete="SET NULL"))
    waiting_for_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scans.id", ondelete="SET NULL"))
    max_pages_per_site: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=20)
    max_crawl_depth: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        Enum("queued", "running", "completed", "failed", "cancelled", name="scan_status"), nullable=False,
        default="queued")
    current_stage: Mapped[Optional[str]] = mapped_column(String(80))
    progress: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    pages_scanned: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    issues_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issues_critical: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issues_serious: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issues_moderate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issues_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    needs_review: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issue_types: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wcag_criteria: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    engines_completed: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    engines_total: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=7)
    ai_status: Mapped[str] = mapped_column(Enum("off", "completed", "unavailable", name="ai_status"), nullable=False,
                                           default="off")
    scan_folder: Mapped[Optional[str]] = mapped_column(String(512))
    report_unlocked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    email_status: Mapped[str] = mapped_column(
        Enum("not_requested", "pending", "sent", "failed", "not_configured", name="email_status"), nullable=False,
        default="not_requested")
    email_error: Mapped[Optional[str]] = mapped_column(String(1000))
    error_message: Mapped[Optional[str]] = mapped_column(String(2000))
    client_ip: Mapped[Optional[str]] = mapped_column(String(45))
    user_agent: Mapped[Optional[str]] = mapped_column(String(512))
    captcha_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancelled_by: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    queued_at: Mapped[datetime] = _now_col()
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col(onupdate=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    website: Mapped[Website] = relationship(foreign_keys=[website_id], lazy="joined")
    user: Mapped[Optional[User]] = relationship(foreign_keys=[user_id])
    subdomains: Mapped[list["ScanSubdomain"]] = relationship(back_populates="scan", cascade="all, delete-orphan",
                                                             order_by="ScanSubdomain.sort_order")
    engine_runs: Mapped[list["ScanEngineRun"]] = relationship(back_populates="scan", cascade="all, delete-orphan",
                                                              order_by="ScanEngineRun.engine_id")
    contacts: Mapped[list["ScanContact"]] = relationship(back_populates="scan", cascade="all, delete-orphan")

    ACTIVE = ("queued", "running")


class ScanContact(Base):
    __tablename__ = "scan_contacts"
    __table_args__ = (UniqueConstraint("scan_id", "email", name="uq_scan_contact"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    full_name: Mapped[Optional[str]] = mapped_column(String(120))
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    requested_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = _now_col()

    scan: Mapped[Scan] = relationship(back_populates="contacts")


class ScanSubdomain(Base):
    __tablename__ = "scan_subdomains"
    __table_args__ = (UniqueConstraint("scan_id", "host", name="uq_scan_subdomain"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    host: Mapped[str] = mapped_column(String(253), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    pages_scanned: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    status: Mapped[str] = mapped_column(Enum("pending", "scanned", "failed", name="subdomain_status"),
                                        nullable=False, default="pending")
    error_message: Mapped[Optional[str]] = mapped_column(String(1000))
    sort_order: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = _now_col()

    scan: Mapped[Scan] = relationship(back_populates="subdomains")


class ScanPage(Base):
    __tablename__ = "scan_pages"
    __table_args__ = (UniqueConstraint("scan_id", "url_hash", name="uq_scan_page"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    subdomain_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scan_subdomains.id", ondelete="SET NULL"))
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    page_title: Mapped[Optional[str]] = mapped_column(String(512))
    crawl_depth: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    http_status: Mapped[Optional[int]] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(Enum("scanned", "failed", "skipped", name="page_status"), nullable=False,
                                        default="scanned")
    error_message: Mapped[Optional[str]] = mapped_column(String(1000))
    issues_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _now_col()


class ScanEngineRun(Base):
    __tablename__ = "scan_engine_runs"
    __table_args__ = (UniqueConstraint("scan_id", "engine_id", name="uq_scan_engine"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    engine_id: Mapped[int] = mapped_column(TinyId, ForeignKey("engines.id"), nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("pending", "running", "completed", "failed", "skipped", name="engine_status"), nullable=False,
        default="pending")
    engine_version: Mapped[Optional[str]] = mapped_column(String(40))
    pages_scanned: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    pages_failed: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    issue_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    needs_review_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    report_md_path: Mapped[Optional[str]] = mapped_column(String(512))
    raw_json_path: Mapped[Optional[str]] = mapped_column(String(512))
    notes: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    error_message: Mapped[Optional[str]] = mapped_column(String(2000))
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer)

    scan: Mapped[Scan] = relationship(back_populates="engine_runs")
    engine: Mapped[EngineRef] = relationship(lazy="joined")


# ===================================================================================== findings
class IssueType(Base):
    __tablename__ = "issue_types"
    __table_args__ = (UniqueConstraint("scan_id", "type_key", name="uq_issue_type"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    type_key: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_engine: Mapped[Optional[int]] = mapped_column(TinyId, ForeignKey("engines.id", ondelete="SET NULL"))
    canonical_rule: Mapped[Optional[str]] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    remediation: Mapped[Optional[str]] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(SEVERITY, nullable=False)
    wcag_level: Mapped[Optional[str]] = mapped_column(LEVEL)
    instance_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    engines_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    merged_from: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    ai_title: Mapped[Optional[str]] = mapped_column(String(500))
    ai_description: Mapped[Optional[str]] = mapped_column(Text)
    ai_remediation: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _now_col()


class IssueTypeWcag(Base):
    __tablename__ = "issue_type_wcag"

    issue_type_id: Mapped[int] = mapped_column(BigId, ForeignKey("issue_types.id", ondelete="CASCADE"),
                                               primary_key=True)
    criterion: Mapped[str] = mapped_column(String(8), ForeignKey("wcag_criteria.criterion"), primary_key=True)


class IssueInstance(Base):
    __tablename__ = "issue_instances"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    issue_type_id: Mapped[int] = mapped_column(BigId, ForeignKey("issue_types.id", ondelete="CASCADE"), nullable=False)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    page_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scan_pages.id", ondelete="SET NULL"))
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    element_key: Mapped[str] = mapped_column(String(255), nullable=False)
    selector: Mapped[Optional[str]] = mapped_column(Text)
    xpath: Mapped[Optional[str]] = mapped_column(Text)
    html_snippet: Mapped[Optional[str]] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(SEVERITY, nullable=False)
    engines_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    created_at: Mapped[datetime] = _now_col()


class EngineFinding(Base):
    __tablename__ = "engine_findings"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    engine_run_id: Mapped[int] = mapped_column(BigId, ForeignKey("scan_engine_runs.id", ondelete="CASCADE"),
                                               nullable=False)
    instance_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("issue_instances.id", ondelete="SET NULL"))
    rule_id: Mapped[str] = mapped_column(String(160), nullable=False)
    title: Mapped[Optional[str]] = mapped_column(String(500))
    description: Mapped[Optional[str]] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(SEVERITY, nullable=False)
    original_severity: Mapped[Optional[str]] = mapped_column(String(40))
    severity_source: Mapped[str] = mapped_column(Enum("engine", "derived", name="severity_source"), nullable=False,
                                                 default="engine")
    is_needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    wcag: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    selector: Mapped[Optional[str]] = mapped_column(Text)
    xpath: Mapped[Optional[str]] = mapped_column(Text)
    node_path: Mapped[Optional[str]] = mapped_column(Text)
    html_snippet: Mapped[Optional[str]] = mapped_column(Text)
    evidence: Mapped[Optional[str]] = mapped_column(Text)
    remediation: Mapped[Optional[str]] = mapped_column(Text)
    help_url: Mapped[Optional[str]] = mapped_column(String(1024))
    tags: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = _now_col()


# ===================================================================================== reports & e-mail
class ReportFile(Base):
    __tablename__ = "report_files"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    scan_id: Mapped[int] = mapped_column(BigId, ForeignKey("scans.id", ondelete="CASCADE"), nullable=False)
    engine_run_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scan_engine_runs.id", ondelete="SET NULL"))
    file_type: Mapped[str] = mapped_column(
        Enum("consolidated_pdf", "consolidated_md", "engine_md", "engine_raw_json", "zip", name="report_file_type"),
        nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = _now_col()


class ReportDownload(Base):
    __tablename__ = "report_downloads"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    report_file_id: Mapped[int] = mapped_column(BigId, ForeignKey("report_files.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    user_agent: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = _now_col()


class EmailLog(Base):
    __tablename__ = "email_logs"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    email_type: Mapped[str] = mapped_column(
        Enum("report", "verification", "sign_in_link", "password_reset", "invite", "notification", name="email_type"),
        nullable=False)
    scan_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scans.id", ondelete="SET NULL"))
    user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    to_email: Mapped[str] = mapped_column(String(254), nullable=False)
    cc_emails: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(Enum("smtp", "sendgrid", "none", name="email_provider"), nullable=False,
                                          default="smtp")
    provider_msg_id: Mapped[Optional[str]] = mapped_column(String(255))
    attachments: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(Enum("queued", "sent", "failed", name="email_log_status"), nullable=False,
                                        default="queued")
    error_message: Mapped[Optional[str]] = mapped_column(String(1000))
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = _now_col()


# ===================================================================================== security
class CaptchaVerification(Base):
    __tablename__ = "captcha_verifications"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(Enum("recaptcha", "turnstile", name="captcha_provider"), nullable=False,
                                          default="recaptcha")
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    hostname: Mapped[Optional[str]] = mapped_column(String(253))
    error_codes: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    scan_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("scans.id", ondelete="SET NULL"))
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    created_at: Mapped[datetime] = _now_col()


class RateLimitHit(Base):
    __tablename__ = "rate_limit_hits"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    bucket_key: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)


# ===================================================================================== admin
class SystemSetting(Base):
    __tablename__ = "system_settings"

    setting_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    setting_value: Mapped[Any] = mapped_column(JSON, nullable=False)
    value_type: Mapped[str] = mapped_column(Enum("int", "bool", "string", "list", name="setting_type"), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255))
    updated_by: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = _now_col(onupdate=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[Optional[int]] = mapped_column(BigId, ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_type: Mapped[str] = mapped_column(
        Enum("user", "scan", "website", "setting", "engine", "report", "session", name="audit_entity"), nullable=False)
    entity_id: Mapped[Optional[str]] = mapped_column(String(64))
    old_values: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    new_values: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45))
    user_agent: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = _now_col()

    actor: Mapped[Optional[User]] = relationship()
