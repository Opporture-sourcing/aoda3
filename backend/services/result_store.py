"""Save the results of a finished scan in the database: crawled pages, consolidated issue types, element
instances, raw engine findings and the generated report files (the files themselves stay on disk)."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlsplit

from sqlalchemy import delete, insert, select

from backend.db.database import session_scope
from backend.db.models import (EngineFinding, IssueInstance, IssueType, IssueTypeWcag, ReportFile, Scan,
                               ScanEngineRun, ScanPage, ScanSubdomain, WcagCriterion)
from backend.engines.base import EngineRunResult
from backend.services import wcag_reference as wcag
from backend.services.consolidation import Consolidation
from backend.services.scan_store import engine_ids

logger = logging.getLogger(__name__)

_TEXT = 60000            # MySQL TEXT holds 65,535 bytes; leave room for multi-byte characters
_LEVEL_RANK = {"A": 0, "AA": 1, "AAA": 2}


def _cut(value: Optional[str], n: int) -> Optional[str]:
    if value is None:
        return None
    value = str(value)
    return value if len(value) <= n else value[: n - 1] + "…"


def url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def save_pages(db, scan: Scan, pages: Iterable[str], skipped: Iterable[dict] = ()) -> dict[str, int]:
    """Crawled pages (scanned) and skipped URLs. Returns url -> page id."""
    subs = {s.host: s.id for s in db.scalars(select(ScanSubdomain).where(ScanSubdomain.scan_id == scan.id))}
    db.execute(delete(ScanPage).where(ScanPage.scan_id == scan.id))
    ids: dict[str, int] = {}
    seen = set()
    rows = [(u, "scanned", None) for u in pages] + [(s.get("url", ""), "skipped", s.get("reason")) for s in skipped]
    for url, status, reason in rows:
        if not url or url in seen:
            continue
        seen.add(url)
        host = (urlsplit(url).hostname or "").lower()
        p = ScanPage(scan_id=scan.id, subdomain_id=subs.get(host), url=_cut(url, 2048), url_hash=url_hash(url),
                     status=status, error_message=_cut(reason, 1000))
        db.add(p)
        db.flush()
        ids[url] = p.id
    for host, sid in subs.items():   # pages per subdomain
        n = sum(1 for u in pages if (urlsplit(u).hostname or "").lower() == host)
        sub = db.get(ScanSubdomain, sid)
        sub.pages_scanned = n
        if sub.status == "pending":
            sub.status = "scanned" if n else "failed"
    return ids


def save_findings(scan_pk: int, results: list[EngineRunResult], cons: Consolidation, pages: list[str],
                  skipped: list[dict]) -> None:
    """Replace the findings of a scan with the given consolidation (also used when a report is rebuilt)."""
    eids = engine_ids()
    with session_scope() as db:
        scan = db.get(Scan, scan_pk)
        db.execute(delete(EngineFinding).where(EngineFinding.scan_id == scan_pk))
        db.execute(delete(IssueInstance).where(IssueInstance.scan_id == scan_pk))
        db.execute(delete(IssueType).where(IssueType.scan_id == scan_pk))
        page_ids = save_pages(db, scan, pages, skipped)
        known_sc = set(db.scalars(select(WcagCriterion.criterion)))
        runs = {r.engine_id: r.id for r in db.scalars(select(ScanEngineRun).where(ScanEngineRun.scan_id == scan_pk))}

        instance_of: dict[int, int] = {}            # id(Finding) -> issue_instances.id
        per_page: dict[int, int] = {}
        for order, t in enumerate(cons.issue_types):
            criteria = [c for c in t.wcag if c in known_sc]
            levels = [wcag.level(c) for c in criteria if wcag.level(c)]
            remediation = next((txt for _, txt, _ in t.remediation_sources if txt), None)
            row = IssueType(
                scan_id=scan_pk, type_key=_cut(t.id, 64), canonical_engine=eids.get(t.canonical_engine),
                canonical_rule=_cut(t.canonical_rule, 160), title=_cut(t.title, 500) or "Untitled issue",
                description=_cut(t.description, _TEXT), remediation=_cut(remediation, _TEXT), severity=t.severity,
                wcag_level=min(levels, key=lambda lv: _LEVEL_RANK[lv]) if levels else None,
                instance_count=len(t.instances), page_count=len(t.pages), engines_count=len(t.engines),
                needs_review=t.needs_review, merged_from=list(t.merged_from) or None,
                ai_title=_cut(t.ai_title, 500), ai_description=_cut(t.ai_description, _TEXT),
                ai_remediation=list(t.ai_remediation) or None, sort_order=order)
            db.add(row)
            db.flush()
            for c in criteria:
                db.add(IssueTypeWcag(issue_type_id=row.id, criterion=c))
            for inst in t.instances:
                pid = page_ids.get(inst.page_url)
                ii = IssueInstance(issue_type_id=row.id, scan_id=scan_pk, page_id=pid,
                                   page_url=_cut(inst.page_url, 2048), element_key=_cut(inst.element_key, 255) or "-",
                                   selector=_cut(inst.selector, _TEXT), xpath=_cut(inst.xpath, _TEXT),
                                   html_snippet=_cut(inst.html, _TEXT), severity=inst.severity,
                                   engines_count=len(inst.engines))
                db.add(ii)
                db.flush()
                for f in inst.findings:
                    instance_of[id(f)] = ii.id
                if pid and not inst.needs_review:
                    per_page[pid] = per_page.get(pid, 0) + 1
        for pid, n in per_page.items():
            db.get(ScanPage, pid).issues_total = n

        rows = []
        for r in results:
            run_id = runs.get(eids.get(r.engine, -1))
            if run_id is None:
                continue
            for f in r.findings:
                rows.append(dict(
                    scan_id=scan_pk, engine_run_id=run_id, instance_id=instance_of.get(id(f)),
                    rule_id=_cut(f.rule_id, 160) or "-", title=_cut(f.title, 500), description=_cut(f.description, _TEXT),
                    severity=f.severity if f.severity in wcag.SEVERITIES else "minor",
                    original_severity=_cut(f.original_severity, 40),
                    severity_source=f.severity_source if f.severity_source in ("engine", "derived") else "engine",
                    is_needs_review=bool(f.needs_review), wcag=list(f.wcag) or None, page_url=_cut(f.page_url, 2048),
                    selector=_cut(f.selector, _TEXT), xpath=_cut(f.xpath, _TEXT), node_path=_cut(f.node_path, _TEXT),
                    html_snippet=_cut(f.html, _TEXT), evidence=_cut(f.evidence, _TEXT),
                    remediation=_cut(f.remediation, _TEXT), help_url=_cut(f.help_url, 1024),
                    tags=list(f.tags) or None))
        for i in range(0, len(rows), 1000):
            db.execute(insert(EngineFinding), rows[i:i + 1000])
        logger.info("Scan %s: saved %d issue types and %d engine findings", scan.scan_uid, len(cons.issue_types),
                    len(rows))


_MIME = {"consolidated_pdf": "application/pdf", "consolidated_md": "text/markdown; charset=utf-8",
         "engine_md": "text/markdown; charset=utf-8", "engine_raw_json": "application/json", "zip": "application/zip"}


def save_report_files(scan_pk: int, site_dir: Path, files: list[tuple[str, Path, Optional[str]]]) -> None:
    """files: (file_type, absolute path, engine code or None). Replaces the scan's file list."""
    eids = engine_ids()
    with session_scope() as db:
        runs = {r.engine_id: r.id for r in db.scalars(select(ScanEngineRun).where(ScanEngineRun.scan_id == scan_pk))}
        db.execute(delete(ReportFile).where(ReportFile.scan_id == scan_pk))
        for ftype, path, engine in files:
            if not path or not path.is_file():
                continue
            try:
                rel = str(path.resolve().relative_to(site_dir.resolve()))
            except ValueError:
                continue
            db.add(ReportFile(scan_id=scan_pk, engine_run_id=runs.get(eids.get(engine, -1)) if engine else None,
                              file_type=ftype, file_name=path.name[:255], file_path=rel[:1024],
                              mime_type=_MIME[ftype], size_bytes=path.stat().st_size))


def collect_report_files(scan_dir: Path, engine_codes: Iterable[str]) -> list[tuple[str, Path, Optional[str]]]:
    """Files written by the pipeline in a scan folder."""
    from backend.services.report_service import ENGINE_REPORT_DIR
    from backend.utils.branding import engine_slug
    out: list[tuple[str, Path, Optional[str]]] = [("consolidated_pdf", scan_dir / "consolidated_report.pdf", None),
                                                  ("consolidated_md", scan_dir / "consolidated_report.md", None)]
    for code in engine_codes:
        for stem in dict.fromkeys((engine_slug(code), code)):
            md = scan_dir / ENGINE_REPORT_DIR / f"{stem}.md"
            if md.is_file():
                out.append(("engine_md", md, code))
                raw = scan_dir / ENGINE_REPORT_DIR / "raw" / f"{stem}.json"
                if raw.is_file():
                    out.append(("engine_raw_json", raw, code))
                break
    return out
