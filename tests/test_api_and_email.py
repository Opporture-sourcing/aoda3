"""API workflow tests: scan wizard, summary, unlock → e-mail verification → dashboard, database storage."""
import asyncio
import json
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config import ALL_ENGINES, settings
from backend.main import app
from backend.routes import auth_routes, scan_routes
from backend.schemas import UnlockRequest
from backend.services import auth_service as auth
from backend.services import scan_manager as sm
from backend.services.email_service import ReportEmail, send_report_email
from sqlalchemy import func, select

from backend.db.database import session_scope
from backend.db.models import RateLimitHit, ReportFile, Scan, ScanContact, User, Website
from backend.services import scan_store as ss
from backend.services.rate_limiter import RateLimiter, limiter
from backend.services.result_store import collect_report_files, save_report_files
from backend.services.scan_store import ScanStatus
from backend.services.recaptcha_service import CaptchaError, captcha_config_problem, verify_captcha

REAL_NAMES = ("axe", "IBM", "Alfa", "Siteimprove", "Pa11y", "Sa11y", "Lighthouse", "Insights")


def _fake_validate(url: str) -> str:
    return url if url.endswith("/") or url.count("/") > 2 else url + "/"


@pytest.fixture
def calls(monkeypatch):
    """Record pipeline runs and e-mails instead of scanning/sending for real."""
    rec = {"pipelines": [], "verify_emails": [], "report_emails": []}

    async def fake_run_scan(self, scan_id):
        rec["pipelines"].append(scan_id)

    async def fake_verify_email(to, link, **kw):
        rec["verify_emails"].append({"to": to, "link": link, **kw})

    async def fake_report_email(self, scan_id, to, user_name=""):
        rec["report_emails"].append({"scan_id": scan_id, "to": to, "user_name": user_name})

    limiter.clear()
    monkeypatch.setattr(sm.ScanManager, "send_reports_email", fake_report_email)
    monkeypatch.setattr(sm.ScanManager, "_run_scan", fake_run_scan)
    monkeypatch.setattr(sm, "validate_target_url", _fake_validate)
    monkeypatch.setattr(scan_routes, "validate_target_url", _fake_validate)
    monkeypatch.setattr(scan_routes, "send_verification_email", fake_verify_email)
    monkeypatch.setattr(auth_routes, "send_verification_email", fake_verify_email)
    return rec


@pytest.fixture
def client(calls):
    with TestClient(app, headers={"Origin": "http://testserver"}) as c:
        yield c


CONTACT = {"user_name": "Jane Doe", "phone": "+1 416 555 0123", "email": "jane@example.com"}


def _start(client, url, **extra):
    return client.post("/api/scans", json={**CONTACT, "website_url": url, **extra})


def _token(body):
    return {"X-Scan-Token": body["access_token"]}


def _scan_record(db, scan_id: str) -> Scan:
    return ss.find_scan(db, scan_id, include_deleted=True)


def _scan(scan_id: str) -> Scan:
    with session_scope() as db:
        s = ss.find_scan(db, scan_id, include_deleted=True)
        _ = (s.website, list(s.contacts), list(s.engine_runs), list(s.subdomains))   # load before the session closes
        return s


def _complete_scan(scan_id: str) -> Path:
    """Simulate a finished pipeline: create report files and mark the scan completed in the database."""
    with session_scope() as db:
        s = ss.find_scan(db, scan_id)
        site_dir = ss.site_dir(s.website)
        scan_dir = site_dir / s.scan_folder
        for r in s.engine_runs:
            r.status = "completed"
        pk = s.id
    (scan_dir / "consolidated_report.pdf").write_bytes(b"%PDF-1.4 test")
    (scan_dir / "consolidated_report.md").write_text("# Report\n\nok")
    (scan_dir / "engine_reports").mkdir(parents=True, exist_ok=True)
    for name in settings.engines:
        (scan_dir / "engine_reports" / f"{name}.md").write_text(f"# {name} report\n")
    save_report_files(pk, site_dir, collect_report_files(scan_dir, settings.engines))
    ss.set_scan(scan_id, status=ScanStatus.COMPLETED, progress=100, current_stage="Completed", pages_scanned=4,
                issue_types=3, wcag_criteria=2, engines_completed=7, issues_total=5, issues_critical=1,
                issues_serious=2, issues_moderate=1, issues_minor=1, needs_review=3,
                completed_at=__import__("backend.db.database", fromlist=["utcnow"]).utcnow())
    return site_dir


def _unlock(client, body, email="jane@example.com", name="Jane Doe", phone="(416) 555-0123"):
    return client.post(f"/api/scans/{body['scan_id']}/unlock", headers=_token(body),
                       json={"user_name": name, "email": email, "phone": phone})


def _verify_link(client, link):
    return client.get(link, follow_redirects=False)


def _wait(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------------------------------------ config
def test_config_shows_aliases_and_no_real_engine_names(client):
    cfg = client.get("/api/config").json()
    assert [e["name"] for e in cfg["engines"]] == ["Sentinel", "Bastion", "Polaris", "Pathfinder", "Beacon", "Atlas", "Insight"]
    assert cfg["engines"][0] == {"id": "engine_1", "name": "Sentinel"}
    assert cfg["recaptcha"]["enabled"] is False
    assert cfg["max_subdomains"] == 5 and cfg["default_level"] == "AA"
    assert [lv["id"] for lv in cfg["scan_levels"]] == ["A", "AA", "AAA"]
    text = json.dumps(cfg)
    assert not any(n.lower() in text.lower() for n in REAL_NAMES), text


def test_engine_aliases_configurable(monkeypatch):
    monkeypatch.setattr(settings, "engine_aliases", "axe_core=Shield Core, pa11y = Shield Lens")
    m = settings.engine_alias_map
    assert m["axe_core"] == {"id": "engine_1", "name": "Shield Core", "slug": "shield_core", "version": "Invinci-S1.0"}
    assert m["pa11y"]["name"] == "Shield Lens" and m["sa11y"]["name"] == "Beacon"


def test_only_expected_apis_exist(client):
    assert set(app.openapi()["paths"]) == {
        "/api/scans", "/api/scans/{scan_id}", "/api/scans/{scan_id}/unlock", "/api/config", "/api/health",
        "/api/auth/login", "/api/auth/logout", "/api/auth/forgot-password", "/api/auth/reset-password",
        "/api/auth/login-link", "/api/me", "/api/me/password", "/api/me/reports", "/api/me/dashboard",
        "/api/me/reports/{scan_id}/files/{file_id}",
        "/api/admin/dashboard", "/api/admin/users", "/api/admin/users/{user_id}",
        "/api/admin/users/{user_id}/send-reset", "/api/admin/scans", "/api/admin/scans/{scan_id}",
        "/api/admin/scans/{scan_id}/issues", "/api/admin/scans/{scan_id}/cancel", "/api/admin/scans/{scan_id}/rescan",
        "/api/admin/scans/{scan_id}/files/{file_id}", "/api/admin/settings", "/api/admin/audit-logs",
        "/api/admin/emails"}
    assert client.post("/api/scan", json={}).status_code in (404, 405)   # old endpoint removed


# ------------------------------------------------------------------------------------------------ step 1
def test_validation_errors(client):
    r = client.post("/api/scans", json={})
    assert r.status_code == 422
    assert {e["field"] for e in r.json()["errors"]} == {"website_url"}     # contact details are optional
    r = client.post("/api/scans", json={"website_url": "https://e.com", "user_name": "J", "phone": "12ab", "email": "bad"})
    assert {"user_name", "phone", "email"} <= {e["field"] for e in r.json()["errors"]}
    r = client.post("/api/scans", json={"website_url": "https://e.com", "user_name": "Jane"})   # partial contact
    assert r.status_code == 422 and r.json()["errors"] == [{"field": "email", "message": "This field is required"}]


def test_unsafe_url_rejected(client, monkeypatch):
    def validate(url):
        raise scan_routes.UnsafeURLError("resolves to a private address")
    monkeypatch.setattr(scan_routes, "validate_target_url", validate)
    r = _start(client, "https://intranet.example.com")
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "website_url"


# ------------------------------------------------------------------------------------------------ step 2
def test_captcha_failure_blocks_scan(client, calls, monkeypatch):
    async def reject(token, ip=None):
        raise CaptchaError("Human verification failed or expired. Please try again.")
    monkeypatch.setattr(scan_routes, "verify_captcha", reject)
    r = _start(client, "https://captcha.example/", captcha_token="bad")
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "captcha"
    assert calls["pipelines"] == []


def test_verify_captcha_against_google_api(monkeypatch):
    monkeypatch.setattr(settings, "recaptcha_enabled", True)
    monkeypatch.setattr(settings, "recaptcha_secret_key", "secret")
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"success": "good" in seen["body"]})
    transport = httpx.MockTransport(handler)
    asyncio.run(verify_captcha("good-token", "1.2.3.4", transport=transport))
    assert "secret=secret" in seen["body"] and "remoteip=1.2.3.4" in seen["body"]
    with pytest.raises(CaptchaError):
        asyncio.run(verify_captcha("bad-token", transport=transport))
    with pytest.raises(CaptchaError):
        asyncio.run(verify_captcha("", transport=transport))
    monkeypatch.setattr(settings, "recaptcha_enabled", False)
    asyncio.run(verify_captcha(""))      # disabled: always passes


def test_verify_captcha_turnstile(monkeypatch):
    monkeypatch.setattr(settings, "recaptcha_enabled", True)
    monkeypatch.setattr(settings, "recaptcha_secret_key", "real-secret")
    monkeypatch.setattr(settings, "captcha_provider", "turnstile")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"success": True})
    asyncio.run(verify_captcha("tok", transport=httpx.MockTransport(handler)))
    assert seen["url"] == "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def test_captcha_test_keys_refused_in_production(monkeypatch):
    monkeypatch.setattr(settings, "recaptcha_enabled", True)
    monkeypatch.setattr(settings, "recaptcha_site_key", "6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI")
    monkeypatch.setattr(settings, "recaptcha_secret_key", "6LeIxAcTAAAAAGG-vFI1TnRWxMZNFuojJ4WifJWe")
    assert "TEST" in captcha_config_problem()
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(CaptchaError):
        asyncio.run(verify_captcha("anything"))


# ------------------------------------------------------------------------------------------------ step 3
def test_new_scan_creates_history(client, calls):
    r = _start(client, "https://newsite.example/")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["message"] == "Your accessibility scan has started." and body["reused"] is False
    assert body["access_token"] and body["subdomains"] == [] and body["scan_level"] == "AA"
    assert calls["pipelines"] == [body["scan_id"]]
    assert "output" not in json.dumps(body) and "scan_001" not in json.dumps(body)
    s = _scan(body["scan_id"])
    assert s.scan_level == "AA" and s.subdomains == [] and s.status == "queued" and s.email_status == "pending"
    assert s.requester_email == "jane@example.com" and s.requester_phone == "+1 416 555 0123"
    assert s.requester_name == "Jane Doe" and s.scan_folder == "scan_001" and s.website.name == "newsite.example"
    assert s.contacts[0].email == "jane@example.com" and s.contacts[0].verified_at is None
    assert len(s.engine_runs) == 7 and {r.status for r in s.engine_runs} == {"pending"}
    assert not (settings.output_dir / "newsite_example" / "file_history.json").exists()   # no JSON any more
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == "jane@example.com"))
        assert user.status == "pending" and user.password_hash is None and s.user_id == user.id


def test_status_requires_scan_token_and_hides_engine_names(client):
    body = _start(client, "https://status.example/").json()
    assert client.get(f"/api/scans/{body['scan_id']}").status_code == 404
    assert client.get(f"/api/scans/{body['scan_id']}", headers={"X-Scan-Token": "wrong"}).status_code == 404
    s = client.get(f"/api/scans/{body['scan_id']}", headers=_token(body)).json()
    assert s["status"] == "Started" and "summary" not in s
    assert [e["name"] for e in s["engines"]] == ["Sentinel", "Bastion", "Polaris", "Pathfinder", "Beacon", "Atlas", "Insight"]
    assert not any(n.lower() in json.dumps(s).lower() for n in REAL_NAMES)


def test_summary_after_completion(client):
    body = _start(client, "https://summary.example/").json()
    _complete_scan(body["scan_id"])
    s = client.get(f"/api/scans/{body['scan_id']}", headers=_token(body)).json()
    assert s["status"] == "Completed" and s["scan_level"] == "AA"
    assert s["summary"] == {"pages_scanned": 4, "engines_completed": 7, "engines_total": 7, "issue_types": 3,
                            "wcag_criteria": 2, "issues": {"total": 5, "critical": 1, "serious": 2,
                                                           "moderate": 1, "minor": 1, "needs_review": 3}}
    assert "contacts" not in json.dumps(s)


def test_repeat_submission_reuses_existing_report(client, calls):
    first = _start(client, "https://reuse.example/").json()
    _complete_scan(first["scan_id"])
    same = _start(client, "https://reuse.example").json()
    assert same["reused"] is True and same["status"] == "Completed" and len(calls["pipelines"]) == 1
    assert same["message"] == "An existing accessibility report was found. The previous report will be sent to your email."
    s = client.get(f"/api/scans/{same['scan_id']}", headers=_token(same)).json()
    assert s["summary"]["issues"]["total"] == 5            # existing results shown immediately
    assert _wait(lambda: calls["report_emails"])           # existing report e-mailed again
    assert calls["report_emails"][-1] == {"scan_id": same["scan_id"], "to": "jane@example.com", "user_name": "Jane Doe"}


def test_force_rescan_from_form(client, calls):
    first = _start(client, "https://forceform.example/").json()
    _complete_scan(first["scan_id"])
    forced = _start(client, "https://forceform.example/", force_rescan=True).json()
    assert forced["reused"] is False and len(calls["pipelines"]) == 2


def test_failed_or_incomplete_scans_are_not_reused(client, calls):
    first = _start(client, "https://failed.example/").json()["scan_id"]
    ss.set_scan(first, status=ScanStatus.FAILED, error_message="boom")
    second = _start(client, "https://failed.example/").json()
    assert second["reused"] is False and len(calls["pipelines"]) == 2
    ss.set_scan(second["scan_id"], status=ScanStatus.COMPLETED)   # completed, but no PDF on disk
    assert _start(client, "https://failed.example/").json()["reused"] is False


def test_failed_scan_reports_error(client):
    body = _start(client, "https://broken.example/").json()
    ss.set_scan(body["scan_id"], status=ScanStatus.FAILED, error_message="Website could not be loaded")
    s = client.get(f"/api/scans/{body['scan_id']}", headers=_token(body)).json()
    assert s["status"] == "Failed" and s["error_message"] == "Website could not be loaded"


def test_submission_while_scan_running_waits(client, calls):
    first = _start(client, "https://running.example/").json()
    late = _start(client, "https://running.example/", email="late@example.com").json()
    assert late["already_running"] is True and len(calls["pipelines"]) == 1
    _complete_scan(first["scan_id"])
    asyncio.run(sm.scan_manager._deliver_to_waiting(first["scan_id"]))
    assert calls["report_emails"][-1]["to"] == "late@example.com"
    s = client.get(f"/api/scans/{late['scan_id']}", headers=_token(late)).json()
    assert s["status"] == "Completed" and s["summary"]["issues"]["total"] == 5


def test_force_rescan_runs_new_scan(calls):
    async def run():
        mgr = sm.ScanManager()
        a = await mgr.submit(website_name="F", website_url="https://force.example/")
        _complete_scan(a.scan_uid)
        return await mgr.submit(website_name="F", website_url="https://force.example/", force=True)
    forced = asyncio.run(run())
    assert forced.reused is False
    folders = sorted(p.name for p in (settings.output_dir / "force_example").glob("scan_*"))
    assert folders == ["scan_001", "scan_002"]


# ------------------------------------------------------------------------------------------------ unlock → verify → dashboard
def test_unlock_requires_completed_scan(client):
    body = _start(client, "https://notready.example/").json()
    assert _unlock(client, body).status_code == 409


def test_unlock_validation(client):
    body = _start(client, "https://unlockval.example/").json()
    _complete_scan(body["scan_id"])
    r = _unlock(client, body, email="bad", phone="12ab", name=" ")
    assert r.status_code == 422 and {"user_name", "email", "phone"} <= {e["field"] for e in r.json()["errors"]}


@pytest.mark.parametrize("phone,ok", [("+1 (416) 555-0123", True), ("4165550123", True), ("123456", False),
                                      ("+1234567890123456", False), ("555-CALL-NOW", False)])
def test_phone_validation(phone, ok):
    data = {"user_name": "Al", "phone": phone, "email": "a@example.com"}
    if ok:
        assert UnlockRequest(**data).phone == phone
    else:
        with pytest.raises(ValueError):
            UnlockRequest(**data)


def test_full_unlock_verify_dashboard_flow(client, calls):
    body = _start(client, "https://flow.example/").json()
    _complete_scan(body["scan_id"])
    assert client.get("/api/me").status_code == 401

    r = _unlock(client, body, email="Jane@Example.com")
    assert r.status_code == 200 and r.json()["expires_in_hours"] == 24
    mail = calls["verify_emails"][-1]
    assert mail["to"] == "jane@example.com" and mail["user_name"] == "Jane Doe"
    assert mail["link"].startswith("http://testserver/api/auth/verify?token=")
    contact = next(c for c in _scan(body["scan_id"]).contacts if c.email == "jane@example.com")
    assert contact.phone == "(416) 555-0123" and contact.verified_at is None
    assert client.get("/api/me/reports").status_code == 401
    assert client.get("/api/me/dashboard").status_code == 401

    v = _verify_link(client, mail["link"])
    assert v.status_code == 303 and v.headers["location"] == "/dashboard.html?auth=verified"
    assert "httponly" in v.headers["set-cookie"].lower() and "samesite=lax" in v.headers["set-cookie"].lower()
    me = client.get("/api/me").json()
    assert me["email"] == "jane@example.com" and me["user_name"] == "Jane Doe" and me["role"] == "user"
    assert "password" not in json.dumps(me).replace("has_password", "")

    reports = client.get("/api/me/reports").json()["reports"]
    assert len(reports) == 1 and reports[0]["website_url"] == "https://flow.example/"
    files = reports[0]["files"]
    assert [f["id"] for f in files] == ["consolidated_pdf", "consolidated_md"] + [f"engine_{i}" for i in range(1, 8)]
    assert not any(n.lower() in json.dumps(reports).lower() for n in REAL_NAMES)
    assert "path" not in json.dumps(files)

    dash = client.get("/api/me/dashboard").json()
    assert dash["totals"]["scans"] == 1 and dash["totals"]["completed"] == 1 and dash["totals"]["websites"] == 1
    assert dash["totals"]["reports"] == 1 and dash["totals"]["in_progress"] == 0 and dash["totals"]["failed"] == 0
    site = dash["websites"][0]
    assert site["website_url"] == "https://flow.example/" and site["scans"] == 1 and site["last_status"] == "completed"
    assert site["latest"]["scan_id"] == body["scan_id"] and site["latest"]["has_report"] is True
    row = dash["recent_scans"][0]
    assert row["scan_id"] == body["scan_id"] and row["status"] == "completed" and row["issues"]["total"] >= 0
    assert "email" not in json.dumps(dash) and not any(n.lower() in json.dumps(dash).lower() for n in REAL_NAMES)

    pdf = client.get(f"/api/me/reports/{body['scan_id']}/files/consolidated_pdf")
    assert pdf.status_code == 200 and pdf.content == b"%PDF-1.4 test"
    assert "flow_example_consolidated_report.pdf" in pdf.headers["content-disposition"]
    eng = client.get(f"/api/me/reports/{body['scan_id']}/files/engine_1")
    assert eng.status_code == 200 and "flow_example_sentinel_report.md" in eng.headers["content-disposition"]
    assert client.get(f"/api/me/reports/{body['scan_id']}/files/../../etc").status_code == 404

    again = _verify_link(client, mail["link"])                  # one-time link
    assert again.headers["location"] == "/dashboard.html?auth=used"

    assert client.post("/api/auth/logout").json() == {"ok": True}
    assert client.get("/api/me").status_code == 401


def test_reports_are_private_to_each_user(client, calls):
    body = _start(client, "https://private.example/").json()
    _complete_scan(body["scan_id"])
    _unlock(client, body, email="owner@example.com")
    _verify_link(client, calls["verify_emails"][-1]["link"])
    with session_scope() as db:
        intruder = auth.get_or_create_user(db, "intruder@example.com", "Intruder")
        intruder_cookie = auth.create_session(db, intruder)
    with TestClient(app) as other:
        other.cookies.set(auth.SESSION_COOKIE, intruder_cookie)
        assert other.get("/api/me/reports").json() == {"reports": []}
        dash = other.get("/api/me/dashboard").json()
        assert dash["totals"]["scans"] == 0 and dash["websites"] == [] and dash["recent_scans"] == []
        assert other.get(f"/api/me/reports/{body['scan_id']}/files/consolidated_pdf").status_code == 404
    # The scan token alone gives no access to report files.
    with TestClient(app) as anon:
        assert anon.get(f"/api/me/reports/{body['scan_id']}/files/consolidated_pdf",
                        headers=_token(body)).status_code == 401


def test_unlock_while_signed_in_with_same_email_skips_email(client, calls):
    first = _start(client, "https://signed.example/").json()
    _complete_scan(first["scan_id"])
    _unlock(client, first, email="signed@example.com")
    _verify_link(client, calls["verify_emails"][-1]["link"])
    sent = len(calls["verify_emails"])
    second = _start(client, "https://signed2.example/").json()
    _complete_scan(second["scan_id"])
    r = _unlock(client, second, email="signed@example.com").json()
    assert r == {"verified": True, "redirect": "/dashboard.html"} and len(calls["verify_emails"]) == sent
    assert len(client.get("/api/me/reports").json()["reports"]) == 2


def test_dashboard_lists_own_scans_only(client, calls):
    with session_scope() as db:
        owner = auth.get_or_create_user(db, "dash@example.com", "Dash Owner")
        cookie = auth.create_session(db, owner)
    # Someone else starts a scan with this address: not the owner's until the address is verified.
    stranger = _start(client, "https://stranger.example/", email="dash@example.com").json()
    with TestClient(app, headers={"Origin": "http://testserver"}) as me:
        me.cookies.set(auth.SESSION_COOKIE, cookie)
        assert me.get("/api/me/dashboard").json()["totals"]["scans"] == 0
        # Scans started while signed in count straight away, also while they run.
        mine = me.post("/api/scans", json={"website_url": "https://mine.example/"}).json()
        dash = me.get("/api/me/dashboard").json()
        assert dash["totals"]["scans"] == 1 and dash["totals"]["in_progress"] == 1 and dash["totals"]["reports"] == 0
        assert dash["recent_scans"][0]["scan_id"] == mine["scan_id"] and dash["recent_scans"][0]["issues"] is None
        assert dash["websites"][0]["latest"] is None
        _complete_scan(mine["scan_id"])
        dash = me.get("/api/me/dashboard").json()
        assert dash["totals"]["completed"] == 1 and dash["totals"]["issues"] == 5 and dash["totals"]["critical"] == 1
        assert dash["websites"][0]["latest"]["issues"]["total"] == 5
        assert stranger["scan_id"] not in json.dumps(dash)


def test_existing_report_is_reused_unless_fresh_scan_is_asked(client, calls):
    from backend.routes.admin_routes import website_scan_stats
    url = f"https://reuse-{time.time_ns()}.example/"
    with session_scope() as db:
        owner = auth.get_or_create_user(db, "reuse@example.com", "Re Use")
        cookie = auth.create_session(db, owner)
    with TestClient(app, headers={"Origin": "http://testserver"}) as me:
        me.cookies.set(auth.SESSION_COOKIE, cookie)
        first = me.post("/api/scans", json={"website_url": url}).json()
        assert first["reused"] is False
        _complete_scan(first["scan_id"])
        again = me.post("/api/scans", json={"website_url": url}).json()      # box not ticked
        assert again["reused"] is True and again["status"] == "Completed"
        fresh = me.post("/api/scans", json={"website_url": url, "force_rescan": True}).json()
        assert fresh["reused"] is False and fresh["scan_id"] not in (first["scan_id"], again["scan_id"])
        dash = me.get("/api/me/dashboard").json()
        site = dash["websites"][0]
        assert site["scans"] == 3 and site["fresh"] == 2 and site["reused"] == 1 and dash["totals"]["reused"] == 1
        assert dash["totals"]["issues"] == 5 and dash["totals"]["pages"] == 4      # the re-sent copy is not counted twice
        rows = {r["scan_id"]: r for r in dash["recent_scans"]}
        assert rows[again["scan_id"]]["reused"] is True and rows[again["scan_id"]]["issues"]["total"] == 5
        assert rows[first["scan_id"]]["reused"] is False
    # someone else scans the same website (after the fresh scan finished): counted per website for the admin
    _complete_scan(fresh["scan_id"])
    other = _start(client, url).json()
    assert other["reused"] is True
    with session_scope() as db:
        wid = _scan_record(db, first["scan_id"]).website_id
        assert website_scan_stats(db, {wid})[wid] == {"website_scans": 4, "website_requesters": 2}


def test_login_link_only_for_known_emails(client, calls):
    body = _start(client, "https://login.example/").json()
    _complete_scan(body["scan_id"])
    _unlock(client, body, email="known@example.com")
    _verify_link(client, calls["verify_emails"][-1]["link"])
    client.post("/api/auth/logout")
    sent = len(calls["verify_emails"])
    unknown = client.post("/api/auth/login-link", json={"email": "nobody@example.com"}).json()
    assert len(calls["verify_emails"]) == sent
    known = client.post("/api/auth/login-link", json={"email": "known@example.com"}).json()
    assert unknown == known                                          # no account enumeration
    mail = calls["verify_emails"][-1]
    assert mail["to"] == "known@example.com" and mail["login"] is True
    _verify_link(client, mail["link"])
    assert len(client.get("/api/me/reports").json()["reports"]) == 1


def test_invalid_and_expired_links(client):
    assert _verify_link(client, "/api/auth/verify?token=garbage").headers["location"] == "/dashboard.html?auth=invalid"
    with session_scope() as db:
        expired = auth.issue_token(db, email="x@example.com", purpose="verify_email", ttl_seconds=-10)
        reset = auth.issue_token(db, email="x@example.com", purpose="password_reset", ttl_seconds=600)
    assert _verify_link(client, f"/api/auth/verify?token={expired}").headers["location"] == "/dashboard.html?auth=expired"
    # a password-reset token is not a verification token
    assert _verify_link(client, f"/api/auth/verify?token={reset}").headers["location"] == "/dashboard.html?auth=invalid"
    with session_scope() as db:   # only the hash of a token is stored
        from backend.db.models import AuthToken
        assert db.scalar(select(func.count()).select_from(AuthToken).where(AuthToken.token_hash == expired)) == 0


def test_tampered_token_rejected():
    tok = auth.create_token("verify", 600, email="a@example.com", scan="scan1")
    body, sig = tok.split(".")
    forged = auth._b64(auth._unb64(body).replace(b"a@example.com", b"b@example.com")) + "." + sig
    with pytest.raises(auth.TokenError) as ex:
        auth.read_token(forged, "verify")
    assert ex.value.reason == "invalid"
    assert auth.read_token(tok, "verify")["scan"] == "scan1"


def test_rate_limit_on_scan_submission(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_scans_per_ip_hour", 5)
    for i in range(5):
        assert _start(client, f"https://rl{i}.example/", email=f"rl{i}@example.com").status_code == 202
    r = _start(client, "https://rl-last.example/", email="rl-last@example.com")
    assert r.status_code == 429 and "network" in r.json()["detail"]


def test_rate_limit_per_email(client, calls, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_scans_per_email_day", 2)
    assert _start(client, "https://em1.example/", email="same@example.com").status_code == 202
    assert _start(client, "https://em2.example/", email="SAME@example.com").status_code == 202
    r = _start(client, "https://em3.example/", email="same@example.com")
    assert r.status_code == 429 and "e-mail" in r.json()["detail"]
    assert _start(client, "https://em3.example/", email="other@example.com").status_code == 202
    # e-mail addresses and IPs are stored only as a hash
    with session_scope() as db:
        keys = list(db.scalars(select(RateLimitHit.bucket_key)))
    assert keys and not any("same@example.com" in k or "testclient" in k for k in keys)


def test_rate_limit_per_site_only_counts_new_scans(client, calls, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_new_scans_per_site_hour", 1)
    first = _start(client, "https://site-rl.example/", email="a1@example.com").json()
    # still running -> joins the running scan, allowed
    assert _start(client, "https://site-rl.example/", email="a2@example.com").json()["already_running"] is True
    _complete_scan(first["scan_id"])
    # completed report is reused, allowed
    assert _start(client, "https://site-rl.example/", email="a3@example.com").json()["reused"] is True
    # a fresh scan within the hour is refused
    r = _start(client, "https://site-rl.example/", email="a4@example.com", force_rescan=True)
    assert r.status_code == 429 and "less than an hour" in r.json()["detail"]
    assert len(calls["pipelines"]) == 1


def test_rate_limit_new_scans_per_day(client, calls, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_new_scans_per_day", 2)
    assert _start(client, "https://day1.example/", email="d1@example.com").status_code == 202
    assert _start(client, "https://day2.example/", email="d2@example.com").status_code == 202
    r = _start(client, "https://day3.example/", email="d3@example.com")
    assert r.status_code == 429 and "daily" in r.json()["detail"]


def test_rate_limits_survive_restart():
    a = RateLimiter()
    assert a.take("restart:k", 2, 3600) and a.take("restart:k", 2, 3600)
    b = RateLimiter()                   # new process: the hits are in the database
    assert not b.take("restart:k", 2, 3600)
    assert b.allowed("restart:other", 2, 3600)


# ------------------------------------------------------------------------------------------------ origin check
@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}, {"Origin": "null"},
                                     {"Referer": "https://evil.example/page"}])
def test_post_from_unknown_origin_is_refused(calls, headers):
    with TestClient(app) as c:
        r = c.post("/api/scans", headers=headers, json={**CONTACT, "website_url": "https://o.example/"})
    assert r.status_code == 403 and calls["pipelines"] == []


def test_post_from_trusted_origins_is_accepted(calls, monkeypatch):
    monkeypatch.setattr(settings, "allowed_origins", "http://localhost:8000, https://aoda.example.ca/")
    with TestClient(app) as c:
        for i, h in enumerate([{"Origin": "http://testserver"}, {"Origin": "http://localhost:8000"},
                               {"Origin": "https://AODA.example.ca"}, {"Referer": "http://testserver/index.html"}]):
            r = c.post("/api/scans", headers=h, json={**CONTACT, "website_url": f"https://ok{i}.example/"})
            assert r.status_code == 202, (h, r.text)
        assert c.get("/api/config").status_code == 200     # GET requests are not checked


def test_null_origin_only_in_development(calls, monkeypatch):
    monkeypatch.setattr(settings, "cors_origins", "null")
    with TestClient(app, headers={"Origin": "null"}) as c:
        assert c.post("/api/scans", json={**CONTACT, "website_url": "https://n1.example/"}).status_code == 202
        monkeypatch.setattr(settings, "app_env", "production")
        assert c.post("/api/scans", json={**CONTACT, "website_url": "https://n2.example/"}).status_code == 403


def test_referrer_policy_keeps_same_origin_header(client):
    assert client.get("/api/config").headers["referrer-policy"] == "same-origin"


def test_email_reports_on_verify_option(client, calls, monkeypatch):
    sent = []

    async def fake_reports(self, scan_id, to, user_name=""):
        sent.append((scan_id, to, user_name))
    monkeypatch.setattr(sm.ScanManager, "send_reports_email", fake_reports)
    monkeypatch.setattr(settings, "email_reports_on_verify", True)
    body = _start(client, "https://mailopt.example/").json()
    _complete_scan(body["scan_id"])
    _unlock(client, body, email="opt@example.com")
    _verify_link(client, calls["verify_emails"][-1]["link"])
    assert _wait(lambda: sent) and sent[0] == (body["scan_id"], "opt@example.com", "Jane Doe")


# ------------------------------------------------------------------------------------------------ storage
def test_different_websites_are_not_mixed(client, calls):
    a = _start(client, "https://shared.example/").json()["scan_id"]
    _complete_scan(a)
    b = _start(client, "https://shared.example/shop").json()
    assert b["reused"] is False and len(calls["pipelines"]) == 2
    with session_scope() as db:
        keys = set(db.scalars(select(Website.site_key).where(Website.site_key.like("shared_example%"))))
    assert keys == {"shared_example", "shared_example_shop"}


def test_resolve_rejects_paths_outside_output(client):
    sid = _start(client, "https://evil.example/").json()["scan_id"]
    site_dir = ss.site_dir(_scan(sid).website)
    assert ss.resolve(site_dir, "../../../../etc/passwd") is None


def test_concurrent_identical_submissions_start_only_one_scan(calls):
    async def run():
        mgr = sm.ScanManager()
        return await asyncio.gather(*[mgr.submit(website_name="C", website_url="https://concurrent.example/")
                                      for _ in range(10)])
    results = asyncio.run(run())
    assert len([r for r in results if not r.already_running and not r.reused]) == 1
    with session_scope() as db:
        rows = list(db.scalars(select(Scan).join(Website, Website.id == Scan.website_id)
                               .where(Website.site_key == "concurrent_example")))
    assert len(rows) == 10 and len({r.scan_uid for r in rows}) == 10
    assert sum(1 for r in rows if r.waiting_for_id) == 9


# ------------------------------------------------------------------------------------------------ e-mail
def _smtp_capture(monkeypatch):
    from aiosmtpd.controller import Controller
    received = []

    class Handler:
        async def handle_DATA(self, server, session, envelope):
            received.append(envelope)
            return "250 OK"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ctl = Controller(Handler(), hostname="127.0.0.1", port=port)
    for k, v in {"email_provider": "smtp", "smtp_host": "127.0.0.1", "smtp_port": port, "smtp_use_tls": False,
                 "email_from": "reports@aoda.test", "smtp_username": ""}.items():
        monkeypatch.setattr(settings, k, v)
    return ctl, received


def test_verification_email_over_smtp(monkeypatch):
    from backend.services.email_service import send_verification_email
    ctl, received = _smtp_capture(monkeypatch)
    ctl.start()
    try:
        asyncio.run(send_verification_email("jane@example.com", "https://scan.example/api/auth/verify?token=abc",
                                            user_name="Jane", website_url="https://flow.example/", hours=24))
    finally:
        ctl.stop()
    from email import message_from_bytes, policy
    msg = message_from_bytes(received[0].content, policy=policy.default)
    text = msg.get_body(("plain",)).get_content()
    html_body = msg.get_body(("html",)).get_content()
    assert received[0].rcpt_tos == ["jane@example.com"] and "Verify your email" in msg["Subject"]
    for body in (text, html_body):
        assert "https://scan.example/api/auth/verify?token=abc" in body and "Hello Jane," in body
    assert "expires in 24 hours" in text


@pytest.mark.skip(reason="Markdown e-mail attachments temporarily disabled - PDF only (see email_service.build_attachments)")
def test_smtp_report_delivery_with_attachments(tmp_path, monkeypatch):
    ctl, received = _smtp_capture(monkeypatch)
    ctl.start()
    try:
        pdf = tmp_path / "consolidated_report.pdf"
        pdf.write_bytes(b"%PDF-1.4 x")
        md = tmp_path / "consolidated_report.md"
        md.write_text("# Consolidated")
        engines = []
        for n in ("axe_core", "pa11y"):
            (tmp_path / f"{n}.md").write_text(f"# {n}")
            engines.append(tmp_path / f"{n}.md")
        asyncio.run(send_report_email(ReportEmail(
            to="to@example.com", cc=["cc@example.com"], website_name="Ex", website_url="https://e.com",
            completed_at="now", summary_lines=["Pages: 1"], pdf_path=pdf, user_name="Jane",
            markdown_path=md, engine_reports=engines)))
    finally:
        ctl.stop()
    env = received[0]
    assert set(env.rcpt_tos) == {"to@example.com", "cc@example.com"}
    raw = env.content.decode()
    assert "consolidated_report.pdf" in raw and "Cc: cc@example.com" in raw and "Hello Jane," in raw
    for name in ("consolidated_report.md", "sentinel_report.md", "pathfinder_report.md"):
        assert f'filename="{name}"' in raw
    assert "axe" not in raw.lower() and "pa11y" not in raw.lower()   # legacy file names / text are rebranded


@pytest.mark.skip(reason="Markdown e-mail attachments temporarily disabled - PDF only (see email_service.build_attachments)")
def test_attachments_zip_markdown_when_too_large(tmp_path, monkeypatch):
    import io
    import zipfile
    from backend.services.email_service import MARKDOWN_ZIP_NAME, build_attachments
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    md = tmp_path / "consolidated_report.md"
    md.write_text("# big\n" + "x" * 400_000)
    eng = []
    for n in ("axe_core", "ibm_accessibility", "sa11y"):
        (tmp_path / f"{n}.md").write_text("y" * 400_000)
        eng.append(tmp_path / f"{n}.md")
    mail = ReportEmail(to="a@b.co", cc=[], website_name="E", website_url="https://e.com", completed_at="now",
                       summary_lines=[], pdf_path=pdf, markdown_path=md, engine_reports=eng + [tmp_path / "gone.md"])
    monkeypatch.setattr(settings, "email_max_attachments_mb", 15)
    assert [a.filename for a in build_attachments(mail)] == [
        "consolidated_report.pdf", "consolidated_report.md", "sentinel_report.md",
        "bastion_report.md", "beacon_report.md"]
    monkeypatch.setattr(settings, "email_max_attachments_mb", 1)
    atts = build_attachments(mail)
    assert [a.filename for a in atts] == ["consolidated_report.pdf", MARKDOWN_ZIP_NAME]
    with zipfile.ZipFile(io.BytesIO(atts[1].data)) as zf:
        assert len(zf.namelist()) == 4
    assert len(atts[1].data) < 100_000


def test_scrub_replaces_engine_names_and_vendor_links():
    from backend.utils.branding import scrub
    text = ("Detected by: axe-core, IBM Equal Access, Siteimprove Alfa, Pa11y, Sa11y, Lighthouse, Accessibility Insights\n"
            "- IBM Equal Access: See IBM rule guidance: https://able.ibm.com/rules/doc/en-US/svg\\_labelled.html\n"
            "- Sa11y: Button has no name. (https://sa11y.netlify.app/)\n"
            "- Pa11y: label missing (HTML\\_CodeSniffer technique 1\\_3\\_1) https://dequeuniversity.com/rules/axe/4.10/x\n"
            "Keep https://www.w3.org/WAI/WCAG22/Understanding/ links.")
    out = scrub(text)
    for real in ("axe", "ibm", "equal access", "siteimprove", "alfa", "pa11y", "sa11y", "lighthouse",
                 "accessibility insights", "codesniffer", "deque", "netlify", "guidance"):
        assert real not in out.lower(), (real, out)
    assert "Sentinel, Bastion, Polaris, Pathfinder, Beacon, Atlas, Insight" in out
    assert "https://www.w3.org/WAI/WCAG22/Understanding/" in out
    assert scrub(out) == out


def test_engine_reports_use_product_names(tmp_path):
    from datetime import datetime
    from backend.engines import ENGINE_CLASSES, create_engine
    from backend.engines.base import EngineRunResult
    from backend.services import markdown_service as mds
    from backend.services.report_service import write_engine_report
    info = mds.ScanInfo(scan_id="s1", website_name="e.com", website_url="https://e.com",
                        started_at=datetime.now().astimezone())
    names = set()
    for name in ENGINE_CLASSES:
        eng = create_engine(name)
        path = write_engine_report(info, tmp_path, eng, EngineRunResult(engine=name, display_name=eng.display_name), None)
        names.add(path.name)
        text = path.read_text().lower()
        for real in ("axe", "ibm", "siteimprove", "alfa", "pa11y", "sa11y", "lighthouse", "insights", "github",
                     "microsoft", "playwright", "license"):
            assert real not in text, (name, real)
    assert names == {f"{n}.md" for n in ("sentinel", "bastion", "polaris", "pathfinder", "beacon", "atlas", "insight")}


def test_verify_redirects_to_external_frontend(client, calls, monkeypatch):
    monkeypatch.setattr(settings, "frontend_base_url", "https://aoda.example.ca/frontend/")
    r = _verify_link(client, "/api/auth/verify?token=garbage")
    assert r.headers["location"] == "https://aoda.example.ca/frontend/dashboard.html?auth=invalid"
