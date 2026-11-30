"""Write-only logs in the database: e-mails sent (email_logs) and admin / security actions (audit_logs).
Logging never breaks the request that triggered it."""
from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.database import session_scope, utcnow
from backend.db.models import AuditLog, EmailLog

logger = logging.getLogger(__name__)


def record_email(kind: str, to: str, subject: str, *, status: str, error: Optional[str] = None,
                 scan_pk: Optional[int] = None, user_id: Optional[int] = None, cc: Optional[list[str]] = None,
                 attachments: Optional[list[dict]] = None) -> None:
    provider = settings.email_provider.lower()
    try:
        with session_scope() as db:
            db.add(EmailLog(email_type=kind, to_email=to[:254], subject=subject[:255], status=status,
                            error_message=(error or "")[:1000] or None, scan_id=scan_pk, user_id=user_id,
                            cc_emails=cc or None, attachments=attachments or None, attempts=1,
                            provider=provider if provider in ("smtp", "sendgrid", "none") else "none",
                            sent_at=utcnow() if status == "sent" else None))
    except Exception:  # pragma: no cover - logging must not fail the caller
        logger.exception("Could not record e-mail log")


def audit(db: Session, action: str, entity_type: str, entity_id: Any = None, *, actor_id: Optional[int] = None,
          old: Optional[dict] = None, new: Optional[dict] = None, ip: Optional[str] = None,
          user_agent: Optional[str] = None) -> None:
    db.add(AuditLog(actor_user_id=actor_id, action=action[:60], entity_type=entity_type,
                    entity_id=None if entity_id is None else str(entity_id)[:64], old_values=old, new_values=new,
                    ip_address=ip, user_agent=(user_agent or "")[:512] or None))
