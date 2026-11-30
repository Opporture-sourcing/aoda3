import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from backend.engines import create_engine
from backend.engines.base import EngineRunResult, PageOutcome
from backend.services import markdown_service as mds
from backend.services.consolidation import consolidate
from backend.services.ollama_service import (AIConsolidator, OllamaClient, OllamaUnavailableError,
                                             validate_summary_text)
from backend.services.pdf_service import markdown_to_html, render_pdf
from tests.conftest import make_finding


def _cons():
    r = EngineRunResult(engine="axe_core", display_name="axe-core", engine_version="4.x")
    r.pages = [PageOutcome(url="https://example.com/", ok=True)]
    r.findings = [make_finding(evidence='<script>alert("x")</script>', html='<img src=x onerror=alert(1)>')]
    return [r], consolidate([r])


def test_ollama_unreachable_raises_clear_error():
    def handler(request):
        raise httpx.ConnectError("refused")
    client = OllamaClient(base_url="http://ollama.test", transport=httpx.MockTransport(handler))
    with pytest.raises(OllamaUnavailableError, match="not reachable"):
        asyncio.run(client.health())


def test_ollama_missing_model():
    client = OllamaClient(base_url="http://ollama.test", model="qwen2.5:7b",
                          transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"models": [{"name": "llama3:8b"}]})))
    with pytest.raises(OllamaUnavailableError, match="ollama pull qwen2.5:7b"):
        asyncio.run(client.health())


def test_ai_enrichment_ignores_unknown_ids_and_invented_merges():
    results, cons = _cons()
    real_id = cons.issue_types[0].id
    reply = {"issues": [
        {"id": real_id, "title": "Images need text alternatives", "description": "Screen reader users miss content.",
         "remediation": ["Add alt"], "same_as": ["ISSUE-777"]},
        {"id": "ISSUE-777", "title": "Invented", "description": "x", "remediation": [], "same_as": []},
    ]}

    def handler(request):
        return httpx.Response(200, json={"message": {"content": json.dumps(reply)}})
    ai = AIConsolidator(OllamaClient(base_url="http://ollama.test", transport=httpx.MockTransport(handler)))
    groups = asyncio.run(ai.enrich_issue_types(cons))
    assert groups == []  # same_as pointing to non-existent id ignored
    assert cons.issue_types[0].ai_title == "Images need text alternatives"
    assert len(cons.issue_types) == 1


def test_summary_guardrails():
    stats = {"pages_scanned": 3, "issue_instances_definite": 42}
    assert validate_summary_text("We scanned 3 pages and found 42 issues.", stats) is None
    assert "number 57" in validate_summary_text("We found 57 issues.", stats)
    assert validate_summary_text("The site is fully compliant with WCAG.", stats)
    assert validate_summary_text("Accessibility score is high.", stats)


def test_reports_escape_untrusted_content_and_render_pdf(tmp_path):
    results, cons = _cons()
    info = mds.ScanInfo(scan_id="t1", website_name="Demo <b>Site</b>", website_url="https://example.com/",
                        started_at=datetime.now(timezone.utc), pages=["https://example.com/"])
    engines = {"axe_core": create_engine("axe_core")}
    md = mds.consolidated_report(info, cons, results, engines,
                                 {"status": "unavailable", "message": "Ollama down", "summary": None, "notes": []})
    for n in ("1. Executive Summary", "4. Accessibility Score", "7. WCAG 2.0, 2.1 and 2.2 Mapping",
              "9. Engine-wise Detection Comparison", "11. Manual Review Recommendations", "12. Conclusion"):
        assert n in md
    html = markdown_to_html(md)
    assert "<script>" not in html and "<b>Site</b>" not in html and "onerror=alert" not in html.replace("onerror=alert(1)&gt;", "")
    assert "AI analysis unavailable" in md
    engine_md = mds.engine_report(info, engines["axe_core"], results[0])
    assert "image-alt" in engine_md and "Occurrence 1" in engine_md
    # Product versions only – the tool's own version (4.x here) would identify it.
    assert "Invinci-S1.0" in md and "Invinci-S1.0" in engine_md and "4.x" not in md and "4.x" not in engine_md
    pdf = render_pdf(md, tmp_path / "r.pdf", website_name="Demo", website_url="https://example.com/",
                     scan_id="t1", scan_date="today", stats={"Pages": 1})
    assert pdf.read_bytes()[:4] == b"%PDF"


def test_ai_required_fails_with_clear_error(monkeypatch):
    from backend.config import settings
    from backend.services import report_service

    async def down(self):
        raise OllamaUnavailableError("Ollama is not reachable at http://x")
    monkeypatch.setattr(OllamaClient, "health", down)
    monkeypatch.setattr(settings, "ai_required", True)
    results, cons = _cons()
    info = mds.ScanInfo(scan_id="t", website_name="D", website_url="https://e.com/", started_at=datetime.now(timezone.utc))
    with pytest.raises(report_service.AIConsolidationRequiredError, match="engine reports have been retained"):
        asyncio.run(report_service.run_ai(cons, info, results))
    monkeypatch.setattr(settings, "ai_required", False)
    ai = asyncio.run(report_service.run_ai(cons, info, results))
    assert ai["status"] == "unavailable" and "not reachable" in ai["message"]


def test_ollama_status_off_skips_ai_and_hides_it_from_the_report(monkeypatch, tmp_path):
    from backend.config import settings
    from backend.services import report_service

    async def must_not_run(*a, **k):
        raise AssertionError("Ollama must not be called when OLLAMA_STATUS=off")

    async def no_locator(findings):
        return 0
    monkeypatch.setattr(settings, "ollama_status", "off")
    monkeypatch.setattr(report_service, "run_ai", must_not_run)
    monkeypatch.setattr(report_service, "assign_canonical_xpaths", no_locator)
    results, cons = _cons()
    info = mds.ScanInfo(scan_id="off1", website_name="Demo", website_url="https://example.com/",
                        started_at=datetime.now(timezone.utc), pages=["https://example.com/"])
    stages = []
    outcome = asyncio.run(report_service.generate_consolidated(
        info, tmp_path, {"axe_core": create_engine("axe_core")}, results, on_stage=lambda m, p: stages.append(m)))
    md = outcome.markdown_path.read_text()
    assert outcome.ai_status == "off"
    assert " AI" not in md and "AI-" not in md
    assert "AI analysis unavailable" not in md and "Ollama" not in md and "LLM" not in md
    assert not any("Ollama" in s for s in stages)


def test_health_hides_ai_when_ollama_status_off(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.config import settings
    from backend.main import app
    monkeypatch.setattr(settings, "ollama_status", "off")
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    assert "ai" not in body and "ai_required" not in body


def test_engine_versions_are_product_versions(monkeypatch):
    from backend.config import settings
    from backend.utils.branding import engine_version
    assert engine_version("axe_core") == "Invinci-S1.0" and engine_version("pa11y") == "Invinci-PF1.0"
    assert len({engine_version(e) for e in settings.engine_alias_map}) == 7          # all different
    monkeypatch.setattr(settings, "engine_versions", "axe_core=Invinci-S2.0")
    assert engine_version("axe_core") == "Invinci-S2.0" and engine_version("sa11y") == "Invinci-BC1.0"
