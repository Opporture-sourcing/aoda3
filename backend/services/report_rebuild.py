"""Rebuild engine results from the raw engine output saved during a scan.

Every scan stores each engine's raw output in ``<scan_folder>/engine_reports/raw/<product slug>.json``
(see ``report_service.write_engine_report``). This module parses those files again with the engines'
own parsers, so the consolidated report (consolidation, AI, Markdown, PDF) can be regenerated without
crawling the website or running the engines again — for example after Ollama was unavailable or slow.

Nothing is invented: an engine without a saved raw file, or a page missing from it, is reported as
not scanned, exactly as a failed engine/page is during a normal scan.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from backend.engines import create_engine
from backend.engines.axe_core import parse_axe_results
from backend.engines.base import EngineRunResult, PageOutcome
from backend.engines.ibm_accessibility import parse_ibm_results
from backend.engines.lighthouse import parse_lighthouse_page
from backend.engines.pa11y import parse_pa11y_page
from backend.engines.sa11y import load_wcag_mapping, parse_sa11y_results
from backend.engines.siteimprove_alfa import parse_alfa_page
from backend.services.report_service import ENGINE_REPORT_DIR
from backend.utils.branding import engine_slug

logger = logging.getLogger(__name__)

# Engines whose runner reports a per-page "status" (failed pages are included in the raw file).
_STATUS_ENGINES = {"lighthouse", "pa11y", "siteimprove_alfa"}


def raw_path(scan_dir: Path, engine: str) -> Optional[Path]:
    """Saved raw output of an engine (product-name file, or the internal name for older scans)."""
    for stem in dict.fromkeys((engine_slug(engine), engine)):
        path = scan_dir / ENGINE_REPORT_DIR / "raw" / f"{stem}.json"
        if path.is_file():
            return path
    return None


async def load_engine_result(engine: str, scan_dir: Path, pages: list[str],
                             previous_error: Optional[str] = None) -> EngineRunResult:
    """Recreate one engine's EngineRunResult from its saved raw output."""
    result = create_engine(engine).new_result()
    path = raw_path(scan_dir, engine)
    if path is None:
        result.error = previous_error or "No saved engine output was found for this scan."
        result.pages = [PageOutcome(url=u, ok=False, error=result.error) for u in pages]
        return result

    raw = json.loads(path.read_text(encoding="utf-8"))
    result.raw = raw
    result.engine_version = raw.get("engineVersion") or "unknown"
    raw_pages = raw.get("pages") or []

    if engine in _STATUS_ENGINES:
        for page in raw_pages:
            ok = page.get("status") == "ok"
            extra = {}
            if ok and engine == "lighthouse":
                extra = {
                    "score": page.get("score"),
                    "manual_audits": [{"id": a["id"], "title": a.get("title", "")}
                                      for a in page.get("manualAudits", [])],
                }
            result.pages.append(PageOutcome(url=page.get("url", ""), ok=ok, error=page.get("error"), extra=extra))
            if ok:
                parser = {"lighthouse": parse_lighthouse_page, "pa11y": parse_pa11y_page,
                          "siteimprove_alfa": parse_alfa_page}[engine]
                result.findings.extend(parser(page))
    else:
        # In-page engines and Accessibility Insights only store pages that were scanned successfully.
        mapping = await load_wcag_mapping((scan_dir / "work" / "sa11y").resolve()) if engine == "sa11y" else {}
        if engine == "sa11y" and not mapping:
            result.notes.append("Sa11y WCAG mapping file could not be loaded; findings have no WCAG reference.")
        done = set()
        for page in raw_pages:
            url = page.get("url", "")
            if engine == "axe_core":
                result.findings.extend(parse_axe_results(url, page, engine))
            elif engine == "accessibility_insights":
                result.findings.extend(parse_axe_results(url, page.get("axe") or {}, engine))
            elif engine == "ibm_accessibility":
                result.findings.extend(parse_ibm_results(url, page))
            elif engine == "sa11y":
                result.findings.extend(parse_sa11y_results(url, page, mapping))
            result.pages.append(PageOutcome(url=url, ok=True))
            done.add(url)
        for url in pages:
            if url not in done:
                result.pages.append(PageOutcome(url=url, ok=False,
                                                error="Page was not scanned successfully during the original scan."))

    if result.pages_ok == 0:
        result.error = previous_error or "No page could be scanned."
    logger.info("Rebuilt %s from %s: %d page(s) ok, %d finding(s)", engine, path.name, result.pages_ok,
                len(result.findings))
    return result
