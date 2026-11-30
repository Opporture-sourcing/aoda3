#!/usr/bin/env python3
"""Import the scans stored in the old OUTPUT_DIR/<site>/file_history.json files into the database.

* One website row per site folder (the folder name stays the same, so the report files keep working).
* One scan row per history entry, with its engine runs, contacts, subdomains and report files.
* Users are created (status 'pending', no password) for the e-mail addresses that requested reports;
  contacts that verified their address keep access to their reports in the dashboard.
* --findings also rebuilds the consolidated issues / raw engine findings from the saved engine output
  (no crawl, no engines, no AI, no new PDF) so the super-admin issue views work for old scans too.

Safe to run more than once: scans that already exist in the database are skipped.
The JSON files are not changed or deleted.

Usage (from the project folder, with DATABASE_URL in .env):
  .venv/bin/python tools/migrate_json_to_db.py --dry-run
  .venv/bin/python tools/migrate_json_to_db.py --findings
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.db.database import session_scope  # noqa: E402
from backend.db.models import Scan, ScanContact, ScanEngineRun, ScanSubdomain, Website  # noqa: E402
from backend.db.seed import seed_reference_data  # noqa: E402
from backend.services import scan_store as ss  # noqa: E402
from backend.services.auth_service import get_or_create_user, normalize_email  # noqa: E402
from backend.services.result_store import collect_report_files, save_findings, save_report_files  # noqa: E402

STATUS = {"Completed": "completed", "Failed": "failed", "Started": "failed", "In Progress": "failed"}
EMAIL_STATUS = {"sent": "sent", "failed": "failed", "not_configured": "not_configured"}
ENGINE_STATUS = {"pending", "running", "completed", "failed", "skipped"}


def ts(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def ai_status(value: Optional[str]) -> str:
    if value == "completed":
        return "completed"
    return "off" if value in (None, "off") else "unavailable"


def import_site(site_dir: Path, dry_run: bool) -> tuple[int, int, list[str]]:
    doc = json.loads((site_dir / "file_history.json").read_text(encoding="utf-8"))
    imported, skipped, uids = 0, 0, []
    eids = ss.engine_ids()
    with session_scope() as db:
        site = db.scalar(select(Website).where(Website.site_key == site_dir.name))
        if site is None:
            identity = doc.get("site_id") or ss.site_identity(doc.get("normalized_url") or doc["url"])
            host = (identity.split("://", 1)[-1].split("/", 1)[0].split(":")[0]).lower()
            site = Website(site_key=site_dir.name, output_folder=site_dir.name, url=doc.get("url") or identity,
                           normalized_url=identity, host=host, base_domain=ss.base_domain(host),
                           name=doc.get("name") or host, created_at=ts(doc.get("created_at")) or ts("2026-01-01"))
            db.add(site)
            db.flush()
        by_uid: dict[str, Scan] = {}
        pending_links = []
        for e in doc.get("history", []):
            uid = e["scan_id"]
            if db.scalar(select(Scan.id).where(Scan.scan_uid == uid)):
                skipped += 1
                continue
            email = normalize_email(e.get("email") or "") or None
            owner = get_or_create_user(db, email, e.get("user_name") or "", e.get("phone") or "") if email else None
            issues = e.get("issues") or {}
            created = ts(e.get("timestamp")) or ts(doc.get("created_at"))
            status = STATUS.get(e.get("status"), "failed")
            scan = Scan(
                scan_uid=uid, website_id=site.id, user_id=owner.id if owner else None,
                requester_name=e.get("user_name") or None, requester_email=email,
                requester_phone=e.get("phone") or None, scan_level=e.get("scan_level") or "AA",
                status=status, current_stage=e.get("current_stage") if status != "failed" or e.get("status") == "Failed"
                else "Interrupted", progress=int(e.get("progress") or 0),
                pages_scanned=int(e.get("pages_scanned") or 0), issues_total=int(issues.get("total") or 0),
                issues_critical=int(issues.get("critical") or 0), issues_serious=int(issues.get("serious") or 0),
                issues_moderate=int(issues.get("moderate") or 0), issues_minor=int(issues.get("minor") or 0),
                needs_review=int(issues.get("needs_review") or 0), issue_types=int(e.get("issue_types") or 0),
                wcag_criteria=int(e.get("wcag_criteria") or 0), ai_status=ai_status(e.get("ai_status")),
                scan_folder=e.get("scan_folder"), email_status=EMAIL_STATUS.get(e.get("email_status") or "", "not_requested"),
                email_error=(e.get("email_error") or "")[:1000] or None,
                error_message=(e.get("error_message") or ("Scan interrupted (imported from the file history)."
                                                         if status == "failed" and e.get("status") != "Failed" else None)
                               or None),
                engines_total=len(e.get("engines") or []) or len(settings.engines),
                engines_completed=sum(1 for x in e.get("engines") or [] if x.get("status") == "completed"),
                queued_at=created, created_at=created, started_at=created, completed_at=ts(e.get("completed_at")),
                updated_at=ts(e.get("updated_at")) or created)
            if scan.progress > 100:
                scan.progress = 100
            scan.scan_folder = scan.scan_folder[:512] if scan.scan_folder else None
            scan.engine_runs = [ScanEngineRun(
                engine_id=eids[x["engine"]], status=x.get("status") if x.get("status") in ENGINE_STATUS else "skipped",
                engine_version=(x.get("engine_version") or "")[:40] or None, pages_scanned=int(x.get("pages_scanned") or 0),
                pages_failed=int(x.get("pages_failed") or 0), issue_count=int(x.get("issue_count") or 0),
                needs_review_count=int(x.get("needs_review_count") or 0), report_md_path=x.get("report"),
                error_message=(x.get("error_message") or "")[:2000] or None, started_at=ts(x.get("started_at")),
                finished_at=ts(x.get("finished_at")),
                duration_ms=int((ts(x["finished_at"]) - ts(x["started_at"])).total_seconds() * 1000)
                if ts(x.get("started_at")) and ts(x.get("finished_at")) else None)
                for x in e.get("engines") or [] if x.get("engine") in eids]
            scan.subdomains = [ScanSubdomain(host=(u.split("://", 1)[-1].split("/", 1)[0]).lower(), url=u, sort_order=i,
                                             status="scanned") for i, u in enumerate(e.get("subdomains") or [])]
            contacts = {}
            for c in e.get("contacts") or []:
                cm = normalize_email(c.get("email") or "")
                if cm and cm not in contacts:
                    u = get_or_create_user(db, cm, c.get("user_name") or "", c.get("phone") or "")
                    if c.get("verified_at"):
                        u.email_verified_at = u.email_verified_at or ts(c["verified_at"])
                        if u.status == "pending":
                            u.status = "active"
                    contacts[cm] = ScanContact(email=cm, user_id=u.id, full_name=c.get("user_name") or None,
                                               phone=c.get("phone") or None, requested_at=ts(c.get("requested_at")),
                                               verified_at=ts(c.get("verified_at")))
            scan.contacts = list(contacts.values())
            db.add(scan)
            db.flush()
            by_uid[uid] = scan
            pending_links.append((scan, e.get("reused_from_scan_id"), e.get("waiting_for_scan_id")))
            imported += 1
            uids.append(uid)
        for scan, reused, waiting in pending_links:
            ids = {u: s.id for u, s in by_uid.items()}
            lookup = lambda u: ids.get(u) or db.scalar(select(Scan.id).where(Scan.scan_uid == u))  # noqa: E731
            scan.reused_from_id = lookup(reused) if reused else None
            scan.waiting_for_id = lookup(waiting) if waiting else None
        latest = max(by_uid.values(), key=lambda s: s.created_at or datetime.min, default=None)
        if latest is not None:
            site.last_scan_id, site.last_scanned_at = latest.id, latest.created_at
        if dry_run:
            db.rollback()
    return imported, skipped, uids


def import_files(uids: list[str]) -> None:
    for uid in uids:
        with session_scope() as db:
            scan = ss.find_scan(db, uid)
            if scan is None or scan.reused_from_id or not scan.scan_folder:
                continue
            folder = ss.site_dir(scan.website)
            codes = [ss.engine_codes()[r.engine_id] for r in scan.engine_runs] or list(settings.engines)
            pk, scan_dir = scan.id, folder / scan.scan_folder
        save_report_files(pk, folder, collect_report_files(scan_dir, codes))


async def import_findings(uids: list[str]) -> None:
    from backend.services.consolidation import consolidate
    from backend.services.report_rebuild import load_engine_result
    from backend.services.scan_manager import in_level
    for uid in uids:
        with session_scope() as db:
            scan = ss.find_scan(db, uid)
            if scan is None or scan.reused_from_id or not scan.scan_folder or scan.status != "completed":
                continue
            scan_dir = ss.site_dir(scan.website) / scan.scan_folder
            codes = [ss.engine_codes()[r.engine_id] for r in scan.engine_runs]
            pk, level = scan.id, scan.scan_level
        crawl_file = scan_dir / "crawl.json"
        if not crawl_file.is_file():
            continue
        crawl = json.loads(crawl_file.read_text(encoding="utf-8"))
        pages = crawl.get("pages") or []
        results = [await load_engine_result(n, scan_dir, pages, None) for n in codes]
        in_scope = [replace(r, findings=[f for f in r.findings if in_level(f, level)]) for r in results]
        save_findings(pk, results, consolidate(in_scope), pages, crawl.get("skipped") or [])
        print(f"    findings rebuilt for {uid}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="show what would be imported, change nothing")
    ap.add_argument("--findings", action="store_true", help="also rebuild issues/findings from saved engine output")
    args = ap.parse_args()
    with session_scope() as db:
        seed_reference_data(db)
    total = 0
    for history in sorted(settings.output_dir.glob("*/file_history.json")):
        site_dir = history.parent
        try:
            imported, skipped, uids = import_site(site_dir, args.dry_run)
        except (OSError, ValueError, KeyError) as exc:
            print(f"{site_dir.name}: SKIPPED – {exc.__class__.__name__}: {exc}")
            continue
        print(f"{site_dir.name}: {imported} scan(s) {'would be ' if args.dry_run else ''}imported, {skipped} already present")
        total += imported
        if not args.dry_run and uids:
            import_files(uids)
            if args.findings:
                asyncio.run(import_findings(uids))
    print(f"Done: {total} scan(s) {'would be ' if args.dry_run else ''}imported.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
