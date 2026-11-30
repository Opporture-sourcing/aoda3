"""Shared runner for engines that are injected into the live page with Python Playwright
(axe-core, IBM Equal Access engine, Sa11y).

Each page is loaded in a fresh, isolated browser context (no shared state), the engine bundle is
injected from the locally installed npm package, and the engine's own API is invoked. Navigation
is retried according to RETRY_ATTEMPTS.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.config import settings
from backend.engines.base import PageOutcome
from backend.services.browser import launch_browser, new_isolated_context, safe_close

logger = logging.getLogger(__name__)

# Unique CSS selector generator injected for engines that do not provide CSS selectors themselves.
SELECTOR_JS = r"""
window.__aodaSelector = function(el) {
  try {
    if (!el || el.nodeType !== 1) { el = el && el.parentElement; }
    if (!el) return '';
    const parts = [];
    while (el && el.nodeType === 1 && parts.length < 12) {
      if (el.id && /^[A-Za-z][\w-]*$/.test(el.id) && document.querySelectorAll('#' + el.id).length === 1) {
        parts.unshift('#' + el.id); break;
      }
      let part = el.localName;
      const parent = el.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter(c => c.localName === el.localName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(el) + 1) + ')';
      }
      parts.unshift(part);
      el = parent;
    }
    return parts.join(' > ');
  } catch (e) { return ''; }
};
window.__aodaXPath = function(el) {
  try {
    if (el && el.nodeType !== 1) el = el.parentElement;
    const parts = [];
    while (el && el.nodeType === 1) {
      let i = 1, s = el.previousElementSibling;
      while (s) { if (s.localName === el.localName) i++; s = s.previousElementSibling; }
      parts.unshift(el.localName + '[' + i + ']');
      el = el.parentElement;
    }
    return parts.length ? '/' + parts.join('/') : '';
  } catch (e) { return ''; }
};
window.__aodaOuter = function(el, max) {
  try {
    if (!el) return '';
    if (el.nodeType !== 1) return (el.textContent || '').slice(0, max || 400);
    return el.outerHTML.replace(/\s{2,}/g, ' ').slice(0, max || 400);
  } catch (e) { return ''; }
};
"""


async def scan_pages_inpage(
    urls: list[str],
    scripts: list[Path],
    run_js: str,
    on_page_result: Callable[[str, Any], None],
    *,
    progress: Callable[[int, int], None] | None = None,
    settle_ms: int = 1000,
    eval_timeout_s: int | None = None,
) -> list[PageOutcome]:
    """Inject ``scripts`` into every page and evaluate ``run_js`` (an async arrow function)."""
    outcomes: list[PageOutcome] = []
    timeout_ms = settings.browser_timeout_seconds * 1000
    eval_timeout_s = eval_timeout_s or max(120, settings.browser_timeout_seconds * 3)

    async with launch_browser() as browser:
        for index, url in enumerate(urls, start=1):
            last_error = None
            for attempt in range(settings.retry_attempts + 1):
                context = await new_isolated_context(browser)
                page = await context.new_page()
                try:
                    response = await page.goto(url, wait_until="load", timeout=timeout_ms)
                    if response is None or response.status >= 400:
                        raise RuntimeError(f"HTTP {response.status if response else 'no response'}")
                    await page.wait_for_timeout(settle_ms)
                    await page.add_script_tag(content=SELECTOR_JS)
                    for script in scripts:
                        await page.add_script_tag(path=str(script))
                    data = await asyncio.wait_for(page.evaluate(run_js), timeout=eval_timeout_s)
                    on_page_result(url, data)
                    outcomes.append(PageOutcome(url=url, ok=True))
                    last_error = None
                    break
                except Exception as exc:
                    last_error = str(exc).splitlines()[0][:500] if str(exc) else exc.__class__.__name__
                    logger.info("In-page scan attempt %s of %s failed: %s", attempt + 1, url, last_error)
                    await asyncio.sleep(1 + attempt)
                finally:
                    await safe_close(context, "browser context")
            if last_error:
                outcomes.append(PageOutcome(url=url, ok=False, error=last_error))
            if progress:
                progress(index, len(urls))
    return outcomes


async def maybe_await(value: Awaitable | Any) -> Any:
    if asyncio.iscoroutine(value):
        return await value
    return value
