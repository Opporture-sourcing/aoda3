"""Markdown report builders (individual engine reports and the consolidated report).

All untrusted text (page content, engine messages, model output) is escaped with the helpers in
``backend.utils.text`` so it cannot inject markup into the rendered HTML/PDF.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from backend.config import settings
from backend.engines.base import BaseEngine, EngineRunResult, Finding
from backend.services import wcag_reference as wcag
from backend.services.consolidation import Consolidation, ElementIssue, IssueType
from backend.utils.branding import engine_name, engine_version
from backend.utils.text import md_cell, md_code, md_code_block, md_text

SEV_LABEL = {"critical": "Critical", "serious": "Serious", "moderate": "Moderate", "minor": "Minor"}


@dataclass
class ScanInfo:
    scan_id: str
    website_name: str
    website_url: str
    started_at: datetime
    completed_at: Optional[datetime] = None
    pages: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    crawl_errors: list[dict] = field(default_factory=list)


def fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return "—"
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def label(engine: str) -> str:
    return engine_name(engine)


def wcag_cell(criteria: list[str]) -> str:
    if not criteria:
        return "Not mapped by engine"
    return ", ".join(f"{c} ({wcag.level(c) or '?'})" for c in criteria)


# ==============================================================================================
# Individual engine report
# ==============================================================================================
def _occurrence_md(f: Finding, n: int) -> list[str]:
    lines = [f"**Occurrence {n}** — page: {md_text(f.page_url)}", ""]
    if f.selector:
        lines.append(f"- CSS selector: {md_code(f.selector)}")
    if f.xpath:
        lines.append(f"- XPath: {md_code(f.xpath)}")
    lines.append(f"- Engine classification: {md_code(f.original_severity)}")
    if f.evidence:
        lines.append(f"- Evidence: {md_text(f.evidence, 1500)}")
    lines.append("")
    if f.html:
        lines += ["Affected HTML element:", "", md_code_block(f.html), ""]
    return lines


def engine_report(info: ScanInfo, engine: BaseEngine, result: Optional[EngineRunResult],
                  error: Optional[str] = None, raw_path: Optional[str] = None) -> str:
    L: list[str] = []
    L += [f"# {md_text(label(engine.name))} — Accessibility Engine Report", ""]
    L += ["| Field | Value |", "|---|---|",
          f"| Website | {md_cell(info.website_name)} |",
          f"| Website URL | {md_cell(info.website_url)} |",
          f"| Scan ID | {md_cell(info.scan_id)} |",
          f"| Scan date and time | {md_cell(fmt_dt(info.started_at))} |",
          f"| Engine | {md_cell(label(engine.name))} ({md_text(engine_version(engine.name))}) |", ""]

    if result is None or (error and not result.pages):
        L += ["## Execution Status", "",
              f"**The engine could not be executed.** Error: {md_text(error or 'unknown error', 2000)}", "",
              "No results are reported for this engine. No findings have been inferred or substituted.", ""]
        L += _limitations(engine)
        return "\n".join(L)

    viol = [f for f in result.findings if not f.needs_review]
    review = [f for f in result.findings if f.needs_review]
    sev = Counter(f.severity for f in viol)
    L += ["## Summary", "",
          "| Metric | Value |", "|---|---|",
          f"| Total pages scanned | {result.pages_ok} |",
          f"| Pages that failed to scan | {result.pages_failed} |",
          f"| Total issues detected (definite failures) | {len(viol)} |",
          f"| Results needing manual review | {len(review)} |",
          f"| Distinct rules triggered | {len({f.rule_id for f in result.findings})} |", "",
          "### Severity breakdown (definite failures)", "",
          "| Severity | Count |", "|---|---|"]
    L += [f"| {SEV_LABEL[s]} | {sev.get(s, 0)} |" for s in wcag.SEVERITIES]
    L += ["", f"*Severity methodology:* {md_text(engine.severity_note)}", ""]
    if result.error:
        L += [f"> **Engine error:** {md_text(result.error, 1500)}", ""]
    for note in result.notes:
        L += [f"> {md_text(note)}", ""]

    L += ["## Pages", "", "| Page | Status | Details |", "|---|---|---|"]
    for p in result.pages:
        detail = md_cell(p.error) if not p.ok else "—"
        if p.ok and p.extra.get("score") is not None:
            detail = f"{label('lighthouse')} accessibility score: {round(p.extra['score'] * 100)} / 100"
        L.append(f"| {md_cell(p.url)} | {'Scanned' if p.ok else 'Failed'} | {detail} |")
    L.append("")

    for heading, items, intro in (
        ("Detected Issues", viol, "Definite failures reported by the engine."),
        ("Results Requiring Manual Review", review,
         "The engine could not determine these automatically ('incomplete', 'potential/manual', 'cantTell' or "
         "'warning' results). They are not confirmed failures."),
    ):
        L += [f"## {heading}", "", intro, ""]
        if not items:
            L += ["None reported.", ""]
            continue
        by_rule: dict[str, list[Finding]] = defaultdict(list)
        for f in items:
            by_rule[f.rule_id].append(f)
        ordered = sorted(by_rule.items(), key=lambda kv: (
            min(wcag.SEVERITY_RANK.get(f.severity, 9) for f in kv[1]), kv[0]))
        for rule_id, fs in ordered:
            first = fs[0]
            L += [f"### {md_text(rule_id)} — {md_text(first.title, 200)}", "",
                  "| Attribute | Value |", "|---|---|",
                  f"| Rule ID | {md_code(rule_id)} |",
                  f"| Severity | {SEV_LABEL.get(first.severity, first.severity)} "
                  f"({'engine-assigned' if first.severity_source == 'engine' else 'derived from WCAG level'}) |",
                  f"| WCAG criteria | {md_cell(', '.join(wcag.describe(c) for c in first.wcag) or 'Not mapped by engine')} |",
                  f"| Occurrences | {len(fs)} |",
                  f"| Help | {md_cell(first.help_url or '—')} |", "",
                  f"**Issue description:** {md_text(first.description, 1500) or '—'}", "",
                  f"**Suggested remediation (from engine):** {md_text(first.remediation, 1500) or '—'}", ""]
            for n, f in enumerate(fs, start=1):
                L += _occurrence_md(f, n)
    L += _limitations(engine)
    if raw_path:
        L += ["## Original Engine Output", "",
              f"The unmodified engine output is preserved in {md_code(raw_path)}.", ""]
    return "\n".join(L)


def _limitations(engine: BaseEngine) -> list[str]:
    L = ["## Engine Notes and Limitations", ""]
    L += [f"- {md_text(x)}" for x in engine.limitations]
    L.append("")
    return L


# ==============================================================================================
# Consolidated report
# ==============================================================================================
def _issue_title(t: IssueType) -> str:
    return t.ai_title or t.title


def _instances_md(instances: list[ElementIssue], limit: int) -> list[str]:
    L: list[str] = []
    for n, inst in enumerate(instances[:limit], start=1):
        L.append(f"**Instance {n}** — {md_text(inst.page_url)}" +
                 (" *(needs manual review)*" if inst.needs_review else ""))
        L.append("")
        if inst.selector:
            L.append(f"- Selector: {md_code(inst.selector)}")
        if inst.xpath:
            L.append(f"- XPath: {md_code(inst.xpath)}")
        L.append(f"- Detected by: {', '.join(label(e) for e in inst.engines)}")
        L.append("")
        if inst.html:
            L += [md_code_block(inst.html, max_len=800), ""]
        L.append("| Engine | Rule | Classification | Original evidence |")
        L.append("|---|---|---|---|")
        for f in inst.findings:
            L.append(f"| {label(f.engine)} | {md_code(f.rule_id, 120)} | {md_cell(f.original_severity, 80)} | "
                     f"{md_cell(f.evidence, 400)} |")
        L.append("")
    if len(instances) > limit:
        L += [f"*{len(instances) - limit} further instance(s) are not shown here; every occurrence is listed in "
              "the individual engine reports.*", ""]
    return L


def consolidated_report(info: ScanInfo, cons: Consolidation, engine_results: list[EngineRunResult],
                        engines: dict[str, BaseEngine], ai: dict) -> str:
    """Build consolidated_report.md.

    ``ai`` keys: status ('completed' | 'unavailable' | 'off'), model, message, summary (dict|None), notes.
    'off' (OLLAMA_STATUS=off): AI is not used and the report does not mention it.
    """
    sev_inst = cons.severity_counts()
    sev_types = cons.severity_type_counts()
    succeeded = [r for r in engine_results if r.succeeded]
    failed = [r for r in engine_results if not r.succeeded]
    summary = ai.get("summary")
    limit = settings.report_max_instances_per_issue
    L: list[str] = []

    L += ["# Website Accessibility Audit Report", "",
          f"**{md_text(info.website_name)}** — {md_text(info.website_url)}", ""]
    if ai.get("status") == "completed":
        L += [f"> AI-assisted consolidation performed with the locally hosted model {md_code(ai.get('model'))} "
              "via Ollama. AI-written text is labelled; all findings and evidence come from the scanning engines.", ""]
    elif ai.get("status") == "unavailable":
        L += [f"> **AI analysis unavailable:** {md_text(ai.get('message') or 'not performed', 600)} "
              "This report was consolidated with AODA Shield's deterministic de-duplication only; "
              "no AI-generated text is included.", ""]

    # 1. Executive summary ----------------------------------------------------------------------
    L += ["## 1. Executive Summary", ""]
    if summary:
        L += ["*AI-generated summary based solely on the findings in this report:*", "",
              md_text(summary["executive_summary"]), ""]
    else:
        L += [deterministic_summary(info, cons, succeeded, failed), ""]

    # 2. Website information ----------------------------------------------------------------------
    L += ["## 2. Website Information", "",
          "| Field | Value |", "|---|---|",
          f"| Website name | {md_cell(info.website_name)} |",
          f"| Website URL | {md_cell(info.website_url)} |",
          f"| Scan ID | {md_cell(info.scan_id)} |",
          f"| Scan started | {md_cell(fmt_dt(info.started_at))} |",
          f"| Report generated | {md_cell(fmt_dt(info.completed_at or datetime.now().astimezone()))} |", ""]

    # 3. Scan summary ----------------------------------------------------------------------------
    L += ["## 3. Scan Summary", "",
          "| Metric | Value |", "|---|---|",
          f"| Pages scanned | {len(info.pages)} |",
          f"| Pages skipped or failed during crawl | {len(info.skipped) + len(info.crawl_errors)} |",
          f"| Engines executed successfully | {len(succeeded)} of {len(engine_results)} |",
          f"| Raw engine results (all engines) | {cons.total_findings} |",
          f"| Consolidated issue instances (definite failures) | {cons.automated_instance_count} |",
          f"| Consolidated instances needing manual review | {cons.review_instance_count} |",
          f"| Distinct issue types (definite failures) | {len(cons.automated_issue_types)} |",
          f"| Distinct issue types (manual review) | {len(cons.review_issue_types)} |", "",
          "**Pages scanned:**", ""]
    L += [f"{i}. {md_text(p)}" for i, p in enumerate(info.pages, start=1)]
    L.append("")
    if failed:
        L += ["**Engines that did not complete:**", ""]
        L += [f"- {md_text(label(r.engine))}: {md_text(r.error or 'no pages could be scanned', 400)}" for r in failed]
        L.append("")

    # 4. Score ------------------------------------------------------------------------------------
    L += ["## 4. Accessibility Score", "",
          "AODA Shield does **not** calculate a composite accessibility or compliance score: automated tools detect "
          "only a subset of accessibility barriers, so any single number would overstate certainty. The only score "
          f"shown below is {label('lighthouse')}'s own accessibility score, reproduced exactly as "
          f"{label('lighthouse')} calculated it (weighted pass/fail of its automated audits).", ""]
    lh = next((r for r in engine_results if r.engine == "lighthouse" and r.succeeded), None)
    if lh:
        L += [f"| Page | {label('lighthouse')} accessibility score |", "|---|---|"]
        for p in lh.pages:
            if p.ok and p.extra.get("score") is not None:
                L.append(f"| {md_cell(p.url)} | {round(p.extra['score'] * 100)} / 100 |")
        L.append("")
    else:
        L += [f"{label('lighthouse')} did not run successfully, so no engine-reported score is available.", ""]

    # 5. Total issues ----------------------------------------------------------------------------
    L += ["## 5. Total Issues", "",
          f"- **{cons.automated_instance_count}** consolidated issue instances reported as definite failures by at "
          f"least one engine, in **{len(cons.automated_issue_types)}** distinct issue types.",
          f"- **{cons.review_instance_count}** instances in **{len(cons.review_issue_types)}** issue types need "
          "manual review (no engine reported them as a definite failure).",
          f"- These were consolidated from **{cons.total_findings}** raw engine results. Duplicate reports of the same "
          "element and WCAG criterion by several engines are counted once.", ""]

    # 6. Severity ----------------------------------------------------------------------------
    L += ["## 6. Severity-wise Breakdown", "",
          "| Severity | Issue instances | Issue types |", "|---|---|---|"]
    L += [f"| {SEV_LABEL[s]} | {sev_inst[s]} | {sev_types[s]} |" for s in wcag.SEVERITIES]
    L += [f"| Needs manual review | {cons.review_instance_count} | {len(cons.review_issue_types)} |", "",
          "Severity is the highest impact assigned by any engine that reported the instance as a definite failure. "
          f"{label('axe_core')}, {label('lighthouse')} and {label('accessibility_insights')} assign impact directly; for "
          f"{label('ibm_accessibility')}, {label('siteimprove_alfa')}, {label('pa11y')} and {label('sa11y')} (which do "
          "not assign impact) severity is derived from the WCAG conformance level: "
          "Level A → Serious, Level AA → Moderate, Level AAA or unmapped → Minor.", ""]

    # 7. WCAG mapping -------------------------------------------------------------------------
    L += ["## 7. WCAG 2.0, 2.1 and 2.2 Mapping {: .new-page }", "",
          "AODA (Integrated Accessibility Standards Regulation, s.14) requires WCAG 2.0 Level AA, excluding 1.2.4 "
          "and 1.2.5. Criteria introduced in WCAG 2.1 and 2.2 are shown for completeness.", ""]
    rows = cons.wcag_summary()
    by_version = Counter()
    for r in rows:
        if r["sc"] != "—" and r["automated"]:
            by_version[wcag.version(r["sc"])] += 1
    L += ["| WCAG version (criterion introduced in) | Criteria with definite failures |", "|---|---|",
          f"| WCAG 2.0 | {by_version.get('2.0', 0)} |",
          f"| WCAG 2.1 | {by_version.get('2.1', 0)} |",
          f"| WCAG 2.2 | {by_version.get('2.2', 0)} |", ""]
    L += ["| Criterion | Level | Version | AODA scope | Definite instances | Review instances | Engines |",
          "|---|---|---|---|---|---|---|"]
    for r in rows:
        sc = r["sc"]
        if sc == "—":
            L.append(f"| No WCAG mapping (best practice) | — | — | — | {r['automated']} | {r['review']} | "
                     f"{', '.join(label(e) for e in sorted(r['engines']))} |")
            continue
        L.append(f"| {md_text(wcag.describe(sc))} | {wcag.level(sc) or '—'} | {wcag.version(sc) or '—'} | "
                 f"{'Yes' if wcag.in_aoda_scope(sc) else 'No'} | {r['automated']} | {r['review']} | "
                 f"{', '.join(label(e) for e in sorted(r['engines']))} |")
    L.append("")

    # 8. Detailed findings ----------------------------------------------------------------------
    L += ["## 8. Detailed Accessibility Findings {: .new-page }", "",
          f"Each issue type lists up to {limit} instances with the original scanner evidence.", ""]
    if not cons.automated_issue_types:
        L += ["No definite failures were reported by the engines that ran successfully.", ""]
    for t in cons.automated_issue_types:
        L += _issue_type_md(t, limit)

    # 9. Engine comparison -------------------------------------------------------------------
    L += ["## 9. Engine-wise Detection Comparison {: .new-page }", "",
          "| Engine | Version | Status | Pages | Definite results | Review results | Instances found only by this engine | Instances shared with other engines |",
          "|---|---|---|---|---|---|---|---|"]
    for row in cons.engine_comparison(engine_results):
        L.append(f"| {md_text(label(row['engine']))} | {md_text(engine_version(row['engine']))} | {row['status']} | "
                 f"{row['pages_ok']} ok / {row['pages_failed']} failed | {row['violations']} | {row['needs_review']} | "
                 f"{row['unique']} | {row['shared']} |")
    L += ["", f"Note: {label('lighthouse')} and {label('accessibility_insights')} share their rule set with "
          f"{label('axe_core')}, so a high overlap with {label('axe_core')} is expected. {label('ibm_accessibility')}, "
          f"{label('siteimprove_alfa')} and {label('pa11y')} are independent rule engines.", ""]

    # 10. Remediation ----------------------------------------------------------------------------
    L += ["## 10. Remediation Recommendations", ""]
    if summary and summary.get("priority_recommendations"):
        L += ["*AI-generated recommendations based on the findings above:*", ""]
        L += [f"{i}. {md_text(r)}" for i, r in enumerate(summary["priority_recommendations"], start=1)]
        L.append("")
    L += ["**Prioritised fix list (by severity and number of instances):**", "",
          "| Priority | Issue | Severity | Instances | WCAG |", "|---|---|---|---|---|"]
    for i, t in enumerate(cons.automated_issue_types[:25], start=1):
        L.append(f"| {i} | {t.id}: {md_cell(_issue_title(t), 120)} | {SEV_LABEL.get(t.severity, t.severity)} | "
                 f"{len(t.automated_instances)} | {md_cell(', '.join(t.wcag) or '—')} |")
    L.append("")

    # 11. Manual review ---------------------------------------------------------------------------
    L += ["## 11. Manual Review Recommendations {: .new-page }", "",
          "### 11.1 Engine results requiring manual verification", ""]
    if cons.review_issue_types:
        L += ["| Issue | Instances | Pages | WCAG | Engines |", "|---|---|---|---|---|"]
        for t in cons.review_issue_types:
            L.append(f"| {t.id}: {md_cell(_issue_title(t), 140)} | {len(t.instances)} | {len(t.pages)} | "
                     f"{md_cell(', '.join(t.wcag) or '—')} | {', '.join(label(e) for e in t.engines)} |")
        L.append("")
        L += ["Representative evidence for each item is available in the individual engine reports "
              "(section \"Results Requiring Manual Review\").", ""]
    else:
        L += ["No engine produced results that require manual verification.", ""]
    if lh:
        manual = {a["id"]: a["title"] for p in lh.pages if p.ok for a in p.extra.get("manual_audits", [])}
        if manual:
            L += [f"### 11.2 {label('lighthouse')} manual audit checklist", ""]
            L += [f"- {md_text(t)}" for t in manual.values()]
            L.append("")
    L += ["### 11.3 Checks automated tools cannot perform", "",
          "Automated engines typically detect only a portion of WCAG failures. A qualified tester should also verify:", "",
          "- Keyboard-only navigation of all interactive elements, logical focus order and visible focus (2.1.1, 2.1.2, 2.4.3, 2.4.7).",
          "- Screen reader experience (NVDA, JAWS, VoiceOver) for page structure, forms, dynamic updates and status messages (1.3.1, 4.1.2, 4.1.3).",
          "- Meaningfulness of alternative text, link text, headings and labels (1.1.1, 2.4.4, 2.4.6).",
          "- Captions, transcripts and audio descriptions for multimedia (1.2.x).",
          "- Content reflow at 320 CSS px and 200% text resize; text spacing (1.4.4, 1.4.10, 1.4.12).",
          "- Error identification, suggestions and prevention in forms (3.3.1, 3.3.3, 3.3.4).",
          "- Timing, moving or auto-updating content and flashing (2.2.1, 2.2.2, 2.3.1).",
          "- Pages behind authentication or reachable only through user interaction, which were not crawled.", ""]

    # 12. Conclusion -------------------------------------------------------------------------------
    L += ["## 12. Conclusion", ""]
    if summary and summary.get("conclusion"):
        L += ["*AI-generated conclusion:*", "", md_text(summary["conclusion"]), ""]
    L += [deterministic_conclusion(cons), ""]

    # Appendix ------------------------------------------------------------------------------------
    L += ["## Appendix A. Methodology {: .new-page }", "",
          "1. The website was crawled with a headless browser (same-site links only, limited by the configured page "
          "and depth limits). All browser traffic passed through an egress filter that blocks private and internal "
          "network destinations.",
          "2. Each engine scanned the same set of pages and produced its own Markdown report and raw JSON output "
          "(folder `engine_reports/`).",
          "3. Findings were consolidated deterministically: results on the same page and the same element (resolved to "
          "a canonical XPath in the live page) that share a WCAG success criterion, or the same rule ID, are treated as "
          "one instance. No finding is discarded; all engine evidence is retained under each instance.",
          "4. Instances are grouped into issue types by their most authoritative engine rule."]
    if ai.get("status") == "completed":
        L.append("5. The local LLM wrote plain-language titles, descriptions, remediation steps and the summary, and "
                 "proposed issue types that describe the same problem. Proposals were accepted only when the issue "
                 "types share a WCAG criterion and the same automated/manual status.")
    L.append("")
    if ai.get("notes"):
        L += ["**AI processing notes:**", ""] + [f"- {md_text(n, 300)}" for n in ai["notes"]] + [""]
    L += ["### Engines", "", "| Engine | Version |", "|---|---|"]
    for r in engine_results:
        if r.engine in engines:
            L.append(f"| {md_text(label(r.engine))} | {md_text(engine_version(r.engine))} |")
    L.append("")
    if info.skipped or info.crawl_errors:
        L += ["### Pages not scanned", "", "| URL | Reason |", "|---|---|"]
        L += [f"| {md_cell(s['url'])} | {md_cell(s['reason'])} |" for s in info.skipped[:50]]
        L += [f"| {md_cell(s['url'])} | {md_cell(s['error'])} |" for s in info.crawl_errors[:50]]
        L.append("")
    L += ["### Disclaimer", "",
          "This report reflects automated testing results only and does not certify compliance with AODA, WCAG or any "
          "other standard. Manual testing by qualified accessibility professionals is required to determine conformance.", ""]
    return "\n".join(L)


def _issue_type_md(t: IssueType, limit: int) -> list[str]:
    L = [f"### {t.id}: {md_text(_issue_title(t), 200)}", "",
         "| Severity | WCAG criteria | Instances | Pages | Detected by |", "|---|---|---|---|---|",
         f"| {SEV_LABEL.get(t.severity, t.severity)} | {md_cell(wcag_cell(t.wcag))} | {len(t.automated_instances)}"
         f"{f' (+{len(t.review_instances)} to review)' if t.review_instances else ''} | {len(t.pages)} | "
         f"{', '.join(label(e) for e in t.engines)} |", ""]
    if t.ai_description:
        L += [f"**Description (AI-generated):** {md_text(t.ai_description)}", ""]
    L += [f"**Engine description:** {md_text(t.description, 800) or '—'}", "",
          "**Engine rules represented:**", ""]
    L += [f"- {label(e)}: {md_code(r, 120)} — {md_text(title, 200)}" for e, r, title in t.rules]
    if t.merged_from:
        L += [f"- *Merged by AI normalisation (validated by shared WCAG criteria):* "
              f"{', '.join(md_code(m, 100) for m in t.merged_from)}"]
    L.append("")
    L += ["**Remediation:**", ""]
    if t.ai_remediation:
        L += ["*AI-suggested steps:*", ""]
        L += [f"{i}. {md_text(s)}" for i, s in enumerate(t.ai_remediation, start=1)]
        L.append("")
    L += ["*Engine guidance:*", ""]
    for engine, text, url in t.remediation_sources[:6]:
        L.append(f"- {label(engine)}: {md_text(text, 400) or '—'}" + (f" ({md_text(url)})" if url and url not in (text or "") else ""))
    L.append("")
    L += ["**Evidence (original scanner output):**", ""]
    L += _instances_md(t.automated_instances + t.review_instances, limit)
    return L


def deterministic_summary(info: ScanInfo, cons: Consolidation, succeeded: list, failed: list) -> str:
    sev = cons.severity_counts()
    # Issue types are ordered by severity, so pick the most frequent ones explicitly (stable on ties).
    by_count = sorted(cons.automated_issue_types, key=lambda t: -len(t.automated_instances))
    top = ", ".join(f"{_issue_title(t)} ({len(t.automated_instances)})" for t in by_count[:3])
    text = (
        f"AODA Shield scanned {len(info.pages)} page(s) of {info.website_name} with {len(succeeded)} automated "
        f"accessibility engine(s). After consolidating duplicate reports, {cons.automated_instance_count} issue "
        f"instance(s) were reported as definite failures ({sev['critical']} critical, {sev['serious']} serious, "
        f"{sev['moderate']} moderate, {sev['minor']} minor) across {len(cons.automated_issue_types)} issue type(s), "
        f"and {cons.review_instance_count} instance(s) require manual review."
    )
    if top:
        text += f" The most frequent issue types are: {top}."
    if failed:
        text += f" {len(failed)} engine(s) did not complete; see the Scan Summary."
    text += " Automated testing cannot detect every accessibility barrier, so manual review is required."
    return md_text(text)


def deterministic_conclusion(cons: Consolidation) -> str:
    sev = cons.severity_counts()
    if cons.automated_instance_count == 0:
        return ("The engines reported no definite failures on the scanned pages. This does not establish conformance; "
                "complete the manual review items in section 11.")
    urgent = sev["critical"] + sev["serious"]
    if urgent:
        first = (f"Address the {urgent} critical or serious instance{'s' if urgent != 1 else ''} first, as "
                 f"{'they are' if urgent != 1 else 'it is'} most likely to block users of assistive technology, then "
                 "work through the moderate and minor issues")
    else:
        first = "No critical or serious instances were reported. Work through the moderate and minor issues"
    return first + " and the manual review items in section 11. Re-scan after remediation to confirm fixes."


def build_stats_for_ai(info: ScanInfo, cons: Consolidation, engine_results: list[EngineRunResult]) -> dict:
    """Compact, factual statistics passed to the model for the executive summary."""
    return {
        "website_name": info.website_name,
        "pages_scanned": len(info.pages),
        "engines_completed": [label(r.engine) for r in engine_results if r.succeeded],
        "engines_failed": [label(r.engine) for r in engine_results if not r.succeeded],
        "raw_engine_results": cons.total_findings,
        "issue_instances_definite": cons.automated_instance_count,
        "issue_instances_needing_review": cons.review_instance_count,
        "issue_types_definite": len(cons.automated_issue_types),
        "issue_types_needing_review": len(cons.review_issue_types),
        "instances_by_severity": cons.severity_counts(),
        "top_issue_types": [
            {"title": _issue_title(t), "severity": t.severity, "instances": len(t.automated_instances),
             "wcag": t.wcag}
            for t in cons.automated_issue_types[:10]
        ],
    }
