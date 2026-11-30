#!/usr/bin/env python3
"""Regenerate the consolidated report of a finished scan from its saved engine output.

The website is NOT crawled and the seven engines are NOT run again: their raw output saved in
<scan_folder>/engine_reports/raw/*.json is parsed again, then consolidation, AI (Ollama), Markdown and
PDF run as in a normal scan. consolidated_report.md/.pdf in the same scan folder are replaced and the
scan's findings and summary in the database are updated.

Usage (from the project folder):
  .venv/bin/python tools/regenerate_report.py www_itsabacus_com            # latest scan of the site
  .venv/bin/python tools/regenerate_report.py www_itsabacus_com --scan scan_001
  .venv/bin/python tools/regenerate_report.py 20261119121236-0f29700f      # by scan id
  options: --no-ai     deterministic report only (no Ollama)
           --email     e-mail the new report to the address entered in the scan form
           --force     also rebuild a scan still marked "In Progress" (e.g. stuck, or server restarted)
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import settings  # noqa: E402
from backend.logging_config import configure_logging  # noqa: E402
from sqlalchemy import select  # noqa: E402

from backend.db.database import session_scope  # noqa: E402
from backend.db.models import Scan, Website  # noqa: E402
from backend.services.scan_manager import scan_manager  # noqa: E402
from backend.services.scan_store import find_scan  # noqa: E402


def resolve_scan_id(target: str, scan_folder: str | None) -> str:
    with session_scope() as db:
        if find_scan(db, target):
            return target
        site = db.scalar(select(Website).where(Website.site_key == target))
        if site is None:
            sys.exit(f"'{target}' is neither a scan id nor a website folder name (websites.site_key)")
        q = select(Scan).where(Scan.website_id == site.id, Scan.scan_folder.is_not(None),
                               Scan.reused_from_id.is_(None), Scan.deleted_at.is_(None))
        if scan_folder:
            q = q.where(Scan.scan_folder == scan_folder)
        scan = db.scalar(q.order_by(Scan.id.desc()))
        if scan is None:
            sys.exit(f"No scan{f' in {scan_folder}' if scan_folder else ''} found for {target}")
        return scan.scan_uid


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="website folder name (e.g. www_itsabacus_com) or scan id")
    ap.add_argument("--scan", help="scan folder, e.g. scan_001 (default: latest)")
    ap.add_argument("--no-ai", action="store_true", help="skip Ollama, deterministic report only")
    ap.add_argument("--email", action="store_true", help="e-mail the regenerated report")
    ap.add_argument("--force", action="store_true", help="rebuild even if the scan is marked In Progress")
    args = ap.parse_args()

    configure_logging()  # logs to the terminal and to data/logs/aoda_shield.log

    scan_id = resolve_scan_id(args.target, args.scan)
    print(f"Rebuilding report of scan {scan_id} "
          f"(AI: {'off' if args.no_ai or not settings.ai_enabled else settings.ollama_model + ' @ ' + settings.ollama_base_url})")
    try:
        outcome = await scan_manager.rebuild_report(scan_id, use_ai=not args.no_ai, send_email=args.email,
                                                    force=args.force)
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"\nDone. AI: {outcome.ai_status}" + (f" ({outcome.ai_message})" if outcome.ai_message else ""))
    print(f"  {outcome.markdown_path}\n  {outcome.pdf_path}")
    if args.email:
        with session_scope() as db:
            scan = find_scan(db, scan_id)
            print(f"  e-mail: {scan.email_status} {scan.email_error or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
