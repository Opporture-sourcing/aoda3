"""Report orchestration: engine reports, consolidation, AI enrichment, consolidated Markdown and PDF."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from backend.config import settings
from backend.engines.base import BaseEngine, EngineRunResult
from backend.services import markdown_service as mds
from backend.services import openai_report as ai_report
from backend.services.consolidation import Consolidation, consolidate, merge_issue_types
from backend.services.element_locator import assign_canonical_xpaths
from backend.services.ollama_service import AIConsolidator, OllamaUnavailableError
from backend.services.pdf_service import render_pdf
from backend.utils.branding import engine_slug, scrub

logger = logging.getLogger(__name__)

ENGINE_REPORT_DIR = "engine_reports"


def engine_report_path(site_dir: Path, folder: Optional[str], engine: str) -> Optional[Path]:
    """Stored Markdown report of one engine in a scan folder (reports from before the product names were
    introduced are stored under the internal engine name)."""
    from backend.services.scan_store import resolve
    if not folder:
        return None
    for stem in dict.fromkeys((engine_slug(engine), engine)):
        path = resolve(site_dir, f"{folder}/{ENGINE_REPORT_DIR}/{stem}.md")
        if path:
            return path
    return None


class AIConsolidationRequiredError(RuntimeError):
    """Raised when AI_REQUIRED=true and Ollama cannot be used."""


@dataclass
class ReportOutcome:
    markdown_path: Path
    pdf_path: Path
    consolidation: Consolidation
    ai_status: str
    ai_message: Optional[str] = None
    ai_notes: list[str] = field(default_factory=list)


def write_engine_report(info: mds.ScanInfo, scan_dir: Path, engine: BaseEngine,
                        result: Optional[EngineRunResult], error: Optional[str]) -> Path:
    report_dir = scan_dir / ENGINE_REPORT_DIR
    raw_dir = report_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_rel = None
    if result is not None and result.raw is not None:
        slug = engine_slug(engine.name)
        raw_path = raw_dir / f"{slug}.json"
        raw_path.write_text(json.dumps(result.raw, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        raw_rel = f"{ENGINE_REPORT_DIR}/raw/{slug}.json"
    md_path = report_dir / f"{engine_slug(engine.name)}.md"
    md_path.write_text(scrub(mds.engine_report(info, engine, result, error, raw_rel)), encoding="utf-8")
    return md_path


async def run_ai(cons: Consolidation, info: mds.ScanInfo, results: list[EngineRunResult],
                 progress=None) -> dict:
    ai = {"status": "unavailable", "model": settings.ollama_model, "message": None, "summary": None, "notes": []}
    consolidator = AIConsolidator(progress=progress)
    try:
        logger.info("AI consolidation: %d issue type(s), model %s at %s", len(cons.issue_types),
                    settings.ollama_model, settings.ollama_base_url)
        await consolidator.client.health()
        groups = await consolidator.enrich_issue_types(cons)
        merged = merge_issue_types(cons, groups)
        if groups:
            consolidator.notes.append(
                f"AI proposed {len(groups)} duplicate group(s); {merged} merge(s) passed validation.")
        ai["summary"] = await consolidator.summarize(mds.build_stats_for_ai(info, cons, results))
        if ai["summary"] is None:
            consolidator.notes.append("AI summary was not used; a deterministic summary is shown instead.")
        ai["status"] = "completed"
        logger.info("AI consolidation completed")
    except OllamaUnavailableError as exc:
        ai["message"] = str(exc)
        if settings.ai_required:
            raise AIConsolidationRequiredError(
                f"AI consolidation failed: {exc} The individual engine reports have been retained.") from exc
        logger.warning("Ollama unavailable, using deterministic consolidation: %s", exc)
    ai["notes"] = consolidator.notes
    return ai


# ----------------------------------------------------------------------------------------------
# Previous version (deterministic / Ollama consolidated report) – replaced by the AI report writer below.
# Kept for reference; its fallback path (mds.consolidated_report) is still used when OpenAI is unavailable.
# ----------------------------------------------------------------------------------------------
# async def generate_consolidated(info: mds.ScanInfo, scan_dir: Path, engines: dict[str, BaseEngine],
#                                 results: list[EngineRunResult], on_stage=None, use_ai: bool = True) -> ReportOutcome:
#     def stage(msg: str, pct: int) -> None:
#         if on_stage:
#             on_stage(msg, pct)
#
#     stage("Resolving element locators for de-duplication", 78)
#     findings = [f for r in results for f in r.findings]
#     resolved = await assign_canonical_xpaths(findings)
#     logger.info("Resolved %d selectors to canonical XPaths", resolved)
#
#     cons = consolidate(results)
#     if use_ai and settings.ai_enabled:
#         stage("AI consolidation (Ollama)", 82)
#         ai = await run_ai(cons, info, results, progress=lambda msg: stage(msg, 82))
#     else:
#         # OLLAMA_STATUS=off or --no-ai: AI is not part of this report, so the report does not mention it.
#         ai = {"status": "off", "model": None, "summary": None, "notes": [], "message": None}
#
#     stage("Writing consolidated report", 90)
#     info.completed_at = datetime.now().astimezone()
#     md_text = scrub(mds.consolidated_report(info, cons, results, engines, ai))
#     md_path = scan_dir / "consolidated_report.md"
#     md_path.write_text(md_text, encoding="utf-8")
#
#     stage("Generating PDF", 93)
#     sev = cons.severity_counts()
#     pdf_path = render_pdf(
#         md_text, scan_dir / "consolidated_report.pdf",
#         website_name=info.website_name, website_url=info.website_url, scan_id=info.scan_id,
#         scan_date=mds.fmt_dt(info.started_at),
#         stats={"Pages scanned": len(info.pages), "Issue instances": cons.automated_instance_count,
#                "Critical": sev["critical"], "Serious": sev["serious"], "Need review": cons.review_instance_count},
#     )
#     return ReportOutcome(md_path, pdf_path, cons, ai["status"], ai.get("message"), ai.get("notes", []))


async def generate_consolidated(info: mds.ScanInfo, scan_dir: Path, engines: dict[str, BaseEngine],
                                results: list[EngineRunResult], on_stage=None, use_ai: bool = True) -> ReportOutcome:
    """Final report after the seven engine reports.

    The findings are still consolidated deterministically – the database, the scan summary and the dashboards
    use those counts. The report itself is written by OpenAI (backend/services/openai_report.py) following the
    client's five report rules, saved as consolidated_report.md and rendered to consolidated_report.pdf.
    Without OPENAI_API_KEY, or if the call fails and AI_REQUIRED=false, the deterministic report is written
    instead (with Ollama enrichment when OLLAMA_STATUS=on)."""
    def stage(msg: str, pct: int) -> None:
        if on_stage:
            on_stage(msg, pct)

    stage("Resolving element locators for de-duplication", 78)
    findings = [f for r in results for f in r.findings]
    resolved = await assign_canonical_xpaths(findings)
    logger.info("Resolved %d selectors to canonical XPaths", resolved)
    cons = consolidate(results)
    score = ai_report.invinci_score(cons, len(info.pages))
    info.completed_at = datetime.now().astimezone()

    md_text: Optional[str] = None
    ai = {"status": "off", "model": None, "summary": None, "notes": [], "message": None}
    if use_ai and settings.openai_enabled:
        stage("Writing the report with AI", 84)
        try:
            data = ai_report.build_report_input(info.website_name, info.website_url, info.pages, cons, results, score)
            body = ai_report.sanitize_markdown(await ai_report.write_report(data))
            body, placed = ai_report.complete_report(body, cons)      # no issue type may be left out
            md_text = (scrub(body + ai_report.appendix_md(cons, placed))
                       + ai_report.methodology_md(settings.openai_model, score))
            ai = {**ai, "status": "completed", "model": settings.openai_model, "writer": "openai"}
        except ai_report.OpenAIReportError as exc:
            ai = {**ai, "status": "unavailable", "message": str(exc)}
            if settings.ai_required:
                raise AIConsolidationRequiredError(
                    f"AI report failed: {exc} The individual engine reports have been retained.") from exc
            logger.warning("AI report failed, writing the deterministic report instead: %s", exc)

    if md_text is None:   # fallback: the deterministic report (previous behaviour)
        if use_ai and settings.ai_enabled:
            stage("AI consolidation (Ollama)", 82)
            ai = await run_ai(cons, info, results, progress=lambda msg: stage(msg, 82))
        stage("Writing consolidated report", 90)
        md_text = scrub(mds.consolidated_report(info, cons, results, engines, ai))

    md_path = scan_dir / "consolidated_report.md"
    md_path.write_text(md_text, encoding="utf-8")

    stage("Generating PDF", 93)
    sev = cons.severity_counts()
    stats = {"Pages scanned": len(info.pages), "Issue instances": cons.automated_instance_count,
             "Critical": sev["critical"], "Serious": sev["serious"], "Need review": cons.review_instance_count}
    if ai.get("writer") == "openai":
        stats = {"Invinci score": f"{score['value']}/100", **stats}
        stats.pop("Serious")
    pdf_path = render_pdf(md_text, scan_dir / "consolidated_report.pdf",
                          website_name=info.website_name, website_url=info.website_url, scan_id=info.scan_id,
                          scan_date=mds.fmt_dt(info.started_at), stats=stats)
    return ReportOutcome(md_path, pdf_path, cons, ai["status"], ai.get("message"), ai.get("notes", []))
