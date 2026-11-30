"""AI report writer (OpenAI) – no real API calls: httpx.MockTransport stands in for the API."""
import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from backend.config import settings
from backend.engines import create_engine
from backend.engines.base import EngineRunResult, PageOutcome
from backend.services import markdown_service as mds
from backend.services import openai_report as ai
from backend.services import report_service
from backend.services.consolidation import consolidate
from tests.conftest import make_finding

AI_MD = """# Title the model should not repeat

## 1. Executive summary
The site has one serious problem. <script>alert(1)</script> <img src="http://evil.test/x.png">
![tracker](http://evil.test/t.png) [doc](https://www.w3.org/WAI/WCAG21/quickref/) [bad](http://evil.test/)

## 3. Fix first - priority actions
| Priority | Finding |
|---|---|
| 1 | VINCI-001 |

## 4. Findings by root cause
### VINCI-001: Images have no text alternative
**Engine rules:** Sentinel `image-alt` and the axe-core rule.
```html
<img src="logo.png" alt="Company logo">
```
""" + ("More text. " * 60)


def _results():
    r = EngineRunResult(engine="axe_core", display_name="Sentinel", engine_version="4.14.0")
    r.pages = [PageOutcome(url="https://example.com/", ok=True), PageOutcome(url="https://example.com/a", ok=True)]
    r.findings = [make_finding(page_url="https://example.com/", selector="nav > li:nth-child(1) > img"),
                  make_finding(page_url="https://example.com/a", selector="nav > li:nth-child(2) > img",
                               xpath="/html[1]/body[1]/img[2]")]
    return [r]


def _mock(handler):
    return httpx.MockTransport(handler)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "sk-test-not-real")
    monkeypatch.setattr(settings, "openai_model", "gpt-test")


def test_score_is_deterministic_and_explained():
    cons = consolidate(_results())
    s1, s2 = ai.invinci_score(cons, 2), ai.invinci_score(cons, 2)
    assert s1 == s2 and 0 <= s1["value"] <= 100 and s1["grade"] in "ABCDE"
    assert s1["components"][0]["severity"] == "critical" and "Page traffic is not available" in s1["method"]
    empty = ai.invinci_score(consolidate([EngineRunResult(engine="axe_core", display_name="x")]), 3)
    assert empty["value"] == 100 and empty["grade"] == "A"


def test_input_has_facts_codenames_and_templates_but_no_contact_details():
    results = _results()
    cons = consolidate(results)
    data = ai.build_report_input("Example", "https://example.com/", ["https://example.com/", "https://example.com/a"],
                                 cons, results, ai.invinci_score(cons, 2))
    text = json.dumps(data)
    assert data["totals"]["definite_issue_instances"] == cons.automated_instance_count
    assert data["engines"][0]["engine"] == "Sentinel" and data["engines"][0]["version"] == "Invinci-S1.0"
    assert "4.14.0" not in text and "@" not in text                      # no tool version, no e-mail addresses
    it = data["issue_types"][0]
    assert it["engine_rules"][0] == {"engine": "Sentinel", "rule": "image-alt", "rule_title": "Images must have alternate text"}
    assert it["template_patterns"][0]["pages"] == 2                       # same nav image on both pages
    assert it["wcag"][0]["aoda_scope"] is True


def test_input_is_shrunk_to_the_budget(monkeypatch):
    results = _results()
    results[0].findings = [make_finding(page_url=f"https://example.com/p{i}", rule_id=f"rule-{i % 40}",
                                        wcag=["1.1.1"], html="<div>" + "x" * 900 + "</div>", selector=f"#e{i}")
                           for i in range(400)]
    cons = consolidate(results)
    monkeypatch.setattr(settings, "openai_max_input_chars", 40000)
    data = ai.build_report_input("E", "https://example.com/", ["https://example.com/"], cons, results, ai.invinci_score(cons, 1))
    assert len(json.dumps(data)) < 60000 and data["issue_types"]


def test_write_report_sends_rules_and_returns_markdown(key):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": AI_MD}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 20}})
    text = asyncio.run(ai.write_report({"x": 1}, transport=_mock(handler)))
    assert text == AI_MD and seen["auth"] == "Bearer sk-test-not-real"
    system = seen["body"]["messages"][0]["content"]
    for rule in ("Invinci rule layer", "CI-001", "Invinci scoring", "ROOT CAUSE", "Fix once, clear N instances",
                 "Fix first", "codenames", "Methodology and credits"):
        assert rule in system
    assert seen["body"]["model"] == "gpt-test"


def test_write_report_errors(key, monkeypatch):
    async def no_wait(seconds):
        return None
    monkeypatch.setattr(ai.asyncio, "sleep", no_wait)
    calls = {"n": 0}

    def busy(request):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": "Rate limit"}})
    with pytest.raises(ai.OpenAIReportError, match="429"):
        asyncio.run(ai.write_report({}, transport=_mock(busy)))
    assert calls["n"] == 3                                                # retried twice
    with pytest.raises(ai.OpenAIReportError, match="401"):
        asyncio.run(ai.write_report({}, transport=_mock(lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}))))
    with pytest.raises(ai.OpenAIReportError, match="no usable"):
        asyncio.run(ai.write_report({}, transport=_mock(lambda r: httpx.Response(
            200, json={"choices": [{"message": {"content": "too short"}}]}))))
    monkeypatch.setattr(settings, "openai_api_key", "")
    with pytest.raises(ai.OpenAIReportError, match="OPENAI_API_KEY"):
        asyncio.run(ai.write_report({}))


def test_sanitize_neutralises_html_images_and_links():
    from backend.services.pdf_service import markdown_to_html
    out = ai.sanitize_markdown(AI_MD)
    html = markdown_to_html(out)
    assert "<script" not in html and '<img src="http://evil' not in html     # raw HTML is shown as text only
    assert "evil.test/t.png" not in out and "http://evil.test/)" not in out   # images and non-W3C links dropped
    assert '<a href="https://www.w3.org/WAI/WCAG21/quickref/">doc</a>' in html
    assert "&lt;img src=&quot;logo.png&quot;" in html or 'alt="Company logo"' in out   # code blocks kept
    assert not out.startswith("# ")
    assert ai.sanitize_markdown("## A\n\n**Fix once, clear 1 instance**\n\n**Effort:** S\n") == "## A\n\n**Effort:** S\n"
    assert "**Fix once, clear 7 instances**" in ai.sanitize_markdown("## A\n\n**Fix once, clear 7 instances**\n")


def test_generate_consolidated_writes_ai_report_and_pdf(key, monkeypatch, tmp_path):
    async def fake_write(data, **kw):
        assert data["invinci_score"]["value"] >= 0
        return AI_MD

    async def no_locator(findings):
        return 0
    monkeypatch.setattr(ai, "write_report", fake_write)
    monkeypatch.setattr(report_service, "assign_canonical_xpaths", no_locator)
    results = _results()
    info = mds.ScanInfo(scan_id="ai1", website_name="Example", website_url="https://example.com/",
                        started_at=datetime.now(timezone.utc), pages=["https://example.com/", "https://example.com/a"])
    out = asyncio.run(report_service.generate_consolidated(info, tmp_path, {"axe_core": create_engine("axe_core")}, results))
    md = out.markdown_path.read_text()
    assert out.ai_status == "completed" and out.pdf_path.read_bytes()[:4] == b"%PDF"
    assert "VINCI-001" in md and "## Methodology and credits" in md and "Invinci score method" in md
    body, credits = md.split("## Methodology and credits")
    assert "axe-core" not in body.lower().replace("the axe-core rule", "")   # the body uses codenames only ...
    assert "axe-core (Deque Systems)" in credits and "MPL-2.0" in credits  # ... the credits name the projects
    assert out.consolidation.automated_instance_count == 2                 # database counts still deterministic


def test_generate_consolidated_falls_back_when_openai_fails(key, monkeypatch, tmp_path):
    async def down(data, **kw):
        raise ai.OpenAIReportError("OpenAI is not reachable: ConnectError")

    async def no_locator(findings):
        return 0
    monkeypatch.setattr(ai, "write_report", down)
    monkeypatch.setattr(report_service, "assign_canonical_xpaths", no_locator)
    monkeypatch.setattr(settings, "ollama_status", "off")
    info = mds.ScanInfo(scan_id="ai2", website_name="Example", website_url="https://example.com/",
                        started_at=datetime.now(timezone.utc), pages=["https://example.com/"])
    monkeypatch.setattr(settings, "ai_required", False)
    out = asyncio.run(report_service.generate_consolidated(info, tmp_path, {"axe_core": create_engine("axe_core")}, _results()))
    assert out.ai_status == "unavailable" and "1. Executive Summary" in out.markdown_path.read_text()
    monkeypatch.setattr(settings, "ai_required", True)
    with pytest.raises(report_service.AIConsolidationRequiredError, match="engine reports have been retained"):
        asyncio.run(report_service.generate_consolidated(info, tmp_path, {"axe_core": create_engine("axe_core")}, _results()))


def _two_issue_types():
    r = EngineRunResult(engine="axe_core", display_name="Sentinel", engine_version="4.14.0")
    r.pages = [PageOutcome(url="https://example.com/", ok=True)]
    r.findings = [make_finding(),
                  make_finding(rule_id="html-has-lang", title="Page has no language", wcag=["3.1.1"], severity="serious",
                               selector="html", html="<html>", xpath="/html[1]")]
    cons = consolidate([r])
    return cons, {t.canonical_rule: t.id for t in cons.issue_types}


def test_coverage_reads_covers_lines_other_findings_and_manual_review():
    md = ("## 4. Findings by root cause\n\n### VINCI-001: Images\n\n**Covers:** ISSUE-001, ISSUE-004\n\n"
          "### Other findings\n\n| Issue | What |\n|---|---|\n| ISSUE-002 | x |\n\n"
          "## 6. Needs manual review\n\n- Check ISSUE-009\n\n## 7. Engine results\n\nISSUE-005 mentioned here\n")
    assert ai.coverage(md) == {"ISSUE-001": "VINCI-001", "ISSUE-004": "VINCI-001", "ISSUE-002": "Other findings",
                               "ISSUE-009": "Manual review"}


def test_missing_issue_types_are_added_and_listed_in_the_appendix():
    cons, ids = _two_issue_types()
    img, lang = ids["image-alt"], ids["html-has-lang"]
    md = (f"## 4. Findings by root cause\n\n### VINCI-001: Images have no text alternative\n\n**Covers:** {img}\n\n"
          "## 5. Invinci checks\n\nNone apply.\n")
    out, placed = ai.complete_report(md, cons)
    sec4 = out.split("## 5.")[0]
    assert "### Other findings" in sec4 and f"| {lang} | Page has no language | Serious | 1 |" in sec4
    assert placed == {img: "VINCI-001", lang: "Other findings"}
    app = ai.appendix_md(cons, placed)
    assert "## Appendix: all issue types" in app and f"| {img} |" in app and "| VINCI-001 |" in app
    assert "Sentinel `html-has-lang`" in app and "| Other findings |" in app
    # nothing missing -> report unchanged
    assert ai.complete_report(out, cons)[0] == out


def test_missing_rows_join_the_ai_s_own_other_findings_table():
    cons, ids = _two_issue_types()
    md = (f"## 4. Findings by root cause\n\n### Other findings\n\n| Issue | What is wrong | Severity | Instances | WCAG |\n"
          f"|---|---|---|---|---|\n| {ids['image-alt']} | Images | Critical | 1 | 1.1.1 (A) |\n\n## 5. Invinci checks\n")
    out, _ = ai.complete_report(md, cons)
    assert out.count("### Other findings") == 1 and f"| {ids['html-has-lang']} |" in out.split("## 5.")[0]
