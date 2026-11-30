"""Google Lighthouse adapter (https://github.com/GoogleChrome/lighthouse, Apache-2.0).

Execution: ``node_engines/run_lighthouse.mjs`` (Node.js >= 22.19) runs Lighthouse's
"accessibility" category against each page using chrome-launcher.

Notes:
  * Lighthouse's accessibility audits are implemented with axe-core, so findings overlap with the
    axe-core engine; the consolidation step records this as multi-engine detection.
  * Lighthouse "manual" audits are listed as manual-review items (they are checklists, not findings).
  * The Lighthouse accessibility score is Lighthouse's own weighted metric and is reported per page,
    attributed to Lighthouse.
"""
from __future__ import annotations

from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.engines.base import BaseEngine, EngineRunResult, Finding, PageOutcome, run_node_runner
from backend.services import wcag_reference as wcag


def _strip_md_links(text: str) -> str:
    import re
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text or "")


def parse_lighthouse_page(page: dict) -> list[Finding]:
    findings = []
    for audit in page.get("failedAudits", []):
        criteria = wcag.from_axe_tags(audit.get("tags", []))
        impact = audit.get("impact")
        sev_ok = impact in wcag.SEVERITIES
        nodes = audit.get("nodes") or [{}]
        for node in nodes:
            findings.append(Finding(
                engine="lighthouse",
                rule_id=audit["id"],
                title=audit.get("title", audit["id"]),
                description=_strip_md_links(audit.get("description", "")),
                severity=impact if sev_ok else wcag.derived_severity(criteria),
                original_severity=f"failed (impact: {impact or 'n/a'}, weight: {audit.get('weight')})",
                severity_source="engine" if sev_ok else "derived",
                wcag=criteria,
                page_url=page.get("url", ""),
                html=node.get("snippet") or "",
                selector=node.get("selector") or "",
                evidence=node.get("explanation") or audit.get("title", ""),
                remediation=_strip_md_links(audit.get("description", "")),
                help_url="",
                needs_review=False,
                node_path=node.get("path") or "",
                tags=[t for t in audit.get("tags", []) if t.startswith("cat.") or t == "best-practice"],
            ))
    return findings


class LighthouseEngine(BaseEngine):
    name = "lighthouse"
    display_name = ENGINE_BRANDS["lighthouse"]
    repository = "https://github.com/GoogleChrome/lighthouse"
    license = "Apache-2.0"
    execution_mode = "Node.js runner (run_lighthouse.mjs): Lighthouse Node API, 'accessibility' category only."
    limitations = [
        "Atlas accessibility audits share their rule set with Sentinel, so findings overlap with Sentinel.",
        "Atlas 'manual' audits are checklists for human testers, not automated findings.",
        "The Atlas score only reflects automated audits and is not a compliance measure.",
    ]
    severity_note = "Severity is the axe-core impact Lighthouse reports for each failing audit."

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        raw = await run_node_runner("run_lighthouse.mjs", urls, workdir)
        result.raw = raw
        result.engine_version = raw.get("engineVersion", "unknown")
        for page in raw.get("pages", []):
            ok = page.get("status") == "ok"
            extra = {}
            if ok:
                extra = {
                    "score": page.get("score"),
                    "manual_audits": [{"id": a["id"], "title": a.get("title", "")} for a in page.get("manualAudits", [])],
                }
            result.pages.append(PageOutcome(url=page.get("url", ""), ok=ok, error=page.get("error"), extra=extra))
            if ok:
                result.findings.extend(parse_lighthouse_page(page))
        self._progress(len(urls), len(urls))
        return result
