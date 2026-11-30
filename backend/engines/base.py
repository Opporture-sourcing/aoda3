"""Common engine abstractions.

Every engine adapter converts the engine's *original* output into ``Finding`` objects without
inventing data. Raw engine output is always saved alongside the Markdown report so the original
evidence is preserved verbatim.
"""
from __future__ import annotations

import abc
import asyncio
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from backend.config import settings

logger = logging.getLogger(__name__)


class EngineUnavailableError(RuntimeError):
    """The engine (or its runtime) is not installed/usable on this host."""


class EngineExecutionError(RuntimeError):
    """The engine was started but failed."""


@dataclass
class Finding:
    engine: str
    rule_id: str
    title: str
    description: str
    severity: str  # critical | serious | moderate | minor (normalised)
    original_severity: str  # exactly as the engine reported it
    severity_source: str  # "engine" or "derived" (from WCAG level, see wcag_reference.derived_severity)
    wcag: list[str]
    page_url: str
    html: str = ""
    selector: str = ""
    xpath: str = ""
    evidence: str = ""
    remediation: str = ""
    help_url: str = ""
    needs_review: bool = False  # True = engine could not decide; manual verification required
    node_path: str = ""  # engine-specific exact node path (Lighthouse DevTools path), used for locating
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PageOutcome:
    url: str
    ok: bool
    error: Optional[str] = None
    extra: dict = field(default_factory=dict)  # engine-specific page data (e.g. Lighthouse score)


@dataclass
class EngineRunResult:
    engine: str
    display_name: str
    engine_version: str = "unknown"
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    pages: list[PageOutcome] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    raw: Any = None
    error: Optional[str] = None
    notes: list[str] = field(default_factory=list)

    @property
    def pages_ok(self) -> int:
        return sum(1 for p in self.pages if p.ok)

    @property
    def pages_failed(self) -> int:
        return sum(1 for p in self.pages if not p.ok)

    @property
    def succeeded(self) -> bool:
        return self.error is None and self.pages_ok > 0

    @property
    def violation_count(self) -> int:
        return sum(1 for f in self.findings if not f.needs_review)

    @property
    def needs_review_count(self) -> int:
        return sum(1 for f in self.findings if f.needs_review)


class BaseEngine(abc.ABC):
    name: str = ""
    display_name: str = ""
    repository: str = ""
    license: str = ""
    execution_mode: str = ""  # human-readable summary of how the engine is executed
    limitations: list[str] = []
    severity_note: str = ""

    def __init__(self) -> None:
        self.progress_callback: Optional[Callable[[int, int], None]] = None

    @abc.abstractmethod
    async def scan(self, urls: list[str], workdir: Path) -> EngineRunResult:
        """Scan the given (already validated) URLs. Must never fabricate results."""

    def new_result(self) -> EngineRunResult:
        return EngineRunResult(engine=self.name, display_name=self.display_name)

    def _progress(self, done: int, total: int) -> None:
        if self.progress_callback:
            try:
                self.progress_callback(done, total)
            except Exception:  # pragma: no cover
                logger.debug("progress callback failed", exc_info=True)


# ----------------------------------------------------------------------------------------------
# Node.js runner helper
# ----------------------------------------------------------------------------------------------
def node_binary() -> str:
    return settings.node_binary or "node"


def node_modules_path(*parts: str) -> Path:
    return settings.node_engines_dir.joinpath("node_modules", *parts)


def require_node_package(*parts: str) -> Path:
    path = node_modules_path(*parts)
    if not path.exists():
        raise EngineUnavailableError(
            f"Required Node package file not found: {path}. Run 'npm install' in node_engines/."
        )
    return path


async def run_subprocess(cmd: list[str], *, timeout: int, cwd: Path, env: Optional[dict] = None,
                         label: str = "process") -> tuple[int, str, str]:
    full_env = os.environ.copy()
    full_env.update(env or {})
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(cwd), env=full_env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise EngineUnavailableError(f"Executable not found: {cmd[0]}") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, 9)
        except ProcessLookupError:
            pass
        await proc.wait()
        raise EngineExecutionError(f"{label} timed out after {timeout} s")
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def run_node_runner(script: str, urls: list[str], workdir: Path, *, options: Optional[dict] = None,
                          timeout: Optional[int] = None) -> dict:
    """Run node_engines/<script> with the standard JSON input/output contract."""
    from backend.services.browser import chrome_args, chrome_path

    script_path = settings.node_engines_dir / script
    if not script_path.exists():
        raise EngineUnavailableError(f"Runner script missing: {script_path}")
    if not settings.node_engines_dir.joinpath("node_modules").exists():
        raise EngineUnavailableError("node_engines/node_modules missing. Run 'npm install' in node_engines/.")
    workdir.mkdir(parents=True, exist_ok=True)
    in_path = workdir / f"{script_path.stem}.input.json"
    out_path = workdir / f"{script_path.stem}.output.json"
    payload = {
        "urls": urls,
        "chromePath": chrome_path(),
        "chromeArgs": await chrome_args(),
        "timeoutMs": settings.browser_timeout_seconds * 1000,
        "options": options or {},
    }
    in_path.write_text(json.dumps(payload), encoding="utf-8")
    if out_path.exists():
        out_path.unlink()
    code, out, err = await run_subprocess(
        [node_binary(), str(script_path), str(in_path), str(out_path)],
        timeout=timeout or settings.engine_timeout_seconds,
        cwd=settings.node_engines_dir,
        env={"PUPPETEER_SKIP_DOWNLOAD": "1", "NODE_NO_WARNINGS": "1"},
        label=script,
    )
    if code != 0 or not out_path.exists():
        tail = (err or out).strip().splitlines()[-8:]
        raise EngineExecutionError(f"{script} exited with code {code}: " + " | ".join(tail)[:1500])
    return json.loads(out_path.read_text(encoding="utf-8"))
