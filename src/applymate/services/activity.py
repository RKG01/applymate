from typing import Any, Optional

from sqlalchemy.orm import Session

from applymate.models import ActivityLog


def redact(details: dict[str, Any]) -> dict[str, Any]:
    """Never persist full phone numbers or email bodies in activity logs."""
    out: dict[str, Any] = {}
    for key, value in details.items():
        lowered = key.lower()
        if lowered in {"phone", "from", "to", "whatsapp"} and isinstance(value, str) and len(value) > 4:
            out[key] = f"***{value[-4:]}"
        elif lowered in {"body", "email_body", "text"} and isinstance(value, str):
            out[key] = f"<{len(value)} chars>"
        else:
            out[key] = value
    return out


def log_event(
    db: Session,
    *,
    student_id: int,
    event_type: str,
    details: Optional[dict[str, Any]] = None,
    application_id: Optional[int] = None,
) -> ActivityLog:
    row = ActivityLog(
        student_id=student_id,
        application_id=application_id,
        event_type=event_type,
        details=redact(details or {}),
    )
    db.add(row)
    db.flush()
    return row
