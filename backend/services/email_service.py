"""Report e-mail delivery (SMTP or SendGrid). Credentials come only from environment variables."""
from __future__ import annotations

import asyncio
import base64
import html
import io
import logging
import smtplib
import ssl
import zipfile
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Optional

import httpx

from backend.config import settings
from backend.utils.branding import engine_for_stem, engine_name, engine_slug, scrub_bytes

logger = logging.getLogger(__name__)

SUBJECT = "AODA Shield – Website Accessibility Audit Report"
MARKDOWN_ZIP_NAME = "accessibility_reports_markdown.zip"


@dataclass
class Attachment:
    filename: str
    data: bytes
    maintype: str
    subtype: str

    @property
    def mime(self) -> str:
        return f"{self.maintype}/{self.subtype}"


class EmailNotConfiguredError(RuntimeError):
    pass


class EmailSendError(RuntimeError):
    pass


@dataclass
class ReportEmail:
    to: str
    cc: list[str]
    website_name: str
    website_url: str
    completed_at: str
    summary_lines: list[str]
    pdf_path: Path
    reused: bool = False
    user_name: str = ""
    markdown_path: Optional[Path] = None  # consolidated_report.md
    engine_reports: list[Path] = field(default_factory=list)  # engine_reports/<engine>.md (one per tool)

    def attachment_lines(self) -> list[str]:
        lines = ["Consolidated report (PDF)"]
        # TEMPORARILY DISABLED: only the consolidated PDF is e-mailed for now.
        # Uncomment to list the Markdown attachments again (see build_attachments).
        # if self.markdown_path:
        #     lines.append("Consolidated report (Markdown)")
        # if self.engine_reports:
        #     lines.append(f"Individual engine reports (Markdown, {len(self.engine_reports)}): "
        #                  + ", ".join(engine_name(engine_for_stem(p.stem) or p.stem) for p in self.engine_reports))
        return lines

    def _greeting(self) -> str:
        return f"Hello {self.user_name}," if self.user_name else "Hello,"

    def text_body(self) -> str:
        lines = [
            self._greeting(),
            "",
            "Your AODA Shield website accessibility audit report is attached.",
            "",
            f"Website name: {self.website_name}",
            f"Website URL: {self.website_url}",
            f"Scan completed: {self.completed_at}",
        ]
        if self.reused:
            lines.append("(This is the most recent report for this website, generated within the report validity period.)")
        lines += ["", "Summary:"] + [f"  - {s}" for s in self.summary_lines]
        lines += ["", "Attachments:"] + [f"  - {a}" for a in self.attachment_lines()]
        lines += ["", "The attached PDF contains the detailed findings, WCAG mapping and remediation recommendations.",
                  "Automated testing does not detect every accessibility barrier; manual review is recommended.", "",
                  "— AODA Shield"]
        return "\n".join(lines)

    def html_body(self) -> str:
        e = html.escape
        items = "".join(f"<li>{e(s)}</li>" for s in self.summary_lines)
        reused = ("<p><em>This is the most recent report for this website, generated within the report validity "
                  "period.</em></p>") if self.reused else ""
        return f"""<html><body style="font-family:Arial,sans-serif;color:#1d2433;line-height:1.5">
<div style="border-top:4px solid #f68b1f;padding-top:8px"></div>
<h2 style="color:#015181">AODA Shield – Website Accessibility Audit Report</h2>
<p>{e(self._greeting())}</p>
<p>Your website accessibility audit report is attached.</p>
<table style="border-collapse:collapse">
<tr><td style="padding:4px 12px 4px 0"><b>Website name</b></td><td>{e(self.website_name)}</td></tr>
<tr><td style="padding:4px 12px 4px 0"><b>Website URL</b></td><td>{e(self.website_url)}</td></tr>
<tr><td style="padding:4px 12px 4px 0"><b>Scan completed</b></td><td>{e(self.completed_at)}</td></tr>
</table>{reused}
<h3>Summary</h3><ul>{items}</ul>
<h3>Attachments</h3><ul>{"".join(f"<li>{e(a)}</li>" for a in self.attachment_lines())}</ul>
<p>The attached PDF contains the detailed findings, WCAG mapping and remediation recommendations.
Automated testing does not detect every accessibility barrier; manual review is recommended.</p>
<p style="color:#5b6475">— AODA Shield by {e(settings.brand_company_name)}</p></body></html>"""


def _sender() -> str:
    if not settings.email_from:
        raise EmailNotConfiguredError("EMAIL_FROM is not configured")
    return settings.email_from


def build_attachments(mail: ReportEmail) -> list[Attachment]:
    """Currently: consolidated PDF only (Markdown attachments temporarily disabled below).

    Original behaviour: PDF + consolidated Markdown + one Markdown report per engine.

    If the files together exceed EMAIL_MAX_ATTACHMENTS_MB, the Markdown files are sent as one zip
    (Markdown compresses ~10x) so the e-mail stays within provider size limits. The PDF is always a
    separate attachment."""
    pdf = Attachment("consolidated_report.pdf", mail.pdf_path.read_bytes(), "application", "pdf")
    # TEMPORARILY DISABLED: only the consolidated PDF is e-mailed for now.
    # Uncomment the block below (and remove `return [pdf]`) to attach the Markdown reports again.
    return [pdf]
    # md_files: list[tuple[str, bytes]] = []
    # if mail.markdown_path and mail.markdown_path.is_file():
    #     md_files.append(("consolidated_report.md", scrub_bytes(mail.markdown_path.read_bytes())))
    # for path in mail.engine_reports:
    #     if path.is_file():
    #         md_files.append((f"{engine_slug(engine_for_stem(path.stem) or path.stem)}_report.md",
    #                          scrub_bytes(path.read_bytes())))
    #     else:
    #         logger.warning("Engine report missing, not attached: %s", path.name)

    # total = len(pdf.data) + sum(len(d) for _, d in md_files)
    # limit = settings.email_max_attachments_mb * 1024 * 1024
    # if md_files and total > limit:
    #     buf = io.BytesIO()
    #     with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    #         for name, data in md_files:
    #             zf.writestr(name, data)
    #     logger.info("Attachments %.1f MB exceed %d MB – Markdown reports sent as %s",
    #                 total / 1048576, settings.email_max_attachments_mb, MARKDOWN_ZIP_NAME)
    #     return [pdf, Attachment(MARKDOWN_ZIP_NAME, buf.getvalue(), "application", "zip")]
    # return [pdf] + [Attachment(name, data, "text", "markdown") for name, data in md_files]


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str
    cc: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)


def _send_smtp_sync(out: OutgoingEmail) -> None:
    if not settings.smtp_host:
        raise EmailNotConfiguredError("SMTP_HOST is not configured")
    msg = EmailMessage()
    msg["Subject"] = out.subject
    msg["From"] = formataddr((settings.email_from_name, _sender()))
    msg["To"] = out.to
    if out.cc:
        msg["Cc"] = ", ".join(out.cc)
    msg["Message-ID"] = make_msgid(domain=_sender().split("@")[-1])
    msg.set_content(out.text)
    msg.add_alternative(out.html, subtype="html")
    for att in out.attachments:
        if att.maintype == "text":
            msg.add_attachment(att.data.decode("utf-8", errors="replace"), subtype=att.subtype,
                               filename=att.filename)
        else:
            msg.add_attachment(att.data, maintype=att.maintype, subtype=att.subtype, filename=att.filename)
    recipients = [out.to, *out.cc]
    context = ssl.create_default_context()
    if settings.smtp_use_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port,
                                                timeout=settings.smtp_timeout_seconds, context=context)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds)
    try:
        server.ehlo()
        if settings.smtp_use_tls and not settings.smtp_use_ssl:
            server.starttls(context=context)
            server.ehlo()
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password)
        server.send_message(msg, to_addrs=recipients)
    finally:
        try:
            server.quit()
        except Exception:
            pass


async def _send_sendgrid(out: OutgoingEmail, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
    if not settings.sendgrid_api_key:
        raise EmailNotConfiguredError("SENDGRID_API_KEY is not configured")
    personalization: dict = {"to": [{"email": out.to}]}
    if out.cc:
        personalization["cc"] = [{"email": c} for c in out.cc]
    payload = {
        "personalizations": [personalization],
        "from": {"email": _sender(), "name": settings.email_from_name},
        "subject": out.subject,
        "content": [{"type": "text/plain", "value": out.text}, {"type": "text/html", "value": out.html}],
    }
    if out.attachments:
        payload["attachments"] = [{"content": base64.b64encode(att.data).decode(), "type": att.mime,
                                   "filename": att.filename, "disposition": "attachment"} for att in out.attachments]
    async with httpx.AsyncClient(timeout=60, transport=transport) as client:
        resp = await client.post("https://api.sendgrid.com/v3/mail/send", json=payload,
                                 headers={"Authorization": f"Bearer {settings.sendgrid_api_key}"})
    if resp.status_code >= 300:
        raise EmailSendError(f"SendGrid returned HTTP {resp.status_code}: {resp.text[:300]}")


async def send_email(out: OutgoingEmail) -> None:
    """Send any e-mail. Raises EmailNotConfiguredError / EmailSendError on failure."""
    provider = settings.email_provider.lower()
    if provider == "none":
        raise EmailNotConfiguredError("Email delivery is disabled (EMAIL_PROVIDER=none)")
    try:
        if provider == "smtp":
            await asyncio.to_thread(_send_smtp_sync, out)
        elif provider == "sendgrid":
            await _send_sendgrid(out)
        else:
            raise EmailNotConfiguredError(f"Unknown EMAIL_PROVIDER '{settings.email_provider}'")
    except (EmailNotConfiguredError, EmailSendError):
        raise
    except (smtplib.SMTPException, OSError, httpx.HTTPError) as exc:
        raise EmailSendError(f"{exc.__class__.__name__}: {exc}") from exc


async def send_report_email(mail: ReportEmail) -> None:
    """Send the report files (PDF + consolidated .md + engine .md files)."""
    if not mail.pdf_path.exists():
        raise EmailSendError(f"PDF not found: {mail.pdf_path}")
    await send_email(OutgoingEmail(to=mail.to, cc=list(mail.cc), subject=SUBJECT, text=mail.text_body(),
                                   html=mail.html_body(), attachments=build_attachments(mail)))
    logger.info("Report e-mailed to %s (cc: %s) with %d engine report(s)", mail.to, ", ".join(mail.cc) or "none",
                len(mail.engine_reports))


VERIFY_SUBJECT = "AODA Shield – Verify your email to view your accessibility report"
LOGIN_SUBJECT = "AODA Shield – Your sign-in link"


async def send_verification_email(to: str, link: str, *, user_name: str = "", website_url: str = "",
                                  hours: int = 24, login: bool = False) -> None:
    """E-mail a verification / sign-in link. The link opens the reports dashboard."""
    e = html.escape
    greeting = f"Hello {user_name}," if user_name else "Hello,"
    if login:
        purpose = "Use the link below to sign in to your AODA Shield reports dashboard."
        subject = LOGIN_SUBJECT
    else:
        purpose = ("Please verify your email address to view and download the detailed accessibility report"
                   + (f" for {website_url}." if website_url else "."))
        subject = VERIFY_SUBJECT
    text = "\n".join([greeting, "", purpose, "", link, "",
                      f"This link expires in {hours} hours and can be used once.",
                      "If you did not request this, you can ignore this email.", "", "— AODA Shield"])
    body = f"""<html><body style="font-family:Arial,sans-serif;color:#1d2433;line-height:1.5">
<div style="border-top:4px solid #f68b1f;padding-top:8px"></div>
<h2 style="color:#015181">{e(subject.split(" – ", 1)[-1])}</h2>
<p>{e(greeting)}</p><p>{e(purpose)}</p>
<p><a href="{e(link)}" style="display:inline-block;background:#015181;color:#ffffff;padding:12px 22px;border-radius:8px;
text-decoration:none;font-weight:bold">{"Sign in" if login else "Verify email and open my report"}</a></p>
<p style="font-size:13px;color:#5b6475">Or copy this link into your browser:<br>{e(link)}</p>
<p style="font-size:13px;color:#5b6475">This link expires in {hours} hours and can be used once.
If you did not request this, you can ignore this email.</p>
<p style="color:#5b6475">— AODA Shield by {e(settings.brand_company_name)}</p></body></html>"""
    await send_email(OutgoingEmail(to=to, subject=subject, text=text, html=body))
    logger.info("%s link e-mailed to %s", "Sign-in" if login else "Verification", to)


RESET_SUBJECT = "AODA Shield – Reset your password"
INVITE_SUBJECT = "AODA Shield – You have been invited"


async def _send_link_email(to: str, subject: str, greeting: str, purpose: str, button: str, link: str,
                           hours: int) -> None:
    e = html.escape
    text = "\n".join([greeting, "", purpose, "", link, "",
                      f"This link expires in {hours} hours and can be used once.",
                      "If you did not expect this email, you can ignore it.", "", "— AODA Shield"])
    body = f"""<html><body style="font-family:Arial,sans-serif;color:#1d2433;line-height:1.5">
<div style="border-top:4px solid #f68b1f;padding-top:8px"></div>
<h2 style="color:#015181">{e(subject.split(" – ", 1)[-1])}</h2>
<p>{e(greeting)}</p><p>{e(purpose)}</p>
<p><a href="{e(link)}" style="display:inline-block;background:#015181;color:#ffffff;padding:12px 22px;border-radius:8px;
text-decoration:none;font-weight:bold">{e(button)}</a></p>
<p style="font-size:13px;color:#5b6475">Or copy this link into your browser:<br>{e(link)}</p>
<p style="font-size:13px;color:#5b6475">This link expires in {hours} hours and can be used once.
If you did not expect this email, you can ignore it.</p>
<p style="color:#5b6475">— AODA Shield by {e(settings.brand_company_name)}</p></body></html>"""
    await send_email(OutgoingEmail(to=to, subject=subject, text=text, html=body))


async def send_password_reset_email(to: str, link: str, *, user_name: str = "", hours: int = 2) -> None:
    await _send_link_email(to, RESET_SUBJECT, f"Hello {user_name}," if user_name else "Hello,",
                           "We received a request to reset the password of your AODA Shield account.",
                           "Choose a new password", link, hours)
    logger.info("Password-reset link e-mailed to %s", to)


async def send_invite_email(to: str, link: str, *, user_name: str = "", role: str = "user", hours: int = 72) -> None:
    what = "a super admin" if role == "super_admin" else "a user"
    await _send_link_email(to, INVITE_SUBJECT, f"Hello {user_name}," if user_name else "Hello,",
                           f"An AODA Shield account has been created for you as {what}. "
                           "Set your password to sign in.", "Set my password", link, hours)
    logger.info("Invitation e-mailed to %s", to)
