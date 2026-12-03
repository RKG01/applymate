from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from applymate.config import get_settings
from applymate.database import get_db
from applymate.models import Application, Reminder, ReminderStatus
from applymate.schemas import CallRecordOut, ReminderOut
from applymate.services.activity import log_event
from applymate.services.hashes import utcnow
from applymate.services.reminders import (
    fire_next_reminder,
    recompute_opportunity_reminders,
)
from applymate.services.voice_calls import attempt_call
from applymate.services.gmail import import_sample_gmail

router = APIRouter(prefix="/demo", tags=["demo"])


def _require_demo_mode() -> None:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=403, detail="Demo endpoints require DEMO_MODE=true")


@router.post("/reminders/{application_id}/fire-now", response_model=ReminderOut)
def fire_now(application_id: int, db: Session = Depends(get_db)) -> Reminder:
    _require_demo_mode()
    if db.get(Application, application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    reminder = fire_next_reminder(db, application_id)
    if reminder is None:
        existing = list(
            db.scalars(
                select(Reminder)
                .where(Reminder.application_id == application_id)
                .order_by(Reminder.scheduled_at, Reminder.id)
            ).all()
        )
        pending_call = any(
            row.status == ReminderStatus.pending_call.value for row in existing
        )
        if pending_call:
            detail = (
                "No pending notification reminder; a call retry is already scheduled. "
                "Use the call demo endpoint to place a demo call now."
            )
        elif not existing:
            detail = "No reminders have been created for this application."
        else:
            counts: dict[str, int] = {}
            for row in existing:
                counts[row.status] = counts.get(row.status, 0) + 1
            summary = ", ".join(
                f"{status}={count}" for status, count in sorted(counts.items())
            )
            detail = (
                "No pending reminder to fire; the scheduler or an earlier request "
                f"may already have processed them ({summary})."
            )
        raise HTTPException(status_code=409, detail=detail)
    return reminder


@router.post("/applications/{application_id}/set-deadline-in/{minutes}")
def set_deadline_in(
    application_id: int,
    minutes: int,
    db: Session = Depends(get_db),
) -> dict:
    _require_demo_mode()
    if minutes < 1:
        raise HTTPException(status_code=422, detail="minutes must be at least 1")
    application = db.get(Application, application_id)
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    deadline = utcnow() + timedelta(minutes=minutes)
    application.opportunity.deadline = deadline
    application.opportunity.reminders_stale = True
    log_event(
        db,
        student_id=application.student_id,
        application_id=application.id,
        event_type="demo.deadline_changed",
        details={"minutes": minutes},
    )
    db.commit()
    recompute_opportunity_reminders(db, application.opportunity_id)
    reminders = (
        db.query(Reminder)
        .filter(Reminder.application_id == application.id, Reminder.status == "pending")
        .order_by(Reminder.scheduled_at)
        .all()
    )
    return {
        "application_id": application.id,
        "deadline": deadline,
        "reminder_ids": [reminder.id for reminder in reminders],
    }


@router.post("/calls/{application_id}/call-now", response_model=CallRecordOut)
def call_now(application_id: int, db: Session = Depends(get_db)):
    _require_demo_mode()
    result = attempt_call(db, application_id, demo=True)
    if result.call_record is not None:
        return result.call_record
    raise HTTPException(
        status_code=409,
        detail=result.reason or "Call could not be initiated",
    )


@router.post("/gmail/import-sample")
def gmail_import_sample(
    student_id: int,
    db: Session = Depends(get_db),
) -> dict:
    _require_demo_mode()
    return import_sample_gmail(db, student_id)
