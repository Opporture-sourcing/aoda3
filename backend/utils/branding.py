"""Engine branding: users only ever see the engine product names (Sentinel, Bastion, Polaris, Pathfinder,
Beacon, Atlas, Insight).

Engine output (rule help texts, messages, help links) can mention the underlying open-source projects.
``scrub`` rewrites every such mention in report text before it is written, attached to an e-mail or
downloaded, and removes help links that point to the projects' own sites. It is idempotent.
"""
from __future__ import annotations

import re
from functools import lru_cache

from backend.config import ALL_ENGINES, settings


def engine_name(engine: str) -> str:
    """Product name of an engine (internal name -> e.g. "Sentinel")."""
    return settings.engine_alias_map.get(engine, {}).get("name", engine)


def engine_version(engine: str) -> str:
    """Product version of an engine shown in reports (e.g. "Invinci-S1.0"), never the open-source tool's version."""
    return settings.engine_alias_map.get(engine, {}).get("version", "Invinci-1.0")


def engine_slug(engine: str) -> str:
    """File-name part of an engine report (e.g. "sentinel" -> engine_reports/sentinel.md)."""
    return settings.engine_alias_map.get(engine, {}).get("slug", engine)


def engine_for_stem(stem: str) -> str | None:
    """Internal engine name for a report file stem (current product slug or a legacy internal name)."""
    if stem in ALL_ENGINES:
        return stem
    return next((e for e in ALL_ENGINES if engine_slug(e) == stem), None)


# Help links on the projects' own sites (their domains reveal the project). WCAG / W3C links are kept.
_VENDOR_URL = re.compile(
    r"\(?<?https?://(?:[\w.-]*\.)?(?:deque\w*\.com|dequelabs|ibm\.com|siteimprove\w*\.\w+|pa11y\.\w+|"
    r"sa11y\.\w+|squizlabs|accessibilityinsights\.io|github\.com|npmjs\.com|developer\.chrome\.com|"
    r"web\.dev|googlechrome\.github\.io|microsoft\.com)[^\s)|>\]]*>?\)?",
    re.IGNORECASE,
)
# Lead-ins left in front of a removed link, e.g. "See IBM rule guidance: <link>".
_LEAD_IN = re.compile(r"\b(?:See|More info(?:rmation)?|Learn more)\s+[^:\n|]{0,40}?(?:rule\s+)?(?:guidance|help|"
                      r"documentation|docs)\s*:\s*(?=$|\||\n)", re.IGNORECASE | re.MULTILINE)


# Rows written by report versions before the product names (repository / licence / execution details).
_LEGACY_ROWS = re.compile(r"^\| (?:Repository|License|Execution method) \|.*\n?", re.MULTILINE)
_LEGACY_ENGINE_TABLE = re.compile(r"^\| Engine \| Repository \| License \| Execution \|\n(?:\|.*\n?)*", re.MULTILINE)


@lru_cache(maxsize=8)
def _replacements(aliases_key: str) -> list[tuple[re.Pattern, str]]:
    n = {e: engine_name(e) for e in ALL_ENGINES}
    pairs = [  # longest phrases first; (?<!…)/(?!…) also split on "_" (file names such as run_pa11y.mjs)
        (r"Accessibility\s+Insights(?:\s+for\s+Web)?(?:\s+Service)?", n["accessibility_insights"]),
        (r"accessibility[-_]insights(?:[-_][\w-]+)?", n["accessibility_insights"]),
        (r"<ai-scan>", n["accessibility_insights"]),
        (r"IBM\s+Equal\s+Access(?:\s+Accessibility\s+Checker)?", n["ibm_accessibility"]),
        (r"accessibility-checker(?:-engine)?", n["ibm_accessibility"]),
        (r"ibm[-_]accessibility", n["ibm_accessibility"]),
        (r"<Equal\s+Access>", n["ibm_accessibility"]),
        (r"<IBMa?>", n["ibm_accessibility"]),
        (r"<Siteimprove(?:[-_\s]+Alfa)?>", n["siteimprove_alfa"]),
        (r"@siteimprove/alfa(?:-[\w-]+)?", n["siteimprove_alfa"]),
        (r"<Alfa>", n["siteimprove_alfa"]),
        (r"HTML(?:\\?_|\s)?CodeSniffer", n["pa11y"]),
        (r"<HTMLCS>", n["pa11y"]),
        (r"<Pa11y>", n["pa11y"]),
        (r"<Sa11y>", n["sa11y"]),
        (r"<Light\s?house>", n["lighthouse"]),
        (r"<axe(?:[-_]core)?(?:\.min)?(?:\.js)?>", n["axe_core"]),
        (r"<ace\.js>", n["ibm_accessibility"]),
        (r"<Deque(?:\s+Systems|\s+University)?>", n["axe_core"]),
        (r"<Microsoft(?:'s)?\s+", ""),
    ]
    edge = lambda x: x.replace("<", r"(?<![A-Za-z0-9])").replace(">", r"(?![A-Za-z0-9])")
    return [(re.compile(edge(p), re.IGNORECASE), r) for p, r in pairs]


def scrub(text: str) -> str:
    """Replace every mention of the underlying open-source engines with the engine product names."""
    if not text:
        return text
    text = _LEGACY_ENGINE_TABLE.sub("", text)
    text = _LEGACY_ROWS.sub("", text)
    text = _VENDOR_URL.sub("", text)
    text = _LEAD_IN.sub("", text)
    for pattern, repl in _replacements(settings.engine_aliases):
        text = pattern.sub(repl, text)
    text = re.sub(r"\(\s*\)", "", text)          # "( )" left by a removed link
    text = re.sub(r"[ \t]{2,}\|", " |", text)
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    return text


def scrub_bytes(data: bytes) -> bytes:
    return scrub(data.decode("utf-8", errors="replace")).encode("utf-8")
