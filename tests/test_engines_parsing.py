"""Parser tests use small samples in the exact shape the engines return (verified against real runs)."""
from backend.engines.axe_core import parse_axe_results
from backend.engines.ibm_accessibility import classify, parse_ibm_results
from backend.engines.lighthouse import parse_lighthouse_page
from backend.engines.pa11y import parse_pa11y_page
from backend.engines.sa11y import parse_sa11y_results
from backend.engines.siteimprove_alfa import parse_alfa_page
from backend.services import wcag_reference as wcag


def test_wcag_helpers():
    assert wcag.from_axe_tags(["wcag2a", "wcag111", "wcag1410", "best-practice"]) == ["1.1.1", "1.4.10"]
    assert wcag.from_htmlcs_code("WCAG2AA.Principle1.Guideline1_4.1_4_3.G18.Fail") == ["1.4.3"]
    assert wcag.derived_severity(["1.1.1"]) == "serious"
    assert wcag.derived_severity(["1.4.3"]) == "moderate"
    assert wcag.derived_severity([]) == "minor"
    assert wcag.in_aoda_scope("1.4.3") and not wcag.in_aoda_scope("1.2.4") and not wcag.in_aoda_scope("2.5.8")


def test_axe_parser_violation_and_incomplete():
    data = {"violations": [{"id": "image-alt", "impact": "critical", "tags": ["wcag2a", "wcag111"], "help": "Images must have alt",
                            "description": "d", "helpUrl": "u", "nodes": [{"target": ["img"], "html": "<img>", "impact": "critical",
                                                                         "failureSummary": "Fix", "messages": []}]}],
            "incomplete": [{"id": "color-contrast", "impact": "serious", "tags": ["wcag143"], "help": "h", "description": "d",
                            "helpUrl": "u", "nodes": [{"target": ["p"], "html": "<p>", "impact": "serious", "messages": ["bg image"]}]}]}
    f = parse_axe_results("https://e.com/", data)
    assert [x.needs_review for x in f] == [False, True]
    assert f[0].wcag == ["1.1.1"] and f[0].severity == "critical" and f[0].severity_source == "engine"
    assert f[1].evidence == "bg image"


def test_ibm_classification():
    assert classify(["VIOLATION", "FAIL"]) == (False, None)
    assert classify(["VIOLATION", "POTENTIAL"]) == (True, None)
    assert classify(["RECOMMENDATION", "FAIL"]) == (False, "minor")
    data = {"results": [
        {"ruleId": "html_lang_exists", "value": ["VIOLATION", "FAIL"], "message": "no lang", "snippet": "<html>",
         "xpath": "/html[1]", "selector": "html", "html": "<html>", "reasonId": "Fail_3", "checkpoints": ["3.1.1"]},
        {"ruleId": "x", "value": ["VIOLATION", "PASS"], "checkpoints": []},
    ]}
    f = parse_ibm_results("https://e.com/", data)
    assert len(f) == 1 and f[0].wcag == ["3.1.1"] and f[0].severity == "serious" and f[0].xpath == "/html[1]"


def test_alfa_pa11y_sa11y_lighthouse_parsers():
    alfa = parse_alfa_page({"url": "https://e.com/", "findings": [{
        "outcome": "cantTell", "ruleId": "sia-r66", "ruleUri": "https://alfa.siteimprove.com/rules/sia-r66",
        "requirements": [{"type": "criterion", "chapter": "1.4.6"}, {"type": "technique", "chapter": None}],
        "target": {"path": "/html[1]/body[1]/p[1]", "html": "<p>"}, "messages": [{"message": "contrast?"}]}]})
    assert alfa[0].needs_review and alfa[0].wcag == ["1.4.6"] and alfa[0].rule_id == "SIA-R66"

    pa = parse_pa11y_page({"url": "https://e.com/", "issues": [
        {"code": "WCAG2AA.Principle3.Guideline3_1.3_1_1.H57.2", "type": "error", "message": "lang", "context": "<html>",
         "selector": "html", "runner": "htmlcs"}]})
    assert pa[0].wcag == ["3.1.1"] and not pa[0].needs_review and pa[0].severity == "serious"

    sa = parse_sa11y_results("https://e.com/", {"results": [
        {"test": "MISSING_ALT", "type": "error", "content": "Missing alt", "cssPath": "img", "htmlPath": "<img>"},
        {"test": "QA_UNDERLINE", "type": "warning", "content": "Underlined", "cssPath": "u", "htmlPath": "<u>"}]},
        {"MISSING_ALT": {"wcag": ["1.1.1"]}})
    assert sa[0].wcag == ["1.1.1"] and not sa[0].needs_review and sa[1].needs_review and sa[1].wcag == []

    lh = parse_lighthouse_page({"url": "https://e.com/", "failedAudits": [
        {"id": "image-alt", "title": "Images lack alt", "description": "x [Learn](https://l)", "impact": "critical",
         "tags": ["wcag111"], "weight": 10, "nodes": [{"selector": "img", "snippet": "<img>", "explanation": "Fix"}]}]})
    assert lh[0].severity == "critical" and lh[0].wcag == ["1.1.1"] and "https://l" in lh[0].remediation
