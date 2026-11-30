from backend.engines.base import EngineRunResult, PageOutcome
from backend.services.consolidation import consolidate, html_fingerprint, merge_issue_types
from tests.conftest import make_finding


def _results(*groups):
    out = []
    for engine, findings in groups:
        r = EngineRunResult(engine=engine, display_name=engine)
        r.pages = [PageOutcome(url="https://example.com/", ok=True)]
        r.findings = findings
        out.append(r)
    return out


def test_same_element_same_sc_merged_across_engines():
    res = _results(
        ("axe_core", [make_finding()]),
        ("ibm_accessibility", [make_finding(engine="ibm_accessibility", rule_id="img_alt_valid", severity="serious",
                                            severity_source="derived")]),
        ("pa11y", [make_finding(engine="pa11y", rule_id="H37", xpath="/HTML[1]/BODY[1]/IMG[1]")]),
    )
    cons = consolidate(res)
    assert cons.total_findings == 3
    assert len(cons.element_issues) == 1
    inst = cons.element_issues[0]
    assert inst.engines == ["axe_core", "ibm_accessibility", "pa11y"]
    assert inst.severity == "critical"
    assert len(inst.findings) == 3  # nothing dropped


def test_disjoint_criteria_not_merged_and_review_kept_separate():
    res = _results(("axe_core", [
        make_finding(),
        make_finding(rule_id="color-contrast", wcag=["1.4.3"], severity="serious"),
        make_finding(rule_id="region", wcag=[], xpath="/html[1]/body[1]/div[1]", needs_review=True, severity="moderate"),
    ]))
    cons = consolidate(res)
    assert len(cons.element_issues) == 3
    assert cons.automated_instance_count == 2 and cons.review_instance_count == 1
    assert cons.severity_counts() == {"critical": 1, "serious": 1, "moderate": 0, "minor": 0}


def test_merge_issue_types_validation_never_drops_instances():
    res = _results(
        ("axe_core", [make_finding()]),
        ("ibm_accessibility", [make_finding(engine="ibm_accessibility", rule_id="img_alt_valid",
                                            xpath="/html[1]/body[1]/img[2]")]),
        ("pa11y", [make_finding(engine="pa11y", rule_id="contrast", wcag=["1.4.3"], xpath="/html[1]/body[1]/p[1]")]),
    )
    cons = consolidate(res)
    ids = {t.canonical_rule: t.id for t in cons.issue_types}
    before = sum(len(t.instances) for t in cons.issue_types)
    # Valid merge (shared 1.1.1) + invalid merge (no shared criterion) + unknown id.
    merged = merge_issue_types(cons, [[ids["image-alt"], ids["img_alt_valid"]], [ids["image-alt"], ids["contrast"]],
                                      ["ISSUE-999", ids["contrast"]]])
    assert merged == 1
    assert sum(len(t.instances) for t in cons.issue_types) == before
    assert len(cons.issue_types) == 2


def test_html_fingerprint():
    assert html_fingerprint('<img src="a.png" class="x" data-y="1">') == "img|class=x|src=a.png"
    assert html_fingerprint("<b>") == ""


def test_unresolved_ambiguous_selector_does_not_collapse_distinct_elements():
    res = _results(("lighthouse", [
        make_finding(engine="lighthouse", xpath="", selector="td > a > img", html='<img src="a.gif">'),
        make_finding(engine="lighthouse", xpath="", selector="td > a > img", html='<img src="b.gif">'),
    ]))
    cons = consolidate(res)
    assert len(cons.element_issues) == 2
