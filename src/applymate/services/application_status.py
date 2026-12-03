"""Shared terminal application-state transitions."""

from __future__ import annotations

from sqlalchemy.orm import Session

from applymate.models import Application, ApplicationStatus
from applymate.services.activity import log_event
from applymate.services.hashes import utcnow
from applymate.services.reminders import _cancel_pending
from applymate.services.scheduler import remove_call_retry_job, remove_reminder_job


def mark_applied(db: Session, application_id: int, source: str) -> Application:
    application = db.get(Application, application_id)
    if application is None:
        from fastapi import HTTPException, status

        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Application {application_id} not found")
    application.status = ApplicationStatus.applied.value
    application.status_source = source
    application.applied_at = utcnow()
    cancelled_ids = _cancel_pending(db, application, "application marked applied")
    log_event(
        db,
        student_id=application.student_id,
        application_id=application.id,
        event_type="application.applied",
        details={"status_source": source},
    )
    db.commit()
    remove_call_retry_job(application.id)
    for reminder_id in cancelled_ids:
        remove_reminder_job(reminder_id)
    db.refresh(application)
    return application


def mark_not_interested(db: Session, application_id: int, source: str) -> Application:
    application = db.get(Application, application_id)
    if application is None:
        from fastapi import HTTPException, status

        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Application {application_id} not found")
    application.status = ApplicationStatus.not_interested.value
    application.status_source = source
    cancelled_ids = _cancel_pending(
        db, application, "application marked not interested"
    )
    log_event(
        db,
        student_id=application.student_id,
        application_id=application.id,
        event_type="application.not_interested",
        details={"status_source": source},
    )
    db.commit()
    remove_call_retry_job(application.id)
    for reminder_id in cancelled_ids:
        remove_reminder_job(reminder_id)
    db.refresh(application)
    return application
