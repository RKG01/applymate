"""Persistent APScheduler integration for reminders and expiry checks."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url

from applymate.config import get_settings
from applymate.database import SessionLocal, configure_sqlite_engine
from applymate.models import Opportunity, Reminder, ReminderStatus

settings = get_settings()


def _jobstore_url(database_url: str) -> str:
    parsed = make_url(database_url)
    if parsed.get_backend_name() != "sqlite":
        return database_url

    database = parsed.database
    if not database or database == ":memory:" or database.startswith("file:"):
        jobstore_path = Path("applymate_jobs.sqlite3")
    else:
        jobstore_path = Path(database).with_name("applymate_jobs.sqlite3")
    return URL.create("sqlite", database=jobstore_path.as_posix()).render_as_string(
        hide_password=False
    )


def _jobstore(url: str) -> SQLAlchemyJobStore:
    parsed = make_url(url)
    connect_args = (
        {"check_same_thread": False, "timeout": 15}
        if parsed.get_backend_name() == "sqlite"
        else {}
    )
    jobstore_engine = create_engine(url, connect_args=connect_args)
    configure_sqlite_engine(jobstore_engine)
    return SQLAlchemyJobStore(engine=jobstore_engine)


scheduler = BackgroundScheduler(
    timezone=timezone.utc,
    jobstores={"default": _jobstore(_jobstore_url(settings.database_url))},
)


def reminder_job_id(reminder_id: int) -> str:
    return f"applymate-reminder-{reminder_id}"


def call_retry_job_id(application_id: int) -> str:
    return f"applymate-call-retry-{application_id}"


def schedule_call_attempt(application_id: int, deadline: datetime, run_at: datetime) -> bool:
    if not scheduler.running:
        return False
    scheduler.add_job(
        run_call_retry_job,
        trigger="date",
        run_date=run_at,
        args=[application_id, deadline.isoformat()],
        id=call_retry_job_id(application_id),
        replace_existing=True,
        misfire_grace_time=24 * 60 * 60,
    )
    return True


def remove_call_retry_job(application_id: int) -> None:
    if not scheduler.running:
        return
    try:
        scheduler.remove_job(call_retry_job_id(application_id))
    except JobLookupError:
        return


def run_call_retry_job(application_id: int, deadline_snapshot: str) -> None:
    from applymate.services.voice_calls import run_scheduled_call_attempt

    with SessionLocal() as db:
        run_scheduled_call_attempt(
            db,
            application_id,
            datetime.fromisoformat(deadline_snapshot),
        )


def schedule_reminder(reminder: Reminder) -> None:
    if not scheduler.running:
        return
    scheduler.add_job(
        run_reminder_job,
        trigger="date",
        run_date=reminder.scheduled_at,
        args=[reminder.id],
        id=reminder_job_id(reminder.id),
        replace_existing=True,
        misfire_grace_time=24 * 60 * 60,
    )


def remove_reminder_job(reminder_id: int) -> None:
    if not scheduler.running:
        return
    try:
        scheduler.remove_job(reminder_job_id(reminder_id))
    except JobLookupError:
        return


def run_reminder_job(reminder_id: int) -> None:
    from applymate.services.reminders import execute_reminder

    with SessionLocal() as db:
        execute_reminder(db, reminder_id)


def run_expiry_job() -> None:
    from applymate.services.reminders import expire_applications

    with SessionLocal() as db:
        expire_applications(db)


def reconcile_reminder_jobs() -> None:
    with SessionLocal() as db:
        stale_opportunities = db.query(Opportunity.id).filter(Opportunity.reminders_stale.is_(True)).all()
        if stale_opportunities:
            from applymate.services.reminders import recompute_opportunity_reminders

            for (opportunity_id,) in stale_opportunities:
                recompute_opportunity_reminders(db, opportunity_id)

        pending = list(
            db.query(Reminder)
            .filter(Reminder.status == ReminderStatus.pending.value)
            .order_by(Reminder.scheduled_at)
            .all()
        )
        pending_ids = {row.id for row in pending}
        for job in scheduler.get_jobs():
            if job.id.startswith("applymate-reminder-"):
                try:
                    job_reminder_id = int(job.id.removeprefix("applymate-reminder-"))
                except ValueError:
                    scheduler.remove_job(job.id)
                    continue
                if job_reminder_id not in pending_ids:
                    scheduler.remove_job(job.id)

        now = datetime.now(timezone.utc)
        for reminder in pending:
            if reminder.scheduled_at <= now:
                execute_id = reminder.id
                from applymate.services.reminders import execute_reminder

                execute_reminder(db, execute_id, now=now)
            elif scheduler.get_job(reminder_job_id(reminder.id)) is None:
                schedule_reminder(reminder)


def start_scheduler() -> None:
    if not scheduler.running:
        scheduler.start()
    scheduler.add_job(
        run_expiry_job,
        trigger="interval",
        minutes=5,
        id="applymate-expiry-check",
        replace_existing=True,
    )
    reconcile_reminder_jobs()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)


def scheduler_for_tests(
    jobstore_url: str,
) -> BackgroundScheduler:
    """Create an independent persistent scheduler for scheduler recovery tests."""
    return BackgroundScheduler(
        timezone=timezone.utc,
        jobstores={"default": _jobstore(jobstore_url)},
    )
