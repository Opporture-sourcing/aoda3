"""Scan lifecycle: submission, duplicate handling, background execution, results and e-mail delivery.

Scan records live in the database (see scan_store.py); report files stay in OUTPUT_DIR/<site>/scan_NNN/.

Duplicate handling for the same website, scanning level and subdomains (decided under a per-site lock):
  1. A completed scan with an existing PDF exists -> a new scan row that reuses that report (no engines run);
     the report is e-mailed to the requester.
  2. A scan is currently running -> a new scan row that waits for it and gets the same report when it ends.
  3. Otherwise (or "force rescan") -> a new scan is started.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from sqlalchemy import select, update

from backend.config import settings
from backend.db.database import session_scope, utcnow
from backend.db.models import ReportFile, Scan, ScanContact, ScanEngineRun, ScanSubdomain, User, Website
from backend.engines import create_engine
from backend.engines.base import BaseEngine, EngineRunResult
from backend.services import markdown_service as mds
from backend.services import scan_store as ss
from backend.services import wcag_reference as wcag
from backend.services.activity_log import record_email
from backend.services.auth_service import get_or_create_user, normalize_email
from backend.services.email_service import (SUBJECT as REPORT_SUBJECT, EmailNotConfiguredError, EmailSendError,
                                            ReportEmail, send_report_email)
from backend.services.report_rebuild import load_engine_result
from backend.services.report_service import (AIConsolidationRequiredError, engine_report_path, generate_consolidated,
                                             write_engine_report)
from backend.services.result_store import collect_report_files, save_findings, save_report_files
from backend.services.scan_store import EngineStatus, ScanStatus
from backend.services.website_crawler import CrawlError, crawl_website
from backend.utils.url_security import UnsafeURLError, validate_target_url

logger = logging.getLogger(__name__)

MSG_NEW = "Your accessibility scan has started."
MSG_REUSED = "An existing accessibility report was found. The previous report will be sent to your email."
MSG_REUSED_NO_EMAIL = "An existing accessibility report was found for this website."
MSG_WAITING = "A scan of this website is already in progress. You will get the same report when it is ready."

LEVEL_SCOPE = {"A": {"A"}, "AA": {"A", "AA"}, "AAA": {"A", "AA", "AAA"}}
# Summary columns copied from a source scan into a scan that reuses its report.
REPORT_COLUMNS = ("scan_folder", "completed_at", "pages_scanned", "issues_total", "issues_critical", "issues_serious",
                  "issues_moderate", "issues_minor", "needs_review", "issue_types", "wcag_criteria",
                  "engines_completed", "engines_total", "ai_status")


def in_level(finding, scan_level: str) -> bool:
    """Keep a finding when one of its WCAG criteria is within the chosen level (or it has no WCAG mapping)."""
    known = [lv for lv in (wcag.level(c) for c in finding.wcag) if lv]
    return not known or any(lv in LEVEL_SCOPE.get(scan_level, LEVEL_SCOPE["AA"]) for lv in known)


@dataclass
class ScanSubmission:
    scan_uid: str
    status: str
    website_url: str
    subdomains: list[str]
    reused: bool
    already_running: bool
    message: str


class ScanManager:
    def __init__(self) -> None:
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancelled: dict[str, Optional[int]] = {}   # scan uid -> admin user id

    @property
    def semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max(1, settings.max_concurrent_scans))
        return self._semaphore

    # ------------------------------------------------------------------------------------------ startup
    def recover_interrupted(self) -> int:
        """Scans left active by a previous process cannot resume: mark them failed."""
        with session_scope() as db:
            active = list(db.scalars(select(Scan).where(Scan.status.in_(ScanStatus.ACTIVE))))
            for s in active:
                s.status, s.current_stage = ScanStatus.FAILED, "Interrupted"
                s.error_message = ("Scan interrupted because the server was restarted. Engine reports produced "
                                   "before the interruption are retained. Please start a rescan.")
                for r in s.engine_runs:
                    if r.status in (EngineStatus.PENDING, EngineStatus.RUNNING):
                        r.status = EngineStatus.SKIPPED
            return len(active)

    # ------------------------------------------------------------------------------------------ submission
    def plan(self, normalized_url: str, force: bool = False, scan_level: str = "AA",
             subdomain_hosts: Optional[list[str]] = None) -> str:
        """What submit() would do right now: "new", "wait" or "reuse" (rate limits apply only to new scans)."""
        hosts = sorted(subdomain_hosts or [])
        with session_scope() as db:
            website = ss.find_website(db, normalized_url)
            if website is None:
                return "new"
            if ss.find_active(db, website, scan_level, hosts) is not None:
                return "wait"
            if not force and ss.find_reusable(db, website, scan_level, hosts) is not None:
                return "reuse"
            return "new"

    async def submit(self, *, website_url: str, website_name: str = "", user_name: str = "", phone: str = "",
                     email: str = "", force: bool = False, scan_level: str = "AA",
                     subdomains: Optional[list[str]] = None, client_ip: Optional[str] = None,
                     user_agent: Optional[str] = None, captcha_passed: bool = False, notify: bool = True,
                     user_id: Optional[int] = None) -> ScanSubmission:
        """`subdomains` must already be validated start URLs (see scan_routes.validate_subdomains)."""
        normalized = await asyncio.to_thread(validate_target_url, website_url)
        subs = sorted({u for u in (subdomains or [])})
        hosts = sorted({(urlsplit(u).hostname or "").lower() for u in subs})
        scan_level = scan_level if scan_level in LEVEL_SCOPE else settings.default_scan_level
        email = normalize_email(email) if email else ""
        uid = ss.new_scan_uid()
        host = (urlsplit(normalized).hostname or "").lower()
        name = website_name or ss.base_domain(host)

        with ss.site_lock(ss.site_identity(normalized)), session_scope() as db:
            website = ss.get_or_create_website(db, normalized, website_url, name)
            owner = db.get(User, user_id) if user_id else (get_or_create_user(db, email, user_name, phone)
                                                            if email else None)
            active = ss.find_active(db, website, scan_level, hosts)
            reusable = None if force else ss.find_reusable(db, website, scan_level, hosts)
            scan = Scan(scan_uid=uid, website_id=website.id, user_id=owner.id if owner else None,
                        requester_name=user_name or None, requester_email=email or None, requester_phone=phone or None,
                        scan_level=scan_level, force_rescan=force, status=ScanStatus.QUEUED, current_stage="Queued",
                        max_pages_per_site=settings.max_pages_per_site, max_crawl_depth=settings.max_crawl_depth,
                        engines_total=len(settings.engines), client_ip=client_ip,
                        user_agent=(user_agent or "")[:512] or None, captcha_passed=captcha_passed,
                        email_status="pending" if (email and notify) else "not_requested")
            if active is not None:
                action = "wait"
                scan.waiting_for_id, scan.status = active.id, ScanStatus.RUNNING
                scan.current_stage = "Waiting for the scan already in progress"
            elif reusable is not None:
                action = "reuse"
                for col in REPORT_COLUMNS:
                    setattr(scan, col, getattr(reusable, col))
                scan.reused_from_id, scan.status, scan.progress = reusable.id, ScanStatus.COMPLETED, 100
                scan.current_stage = "Completed (existing report)"
            else:
                action = "new"
                scan.scan_folder = ss.allocate_scan_folder(ss.site_dir(website))
                eids = ss.engine_ids()
                scan.engine_runs = [ScanEngineRun(engine_id=eids[n], status=EngineStatus.PENDING)
                                    for n in settings.engines if n in eids]
            scan.subdomains = [ScanSubdomain(host=(urlsplit(u).hostname or "").lower(), url=u[:2048], sort_order=i)
                               for i, u in enumerate(subs)]
            if email:
                scan.contacts = [ScanContact(email=email, full_name=user_name or None, phone=phone or None,
                                             user_id=owner.id if owner else None, requested_at=utcnow())]
            db.add(scan)
            db.flush()
            website.last_scan_id, website.last_scanned_at = scan.id, utcnow()
            status = scan.status

        logger.info("Scan request %s for %s (level %s, %d subdomain(s)): %s", uid, normalized, scan_level, len(hosts),
                    action)
        if action == "reuse":
            if email and notify:
                self._spawn(uid, self.email_report(uid))
            msg = MSG_REUSED if (email and notify) else MSG_REUSED_NO_EMAIL
            return ScanSubmission(uid, status, website_url, hosts, reused=True, already_running=False, message=msg)
        if action == "wait":
            return ScanSubmission(uid, status, website_url, hosts, reused=False, already_running=True,
                                  message=MSG_WAITING)
        self._spawn(uid, self._run_scan(uid))
        return ScanSubmission(uid, status, website_url, hosts, reused=False, already_running=False, message=MSG_NEW)

    def _spawn(self, scan_uid: str, coro) -> None:
        task = asyncio.create_task(coro, name=f"scan-{scan_uid}")
        self._tasks[scan_uid] = task
        task.add_done_callback(lambda t: self._tasks.pop(scan_uid, None))

    # ------------------------------------------------------------------------------------------ pipeline
    def _update(self, scan_uid: str, **fields) -> None:
        ss.set_scan(scan_uid, **fields)

    def _update_engine(self, scan_uid: str, engine: str, **fields) -> None:
        ss.set_engine(scan_uid, engine, **fields)

    async def _run_scan(self, scan_uid: str) -> None:
        async with self.semaphore:
            try:
                await asyncio.wait_for(self._pipeline(scan_uid), timeout=settings.scan_timeout_seconds)
            except asyncio.CancelledError:
                if scan_uid in self._cancelled:
                    await asyncio.to_thread(self._mark_cancelled, scan_uid, self._cancelled.pop(scan_uid))
                    return
                raise
            except asyncio.TimeoutError:
                await self._fail(scan_uid, f"Scan exceeded the maximum duration of {settings.scan_timeout_seconds} s. "
                                           "Engine reports produced so far are retained.")
            except (UnsafeURLError, CrawlError, AIConsolidationRequiredError) as exc:
                await self._fail(scan_uid, str(exc))
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Scan %s crashed", scan_uid)
                await self._fail(scan_uid, f"Unexpected error: {exc.__class__.__name__}: {exc}")

    def _finish_engine_runs(self, db, scan: Scan, message: str) -> None:
        for r in scan.engine_runs:
            if r.status in (EngineStatus.PENDING, EngineStatus.RUNNING):
                r.status = EngineStatus.SKIPPED
                r.error_message = r.error_message or message

    async def _fail(self, scan_uid: str, message: str) -> None:
        logger.error("Scan %s failed: %s", scan_uid, message)

        def work() -> None:
            with session_scope() as db:
                scan = ss.find_scan(db, scan_uid, include_deleted=True)
                if scan is None:
                    return
                scan.status, scan.current_stage, scan.error_message = ScanStatus.FAILED, "Failed", message[:2000]
                self._finish_engine_runs(db, scan, "Not run because the scan stopped.")
                for w in db.scalars(select(Scan).where(Scan.waiting_for_id == scan.id,
                                                       Scan.status.in_(ScanStatus.ACTIVE))):
                    w.status, w.current_stage = ScanStatus.FAILED, "Failed"
                    w.error_message = ("The scan this request was waiting for failed: " + message)[:2000]
        await asyncio.to_thread(work)

    def _mark_cancelled(self, scan_uid: str, admin_id: Optional[int]) -> None:
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid, include_deleted=True)
            if scan is None:
                return
            scan.status, scan.current_stage, scan.cancelled_by = ScanStatus.CANCELLED, "Cancelled", admin_id
            scan.error_message = "Cancelled by a super admin."
            self._finish_engine_runs(db, scan, "Not run because the scan was cancelled.")
            for w in db.scalars(select(Scan).where(Scan.waiting_for_id == scan.id, Scan.status.in_(ScanStatus.ACTIVE))):
                w.status, w.current_stage = ScanStatus.CANCELLED, "Cancelled"
                w.error_message, w.cancelled_by = "The scan this request was waiting for was cancelled.", admin_id

    def cancel(self, scan_uid: str, admin_id: Optional[int] = None) -> bool:
        """Stop a queued/running scan. Returns False when the scan is not active."""
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None or scan.status not in ScanStatus.ACTIVE:
                return False
        task = self._tasks.get(scan_uid)
        if task is not None and not task.done():
            self._cancelled[scan_uid] = admin_id
            task.cancel()
            self._mark_cancelled(scan_uid, admin_id)   # immediately visible; the task confirms when it stops
        else:
            self._mark_cancelled(scan_uid, admin_id)
        return True

    async def _pipeline(self, scan_uid: str) -> None:
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            website = scan.website
            url, name = website.normalized_url, website.name or website.host
            folder = ss.site_dir(website)
            scan_dir = folder / scan.scan_folder
            level = scan.scan_level
            starts = [url] + [s.url for s in scan.subdomains if s.url != url]
            engine_names = [ss.engine_codes()[r.engine_id] for r in scan.engine_runs] or list(settings.engines)
            started = scan.created_at.replace(tzinfo=timezone.utc)
            scan_pk = scan.id
        scan_dir.mkdir(parents=True, exist_ok=True)
        self._update(scan_uid, status=ScanStatus.RUNNING, progress=2, current_stage="Crawling website",
                     started_at=utcnow())
        logger.info("Scan %s started for %s -> %s", scan_uid, url, scan_dir)

        # 1. Crawl the main website, then each subdomain (each gets its own MAX_PAGES_PER_SITE budget) ----------
        pages: list[str] = []
        skipped: list[dict] = []
        crawl_errors: list[dict] = []
        for i, start in enumerate(starts):
            host = urlsplit(start).hostname or start

            def crawl_progress(found: int, limit: int, _i=i, _h=host) -> None:
                self._update(scan_uid, progress=2 + int(8 * (_i + min(found, limit) / max(limit, 1)) / len(starts)),
                             current_stage=f"Crawling {_h} ({found} page(s) found)"[:80])

            try:
                crawl = await crawl_website(start, progress=crawl_progress)
            except CrawlError as exc:
                if i == 0:
                    raise                      # the main website must be reachable
                skipped.append({"url": start, "reason": f"Subdomain could not be crawled: {exc}"})
                with session_scope() as db:
                    db.execute(update(ScanSubdomain).where(ScanSubdomain.scan_id == scan_pk,
                                                           ScanSubdomain.url == start)
                               .values(status="failed", error_message=str(exc)[:1000]))
                continue
            pages += [pg for pg in crawl.pages if pg not in pages]
            skipped += crawl.skipped
            crawl_errors += crawl.errors
        info = mds.ScanInfo(scan_id=scan_uid, website_name=name, website_url=url, started_at=started,
                            pages=pages, skipped=skipped, crawl_errors=crawl_errors)
        (scan_dir / "crawl.json").write_text(json.dumps(
            {"start_url": url, "start_urls": starts, "scan_level": level, "pages": pages, "skipped": skipped,
             "errors": crawl_errors}, indent=2), encoding="utf-8")
        self._update(scan_uid, pages_scanned=len(pages), progress=10,
                     current_stage=f"{len(pages)} page(s) found; running engines"[:80])

        # 2. Engines ----------------------------------------------------------------------------
        engines: dict[str, BaseEngine] = {n: create_engine(n) for n in engine_names}
        if "pa11y" in engines and hasattr(engines["pa11y"], "standard"):
            engines["pa11y"].standard = f"WCAG2{level}"       # Pa11y supports WCAG2A / WCAG2AA / WCAG2AAA
        results: list[EngineRunResult] = []
        work_root = scan_dir / "work"
        span = 65 / max(len(engine_names), 1)
        aliases = settings.engine_alias_map
        for idx, name_ in enumerate(engine_names):
            engine = engines[name_]
            base_pct = 10 + idx * span
            alias = aliases.get(name_, {}).get("name", name_)

            def eng_progress(done: int, total: int, _b=base_pct, _n=alias) -> None:
                self._update(scan_uid, progress=int(_b + span * done / max(total, 1)),
                             current_stage=f"Running {_n} ({done}/{total} pages)"[:80])

            engine.progress_callback = eng_progress
            self._update(scan_uid, progress=int(base_pct), current_stage=f"Running {alias}"[:80])
            t0 = utcnow()
            self._update_engine(scan_uid, name_, status=EngineStatus.RUNNING, started_at=t0)
            result: Optional[EngineRunResult] = None
            error: Optional[str] = None
            try:
                result = await asyncio.wait_for(engine.scan(pages, work_root / name_),
                                                timeout=settings.engine_timeout_seconds)
                result.finished_at = datetime.now().timestamp()
                if result.pages_ok == 0:
                    errs = "; ".join(sorted({p.error or "unknown" for p in result.pages}))[:1500]
                    result.error = f"No page could be scanned: {errs}"
            except asyncio.TimeoutError:
                error = f"Engine timed out after {settings.engine_timeout_seconds} s"
            except Exception as exc:
                error = f"{exc.__class__.__name__}: {exc}"
                logger.warning("Engine %s failed on scan %s: %s", name_, scan_uid, error)
            report_path = write_engine_report(info, scan_dir, engine, result, error or (result.error if result else None))
            if result is None:
                result = engine.new_result()
                result.error = error
            results.append(result)
            t1 = utcnow()
            self._update_engine(
                scan_uid, name_,
                status=EngineStatus.COMPLETED if result.succeeded else EngineStatus.FAILED,
                engine_version=(result.engine_version or "")[:40] or None, pages_scanned=result.pages_ok,
                pages_failed=result.pages_failed, issue_count=result.violation_count,
                needs_review_count=result.needs_review_count, report_md_path=str(report_path.relative_to(folder)),
                notes=list(result.notes) or None, error_message=(result.error or "")[:2000] or None,
                finished_at=t1, duration_ms=int((t1 - t0).total_seconds() * 1000))

        if not any(r.succeeded for r in results):
            raise CrawlError("None of the accessibility engines could scan the website. "
                             "See the individual engine reports for details.")

        # 3. Consolidation, AI, Markdown, PDF (the engine reports above keep every original finding; the
        #    consolidated report and the summary cover the selected WCAG level) ------------------------------
        def on_stage(msg: str, pct: int) -> None:
            self._update(scan_uid, current_stage=msg[:80], progress=pct)

        in_scope = [replace(r, findings=[f for f in r.findings if in_level(f, level)]) for r in results]
        outcome = await generate_consolidated(info, scan_dir, engines, in_scope, on_stage)
        await asyncio.to_thread(self._store_results, scan_uid, scan_pk, folder, scan_dir, engine_names, results,
                                outcome, pages, skipped)
        logger.info("Scan %s completed: %s", scan_uid, outcome.pdf_path)
        await self.email_report(scan_uid)
        await self._deliver_to_waiting(scan_uid)

    def _store_results(self, scan_uid: str, scan_pk: int, folder: Path, scan_dir: Path, engine_names: list[str],
                       results: list[EngineRunResult], outcome, pages: list[str], skipped: list[dict],
                       **extra) -> None:
        save_findings(scan_pk, results, outcome.consolidation, pages, skipped)
        save_report_files(scan_pk, folder, collect_report_files(scan_dir, engine_names))
        cons = outcome.consolidation
        sev = cons.severity_counts()
        self._update(
            scan_uid, status=ScanStatus.COMPLETED, completed_at=utcnow(), progress=100, current_stage="Completed",
            issue_types=len(cons.automated_issue_types),
            wcag_criteria=len({c for i in cons.element_issues if not i.needs_review for c in i.wcag}),
            issues_total=cons.automated_instance_count, issues_critical=sev.get("critical", 0),
            issues_serious=sev.get("serious", 0), issues_moderate=sev.get("moderate", 0),
            issues_minor=sev.get("minor", 0), needs_review=cons.review_instance_count,
            engines_completed=sum(1 for r in results if r.succeeded),
            ai_status="completed" if outcome.ai_status == "completed" else (
                "off" if outcome.ai_status == "off" else "unavailable"),
            error_message=None, **extra)

    async def rebuild_report(self, scan_uid: str, *, use_ai: bool = True, send_email: bool = False,
                             force: bool = False):
        """Regenerate the consolidated report of a scan from its saved engine output (no crawl, no engines)."""
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None:
                raise ValueError(f"Scan {scan_uid} not found.")
            if scan.status in ScanStatus.ACTIVE and not force:
                raise RuntimeError(f"Scan {scan_uid} is still {scan.status} ({scan.current_stage}). "
                                   "Wait for it to finish, or use force.")
            if not scan.scan_folder or scan.reused_from_id:
                raise RuntimeError(f"Scan {scan_uid} has no scan folder of its own (it reused another scan's report).")
            folder = ss.site_dir(scan.website)
            scan_dir = folder / scan.scan_folder
            website_url, name, level = scan.website.normalized_url, scan.website.name or scan.website.host, scan.scan_level
            previous = {ss.engine_codes()[r.engine_id]: r.error_message for r in scan.engine_runs}
            started = scan.created_at.replace(tzinfo=timezone.utc)
            scan_pk = scan.id
        crawl_file = scan_dir / "crawl.json"
        if not crawl_file.is_file():
            raise RuntimeError(f"{crawl_file} is missing; the scan did not get past the crawl.")
        crawl = json.loads(crawl_file.read_text(encoding="utf-8"))
        pages = crawl.get("pages") or []
        info = mds.ScanInfo(scan_id=scan_uid, website_name=name, website_url=website_url, started_at=started,
                            pages=pages, skipped=crawl.get("skipped") or [], crawl_errors=crawl.get("errors") or [])
        engine_names = list(previous) or list(settings.engines)
        engines = {n: create_engine(n) for n in engine_names}
        results = [await load_engine_result(n, scan_dir, pages, previous.get(n)) for n in engine_names]
        if not any(r.succeeded for r in results):
            raise RuntimeError("None of the engines has usable saved output for this scan.")
        logger.info("Rebuilding report of scan %s (%s), AI %s", scan_uid, scan_dir, "on" if use_ai else "off")
        self._update(scan_uid, status=ScanStatus.RUNNING, progress=75, current_stage="Rebuilding report")

        def on_stage(msg: str, pct: int) -> None:
            self._update(scan_uid, current_stage=msg[:80], progress=pct)

        in_scope = [replace(r, findings=[f for f in r.findings if in_level(f, level)]) for r in results]
        try:
            outcome = await generate_consolidated(info, scan_dir, engines, in_scope, on_stage, use_ai=use_ai)
        except Exception as exc:
            await self._fail(scan_uid, f"Report rebuild failed: {exc.__class__.__name__}: {exc}")
            raise
        await asyncio.to_thread(self._store_results, scan_uid, scan_pk, folder, scan_dir, engine_names, results,
                                outcome, pages, crawl.get("skipped") or [])
        logger.info("Scan %s report rebuilt: %s (AI: %s)", scan_uid, outcome.pdf_path, outcome.ai_status)
        if send_email:
            await self.email_report(scan_uid, force=True)
        return outcome

    async def _deliver_to_waiting(self, source_uid: str) -> None:
        """Requests that arrived while this scan was running receive the same report."""
        with session_scope() as db:
            source = ss.find_scan(db, source_uid)
            if source is None:
                return
            waiting = list(db.scalars(select(Scan).where(Scan.waiting_for_id == source.id,
                                                         Scan.status.in_(ScanStatus.ACTIVE))))
            uids = []
            for w in waiting:
                for col in REPORT_COLUMNS:
                    setattr(w, col, getattr(source, col))
                w.reused_from_id, w.progress, w.status, w.current_stage = source.id, 100, ScanStatus.COMPLETED, "Completed"
                uids.append(w.scan_uid)
        for wid in uids:
            await self.email_report(wid)

    async def email_report(self, scan_uid: str, force: bool = False) -> None:
        """E-mail the report to the address entered in the scan form (failure never fails the scan)."""
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None or not scan.requester_email or (scan.email_status != "pending" and not force):
                return
            to, name = scan.requester_email, scan.requester_name or ""
        await self.send_reports_email(scan_uid, to, name)

    # ------------------------------------------------------------------------------------------ report access
    def record_unlock(self, scan_uid: str, *, user_name: str, email: str, phone: str) -> None:
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None:
                return
            user = get_or_create_user(db, email, user_name, phone)
            contact = db.scalar(select(ScanContact).where(ScanContact.scan_id == scan.id,
                                                          ScanContact.email == normalize_email(email)))
            if contact is None:
                contact = ScanContact(scan_id=scan.id, email=normalize_email(email))
                db.add(contact)
            contact.user_id, contact.full_name, contact.phone = user.id, user_name, phone
            contact.requested_at = utcnow()
            if scan.user_id is None:
                scan.user_id = user.id
            if not scan.requester_email:
                scan.requester_name, scan.requester_email, scan.requester_phone = user_name, normalize_email(email), phone

    def mark_verified(self, scan_uid: str, email: str, user_name: str = "") -> bool:
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None:
                return False
            email = normalize_email(email)
            contact = db.scalar(select(ScanContact).where(ScanContact.scan_id == scan.id, ScanContact.email == email))
            if contact is None:
                contact = ScanContact(scan_id=scan.id, email=email, full_name=user_name or None)
                db.add(contact)
            contact.verified_at = contact.verified_at or utcnow()
            scan.report_unlocked_at = scan.report_unlocked_at or utcnow()
            return True

    @staticmethod
    def report_scan_ids(db, email: str) -> list[int]:
        """Completed scans this verified e-mail address may open, newest first."""
        q = (select(Scan.id).join(ScanContact, ScanContact.scan_id == Scan.id)
             .where(ScanContact.email == normalize_email(email), ScanContact.verified_at.is_not(None),
                    Scan.status == ScanStatus.COMPLETED, Scan.deleted_at.is_(None))
             .order_by(Scan.completed_at.desc(), Scan.id.desc()))
        return list(dict.fromkeys(db.scalars(q)))

    def has_reports(self, email: str) -> bool:
        with session_scope() as db:
            return bool(self.report_scan_ids(db, email))

    async def send_reports_email(self, scan_uid: str, to: str, user_name: str = "") -> None:
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None:
                return
            source = ss.report_source(db, scan)
            folder = ss.site_dir(scan.website)
            files = {f.file_type: f for f in db.scalars(select(ReportFile).where(ReportFile.scan_id == source.id))}
            pdf = ss.resolve(folder, files["consolidated_pdf"].file_path) if "consolidated_pdf" in files else None
            md = ss.resolve(folder, files["consolidated_md"].file_path) if "consolidated_md" in files else None
            engine_reports = [p for p in (engine_report_path(folder, source.scan_folder, n) for n in settings.engines) if p]
            completed = scan.completed_at.replace(tzinfo=timezone.utc) if scan.completed_at else None
            mail = ReportEmail(
                to=to, cc=settings.email_cc_list, user_name=user_name, website_name=scan.website.name or scan.website.host,
                website_url=scan.website.url,
                completed_at=completed.astimezone().strftime("%Y-%m-%d %H:%M %Z") if completed else "—",
                summary_lines=[
                    f"Pages scanned: {scan.pages_scanned}",
                    f"Issue instances (definite failures): {scan.issues_total}",
                    f"Critical: {scan.issues_critical} · Serious: {scan.issues_serious} · "
                    f"Moderate: {scan.issues_moderate} · Minor: {scan.issues_minor}",
                    f"Items needing manual review: {scan.needs_review}",
                ],
                pdf_path=pdf or Path("/nonexistent/consolidated_report.pdf"), reused=bool(scan.reused_from_id),
                markdown_path=md, engine_reports=engine_reports)
            scan_pk, user_id = scan.id, scan.user_id
        attach = [{"name": "consolidated_report.pdf", "size_bytes": pdf.stat().st_size}] if pdf else []
        try:
            await send_report_email(mail)
            self._update(scan_uid, email_status="sent", email_error=None)
            record_email("report", to, REPORT_SUBJECT, status="sent", scan_pk=scan_pk, user_id=user_id,
                         cc=mail.cc, attachments=attach)
        except EmailNotConfiguredError as exc:
            logger.warning("E-mail not sent for %s: %s", scan_uid, exc)
            self._update(scan_uid, email_status="not_configured", email_error=str(exc)[:1000])
            record_email("report", to, REPORT_SUBJECT, status="failed", error=str(exc), scan_pk=scan_pk, user_id=user_id)
        except EmailSendError as exc:
            logger.error("E-mail failed for %s: %s", scan_uid, exc)
            self._update(scan_uid, email_status="failed", email_error=str(exc)[:1000])
            record_email("report", to, REPORT_SUBJECT, status="failed", error=str(exc), scan_pk=scan_pk, user_id=user_id,
                         cc=mail.cc)

    # ------------------------------------------------------------------------------------------ admin actions
    async def rescan(self, scan_uid: str, admin_id: Optional[int] = None) -> ScanSubmission:
        """Start a fresh scan with the same website, level and subdomains (no e-mail to the original requester)."""
        with session_scope() as db:
            scan = ss.find_scan(db, scan_uid)
            if scan is None:
                raise ValueError("Scan not found.")
            url, level = scan.website.url, scan.scan_level
            subs = [s.url for s in scan.subdomains]
            owner = scan.user_id
            name = scan.website.name or ""
        return await self.submit(website_url=url, website_name=name, force=True, scan_level=level, subdomains=subs,
                                 notify=False, user_id=owner)

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)


scan_manager = ScanManager()
