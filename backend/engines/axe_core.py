"""axe-core adapter (https://github.com/dequelabs/axe-core, MPL-2.0).

Execution: axe.min.js from the locally installed npm package is injected into each page with
Python Playwright and ``axe.run()`` is executed with all rules (WCAG 2.0/2.1/2.2 A/AA/AAA tags and
best-practices). ``violations`` are definite failures; ``incomplete`` results are reported as
"needs review" because axe could not determine the outcome automatically.
"""
from __future__ import annotations

import json
from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.engines.base import BaseEngine, EngineRunResult, Finding, require_node_package
from backend.engines.inpage import scan_pages_inpage
from backend.services import wcag_reference as wcag

RUN_JS = """async () => {
  const r = await axe.run(document, { resultTypes: ['violations', 'incomplete'] });
  const pick = (items) => items.map(v => ({
    id: v.id, impact: v.impact, tags: v.tags, description: v.description, help: v.help, helpUrl: v.helpUrl,
    nodes: v.nodes.map(n => ({ target: n.target, html: n.html, impact: n.impact, failureSummary: n.failureSummary,
      messages: [...(n.any||[]), ...(n.all||[]), ...(n.none||[])].map(c => c.message).filter(Boolean) }))
  }));
  return { version: axe.version, violations: pick(r.violations), incomplete: pick(r.incomplete) };
}"""


def _selector(target) -> str:
    if not target:
        return ""
    # Targets inside shadow DOM / iframes are nested arrays.
    return " >>> ".join(t if isinstance(t, str) else " >>> ".join(t) for t in target)


def parse_axe_results(page_url: str, data: dict, engine: str = "axe_core") -> list[Finding]:
    """Convert raw axe-core results to Findings (also reused by Accessibility Insights)."""
    findings: list[Finding] = []
    for bucket, needs_review in (("violations", False), ("incomplete", True)):
        for rule in data.get(bucket, []):
            criteria = wcag.from_axe_tags(rule.get("tags", []))
            for node in rule.get("nodes", []):
                impact = node.get("impact") or rule.get("impact")
                evidence = node.get("failureSummary") or "; ".join(node.get("messages") or [])
                findings.append(Finding(
                    engine=engine,
                    rule_id=rule["id"],
                    title=rule.get("help") or rule["id"],
                    description=rule.get("description", ""),
                    severity=impact if impact in wcag.SEVERITIES else wcag.derived_severity(criteria),
                    original_severity=f"{bucket}:{impact or 'none'}",
                    severity_source="engine" if impact in wcag.SEVERITIES else "derived",
                    wcag=criteria,
                    page_url=page_url,
                    html=node.get("html", ""),
                    selector=_selector(node.get("target")),
                    evidence=evidence,
                    remediation=rule.get("help", ""),
                    help_url=rule.get("helpUrl", ""),
                    needs_review=needs_review,
                    tags=[t for t in rule.get("tags", []) if not t.startswith("wcag") or t in ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa")],
                ))
    return findings


class AxeCoreEngine(BaseEngine):
    name = "axe_core"
    display_name = ENGINE_BRANDS["axe_core"]
    repository = "https://github.com/dequelabs/axe-core"
    license = "MPL-2.0"
    execution_mode = "axe.min.js injected into each page via Python Playwright (headless Chrome); axe.run() with all rules."
    limitations = [
        "Automated rules only; Sentinel reports 'incomplete' results that need manual verification.",
        "Cannot evaluate content behind authentication or interactions that require user input.",
    ]
    severity_note = "Severity is axe-core's own impact rating (critical/serious/moderate/minor)."

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        script = require_node_package("axe-core", "axe.min.js")
        version = json.loads(require_node_package("axe-core", "package.json").read_text())["version"]
        result.engine_version = version
        raw_pages: list[dict] = []

        def on_page(url: str, data: dict) -> None:
            raw_pages.append({"url": url, **data})
            result.findings.extend(parse_axe_results(url, data, self.name))

        result.pages = await scan_pages_inpage(urls, [script], RUN_JS, on_page, progress=self._progress)
        result.raw = {"engine": self.name, "engineVersion": version, "pages": raw_pages}
        return result
