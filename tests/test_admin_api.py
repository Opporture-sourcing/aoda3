"""Password sign-in, roles, super-admin API, subdomains / scanning level, the scan pipeline writing its results
to the database, and the SQL schema staying in sync with the ORM models."""
import asyncio
import re
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.config import settings
from backend.db.database import session_scope, utcnow
from backend.db import models as m
from backend.engines.base import PageOutcome
from backend.main import app
from backend.routes import admin_routes, auth_routes, scan_routes
from backend.services import auth_service as auth
from backend.services import report_service
from backend.services import scan_manager as sm
from backend.services import scan_store as ss
from backend.services.passwords import hash_password, password_problem, verify_password
from backend.services.rate_limiter import limiter
from tests.conftest import make_finding

ORIGIN = {"Origin": "http://testserver"}


def _fake_validate(url: str) -> str:
    return url if url.endswith("/") or url.count("/") > 2 else url + "/"


def make_user(email: str, password: str = "Passw0rd!", role: str = "user", status: str = "active",
              name: str = "Test User") -> str:
    with session_scope() as db:
        u = auth.find_user(db, email, include_deleted=True)
        if u is None:
            u = m.User(public_id=str(uuid.uuid4()), email=email)
            db.add(u)
        u.full_name, u.role, u.status, u.deleted_at = name, role, status, None
        u.password_hash, u.failed_login_count, u.locked_until = hash_password(password), 0, None
        db.flush()
        return u.public_id


def login(c: TestClient, email: str, password: str = "Passw0rd!"):
    return c.post("/api/auth/login", json={"email": email, "password": password})


@pytest.fixture
def mocks(monkeypatch):
    rec = {"pipelines": [], "mails": []}

    async def fake_run_scan(self, scan_id):
        rec["pipelines"].append(scan_id)

    async def fake_mail(*args, **kw):
        rec["mails"].append((args, kw))

    limiter.clear()
    monkeypatch.setattr(sm.ScanManager, "_run_scan", fake_run_scan)
    monkeypatch.setattr(sm, "validate_target_url", _fake_validate)
    monkeypatch.setattr(scan_routes, "validate_target_url", _fake_validate)
    for mod, names in ((auth_routes, ("send_password_reset_email", "send_verification_email")),
                       (admin_routes, ("send_password_reset_email",)),
                       (scan_routes, ("send_verification_email",))):
        for n in names:
            monkeypatch.setattr(mod, n, fake_mail)
    return rec


@pytest.fixture
def admin(mocks):
    make_user("boss@example.com", "Boss@2026x", role="super_admin", name="Boss Admin")
    with TestClient(app, headers=ORIGIN) as c:
        assert login(c, "boss@example.com", "Boss@2026x").status_code == 200
        yield c


# ------------------------------------------------------------------------------------------------ passwords
def test_password_hashing():
    h = hash_password("Secret123")
    assert h.startswith("scrypt$") and "Secret123" not in h
    assert verify_password("Secret123", h) and not verify_password("secret123", h)
    assert not verify_password("x", None) and not verify_password("x", "bcrypt$whatever")
    assert password_problem("short1") and password_problem("lettersonly") and not password_problem("Letters123")


# ------------------------------------------------------------------------------------------------ sign-in
def test_login_roles_and_redirects(mocks):
    make_user("plain@example.com")
    make_user("root@example.com", role="super_admin")
    with TestClient(app, headers=ORIGIN) as c:
        r = login(c, "plain@example.com")
        assert r.status_code == 200 and r.json()["redirect"] == "/dashboard"
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie
        assert c.get("/api/me").json()["role"] == "user"
        assert c.get("/api/admin/dashboard").status_code == 403
    with TestClient(app, headers=ORIGIN) as c:
        r = login(c, "ROOT@example.com")
        assert r.json()["redirect"] == "/super-admin" and r.json()["user"]["role"] == "super_admin"
        assert "password_hash" not in r.text
        assert c.get("/api/admin/dashboard").status_code == 200


def test_login_failures_are_generic_and_logged(mocks):
    make_user("fail@example.com")
    with TestClient(app, headers=ORIGIN) as c:
        unknown = login(c, "nobody@example.com")
        wrong = login(c, "fail@example.com", "Wrong1234")
        assert unknown.status_code == wrong.status_code == 401
        assert unknown.json() == wrong.json() == {"detail": "The email or password is incorrect."}
    with session_scope() as db:
        reasons = set(db.scalars(select(m.LoginAttempt.failure_reason).where(
            m.LoginAttempt.email.in_(["nobody@example.com", "fail@example.com"]))))
    assert reasons == {"unknown_email", "wrong_password"}


def test_account_locks_after_repeated_failures(mocks, monkeypatch):
    monkeypatch.setattr(settings, "login_max_failed_attempts", 3)
    make_user("lock@example.com")
    with TestClient(app, headers=ORIGIN) as c:
        for _ in range(3):
            assert login(c, "lock@example.com", "Wrong1234").status_code == 401
        r = login(c, "lock@example.com")          # correct password, but locked
        assert r.status_code == 423


def test_inactive_user_cannot_sign_in_and_is_signed_out(admin):
    uid = make_user("gone@example.com")
    with TestClient(app, headers=ORIGIN) as user:
        assert login(user, "gone@example.com").status_code == 200
        assert admin.patch(f"/api/admin/users/{uid}", json={"status": "inactive"}).status_code == 200
        assert user.get("/api/me").status_code == 401           # session revoked
        assert login(user, "gone@example.com").status_code == 403


def test_change_password_and_profile(mocks):
    make_user("me@example.com")
    with TestClient(app, headers=ORIGIN) as c, TestClient(app, headers=ORIGIN) as other_device:
        login(c, "me@example.com")
        login(other_device, "me@example.com")
        r = c.post("/api/me/password", json={"current_password": "nope", "new_password": "abc"})
        assert r.status_code == 422 and {e["field"] for e in r.json()["errors"]} == {"current_password", "new_password"}
        r = c.post("/api/me/password", json={"current_password": "Passw0rd!", "new_password": "NewPass123"})
        assert r.status_code == 200
        assert c.get("/api/me").status_code == 200                       # this device stays signed in
        assert other_device.get("/api/me").status_code == 401            # other devices are signed out
        assert login(c, "me@example.com", "NewPass123").status_code == 200
        r = c.patch("/api/me", json={"full_name": "Me Myself", "phone": "(416) 555-0199"})
        assert r.json()["user"]["full_name"] == "Me Myself" and r.json()["user"]["phone"] == "(416) 555-0199"
        make_user("taken@example.com")
        assert c.patch("/api/me", json={"email": "taken@example.com"}).status_code == 409


def test_forgot_and_reset_password(mocks):
    make_user("reset@example.com")
    with TestClient(app, headers=ORIGIN) as c:
        a = c.post("/api/auth/forgot-password", json={"email": "reset@example.com"}).json()
        b = c.post("/api/auth/forgot-password", json={"email": "unknown@example.com"}).json()
        assert a == b                                                    # no account enumeration
        assert len(mocks["mails"]) == 1
        link = mocks["mails"][0][0][1]
        token = re.search(r"token=([^&]+)", link).group(1)
        assert c.post("/api/auth/reset-password", json={"token": token, "new_password": "weak"}).status_code == 422
        assert c.post("/api/auth/reset-password", json={"token": token, "new_password": "Brand1New"}).status_code == 200
        assert c.post("/api/auth/reset-password", json={"token": token, "new_password": "Brand2New"}).status_code == 400
        assert login(c, "reset@example.com", "Brand1New").status_code == 200


# ------------------------------------------------------------------------------------------------ admin: users
def test_admin_requires_super_admin(mocks):
    with TestClient(app, headers=ORIGIN) as anon:
        for path in ("/api/admin/dashboard", "/api/admin/users", "/api/admin/scans", "/api/admin/settings",
                     "/api/admin/audit-logs", "/api/admin/emails"):
            assert anon.get(path).status_code == 401


def test_admin_user_crud(admin, mocks):
    # Users can't be added from the admin panel.
    r = admin.post("/api/admin/users", json={"full_name": "Nina Gill", "email": "nina@example.com"})
    assert r.status_code == 405
    uid = make_user("nina@example.com", name="Nina Gill")
    pat = make_user("pat@example.com", role="super_admin", name="Pat Lee")

    # Super admins never appear in user management.
    listed = admin.get("/api/admin/users").json()
    emails = [u["email"] for u in listed["items"]]
    assert "nina@example.com" in emails and "pat@example.com" not in emails and "boss@example.com" not in emails
    assert all(u["role"] == "user" for u in listed["items"]) and "super_admins" not in listed["totals"]
    assert listed["totals"]["all"] == listed["total"]
    assert [u["email"] for u in admin.get("/api/admin/users", params={"search": "nina"}).json()["items"]] \
        == ["nina@example.com"]
    assert admin.get("/api/admin/users", params={"search": "pat"}).json()["total"] == 0
    for u in admin.get("/api/admin/dashboard").json()["recent_users"]:
        assert u["role"] == "user"
    assert admin.get(f"/api/admin/users/{pat}").status_code == 404
    assert admin.patch(f"/api/admin/users/{pat}", json={"status": "inactive"}).status_code == 404
    assert admin.delete(f"/api/admin/users/{pat}").status_code == 404

    # The role can't be changed (a user can't be promoted to super admin here).
    r = admin.patch(f"/api/admin/users/{uid}", json={"full_name": "Nina G.", "role": "super_admin"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "user"
    detail = admin.get(f"/api/admin/users/{uid}").json()
    assert detail["user"]["full_name"] == "Nina G." and detail["recent_scans"] == []
    assert admin.post(f"/api/admin/users/{uid}/send-reset").status_code == 200
    assert admin.delete(f"/api/admin/users/{uid}").status_code == 200
    assert admin.get(f"/api/admin/users/{uid}").status_code == 404

    me = admin.get("/api/me").json()["id"]
    assert admin.delete(f"/api/admin/users/{me}").status_code == 404
    actions = [a["action"] for a in admin.get("/api/admin/audit-logs").json()["items"]]
    assert {"user.update", "user.delete", "user.send_reset"} <= set(actions)


# ------------------------------------------------------------------------------------------------ scan options
def test_subdomains_and_level_validation(mocks):
    with TestClient(app, headers=ORIGIN) as c:
        r = c.post("/api/scans", json={"website_url": "https://www.levels.example",
                                       "subdomains": ["blog.other.com", "www.levels.example", "shop.levels.example",
                                                      "shop.levels.example"]})
        assert r.status_code == 422
        assert [(e["field"], e["message"]) for e in r.json()["errors"]] == [
            ("subdomains.0", "blog.other.com does not belong to the main domain levels.example."),
            ("subdomains.1", "This is the main website – enter a subdomain such as blog.levels.example."),
            ("subdomains.3", "This subdomain has already been added.")]
        too_many = [f"s{i}.levels.example" for i in range(settings.max_subdomains + 1)]
        assert c.post("/api/scans", json={"website_url": "https://levels.example",
                                          "subdomains": too_many}).status_code == 422
        assert c.post("/api/scans", json={"website_url": "https://levels.example", "scan_level": "B"}).status_code == 422
        r = c.post("/api/scans", json={"website_url": "https://levels.example", "scan_level": "AAA",
                                       "subdomains": ["Shop.Levels.example", "https://blog.levels.example/"]})
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["scan_level"] == "AAA" and sorted(body["subdomains"]) == ["blog.levels.example", "shop.levels.example"]
        s = c.get(f"/api/scans/{body['scan_id']}", headers={"X-Scan-Token": body["access_token"]}).json()
        assert s["scan_level"] == "AAA" and len(s["subdomains"]) == 2
        # a different level is a different report: not reused / not joined
        other = c.post("/api/scans", json={"website_url": "https://levels.example", "scan_level": "AA"}).json()
        assert other["already_running"] is False and len(mocks["pipelines"]) == 2


def test_wizard_flow_without_contact_details(mocks):
    """Angular wizard: Step 1+2 without e-mail; nothing is e-mailed until the report is unlocked."""
    with TestClient(app, headers=ORIGIN) as c:
        body = c.post("/api/scans", json={"website_url": "https://wizard.example"}).json()
        with session_scope() as db:
            s = ss.find_scan(db, body["scan_id"])
            assert s.requester_email is None and s.email_status == "not_requested" and s.user_id is None


def test_in_level_filter():
    a = make_finding(wcag=["1.1.1"])          # level A
    aaa = make_finding(wcag=["1.4.6"])        # level AAA
    none = make_finding(wcag=[])
    assert sm.in_level(a, "A") and not sm.in_level(aaa, "AA") and sm.in_level(aaa, "AAA") and sm.in_level(none, "A")


# ------------------------------------------------------------------------------------------------ full pipeline
@pytest.fixture
def fake_engines(monkeypatch):
    """Run the real pipeline with a fake crawler and engines that report two findings each."""
    from backend.engines import create_engine as real_create

    async def fake_crawl(start, progress=None, **kw):
        from backend.services.website_crawler import CrawlResult
        host = start.split("//", 1)[1].split("/", 1)[0]
        return CrawlResult(start_url=start, pages=[f"https://{host}/", f"https://{host}/about"])

    def fake_create(name):
        engine = real_create(name)

        async def scan(pages, work_dir):
            r = engine.new_result()
            r.engine_version = "1.0-test"
            r.pages = [PageOutcome(url=p, ok=True) for p in pages]
            r.findings = [make_finding(engine=name, page_url=pages[0]),
                          make_finding(engine=name, rule_id="contrast", title="Low contrast", wcag=["1.4.6"],
                                       severity="serious", page_url=pages[1], selector="p", html="<p>x</p>",
                                       xpath="/html[1]/body[1]/p[1]")]
            r.raw = {"engineVersion": "1.0-test", "pages": pages}
            return r
        engine.scan = scan
        return engine

    async def no_xpaths(findings):
        return 0

    limiter.clear()
    monkeypatch.setattr(sm, "validate_target_url", _fake_validate)
    monkeypatch.setattr(scan_routes, "validate_target_url", _fake_validate)
    monkeypatch.setattr(sm, "crawl_website", fake_crawl)
    monkeypatch.setattr(sm, "create_engine", fake_create)
    monkeypatch.setattr(report_service, "assign_canonical_xpaths", no_xpaths)
    monkeypatch.setattr(settings, "ollama_status", "off")
    monkeypatch.setattr(settings, "email_provider", "none")


def _wait_status(scan_id, statuses, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        with session_scope() as db:
            s = ss.find_scan(db, scan_id, include_deleted=True)
            if s and s.status in statuses:
                return s
        time.sleep(0.1)
    raise AssertionError(f"scan {scan_id} did not reach {statuses}")


def test_pipeline_stores_results_in_database(fake_engines):
    make_user("pipe-admin@example.com", "Pipe1234!", role="super_admin")
    with TestClient(app, headers=ORIGIN) as c:
        body = c.post("/api/scans", json={"website_url": "https://pipe.example", "scan_level": "AA",
                                          "subdomains": ["docs.pipe.example"], "user_name": "Ann Lee",
                                          "email": "ann@example.com", "phone": "(416) 555-0111"}).json()
        s = _wait_status(body["scan_id"], ("completed", "failed"))
        assert s.status == "completed", s.error_message
        assert s.pages_scanned == 4 and s.engines_completed == 7 and s.email_status == "not_configured"
        # the AAA contrast finding is outside level AA; the 7 engines report the same image -> 1 merged instance
        assert s.issues_total == 1 and s.issues_critical == 1 and s.issues_serious == 0
        with session_scope() as db:
            pk = s.id
            count = lambda model, col: db.scalar(select(func.count()).select_from(model).where(col == pk))  # noqa: E731
            assert count(m.ScanPage, m.ScanPage.scan_id) == 4
            assert count(m.IssueType, m.IssueType.scan_id) == 1
            assert count(m.EngineFinding, m.EngineFinding.scan_id) == 14          # every raw finding is kept (7 x 2)
            linked = db.scalar(select(func.count()).select_from(m.EngineFinding).where(
                m.EngineFinding.scan_id == pk, m.EngineFinding.instance_id.is_not(None)))
            assert linked == 7
            assert db.scalar(select(m.IssueTypeWcag.criterion).join(m.IssueType).where(m.IssueType.scan_id == pk)) == "1.1.1"
            types = set(db.scalars(select(m.ReportFile.file_type).where(m.ReportFile.scan_id == pk)))
            assert types == {"consolidated_pdf", "consolidated_md", "engine_md", "engine_raw_json"}
            sub = db.scalar(select(m.ScanSubdomain).where(m.ScanSubdomain.scan_id == pk))
            assert sub.status == "scanned" and sub.pages_scanned == 2
            assert {r.status for r in db.scalars(select(m.ScanEngineRun).where(m.ScanEngineRun.scan_id == pk))} == {"completed"}
            mail = db.scalar(select(m.EmailLog).where(m.EmailLog.scan_id == pk))
            assert mail.email_type == "report" and mail.status == "failed"

        login(c, "pipe-admin@example.com", "Pipe1234!")
        d = c.get(f"/api/admin/scans/{body['scan_id']}").json()
        assert d["top_issues"][0]["wcag"] == ["1.1.1"] and len(d["engines"]) == 7
        assert d["subdomain_details"][0]["host"] == "docs.pipe.example"
        assert c.get(f"/api/admin/scans/{body['scan_id']}/files/consolidated_pdf").content.startswith(b"%PDF")
        dash = c.get("/api/admin/dashboard", params={"days": 7}).json()
        assert {k["key"] for k in dash["kpis"]} == {"total_scans", "reports_generated", "users_signed_in",
                                                    "registered_users", "emails_sent", "failed_scans"}
        assert len(dash["scans_per_day"]) == 7 and dash["issues_by_severity"]["critical"] >= 1
        assert any(e["runs"] for e in dash["engine_health"])

        r = c.post(f"/api/admin/scans/{body['scan_id']}/rescan")
        assert r.status_code == 202
        new = _wait_status(r.json()["scan_id"], ("completed", "failed"))
        assert new.status == "completed" and new.email_status == "not_requested"   # admin rescan: no e-mail


def test_admin_can_cancel_a_running_scan(fake_engines, monkeypatch):
    started = asyncio.Event()

    async def slow_crawl(start, progress=None, **kw):
        await asyncio.sleep(30)
    monkeypatch.setattr(sm, "crawl_website", slow_crawl)
    make_user("cancel-admin@example.com", "Cancel123", role="super_admin")
    with TestClient(app, headers=ORIGIN) as c:
        body = c.post("/api/scans", json={"website_url": "https://slow.example"}).json()
        _wait_status(body["scan_id"], ("running",))
        login(c, "cancel-admin@example.com", "Cancel123")
        r = c.post(f"/api/admin/scans/{body['scan_id']}/cancel")
        assert r.status_code == 200
        s = _wait_status(body["scan_id"], ("cancelled",))
        assert s.cancelled_by is not None
        assert c.post(f"/api/admin/scans/{body['scan_id']}/cancel").status_code == 409
        assert c.delete(f"/api/admin/scans/{body['scan_id']}").status_code == 200
        assert c.get(f"/api/admin/scans/{body['scan_id']}").status_code == 404
        assert body["scan_id"] not in [x["scan_id"] for x in c.get("/api/admin/scans").json()["items"]]
    del started


# ------------------------------------------------------------------------------------------------ settings
def test_settings_validation_and_apply(admin, monkeypatch):
    monkeypatch.setattr(settings, "max_subdomains", settings.max_subdomains)   # restore after the test
    monkeypatch.setattr(settings, "recaptcha_site_key", "")
    items = {i["key"]: i for i in admin.get("/api/admin/settings").json()["items"]}
    assert items["max_subdomains"]["value"] == settings.max_subdomains
    r = admin.patch("/api/admin/settings", json={"values": {"max_subdomains": 99, "nope": 1}})
    assert r.status_code == 422 and {e["field"] for e in r.json()["errors"]} == {"max_subdomains", "nope"}
    r = admin.patch("/api/admin/settings", json={"values": {"captcha_enabled": True}})
    assert r.status_code == 422 and "RECAPTCHA" in r.json()["errors"][0]["message"]
    assert admin.patch("/api/admin/settings", json={"values": {"max_subdomains": 2}}).status_code == 200
    assert admin.get("/api/config").json()["max_subdomains"] == 2
    with session_scope() as db:            # stored and applied again after a restart
        settings.max_subdomains = 9
        admin_routes.apply_settings(db)
    assert settings.max_subdomains == 2
    with session_scope() as db:            # undo, so later tests (and app startups) use the .env value again
        row = db.get(m.SystemSetting, "max_subdomains")
        row.setting_value, row.updated_by = 5, None


# ------------------------------------------------------------------------------------------------ schema sync
def _sql_columns() -> dict[str, set[str]]:
    sql = (Path(__file__).resolve().parent.parent / "backend" / "database" / "aoda_shield.sql").read_text()
    tables = {}
    for name, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\n\) ENGINE", sql, re.S):
        cols = set()
        for line in body.splitlines():
            mm = re.match(r"\s+(\w+)\s+[A-Z]", line)
            if mm and mm.group(1) not in ("PRIMARY", "UNIQUE", "KEY", "CONSTRAINT"):
                cols.add(mm.group(1))
        tables[name] = cols
    return tables


def test_sql_schema_matches_orm_models():
    sql = _sql_columns()
    orm = {t.name: {c.name for c in t.columns} for t in m.Base.metadata.sorted_tables}
    assert set(sql) == set(orm)
    for table, cols in orm.items():
        assert sql[table] == cols, (table, sql[table] ^ cols)
