"""Reference data (engines, WCAG criteria, default settings) – the same rows as the seed section of
backend/database/aoda_shield.sql. Used for sqlite/tests and by tools to top up a database after an upgrade."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import ALL_ENGINES, ENGINE_BRANDS
from backend.db.models import EngineRef, SystemSetting, WcagCriterion
from backend.services.wcag_reference import AODA_EXEMPT, WCAG_CRITERIA

ENGINE_DESCRIPTIONS = {
    "axe_core": "Rule-based automated WCAG checks",
    "ibm_accessibility": "Enterprise accessibility rule set",
    "siteimprove_alfa": "ACT-rules based conformance checks",
    "pa11y": "WCAG 2 AA page checks",
    "sa11y": "Content and readability checks",
    "lighthouse": "Accessibility audit with an overall score",
    "accessibility_insights": "Automated checks plus items for manual review",
}

# key: (value, type, description) – editable by a super admin (PATCH /api/admin/settings)
DEFAULT_SETTINGS = {
    "max_pages_per_site": (20, "int", "Pages crawled per website or subdomain"),
    "max_crawl_depth": (1, "int", "Link depth followed from the start page"),
    "max_subdomains": (5, "int", "Subdomains allowed per scan (Step 1)"),
    "default_scan_level": ("AA", "string", "Pre-selected scanning level: A, AA or AAA"),
    "captcha_enabled": (True, "bool", "Require Google reCAPTCHA in Step 2"),
    "rate_scans_per_ip_hour": (5, "int", "New scans per IP address per hour"),
    "rate_scans_per_email_day": (3, "int", "New scans per e-mail address per day"),
    "rate_scans_per_site_hour": (1, "int", "New scans per website per hour"),
    "rate_scans_per_day_total": (50, "int", "New scans per day for the whole system"),
    "verification_link_hours": (24, "int", "Validity of e-mail verification links"),
    "session_days": (7, "int", "Sign-in session length"),
    "email_cc": ([], "list", "Addresses copied on every report e-mail"),
    "email_attach_engine_reports": (False, "bool", "Attach the 7 engine reports (false = consolidated PDF only)"),
}


def seed_reference_data(db: Session) -> None:
    """Insert missing reference rows (never overwrites existing values)."""
    have = set(db.scalars(select(EngineRef.code)))
    for i, code in enumerate(ALL_ENGINES, start=1):
        if code not in have:
            db.add(EngineRef(code=code, display_name=ENGINE_BRANDS[code], description=ENGINE_DESCRIPTIONS.get(code),
                             sort_order=i))
    have_sc = set(db.scalars(select(WcagCriterion.criterion)))
    for sc, (title, level, version) in WCAG_CRITERIA.items():
        if sc not in have_sc:
            db.add(WcagCriterion(criterion=sc, title=title, level=level, introduced_in=version,
                                 aoda_required=not (level == "AAA" or sc in AODA_EXEMPT)))
    have_set = set(db.scalars(select(SystemSetting.setting_key)))
    for key, (value, vtype, desc) in DEFAULT_SETTINGS.items():
        if key not in have_set:
            db.add(SystemSetting(setting_key=key, setting_value=value, value_type=vtype, description=desc))
    db.flush()
