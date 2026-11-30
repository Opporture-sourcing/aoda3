"""IBM Equal Access adapter (https://github.com/IBMa/equal-access, Apache-2.0).

Execution: the ``accessibility-checker-engine`` browser bundle (ace.js – the same rules engine used
by the IBM Equal Access Accessibility Checker extension and the ``accessibility-checker`` npm
package) is injected into each page with Python Playwright and run with the "IBM_Accessibility"
policy (WCAG 2.0/2.1/2.2 A & AA plus IBM requirements).

IBM result classification ``[policy, outcome]``:
  * VIOLATION/FAIL               -> definite violation
  * VIOLATION/POTENTIAL, MANUAL  -> needs review
  * RECOMMENDATION/*             -> recommendation (minor; FAIL counted as finding, others review)
IBM does not assign impact levels; severity is derived from the WCAG level of the mapped checkpoint.
"""
from __future__ import annotations

import json
from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.engines.base import BaseEngine, EngineRunResult, Finding, require_node_package
from backend.engines.inpage import scan_pages_inpage
from backend.services import wcag_reference as wcag

HELP_BASE = "https://able.ibm.com/rules/archives/latest/doc/en-US/"

RUN_JS = """async () => {
  const checker = new ace.Checker();
  const report = await checker.check(document, ['IBM_Accessibility']);
  const ruleToCp = {};
  for (const g of checker.getGuidelines()) {
    if (g.id !== 'IBM_Accessibility') continue;
    for (const cp of g.checkpoints || []) {
      for (const r of cp.rules || []) { (ruleToCp[r.id] = ruleToCp[r.id] || []).push(cp.num); }
    }
  }
  const results = report.results.filter(r => r.value && r.value[1] !== 'PASS').map(r => ({
    ruleId: r.ruleId, reasonId: r.reasonId, value: r.value, message: r.message, snippet: r.snippet,
    xpath: r.path && r.path.dom, selector: window.__aodaSelector(r.node), html: window.__aodaOuter(r.node, 400),
    category: r.category, checkpoints: ruleToCp[r.ruleId] || []
  }));
  return { results, numExecuted: report.numExecuted };
}"""


def classify(value: list[str]) -> tuple[bool, str | None]:
    """Return (needs_review, forced_severity) for an IBM [policy, outcome] pair, or None to drop."""
    policy, outcome = (value + ["", ""])[:2]
    if outcome == "FAIL" and policy == "VIOLATION":
        return False, None
    if policy == "VIOLATION" and outcome in ("POTENTIAL", "MANUAL"):
        return True, None
    if policy == "RECOMMENDATION" and outcome == "FAIL":
        return False, "minor"
    if policy == "RECOMMENDATION":
        return True, "minor"
    return True, None


def parse_ibm_results(page_url: str, data: dict) -> list[Finding]:
    findings = []
    for r in data.get("results", []):
        value = r.get("value") or []
        if len(value) < 2 or value[1] == "PASS" or value[0] == "INFORMATION":
            continue
        needs_review, forced = classify(value)
        criteria = wcag.sort_criteria(c for c in r.get("checkpoints", []) if c in wcag.WCAG_CRITERIA)
        severity = forced or wcag.derived_severity(criteria)
        findings.append(Finding(
            engine="ibm_accessibility",
            rule_id=r["ruleId"],
            title=r["ruleId"].replace("_", " "),
            description=r.get("message", ""),
            severity=severity,
            original_severity="/".join(value),
            severity_source="derived",
            wcag=criteria,
            page_url=page_url,
            html=r.get("html") or r.get("snippet") or "",
            selector=r.get("selector", ""),
            xpath=r.get("xpath", ""),
            evidence=f"{r.get('message', '')} (reason: {r.get('reasonId', '')}; element: {r.get('snippet', '')})",
            remediation="See IBM rule guidance: " + HELP_BASE + r["ruleId"] + ".html",
            help_url=HELP_BASE + r["ruleId"] + ".html",
            needs_review=needs_review,
            tags=[r.get("category", "")] if r.get("category") else [],
        ))
    return findings


class IBMAccessibilityEngine(BaseEngine):
    name = "ibm_accessibility"
    display_name = ENGINE_BRANDS["ibm_accessibility"]
    repository = "https://github.com/IBMa/equal-access"
    license = "Apache-2.0"
    execution_mode = ("accessibility-checker-engine (ace.js) injected into each page via Python Playwright; "
                      "policy 'IBM_Accessibility'.")
    limitations = [
        "POTENTIAL and MANUAL results require human verification and are reported as 'needs review'.",
        "Bastion does not assign impact levels; severity is derived from the WCAG conformance level.",
    ]
    severity_note = ("IBM does not rate impact. AODA Shield derives severity from the WCAG level of the rule's "
                     "checkpoint (A→serious, AA→moderate, AAA/none→minor); RECOMMENDATION results are 'minor'.")

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        script = require_node_package("accessibility-checker-engine", "ace.js")
        result.engine_version = json.loads(
            require_node_package("accessibility-checker-engine", "package.json").read_text())["version"]
        raw_pages: list[dict] = []

        def on_page(url: str, data: dict) -> None:
            raw_pages.append({"url": url, **data})
            result.findings.extend(parse_ibm_results(url, data))

        result.pages = await scan_pages_inpage(urls, [script], RUN_JS, on_page, progress=self._progress)
        result.raw = {"engine": self.name, "engineVersion": result.engine_version, "pages": raw_pages}
        return result
