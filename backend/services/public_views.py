"""What the browser is allowed to see about a scan.

Engines are always shown by their configured alias (settings.engine_alias_map); real engine names,
internal paths and contact details are never returned by the public API.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import iso
from backend.db.models import ReportFile, Scan, ScanEngineRun
from backend.services import scan_store as ss
from backend.services.scan_store import STATUS_LABEL, EngineStatus, ScanStatus

EMPTY_ISSUES = {"total": 0, "critical": 0, "serious": 0, "moderate": 0, "minor": 0, "needs_review": 0}


def host_of(url: str) -> str:
    return urlsplit(url).hostname or url


def _runs(db: Session, scan: Scan) -> list[ScanEngineRun]:
    source = ss.report_source(db, scan)
    if source.id == scan.id:
        return list(scan.engine_runs)
    return list(db.scalars(select(ScanEngineRun).where(ScanEngineRun.scan_id == source.id)
                           .order_by(ScanEngineRun.engine_id)))


def engine_views(db: Session, scan: Scan) -> list[dict]:
    aliases = settings.engine_alias_map
    codes = ss.engine_codes()
    runs = _runs(db, scan)
    if not runs:   # waiting for another scan: show the engines as pending
        return [{"id": aliases[n]["id"], "name": aliases[n]["name"], "status": EngineStatus.PENDING}
                for n in settings.engines if n in aliases]
    return [{"id": aliases[codes[r.engine_id]]["id"], "name": aliases[codes[r.engine_id]]["name"], "status": r.status}
            for r in runs if codes.get(r.engine_id) in aliases]


def issues_of(scan: Scan) -> dict:
    return {"total": scan.issues_total, "critical": scan.issues_critical, "serious": scan.issues_serious,
            "moderate": scan.issues_moderate, "minor": scan.issues_minor, "needs_review": scan.needs_review}


def summary_view(scan: Scan) -> dict:
    return {
        "pages_scanned": scan.pages_scanned,
        "engines_completed": scan.engines_completed,
        "engines_total": scan.engines_total or len(settings.engines),
        "issues": issues_of(scan),
        "issue_types": scan.issue_types,
        "wcag_criteria": scan.wcag_criteria,
    }


def _base(scan: Scan) -> dict:
    return {"scan_id": scan.scan_uid, "website_url": scan.website.url, "scan_level": scan.scan_level,
            "subdomains": [s.host for s in scan.subdomains]}


def status_view(db: Session, scan: Scan) -> dict:
    view = {**_base(scan), "status": STATUS_LABEL.get(scan.status, scan.status), "progress": scan.progress,
            "current_stage": scan.current_stage or "Queued", "engines": engine_views(db, scan)}
    if scan.status == ScanStatus.COMPLETED:
        view["summary"] = summary_view(scan)
    if scan.status in (ScanStatus.FAILED, ScanStatus.CANCELLED):
        view["error_message"] = scan.error_message or "The scan failed."
    return view


def report_files(db: Session, scan: Scan) -> list[dict]:
    """Downloadable files of a completed scan: id, label, type, group, path, download name, report_file id."""
    source = ss.report_source(db, scan)
    folder = ss.site_dir(scan.website)
    slug = scan.website.site_key
    rows = list(db.scalars(select(ReportFile).where(ReportFile.scan_id == source.id)))
    run_engine = {r.id: ss.engine_codes().get(r.engine_id) for r in _runs(db, scan)}
    aliases = settings.engine_alias_map
    files: list[dict] = []
    for f in sorted(rows, key=lambda r: ("consolidated_pdf", "consolidated_md", "engine_md").index(r.file_type)
                    if r.file_type in ("consolidated_pdf", "consolidated_md", "engine_md") else 9):
        path = ss.resolve(folder, f.file_path)
        if path is None:
            continue
        if f.file_type == "consolidated_pdf":
            files.append({"id": "consolidated_pdf", "label": "Consolidated report (PDF)", "type": "pdf",
                          "group": "consolidated", "primary": True, "path": path, "row_id": f.id,
                          "download": f"{slug}_consolidated_report.pdf", "media_type": "application/pdf"})
        elif f.file_type == "consolidated_md":
            files.append({"id": "consolidated_md", "label": "Consolidated report (Markdown)", "type": "md",
                          "group": "consolidated", "path": path, "row_id": f.id,
                          "download": f"{slug}_consolidated_report.md", "media_type": "text/markdown; charset=utf-8"})
        elif f.file_type == "engine_md":
            code = run_engine.get(f.engine_run_id)
            a = aliases.get(code or "")
            if a:
                files.append({"id": a["id"], "label": f"{a['name']} report", "type": "md", "group": "engine",
                              "path": path, "row_id": f.id, "download": f"{slug}_{a['slug']}_report.md",
                              "media_type": "text/markdown; charset=utf-8"})
    return files


def public_files(files: list[dict]) -> list[dict]:
    return [{k: v for k, v in f.items() if k not in ("path", "download", "media_type", "row_id")} for f in files]


def report_view(db: Session, scan: Scan) -> dict:
    return {**_base(scan), "completed_at": iso(scan.completed_at), "summary": summary_view(scan),
            "files": public_files(report_files(db, scan))}


def find_file(db: Session, scan: Scan, file_id: str) -> Optional[dict]:
    return next((f for f in report_files(db, scan) if f["id"] == file_id), None)


def file_path_of(f: dict) -> Path:
    return f["path"]
