"""Accessibility Insights adapter (https://github.com/microsoft/accessibility-insights-web, MIT).

Accessibility Insights for Web is a browser extension (FastPass, Assessment, Ad hoc tools) and is
interactive by design – it cannot be driven as a backend package. Microsoft publishes the official
headless equivalent of its automated checks as the ``accessibility-insights-scan`` CLI (``ai-scan``,
from https://github.com/microsoft/accessibility-insights-service), which runs axe-core with the
Accessibility Insights rule configuration in Puppeteer-controlled Chrome.

Execution: ``ai-scan --url <page> --output <dir>`` is executed once per page (the CLI's batch
``--inputFile`` mode is broken in v3.5.0: "this.fileSystem.existsSync is not a function"). The
per-page axe-core result file ``key_value_stores/scan-results/*.axe.json`` written by the CLI is
parsed. Chrome is forced through the AODA Shield egress proxy via a wrapper executable.

Limitations:
  * Only the automated checks (FastPass "Automated checks" equivalent) can run headlessly. The
    Assessment / Tab-stops / guided manual tests require a human with the browser extension.
  * Findings overlap with axe-core (same underlying engine, Accessibility Insights rule set).
"""
from __future__ import annotations

import json
import shlex
import stat
from pathlib import Path

from backend.config import ENGINE_BRANDS
from backend.config import settings
from backend.engines.axe_core import parse_axe_results
from backend.engines.base import (BaseEngine, EngineExecutionError, EngineRunResult, PageOutcome,
                                  node_binary, require_node_package, run_subprocess)
from backend.services.browser import chrome_args, chrome_path


async def _chrome_wrapper(workdir: Path) -> Path:
    """ai-scan does not accept Chrome flags; wrap the Chrome binary so the egress proxy is enforced."""
    args = " ".join(shlex.quote(a) for a in await chrome_args())
    wrapper = workdir / "chrome-guarded.sh"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(chrome_path())} {args} "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


class AccessibilityInsightsEngine(BaseEngine):
    name = "accessibility_insights"
    display_name = ENGINE_BRANDS["accessibility_insights"]
    repository = "https://github.com/microsoft/accessibility-insights-web"
    license = "MIT"
    execution_mode = ("Microsoft 'accessibility-insights-scan' CLI (ai-scan) – the official headless runner of "
                      "Accessibility Insights automated checks (axe-core with the Accessibility Insights rule set).")
    limitations = [
        "Insight's assessment and guided manual tests (e.g. Tab stops) require a human tester and are not executed.",
        "Automated checks share their rule set with Sentinel, so findings overlap with Sentinel.",
    ]
    severity_note = "Severity is the axe-core impact reported by the Accessibility Insights scan."

    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        result = self.new_result()
        cli = require_node_package("accessibility-insights-scan", "dist", "ai-scan-cli.js")
        result.engine_version = json.loads(
            require_node_package("accessibility-insights-scan", "package.json").read_text())["version"]
        workdir.mkdir(parents=True, exist_ok=True)
        wrapper = await _chrome_wrapper(workdir)
        raw_pages = []
        for index, url in enumerate(urls, start=1):
            out_dir = workdir / f"ai_scan_page_{index:03d}"
            error = None
            data = None
            for attempt in range(settings.retry_attempts + 1):
                try:
                    code, out, err = await run_subprocess(
                        [node_binary(), str(cli), "--url", url, "--output", str(out_dir)],
                        timeout=max(180, settings.browser_timeout_seconds * 4),
                        cwd=workdir,
                        env={"PUPPETEER_EXECUTABLE_PATH": str(wrapper), "PUPPETEER_SKIP_DOWNLOAD": "1",
                             "CRAWLEE_STORAGE_DIR": str(out_dir), "NODE_NO_WARNINGS": "1"},
                        label=f"ai-scan {url}",
                    )
                    files = sorted((out_dir / "key_value_stores" / "scan-results").glob("*.axe.json"))
                    if not files:
                        tail = " | ".join((err or out).strip().splitlines()[-5:])
                        raise EngineExecutionError(f"ai-scan produced no axe result (exit {code}): {tail[:800]}")
                    data = json.loads(files[0].read_text(encoding="utf-8"))
                    error = None
                    break
                except EngineExecutionError as exc:
                    error = str(exc)
            if data is not None:
                raw_pages.append({"url": url, "axe": {k: data.get(k) for k in
                                  ("testEngine", "timestamp", "url", "violations", "incomplete")}})
                result.findings.extend(parse_axe_results(url, data, self.name))
                result.pages.append(PageOutcome(url=url, ok=True))
            else:
                result.pages.append(PageOutcome(url=url, ok=False, error=error))
            self._progress(index, len(urls))
        result.raw = {"engine": self.name, "engineVersion": result.engine_version, "pages": raw_pages}
        return result
