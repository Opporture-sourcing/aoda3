"""Playwright-based website crawler.

Breadth-first crawl of internal (same-site) pages with configurable page/depth limits, timeouts and
retries. Pages are rendered in a real browser so JavaScript-generated links are discovered. Every
candidate URL is re-validated against the SSRF policy, and all browser traffic passes through the
egress proxy.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from backend.config import settings
from backend.services.browser import launch_browser, new_isolated_context
from backend.services.egress_proxy import get_egress_proxy
from backend.utils.url_security import UnsafeURLError, normalize_url, same_site, validate_target_url

logger = logging.getLogger(__name__)

SKIP_EXTENSIONS = re.compile(
    r"\.(pdf|docx?|xlsx?|pptx?|zip|gz|tar|rar|7z|exe|dmg|msi|apk|jpe?g|png|gif|webp|svg|ico|bmp|tiff?"
    r"|mp3|mp4|m4a|wav|ogg|webm|avi|mov|mkv|css|js|json|xml|rss|atom|txt|csv|woff2?|ttf|eot)$",
    re.I,
)
USER_AGENT = "AODAShield-AccessibilityAuditor/1.0 (+automated accessibility audit)"


class CrawlError(RuntimeError):
    pass


@dataclass
class CrawlResult:
    start_url: str
    pages: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)


async def _load_robots(start_url: str) -> Optional[RobotFileParser]:
    if not settings.respect_robots_txt:
        return None
    parts = urlsplit(start_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    proxy = await get_egress_proxy()
    try:
        async with httpx.AsyncClient(proxy=proxy.url, timeout=15, follow_redirects=False,
                                     headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(robots_url)
        if resp.status_code != 200:
            return None
        parser = RobotFileParser()
        parser.parse(resp.text.splitlines())
        return parser
    except Exception as exc:  # robots.txt is advisory; failure to fetch means "allowed"
        logger.info("robots.txt not available for %s: %s", start_url, exc)
        return None


def _candidate(base: str, href: str, start_url: str) -> Optional[str]:
    if not href:
        return None
    href = href.strip()
    if href.startswith(("mailto:", "tel:", "javascript:", "data:", "#", "ftp:", "file:")):
        return None
    absolute, _ = urldefrag(urljoin(base, href))
    parts = urlsplit(absolute)
    if parts.scheme not in ("http", "https"):
        return None
    if not same_site(absolute, start_url):
        return None
    if SKIP_EXTENSIONS.search(parts.path or ""):
        return None
    return normalize_url(absolute)


async def crawl_website(
    start_url: str,
    *,
    max_pages: Optional[int] = None,
    max_depth: Optional[int] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> CrawlResult:
    """Discover up to ``max_pages`` internal HTML pages starting at ``start_url``."""
    max_pages = max_pages or settings.max_pages_per_site
    max_depth = settings.max_crawl_depth if max_depth is None else max_depth
    timeout_ms = settings.browser_timeout_seconds * 1000
    start_url = validate_target_url(start_url)
    result = CrawlResult(start_url=start_url)
    robots = await _load_robots(start_url)

    queue: list[tuple[str, int]] = [(start_url, 0)]
    seen: set[str] = {start_url}

    async with launch_browser() as browser:
        while queue and len(result.pages) < max_pages:
            url, depth = queue.pop(0)
            if robots is not None and not robots.can_fetch(USER_AGENT, url):
                result.skipped.append({"url": url, "reason": "Disallowed by robots.txt"})
                continue
            try:
                validate_target_url(url)
            except UnsafeURLError as exc:
                result.skipped.append({"url": url, "reason": str(exc)})
                continue

            links: list[str] = []
            last_error = None
            for attempt in range(settings.retry_attempts + 1):
                context = await new_isolated_context(browser)
                page = await context.new_page()
                try:
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    if response is None:
                        raise CrawlError("No response received")
                    final_url = normalize_url(urldefrag(page.url)[0])
                    if not same_site(final_url, start_url):
                        result.skipped.append({"url": url, "reason": f"Redirected off-site to {final_url}"})
                        last_error = None
                        break
                    validate_target_url(final_url)
                    ctype = (response.headers.get("content-type") or "").lower()
                    if response.status >= 400:
                        raise CrawlError(f"HTTP {response.status}")
                    if "html" not in ctype:
                        result.skipped.append({"url": url, "reason": f"Not an HTML page ({ctype or 'unknown type'})"})
                        last_error = None
                        break
                    try:
                        await page.wait_for_load_state("load", timeout=min(timeout_ms, 15000))
                    except Exception:
                        pass  # proceed with whatever has rendered
                    if final_url not in result.pages:
                        result.pages.append(final_url)
                        seen.add(final_url)
                    if depth < max_depth:
                        links = await page.eval_on_selector_all(
                            "a[href]", "els => els.map(e => e.getAttribute('href'))"
                        )
                        base = page.url
                        for href in links:
                            cand = _candidate(base, href, start_url)
                            if cand and cand not in seen:
                                seen.add(cand)
                                queue.append((cand, depth + 1))
                    last_error = None
                    break
                except UnsafeURLError as exc:
                    result.skipped.append({"url": url, "reason": str(exc)})
                    last_error = None
                    break
                except Exception as exc:
                    last_error = str(exc).splitlines()[0][:500]
                    logger.info("Crawl attempt %s for %s failed: %s", attempt + 1, url, last_error)
                    await asyncio.sleep(1 + attempt)
                finally:
                    await context.close()
            if last_error:
                result.errors.append({"url": url, "error": last_error})
            if progress:
                progress(len(result.pages), max_pages)

    if not result.pages:
        detail = result.errors[0]["error"] if result.errors else (
            result.skipped[0]["reason"] if result.skipped else "no pages found")
        raise CrawlError(f"Website could not be loaded for scanning: {detail}")
    logger.info("Crawl of %s found %d page(s) (%d skipped, %d errors)",
                start_url, len(result.pages), len(result.skipped), len(result.errors))
    return result
