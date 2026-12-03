"""Reminder lifecycle: create, schedule, validate, deliver, and expire."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from applymate.config import get_settings
from applymate.models import (
    Application,
    ApplicationStatus,
    EligibilityResult,
    Opportunity,
    Reminder,
    ReminderStatus,
)
from applymate.services.activity import log_event
from applymate.services.hashes import utcnow
from applymate.services.notifiers import ChannelResult, get_notifiers
from applymate.services.scheduler import (
    remove_call_retry_job,
    remove_reminder_job,
    schedule_reminder,
)

logger = logging.getLogger(__name__)
TERMINAL_APPLICATION_STATUSES = {
    ApplicationStatus.applied.value,
    ApplicationStatus.not_interested.value,
    ApplicationStatus.expired.value,
}
ACTIVE_REMINDER_STATUSES = {
    ReminderStatus.pending.value,
    ReminderStatus.pending_call.value,
}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _cancel_pending(db: Session, application: Application, reason: str) -> list[int]:
    rows = db.scalars(
        select(Reminder).where(
            Reminder.application_id == application.id,
            Reminder.status.in_(ACTIVE_REMINDER_STATUSES),
        )
    ).all()
    for reminder in rows:
        reminder.status = ReminderStatus.cancelled.value
        reminder.skip_reason = reason
        log_event(
            db,
            student_id=application.student_id,
            application_id=application.id,
            event_type="reminder.cancelled",
            details={"reminder_id": reminder.id, "reason": reason},
        )
    return [reminder.id for reminder in rows]


def _upsert_reminder(
    db: Session,
    application: Application,
    *,
    reminder_type: str,
    offset_hours: int,
    scheduled_at: datetime,
    deadline: datetime,
) -> Reminder | None:
    row = db.scalar(
        select(Reminder).where(
            Reminder.application_id == application.id,
            Reminder.type == reminder_type,
            Reminder.offset_hours == offset_hours,
        )
    )
    if row and row.status in {
        ReminderStatus.sent.value,
        ReminderStatus.pending_call.value,
    }:
        return None
    if (
        row
        and reminder_type == "call"
        and row.status == ReminderStatus.skipped.value
        and row.deadline_snapshot is not None
        and _utc(row.deadline_snapshot) == _utc(deadline)
    ):
        return None
    if row is None:
        row = Reminder(
            application_id=application.id,
            type=reminder_type,
            offset_hours=offset_hours,
            scheduled_at=scheduled_at,
            deadline_snapshot=deadline,
            status=ReminderStatus.pending.value,
        )
        db.add(row)
        db.flush()
        log_event(
            db,
            student_id=application.student_id,
            application_id=application.id,
            event_type="reminder.created",
            details={
                "reminder_id": row.id,
                "type": reminder_type,
                "offset_hours": offset_hours,
            },
        )
        return row
    was_rescheduled = (
        row.status != ReminderStatus.pending.value
        or row.scheduled_at != scheduled_at
        or row.deadline_snapshot is None
        or _utc(row.deadline_snapshot) != deadline
    )
    row.scheduled_at = scheduled_at
    row.deadline_snapshot = deadline
    row.status = ReminderStatus.pending.value
    row.skip_reason = None
    row.channel_results = {}
    if was_rescheduled:
        log_event(
            db,
            student_id=application.student_id,
            application_id=application.id,
            event_type="reminder.rescheduled",
            details={
                "reminder_id": row.id,
                "type": reminder_type,
                "offset_hours": offset_hours,
            },
        )
    return row


def recompute_application_reminders(
    db: Session,
    application_id: int,
    *,
    now: datetime | None = None,
) -> list[Reminder]:
    application = db.get(Application, application_id)
    if application is None:
        return []
    opportunity = db.get(Opportunity, application.opportunity_id)
    student = application.student
    settings = get_settings()

    if (
        opportunity is None
        or opportunity.deadline is None
        or application.eligibility_result
        not in {EligibilityResult.eligible.value, EligibilityResult.potentially_eligible.value}
        or application.status in TERMINAL_APPLICATION_STATUSES
        or not student.reminders_enabled
    ):
        cancelled_ids = _cancel_pending(
            db, application, "application is not reminder-eligible"
        )
        db.commit()
        remove_call_retry_job(application.id)
        for reminder_id in cancelled_ids:
            remove_reminder_job(reminder_id)
        return []

    current_time = _utc(now or utcnow())
    deadline = _utc(opportunity.deadline)
    if deadline <= current_time:
        cancelled_ids = _cancel_pending(db, application, "deadline has passed")
        db.commit()
        remove_call_retry_job(application.id)
        for reminder_id in cancelled_ids:
            remove_reminder_job(reminder_id)
        return []

    remaining = (deadline - current_time).total_seconds() / 3600
    notify_offsets = settings.notify_hours_before
    call_offset = settings.reminder_call_offset_hours
    plan: list[tuple[str, int, datetime]] = []
    if 0 < remaining < call_offset:
        plan.append(("notification", -1, current_time))
    else:
        for offset in notify_offsets:
            scheduled_at = deadline - timedelta(hours=offset)
            if scheduled_at <= current_time:
                continue
            plan.append(("notification", offset, scheduled_at))
        call_at = deadline - timedelta(hours=call_offset)
        if call_at > current_time:
            plan.append(("call", call_offset, call_at))

    desired_keys = {(kind, offset) for kind, offset, _ in plan}
    existing_pending = db.scalars(
        select(Reminder).where(
            Reminder.application_id == application.id,
            Reminder.status.in_(ACTIVE_REMINDER_STATUSES),
        )
    ).all()
    cancelled_job_ids: list[int] = []
    remove_retry_job = False
    for reminder in existing_pending:
        deadline_changed = (
            reminder.deadline_snapshot is None
            or _utc(reminder.deadline_snapshot) != deadline
        )
        no_longer_scheduled = (reminder.type, reminder.offset_hours) not in desired_keys
        if deadline_changed or no_longer_scheduled:
            reason = "deadline changed" if deadline_changed else "reminder no longer scheduled"
            reminder.status = ReminderStatus.cancelled.value
            reminder.skip_reason = reason
            cancelled_job_ids.append(reminder.id)
            remove_retry_job = remove_retry_job or deadline_changed or reminder.type == "call"
            log_event(
                db,
                student_id=application.student_id,
                application_id=application.id,
                event_type="reminder.cancelled",
                details={"reminder_id": reminder.id, "reason": reason},
            )

    created: list[Reminder] = []
    for reminder_type, offset, scheduled_at in plan:
        row = _upsert_reminder(
            db,
            application,
            reminder_type=reminder_type,
            offset_hours=offset,
            scheduled_at=scheduled_at,
            deadline=deadline,
        )
        if row:
            created.append(row)

    db.commit()
    if remove_retry_job:
            remove_call_retry_job(application.id)
    for reminder_id in cancelled_job_ids:
            remove_reminder_job(reminder_id)
    for reminder in created:
        schedule_reminder(reminder)
    return created


def recompute_opportunity_reminders(db: Session, opportunity_id: int) -> None:
    opportunity = db.get(Opportunity, opportunity_id)
    if opportunity is None:
        return
    applications = db.scalars(
        select(Application).where(Application.opportunity_id == opportunity_id)
    ).all()
    for application in applications:
        recompute_application_reminders(db, application.id)
    opportunity.reminders_stale = False
    db.commit()


def _skip(db: Session, reminder: Reminder, application: Application, reason: str) -> Reminder:
    reminder.status = ReminderStatus.skipped.value
    reminder.skip_reason = reason
    remove_reminder_job(reminder.id)
    log_event(
        db,
        student_id=application.student_id,
        application_id=application.id,
        event_type="reminder.skipped",
        details={"reminder_id": reminder.id, "reason": reason},
    )
    db.commit()
    return reminder


def _time_remaining(deadline: datetime, now: datetime) -> str:
    total_minutes = max(0, int((_utc(deadline) - _utc(now)).total_seconds() // 60))
    days, minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _channel_result(
    *,
    enabled: bool,
    notifier,
    student,
    subject: str,
    body: str,
    channel: str,
) -> dict[str, str]:
    if not enabled:
        if not notifier.is_configured:
            logger.warning("%s reminders disabled and transport is not configured", channel)
            return {"status": "not_configured"}
        return {"status": "disabled"}
    try:
        result: ChannelResult = notifier.send(student, subject, body)
        if result.status == "not_configured":
            logger.warning("%s reminders enabled but credentials are not configured", channel)
        return {"status": result.status, **({"detail": result.detail} if result.detail else {})}
    except Exception as exc:
        logger.warning("%s reminder failed (%s)", channel, type(exc).__name__)
        return {"status": "failed", "detail": type(exc).__name__}


def execute_reminder(
    db: Session,
    reminder_id: int,
    *,
    now: datetime | None = None,
) -> Reminder | None:
    reminder = db.get(Reminder, reminder_id)
    if reminder is None:
        return None
    application = db.get(Application, reminder.application_id)
    if application is None:
        reminder.status = ReminderStatus.skipped.value
        reminder.skip_reason = "application missing"
        db.commit()
        return reminder
    opportunity = db.get(Opportunity, application.opportunity_id)
    student = application.student
    current_time = _utc(now or utcnow())

    if reminder.status == ReminderStatus.sent.value:
        return _skip(db, reminder, application, "already sent")
    if reminder.status != ReminderStatus.pending.value:
        return reminder
    if application.status in TERMINAL_APPLICATION_STATUSES:
        return _skip(db, reminder, application, f"application status is {application.status}")
    if opportunity is None or opportunity.deadline is None:
        return _skip(db, reminder, application, "opportunity deadline missing")
    if reminder.deadline_snapshot is None or _utc(reminder.deadline_snapshot) != _utc(
        opportunity.deadline
    ):
        return _skip(db, reminder, application, "deadline changed")
    if not student.reminders_enabled:
        return _skip(db, reminder, application, "student reminders disabled")
    if application.eligibility_result == EligibilityResult.not_eligible.value:
        return _skip(db, reminder, application, "student is not eligible")
    if _utc(opportunity.deadline) <= current_time:
        return _skip(db, reminder, application, "deadline has passed")

    if reminder.type == "call":
        from applymate.services.voice_calls import handle_call_reminder

        return handle_call_reminder(db, reminder.id, now=current_time)

    subject = f"ApplyMate reminder: {opportunity.company} — {opportunity.role}"
    apply_link = opportunity.application_url or "See the opportunity details in ApplyMate."
    body = (
        f"{opportunity.company} — {opportunity.role}\n"
        f"Time remaining: {_time_remaining(opportunity.deadline, current_time)}\n"
        f"Application link: {apply_link}\n\n"
        f"Reply \"applied {opportunity.company}\" to stop reminders."
    )
    settings = get_settings()
    email_notifier, whatsapp_notifier = get_notifiers()
    results = {
        "email": _channel_result(
            enabled=settings.notify_email_enabled,
            notifier=email_notifier,
            student=student,
            subject=subject,
            body=body,
            channel="email",
        ),
        "whatsapp": _channel_result(
            enabled=settings.notify_whatsapp_enabled,
            notifier=whatsapp_notifier,
            student=student,
            subject=subject,
            body=body,
            channel="WhatsApp",
        ),
    }
    reminder.channel_results = results
    reminder.status = (
        ReminderStatus.sent.value
        if any(result["status"] == "sent" for result in results.values())
        else ReminderStatus.failed.value
    )
    reminder.skip_reason = None
    remove_reminder_job(reminder.id)
    log_event(
        db,
        student_id=student.id,
        application_id=application.id,
        event_type="reminder.executed",
        details={
            "reminder_id": reminder.id,
            "channels": {key: value["status"] for key, value in results.items()},
        },
    )
    db.commit()
    return reminder


def expire_applications(db: Session, *, now: datetime | None = None) -> int:
    current_time = _utc(now or utcnow())
    rows = db.scalars(
        select(Application)
        .join(Opportunity, Opportunity.id == Application.opportunity_id)
        .where(
            Application.status.not_in(tuple(TERMINAL_APPLICATION_STATUSES)),
            Opportunity.deadline.is_not(None),
        )
    ).all()
    expired = 0
    cancelled_reminder_ids: list[int] = []
    expired_application_ids: list[int] = []
    for application in rows:
        opportunity = application.opportunity
        if opportunity.deadline and _utc(opportunity.deadline) <= current_time:
            application.status = ApplicationStatus.expired.value
            cancelled_reminder_ids.extend(
                _cancel_pending(db, application, "application expired")
            )
            expired_application_ids.append(application.id)
            log_event(
                db,
                student_id=application.student_id,
                application_id=application.id,
                event_type="application.expired",
                details={"opportunity_id": opportunity.id},
            )
            expired += 1
    db.commit()
    for application_id in expired_application_ids:
        remove_call_retry_job(application_id)
    for reminder_id in cancelled_reminder_ids:
        remove_reminder_job(reminder_id)
    return expired


def fire_next_reminder(db: Session, application_id: int) -> Reminder | None:
    reminder = db.scalar(
        select(Reminder)
        .where(
            Reminder.application_id == application_id,
            Reminder.status == ReminderStatus.pending.value,
        )
        .order_by(Reminder.scheduled_at, Reminder.id)
    )
    if reminder is None:
        return None
    remove_reminder_job(reminder.id)
    return execute_reminder(db, reminder.id, now=utcnow())
