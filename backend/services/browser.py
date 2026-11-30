"""Browser launch helpers shared by the crawler and the engine adapters.

Every Chrome process is launched headless with the egress proxy enforced (see egress_proxy.py).
Uses the configured Chrome/Chromium executable (CHROME_PATH, or auto-detected).
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from playwright.async_api import Browser, async_playwright

from backend.config import settings
from backend.services.egress_proxy import get_egress_proxy

logger = logging.getLogger(__name__)

LAUNCH_ATTEMPTS = 3
DRIVER_START_TIMEOUT = 30
CHROME_LAUNCH_TIMEOUT = 45


class BrowserUnavailableError(RuntimeError):
    pass


def chrome_path() -> str:
    """Return the configured Chrome/Chromium executable path, checking that it exists and is executable."""
    path = settings.resolved_chrome_path()
    if not path:
        raise BrowserUnavailableError(
            "Chrome/Chromium executable not found. Install Google Chrome or set CHROME_PATH in .env."
        )
    executable = Path(path)
    if not executable.is_file():
        raise BrowserUnavailableError(f"Chrome/Chromium executable does not exist: {path}")
    if not executable.stat().st_mode & 0o111:
        raise BrowserUnavailableError(f"Chrome/Chromium is not executable: {path}")
    return str(executable)


async def chrome_args() -> list[str]:
    proxy = await get_egress_proxy()
    args = [
        f"--proxy-server={proxy.url}",
        "--proxy-bypass-list=<-loopback>",  # force even localhost through the filtering proxy
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-sync",
        "--metrics-recording-only",
        "--mute-audio",
    ]
    if settings.chrome_no_sandbox:
        args.append("--no-sandbox")
    return args


def _describe(exc: BaseException) -> str:
    """Exception class plus its message (first lines), so the real cause shows up in the log."""
    text = str(exc).strip()
    if isinstance(exc, asyncio.TimeoutError) or not text:
        return exc.__class__.__name__
    lines = text.splitlines()
    short = "\n".join(lines[:15]) + ("\n…" if len(lines) > 15 else "")
    return f"{exc.__class__.__name__}: {short}"


@asynccontextmanager
async def launch_browser() -> AsyncIterator[Browser]:
    """Launch an isolated headless Chrome via Python Playwright.

    Starting the Playwright driver or Chrome can occasionally hang (e.g. Chrome's sandbox on some kernels).
    Each step is time-limited and the launch is retried, so a hang becomes a fast, reported failure instead
    of blocking the whole scan. Only launch failures become BrowserUnavailableError; errors raised by the
    code using the browser are passed through unchanged."""
    executable = chrome_path()  # clear error straight away if Chrome is missing (no point retrying)
    args = await chrome_args()
    last_error: Exception | None = None
    for attempt in range(1, LAUNCH_ATTEMPTS + 1):
        manager = async_playwright()
        try:
            pw = await asyncio.wait_for(manager.__aenter__(), timeout=DRIVER_START_TIMEOUT)
        except Exception as exc:
            last_error = exc
            logger.warning("Playwright driver start failed (attempt %d/%d): %s", attempt, LAUNCH_ATTEMPTS,
                           _describe(exc))
            await _stop_driver(manager)
            continue
        try:
            browser = await asyncio.wait_for(pw.chromium.launch(
                executable_path=executable,
                headless=True,
                args=args,
                chromium_sandbox=not settings.chrome_no_sandbox,
            ), timeout=CHROME_LAUNCH_TIMEOUT)
        except Exception as exc:
            last_error = exc
            logger.warning("Chrome launch failed (attempt %d/%d, %s): %s", attempt, LAUNCH_ATTEMPTS, executable,
                           _describe(exc))
            await _stop_driver(manager)
            continue
        try:
            yield browser
        finally:
            await safe_close(browser, "browser")
            await _stop_driver(manager)
        return
    hint = ""
    if last_error is not None and "sandbox" in str(last_error).lower() and not settings.chrome_no_sandbox:
        hint = " If the server runs as root or without user namespaces, set CHROME_NO_SANDBOX=true in .env."
    logger.error("Chrome could not be started after %d attempts (%s)", LAUNCH_ATTEMPTS, executable)
    raise BrowserUnavailableError(
        f"Chrome could not be started after {LAUNCH_ATTEMPTS} attempts: "
        f"{_describe(last_error) if last_error else 'unknown error'}. "
        f"Check the Chrome installation and its system libraries.{hint}")


async def _stop_driver(manager) -> None:
    try:
        await asyncio.wait_for(manager.__aexit__(None, None, None), timeout=20)
    except Exception as exc:
        logger.warning("Playwright driver did not stop cleanly (%s)", exc.__class__.__name__)


async def safe_close(obj, what: str, timeout: float = 20) -> None:
    """Close a browser/context without hanging forever if Chrome has crashed or stopped responding."""
    try:
        await asyncio.wait_for(obj.close(), timeout=timeout)
    except Exception as exc:  # TimeoutError, or the driver connection is already gone
        logger.warning("Could not close %s cleanly (%s); continuing", what, exc.__class__.__name__)


async def new_isolated_context(browser: Browser):
    """Fresh context per page: no shared cookies/storage between pages or scans."""
    return await browser.new_context(
        bypass_csp=True,  # required to inject engine scripts into pages with strict CSP
        ignore_https_errors=False,
        java_script_enabled=True,
        accept_downloads=False,
        service_workers="block",
        viewport={"width": 1366, "height": 900},
        user_agent=None,
    )
