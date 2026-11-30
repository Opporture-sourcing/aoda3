"""Deterministic consolidation of multi-engine findings.

This step never creates or deletes findings – it only groups them:

1. **Element issues** – findings on the same page and the same element (canonical XPath, else CSS
   selector, else HTML fingerprint) are linked when they share at least one WCAG success criterion,
   or when they carry the identical rule ID (axe-core, Lighthouse and Accessibility Insights share
   axe rule IDs). Linked findings become one ``ElementIssue`` that keeps every original finding.
2. **Issue types** – element issues are grouped by their canonical rule so the report can present
   "Images must have alternate text – 33 instances on 1 page, detected by 6 engines".

The AI layer (ollama_service) may later merge issue types that describe the same problem; that
merge is validated against the data here (shared WCAG criteria) and can never drop an instance.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional

from backend.engines.base import EngineRunResult, Finding
from backend.services import wcag_reference as wcag
from backend.utils.branding import engine_version

# Preference when choosing the canonical rule that names an issue type.
ENGINE_PRIORITY = ["axe_core", "accessibility_insights", "lighthouse", "siteimprove_alfa",
                   "ibm_accessibility", "pa11y", "sa11y"]
_PRIO = {e: i for i, e in enumerate(ENGINE_PRIORITY)}
_OPEN_TAG = re.compile(r"<\s*([a-zA-Z][\w:-]*)([^>]*)>?", re.S)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*"([^"]*)"|([\w:-]+)\s*=\s*\'([^\']*)\'')


def html_fingerprint(snippet: str) -> str:
    """Stable fingerprint of an element's opening tag (tag + id/name/src/href/class)."""
    m = _OPEN_TAG.search(snippet or "")
    if not m:
        return ""
    tag = m.group(1).lower()
    attrs = {}
    for am in _ATTR.finditer(m.group(2) or ""):
        name = (am.group(1) or am.group(3) or "").lower()
        value = am.group(2) if am.group(1) else am.group(4)
        if name in ("id", "name", "src", "href", "class", "for", "type", "role", "aria-label", "alt", "title"):
            attrs[name] = (value or "").strip()
    if not attrs:
        return ""  # too generic to identify an element (e.g. "<b>")
    return tag + "|" + "|".join(f"{k}={attrs[k]}" for k in sorted(attrs))


def element_key(f: Finding) -> str:
    if f.xpath:
        return "xp:" + f.xpath.lower()
    fp = html_fingerprint(f.html)
    if f.selector:
        # Unresolved selector (possibly ambiguous): qualify it with the element fingerprint/snippet.
        return "css:" + f.selector + "|" + (fp or " ".join((f.html or "").split())[:200])
    if fp:
        return "html:" + fp
    return f"rule:{f.engine}:{f.rule_id}"


@dataclass
class ElementIssue:
    id: str
    page_url: str
    element_key: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def engines(self) -> list[str]:
        return sorted({f.engine for f in self.findings}, key=lambda e: _PRIO.get(e, 99))

    @property
    def wcag(self) -> list[str]:
        return wcag.sort_criteria(c for f in self.findings for c in f.wcag)

    @property
    def needs_review(self) -> bool:
        """Needs review only when *no* engine reported it as a definite failure."""
        return all(f.needs_review for f in self.findings)

    @property
    def severity(self) -> str:
        pool = [f for f in self.findings if not f.needs_review] or self.findings
        return min((f.severity for f in pool), key=lambda s: wcag.SEVERITY_RANK.get(s, 9))

    @property
    def canonical(self) -> Finding:
        pool = [f for f in self.findings if not f.needs_review] or self.findings
        return sorted(pool, key=lambda f: (_PRIO.get(f.engine, 99), f.rule_id))[0]

    @property
    def html(self) -> str:
        return max((f.html for f in self.findings if f.html), key=len, default="")

    @property
    def selector(self) -> str:
        return next((f.selector for f in sorted(self.findings, key=lambda f: _PRIO.get(f.engine, 99))
                     if f.selector), "")

    @property
    def xpath(self) -> str:
        return next((f.xpath for f in self.findings if f.xpath), "")


@dataclass
class IssueType:
    id: str
    canonical_engine: str
    canonical_rule: str
    title: str
    description: str
    instances: list[ElementIssue] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)  # 'engine:rule' of issue types merged in (AI-proposed)
    ai_title: Optional[str] = None
    ai_description: Optional[str] = None
    ai_remediation: list[str] = field(default_factory=list)

    @property
    def wcag(self) -> list[str]:
        return wcag.sort_criteria(c for i in self.instances for c in i.wcag)

    @property
    def engines(self) -> list[str]:
        return sorted({e for i in self.instances for e in i.engines}, key=lambda e: _PRIO.get(e, 99))

    @property
    def pages(self) -> list[str]:
        return sorted({i.page_url for i in self.instances})

    @property
    def automated_instances(self) -> list[ElementIssue]:
        return [i for i in self.instances if not i.needs_review]

    @property
    def review_instances(self) -> list[ElementIssue]:
        return [i for i in self.instances if i.needs_review]

    @property
    def needs_review(self) -> bool:
        return not self.automated_instances

    @property
    def severity(self) -> str:
        pool = self.automated_instances or self.instances
        return min((i.severity for i in pool), key=lambda s: wcag.SEVERITY_RANK.get(s, 9))

    @property
    def rules(self) -> list[tuple[str, str, str]]:
        """(engine, rule_id, title) for every engine rule represented in this issue type."""
        seen = {}
        for inst in self.instances:
            for f in inst.findings:
                seen.setdefault((f.engine, f.rule_id), f.title)
        return sorted(((e, r, t) for (e, r), t in seen.items()), key=lambda x: (_PRIO.get(x[0], 99), x[1]))

    @property
    def remediation_sources(self) -> list[tuple[str, str, str]]:
        """Engine-provided remediation guidance: (engine, text, help_url), deduplicated."""
        out, seen = [], set()
        for inst in self.instances:
            for f in inst.findings:
                key = (f.engine, f.rule_id)
                if key in seen:
                    continue
                seen.add(key)
                out.append((f.engine, f.remediation, f.help_url))
        return sorted(out, key=lambda x: _PRIO.get(x[0], 99))


@dataclass
class Consolidation:
    issue_types: list[IssueType]
    element_issues: list[ElementIssue]
    total_findings: int

    @property
    def automated_issue_types(self) -> list[IssueType]:
        return [t for t in self.issue_types if not t.needs_review]

    @property
    def review_issue_types(self) -> list[IssueType]:
        return [t for t in self.issue_types if t.needs_review]

    def severity_counts(self) -> dict[str, int]:
        """Instance counts (automated element issues) per severity."""
        counts = Counter(i.severity for i in self.element_issues if not i.needs_review)
        return {s: counts.get(s, 0) for s in wcag.SEVERITIES}

    def severity_type_counts(self) -> dict[str, int]:
        counts = Counter(t.severity for t in self.automated_issue_types)
        return {s: counts.get(s, 0) for s in wcag.SEVERITIES}

    @property
    def automated_instance_count(self) -> int:
        return sum(1 for i in self.element_issues if not i.needs_review)

    @property
    def review_instance_count(self) -> int:
        return sum(1 for i in self.element_issues if i.needs_review)

    def wcag_summary(self) -> list[dict]:
        rows: dict[str, dict] = {}
        for inst in self.element_issues:
            for sc in inst.wcag or ["—"]:
                row = rows.setdefault(sc, {"sc": sc, "automated": 0, "review": 0, "engines": set(), "types": set()})
                row["review" if inst.needs_review else "automated"] += 1
                row["engines"].update(inst.engines)
        for t in self.issue_types:
            for sc in t.wcag or ["—"]:
                if sc in rows:
                    rows[sc]["types"].add(t.id)
        return sorted(rows.values(), key=lambda r: wcag.sc_key(r["sc"]) if r["sc"] != "—" else (99,))

    def engine_comparison(self, engine_results: Iterable[EngineRunResult]) -> list[dict]:
        unique = Counter()
        shared = Counter()
        for inst in self.element_issues:
            engines = inst.engines
            for e in engines:
                (unique if len(engines) == 1 else shared)[e] += 1
        rows = []
        for r in engine_results:
            rows.append({
                "engine": r.engine,
                "display_name": r.display_name,
                "version": engine_version(r.engine),   # product version, never the tool's own
                "status": "completed" if r.succeeded else ("failed" if r.error or r.pages_failed else "no data"),
                "pages_ok": r.pages_ok,
                "pages_failed": r.pages_failed,
                "violations": r.violation_count,
                "needs_review": r.needs_review_count,
                "unique": unique.get(r.engine, 0),
                "shared": shared.get(r.engine, 0),
                "error": r.error,
            })
        return rows


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def build_element_issues(findings: list[Finding]) -> list[ElementIssue]:
    buckets: dict[tuple[str, str], list[Finding]] = defaultdict(list)
    for f in findings:
        buckets[(f.page_url, element_key(f))].append(f)

    issues: list[ElementIssue] = []
    counter = 0
    for (page, key), group in sorted(buckets.items()):
        uf = _UnionFind(len(group))
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                if (set(a.wcag) & set(b.wcag)) or (a.rule_id == b.rule_id):
                    uf.union(i, j)
        clusters: dict[int, list[Finding]] = defaultdict(list)
        for idx, f in enumerate(group):
            clusters[uf.find(idx)].append(f)
        for members in clusters.values():
            counter += 1
            issues.append(ElementIssue(id=f"E{counter:05d}", page_url=page, element_key=key, findings=members))
    return issues


def build_issue_types(element_issues: list[ElementIssue]) -> list[IssueType]:
    groups: dict[tuple[str, str], list[ElementIssue]] = defaultdict(list)
    for inst in element_issues:
        c = inst.canonical
        groups[(c.engine, c.rule_id)].append(inst)

    types: list[IssueType] = []
    for (engine, rule_id), instances in groups.items():
        c = instances[0].canonical
        types.append(IssueType(id="", canonical_engine=engine, canonical_rule=rule_id,
                               title=c.title, description=c.description, instances=instances))
    sort_issue_types(types)
    return types


def sort_issue_types(types: list[IssueType]) -> None:
    types.sort(key=lambda t: (t.needs_review, wcag.SEVERITY_RANK.get(t.severity, 9),
                              wcag.sc_key(t.wcag[0]) if t.wcag else (99,), -len(t.instances), t.canonical_rule))
    for n, t in enumerate(types, start=1):
        t.id = f"ISSUE-{n:03d}"


def consolidate(engine_results: list[EngineRunResult]) -> Consolidation:
    findings = [f for r in engine_results for f in r.findings]
    element_issues = build_element_issues(findings)
    issue_types = build_issue_types(element_issues)
    return Consolidation(issue_types=issue_types, element_issues=element_issues, total_findings=len(findings))


def merge_issue_types(consolidation: Consolidation, groups: list[list[str]]) -> int:
    """Merge issue types (by id) proposed as duplicates. Validation rules:
    every id must exist, all members must share at least one WCAG criterion with the target and the
    same automated/needs-review status. Instances are moved, never dropped. Returns merges applied."""
    by_id = {t.id: t for t in consolidation.issue_types}
    merged = 0
    for group in groups:
        members = [by_id[i] for i in dict.fromkeys(group) if i in by_id]
        if len(members) < 2:
            continue
        members.sort(key=lambda t: (-len(t.engines), -len(t.instances)))
        target = members[0]
        for other in members[1:]:
            if other is target or other.id not in by_id:
                continue
            if not (set(target.wcag) & set(other.wcag)) or target.needs_review != other.needs_review:
                continue
            target.instances.extend(other.instances)
            target.merged_from.append(f"{other.canonical_engine}:{other.canonical_rule}")
            target.merged_from.extend(other.merged_from)
            consolidation.issue_types.remove(other)
            del by_id[other.id]
            merged += 1
    if merged:
        sort_issue_types(consolidation.issue_types)
    return merged
