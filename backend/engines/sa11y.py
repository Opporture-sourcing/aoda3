"""Sa11y adapter (https://github.com/ryersondmp/sa11y, GPL-2.0-or-later).

Sa11y is primarily an interactive, in-page QA overlay for content authors. It does, however, ship a
documented ``headless: true`` option that runs all checks without building the UI and publishes the
results through the ``sa11y-check-complete`` DOM event / ``window.sa11yCheckComplete``.

Execution: the UMD bundle and English language pack from the installed npm package are injected
into each page with Python Playwright; Sa11y is instantiated in headless mode with developer checks
enabled and CSS selector paths turned on.

Limitations (documented in the report):
  * Sa11y focuses on content-authoring issues (headings, link text, alt text, readability, contrast)
    and is not a full WCAG test suite.
  * Sa11y does not assign WCAG criteria to results. The mapping used here comes from the ACT-rule
    mapping that ships with the Sa11y package (conformance/mapping/act-rule-mapping.js); checks not
    covered by that file are reported without a WCAG reference.
  * 'warning' results are heuristics and are reported as "needs review".
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.config import settings
from backend.engines.base import (BaseEngine, EngineRunResult, Finding, require_node_package, run_subprocess,
                                  node_binary)
from backend.engines.inpage import scan_pages_inpage
from backend.services import wcag_reference as wcag

logger = logging.getLogger(__name__)

RUN_JS = """async () => new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(new Error('Sa11y did not complete within 60s')), 60000);
  document.addEventListener('sa11y-check-complete', (e) => {
    clearTimeout(timer);
    const results = (e.detail.results || []).filter(r => r.type === 'error' || r.type === 'warning').map(r => ({
      test: r.test, type: r.type, developer: !!r.developer,
      content: (r.content && r.content.textContent !== undefined ? r.content.textContent : String(r.content || '')).replace(/\\s+/g, ' ').trim(),
      cssPath: r.cssPath || window.__aodaSelector(r.element), xpath: r.element ? window.__aodaXPath(r.element) : '',
      htmlPath: (r.htmlPath || '').slice(0, 600)
    }));
    resolve({ results });
  }, { once: true });
  try {
    Sa11y.Lang.addI18n(Sa11yLangEn.strings);
    new Sa11y.Sa11y({ headless: true, selectorPath: true, developerChecksOnByDefault: true,
                      checkAllHideToggles: true, readabilityPlugin: false, exportResultsPlugin: false });
  } catch (err) { clearTimeout(timer); reject(err); }
})"""

_MAP_CACHE: dict | None = None


async def load_wcag_mapping(workdir: Path) -> dict:
    """Load Sa11y check -> WCAG mapping produced from the Sa11y package's own ACT mapping file."""
    global _MAP_CACHE
    if _MAP_CACHE is not None:
        return _MAP_CACHE
    workdir.mkdir(parents=True, exist_ok=True)
    out = workdir / "sa11y_wcag_map.json"
    try:
        code, _, err = await run_subprocess(
            [node_binary(), str(settings.node_engines_dir / "sa11y_wcag_map.mjs"), str(out)],
            timeout=60, cwd=settings.node_engines_dir, label="sa11y_wcag_map")
        if code == 0 and out.exists():
            _MAP_CACHE = json.loads(out.read_text())
            return _MAP_CACHE
        logger.warning("Sa11y WCAG mapping unavailable: %s", err.strip()[:300])
    except Exception as exc:
        logger.warning("Sa11y WCAG mapping unavailable: %s", exc)
    return {}


def _title(test: str) -> str:
    return test.replace("_", " ").title()


def parse_sa11y_results(page_url: str, data: dict, mapping: dict) -> list[Finding]:
    findings = []
    for r in data.get("results", []):
        test = r.get("test") or "UNKNOWN"
        criteria = wcag.sort_criteria(c for c in mapping.get(test, {}).get("wcag", []) if c in wcag.WCAG_CRITERIA)
        needs_review = r.get("type") != "error"
        findings.append(Finding(
            engine="sa11y",
            rule_id=test,
            title=_title(test),
            description=r.get("content", ""),
            severity=wcag.derived_severity(criteria) if not needs_review else "minor",
            original_severity=r.get("type", ""),
            severity_source="derived",
            wcag=criteria,
            page_url=page_url,
            html=r.get("htmlPath", ""),
            selector=r.get("cssPath", ""),
            xpath=r.get("xpath", ""),
            evidence=r.get("content", ""),
            remediation=r.get("content", ""),
            help_url="https://sa11y.netlify.app/",
            needs_review=needs_review,
            tags=["developer-check"] if r.get("developer") else ["content-check"],
        ))
    return findings


class Sa11yEngine(BaseEngine):
    name = "sa11y"
    display_name = ENGINE_BRANDS["sa11y"]
    repository = "https://github.com/ryersondmp/sa11y"
    license = "GPL-2.0-or-later"
    execution_mode = ("Sa11y UMD bundle injected via Python Playwright and run with its documented "
                      "headless option (no UI); results read from the 'sa11y-check-complete' event.")
    limitations = [
        "Beacon is designed as an interactive tool for content authors; only its headless automated checks are used.",
        "Focuses on content quality (alt text, headings, link text, contrast); not a complete WCAG test suite.",
        "Beacon does not label results with WCAG criteria; the mapping comes from ACT rules and is partial.",
        "Warnings are heuristic and reported as 'needs review'.",
    ]
    severity_note = ("Sa11y reports 'error' or 'warning' only. Errors are given a severity derived from the mapped "
                     "WCAG level (A→serious, AA→moderate, otherwise minor); warnings are 'minor' and need review.")

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        lang = require_node_package("sa11y", "dist", "js", "lang", "en.umd.js")
        bundle = require_node_package("sa11y", "dist", "js", "sa11y.umd.min.js")
        result.engine_version = json.loads(require_node_package("sa11y", "package.json").read_text())["version"]
        mapping = await load_wcag_mapping(workdir)
        if not mapping:
            result.notes.append("Sa11y WCAG mapping file could not be loaded; findings have no WCAG reference.")
        raw_pages: list[dict] = []

        def on_page(url: str, data: dict) -> None:
            raw_pages.append({"url": url, **data})
            result.findings.extend(parse_sa11y_results(url, data, mapping))

        result.pages = await scan_pages_inpage(urls, [lang, bundle], RUN_JS, on_page, progress=self._progress)
        result.raw = {"engine": self.name, "engineVersion": result.engine_version, "pages": raw_pages}
        return result
