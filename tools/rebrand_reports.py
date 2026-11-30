#!/usr/bin/env python3
"""One-off: rebrand reports created before the engine product names were introduced.

For every scan folder in OUTPUT_DIR it
  * renames engine_reports/<internal>.md (and raw/<internal>.json) to the product name (sentinel.md, …),
  * rewrites the Markdown reports so they only use the product names (backend.utils.branding.scrub),
  * regenerates consolidated_report.pdf from the rewritten Markdown,
  * updates the engine entries (display name, report path) in file_history.json.

Works on the legacy file_history.json files – run it BEFORE tools/migrate_json_to_db.py.
Safe to run more than once. Stop the server first:  ./stop.sh && .venv/bin/python tools/rebrand_reports.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import ALL_ENGINES, settings  # noqa: E402
from backend.services.scan_store import resolve  # noqa: E402
from backend.services.pdf_service import render_pdf  # noqa: E402
from backend.services.report_service import ENGINE_REPORT_DIR  # noqa: E402
from backend.utils.branding import engine_name, engine_slug, scrub  # noqa: E402


def rebrand_scan_folder(scan_dir: Path) -> bool:
    changed = False
    report_dir = scan_dir / ENGINE_REPORT_DIR
    for engine in ALL_ENGINES:
        slug = engine_slug(engine)
        for old, new in ((report_dir / f"{engine}.md", report_dir / f"{slug}.md"),
                         (report_dir / "raw" / f"{engine}.json", report_dir / "raw" / f"{slug}.json")):
            if old.is_file() and old != new:
                old.replace(new)
                changed = True
    for md in [scan_dir / "consolidated_report.md", *report_dir.glob("*.md")]:
        if md.is_file():
            text = md.read_text(encoding="utf-8")
            new_text = scrub(text)
            if new_text != text:
                md.write_text(new_text, encoding="utf-8")
                changed = True
    return changed


def regenerate_pdf(site_dir: Path, doc: dict, entry: dict) -> None:
    md = resolve(site_dir, entry.get("markdown_path"))
    pdf_rel = entry.get("report_path")
    if not md or not pdf_rel:
        return
    text = md.read_text(encoding="utf-8")
    started = re.search(r"^\| Scan started \| (.+?) \|$", text, re.MULTILINE)
    issues = entry.get("issues") or {}
    render_pdf(text, site_dir / pdf_rel,
               website_name=entry.get("website_name") or doc["name"], website_url=doc["url"],
               scan_id=entry["scan_id"], scan_date=started.group(1) if started else "—",
               stats={"Pages scanned": entry.get("pages_scanned", 0), "Issue instances": issues.get("total", 0),
                      "Critical": issues.get("critical", 0), "Serious": issues.get("serious", 0),
                      "Need review": issues.get("needs_review", 0)})


def main() -> None:
    root = settings.output_dir
    for site_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        history = site_dir / "file_history.json"
        if not history.is_file():
            continue
        doc = json.loads(history.read_text(encoding="utf-8"))
        if True:
            folders = {e.get("scan_folder") for e in doc["history"] if e.get("scan_folder")}
            changed = {f for f in folders if (site_dir / f).is_dir() and rebrand_scan_folder(site_dir / f)}
            done_pdfs = set()
            for entry in doc["history"]:
                for e in entry.get("engines") or []:
                    e["display_name"] = engine_name(e["engine"])
                    if e.get("report"):
                        e["report"] = re.sub(rf"/{re.escape(e['engine'])}\.md$", f"/{engine_slug(e['engine'])}.md",
                                             e["report"])
                if entry.get("scan_folder") in changed and entry.get("report_path") not in done_pdfs:
                    regenerate_pdf(site_dir, doc, entry)
                    done_pdfs.add(entry.get("report_path"))
            history.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"{site_dir.name}: {len(changed)} scan folder(s) rebranded, {len(done_pdfs)} PDF(s) regenerated")


if __name__ == "__main__":
    main()
