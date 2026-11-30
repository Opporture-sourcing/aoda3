"""Siteimprove Alfa adapter (https://github.com/Siteimprove/alfa, MIT).

Execution: ``node_engines/run_alfa.mjs`` (Node.js >= 22) loads each page in Playwright-controlled
Chrome, converts the DOM with ``@siteimprove/alfa-playwright`` and evaluates every stable rule in
``@siteimprove/alfa-rules`` (ACT-aligned rules, "SIA-Rxx"). ``failed`` outcomes are violations,
``cantTell`` outcomes need manual review.
"""
from __future__ import annotations

from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.engines.base import BaseEngine, EngineRunResult, Finding, PageOutcome, run_node_runner
from backend.services import wcag_reference as wcag


def parse_alfa_page(page: dict) -> list[Finding]:
    findings = []
    for f in page.get("findings", []):
        criteria = wcag.sort_criteria(
            r["chapter"] for r in f.get("requirements", [])
            if r.get("type") == "criterion" and r.get("chapter") in wcag.WCAG_CRITERIA)
        messages = [m["message"] for m in f.get("messages", []) if m.get("message")]
        needs_review = f.get("outcome") != "failed"
        target = f.get("target") or {}
        rule_id = f.get("ruleId", "")
        findings.append(Finding(
            engine="siteimprove_alfa",
            rule_id=rule_id.upper(),
            title=messages[0] if messages else rule_id.upper(),
            description="; ".join(messages),
            severity=wcag.derived_severity(criteria),
            original_severity=f.get("outcome", ""),
            severity_source="derived",
            wcag=criteria,
            page_url=page.get("url", ""),
            html=target.get("html") or "",
            xpath=target.get("path") or "",
            selector="",
            evidence="; ".join(messages) or f"Alfa outcome: {f.get('outcome')}",
            remediation=f"See Alfa rule documentation: {f.get('ruleUri', '')}",
            help_url=f.get("ruleUri", ""),
            needs_review=needs_review,
            tags=f.get("tags", []),
        ))
    return findings


class SiteimproveAlfaEngine(BaseEngine):
    name = "siteimprove_alfa"
    display_name = ENGINE_BRANDS["siteimprove_alfa"]
    repository = "https://github.com/Siteimprove/alfa"
    license = "MIT"
    execution_mode = ("Node.js runner (run_alfa.mjs): Playwright + @siteimprove/alfa-playwright, "
                      "all stable @siteimprove/alfa-rules.")
    limitations = [
        "'cantTell' outcomes are questions Polaris cannot answer automatically and are reported as 'needs review'.",
        "Polaris does not assign impact levels; severity is derived from the WCAG conformance level.",
        "Polaris identifies elements by XPath rather than CSS selector.",
    ]
    severity_note = ("Alfa does not rate impact. AODA Shield derives severity from the WCAG level of the rule "
                     "(A→serious, AA→moderate, AAA/none→minor).")

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        raw = await run_node_runner("run_alfa.mjs", urls, workdir)
        result.raw = raw
        result.engine_version = raw.get("engineVersion", "unknown")
        for page in raw.get("pages", []):
            ok = page.get("status") == "ok"
            result.pages.append(PageOutcome(url=page.get("url", ""), ok=ok, error=page.get("error")))
            if ok:
                result.findings.extend(parse_alfa_page(page))
        self._progress(len(urls), len(urls))
        return result
