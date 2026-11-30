"""Canonical element locator.

Engines identify elements differently (axe/Lighthouse/Accessibility Insights: CSS selectors, IBM and
Alfa: XPath, Pa11y: HTML_CodeSniffer selectors, Sa11y: its own CSS path). To deduplicate reliably,
each page is loaded once more and every CSS selector is resolved to a canonical absolute XPath of
the form ``/html[1]/body[1]/div[2]`` (the same format IBM and Alfa already emit).

Selectors that cannot be resolved (dynamic content, shadow DOM, iframes) keep their original
locator and fall back to HTML-snippet fingerprinting during consolidation.
"""
from __future__ import annotations

import logging
from collections import defaultdict

from backend.config import settings
from backend.engines.base import Finding
from backend.services.browser import launch_browser, new_isolated_context

logger = logging.getLogger(__name__)

RESOLVE_JS = r"""(selectors) => {
  const xpath = (el) => {
    const parts = [];
    while (el && el.nodeType === 1) {
      let i = 1, s = el.previousElementSibling;
      while (s) { if (s.localName === el.localName) i++; s = s.previousElementSibling; }
      parts.unshift(el.localName + '[' + i + ']');
      el = el.parentElement;
    }
    return '/' + parts.join('/');
  };
  // Lighthouse/DevTools node path: "idx,NODENAME,idx,NODENAME,..." where idx counts previous siblings,
  // skipping whitespace-only text nodes (same algorithm as Lighthouse's getNodePath).
  const fromNodePath = (p) => {
    const parts = p.split(',');
    let node = document;
    for (let i = 0; i + 1 < parts.length; i += 2) {
      const idx = parseInt(parts[i], 10), name = parts[i + 1];
      const kids = Array.from(node.childNodes).filter(n => !(n.nodeType === 3 && !(n.nodeValue || '').trim()));
      node = kids[idx];
      if (!node || node.nodeName !== name) return null;
    }
    return node && node.nodeType === 1 ? node : null;
  };
  return selectors.map(sel => {
    try {
      if (sel.startsWith('nodepath:')) { const el = fromNodePath(sel.slice(9)); return el ? xpath(el) : null; }
      const all = document.querySelectorAll(sel);
      return all.length === 1 ? xpath(all[0]) : null;  // ambiguous selectors are not resolved
    } catch (e) { return null; }
  });
}"""


def _locator(f: Finding) -> str:
    if f.xpath:
        return ""
    if f.node_path and "," in f.node_path:
        return "nodepath:" + f.node_path
    if f.selector and ">>>" not in f.selector:
        return f.selector
    return ""


async def assign_canonical_xpaths(findings: list[Finding]) -> int:
    """Fill ``Finding.xpath`` for findings that only have a CSS selector. Returns resolved count."""
    by_page: dict[str, set[str]] = defaultdict(set)
    for f in findings:
        key = _locator(f)
        if key:
            by_page[f.page_url].add(key)
    if not by_page:
        return 0
    resolved: dict[tuple[str, str], str] = {}
    timeout_ms = settings.browser_timeout_seconds * 1000
    try:
        async with launch_browser() as browser:
            for url, selectors in by_page.items():
                context = await new_isolated_context(browser)
                page = await context.new_page()
                try:
                    await page.goto(url, wait_until="load", timeout=timeout_ms)
                    await page.wait_for_timeout(1000)
                    sel_list = sorted(selectors)
                    xpaths = await page.evaluate(RESOLVE_JS, sel_list)
                    for sel, xp in zip(sel_list, xpaths):
                        if xp:
                            resolved[(url, sel)] = xp
                except Exception as exc:
                    logger.info("Locator pass failed for %s: %s", url, str(exc).splitlines()[0][:200])
                finally:
                    await context.close()
    except Exception as exc:
        logger.warning("Locator pass unavailable: %s", exc)
        return 0
    count = 0
    for f in findings:
        key = _locator(f)
        if key and (f.page_url, key) in resolved:
            f.xpath = resolved[(f.page_url, key)]
            count += 1
    return count
