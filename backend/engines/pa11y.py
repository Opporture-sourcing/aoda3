"""Pa11y adapter (https://github.com/pa11y/pa11y, LGPL-3.0).

Execution: ``node_engines/run_pa11y.mjs`` (Node.js >= 22) runs Pa11y with its default
HTML_CodeSniffer runner against the configured standard (default WCAG2AA). HTML_CodeSniffer is a
rule engine independent of axe-core. Pa11y ``error`` results are violations; ``warning`` and
``notice`` results require manual review.
"""
from __future__ import annotations

from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.engines.base import BaseEngine, EngineRunResult, Finding, PageOutcome, run_node_runner
from backend.services import wcag_reference as wcag


def parse_pa11y_page(page: dict) -> list[Finding]:
    findings = []
    for issue in page.get("issues", []):
        code = issue.get("code", "")
        criteria = wcag.from_htmlcs_code(code)
        needs_review = issue.get("type") != "error"
        technique = code.split(".")[-2] if code.count(".") >= 4 else ""
        findings.append(Finding(
            engine="pa11y",
            rule_id=code,
            title=issue.get("message", code)[:160],
            description=issue.get("message", ""),
            severity=wcag.derived_severity(criteria) if not needs_review else "minor",
            original_severity=issue.get("type", ""),
            severity_source="derived",
            wcag=criteria,
            page_url=page.get("url", ""),
            html=issue.get("context") or "",
            selector=issue.get("selector") or "",
            evidence=issue.get("message", ""),
            remediation=issue.get("message", "") + (
                f" (HTML_CodeSniffer technique {technique})" if technique else ""),
            help_url=(f"https://www.w3.org/WAI/WCAG21/Techniques/html/{technique}" if technique.startswith("H") and technique[1:].isdigit() else ""),
            needs_review=needs_review,
            tags=[issue.get("runner", "htmlcs")],
        ))
    return findings


class Pa11yEngine(BaseEngine):
    name = "pa11y"
    display_name = ENGINE_BRANDS["pa11y"]
    repository = "https://github.com/pa11y/pa11y"
    license = "LGPL-3.0"
    execution_mode = "Node.js runner (run_pa11y.mjs): Pa11y with the HTML_CodeSniffer runner, standard WCAG2AA."
    limitations = [
        "Pathfinder 'warning' results are heuristics that need manual verification ('needs review').",
        "Pathfinder does not assign impact levels; severity is derived from the WCAG conformance level.",
    ]
    severity_note = ("Pa11y reports error/warning/notice. Errors are given a severity derived from the WCAG level "
                     "encoded in the HTML_CodeSniffer code (A→serious, AA→moderate); warnings are 'minor' and need review.")

    def __init__(self, standard: str = "WCAG2AA") -> None:
        super().__init__()
        self.standard = standard

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        raw = await run_node_runner("run_pa11y.mjs", urls, workdir,
                                    options={"standard": self.standard, "includeWarnings": True})
        result.raw = raw
        result.engine_version = raw.get("engineVersion", "unknown")
        for page in raw.get("pages", []):
            ok = page.get("status") == "ok"
            result.pages.append(PageOutcome(url=page.get("url", ""), ok=ok, error=page.get("error")))
            if ok:
                result.findings.extend(parse_pa11y_page(page))
        self._progress(len(urls), len(urls))
        return result
