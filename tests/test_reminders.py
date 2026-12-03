from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from applymate.config import Settings
from applymate.routers import demo
from applymate.models import (
    ActivityLog,
    Application,
    Opportunity,
    Reminder,
    Student,
)
from applymate.services import reminders, scheduler
from applymate.services import application_status
from applymate.services.application_status import mark_applied
from applymate.services.notifiers import (
    ChannelResult,
    FakeEmailNotifier,
    WhatsAppNotifier,
)

FIXED_NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)


def _settings(monkeypatch, **values):
    settings = Settings(_env_file=None, **values)
    monkeypatch.setattr(reminders, "get_settings", lambda: settings)
    return settings


def _application(db, student, *, deadline=None, eligibility="eligible", status="new"):
    opportunity = Opportunity(
        company="Acme",
        role="Software Engineer",
        deadline=deadline or FIXED_NOW + timedelta(hours=48),
        application_url="https://careers.acme.example/apply",
        eligibility={},
        required_documents=[],
        credibility_status="verified",
        credibility_reasons=[],
        missing_fields=[],
        conflicting_fields={},
    )
    db.add(opportunity)
    db.flush()
    application = Application(
        student_id=student.id,
        opportunity_id=opportunity.id,
        status=status,
        eligibility_result=eligibility,
    )
    db.add(application)
    db.commit()
    return application, opportunity


def test_reminders_created_for_eligible_application_and_not_duplicates(
    db, student, monkeypatch
):
    _settings(monkeypatch)
    monkeypatch.setattr(reminders, "schedule_reminder", lambda _: None)
    application, _ = _application(db, student)

    created = reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)
    again = reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)

    assert {(row.type, row.offset_hours) for row in created} == {
        ("notification", 24),
        ("notification", 6),
        ("call", 2),
    }
    assert len(again) == 3
    assert db.query(Reminder).filter_by(application_id=application.id).count() == 3


def test_no_reminders_for_ineligible_or_past_deadline(db, student, monkeypatch):
    _settings(monkeypatch)
    monkeypatch.setattr(reminders, "schedule_reminder", lambda _: None)
    ineligible, _ = _application(db, student, eligibility="not_eligible")
    expired, _ = _application(
        db,
        student,
        deadline=FIXED_NOW - timedelta(minutes=1),
    )

    assert reminders.recompute_application_reminders(db, ineligible.id, now=FIXED_NOW) == []
    assert reminders.recompute_application_reminders(db, expired.id, now=FIXED_NOW) == []
    assert db.query(Reminder).count() == 0


def test_less_than_two_hours_creates_only_urgent_notification(db, student, monkeypatch):
    _settings(monkeypatch)
    monkeypatch.setattr(reminders, "schedule_reminder", lambda _: None)
    application, _ = _application(
        db,
        student,
        deadline=FIXED_NOW + timedelta(minutes=75),
    )

    created = reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)

    assert [(row.type, row.offset_hours) for row in created] == [("notification", -1)]
    assert created[0].scheduled_at == FIXED_NOW


def test_demo_fire_now_explains_when_scheduler_already_processed_reminders(
    db, student, monkeypatch
):
    monkeypatch.setattr(
        demo,
        "get_settings",
        lambda: Settings(_env_file=None, demo_mode=True),
    )
    application, opportunity = _application(db, student)
    db.add(
        Reminder(
            application_id=application.id,
            type="notification",
            offset_hours=-1,
            scheduled_at=FIXED_NOW,
            deadline_snapshot=opportunity.deadline,
            status="sent",
        )
    )
    db.commit()

    with pytest.raises(HTTPException) as exc:
        demo.fire_now(application.id, db)

    assert exc.value.status_code == 409
    assert "scheduler or an earlier request" in exc.value.detail


def test_deadline_recompute_reuses_unique_reminder_keys(db, student, monkeypatch):
    _settings(monkeypatch)
    monkeypatch.setattr(reminders, "schedule_reminder", lambda _: None)
    application, opportunity = _application(db, student)
    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)
    first_ids = {
        (row.type, row.offset_hours): row.id
        for row in db.query(Reminder).filter_by(application_id=application.id).all()
    }
    opportunity.deadline += timedelta(days=1)
    db.commit()

    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)
    rows = db.query(Reminder).filter_by(application_id=application.id).all()

    assert len(rows) == 3
    assert {(row.type, row.offset_hours): row.id for row in rows} == first_ids
    assert all(row.deadline_snapshot == opportunity.deadline for row in rows)


def test_deadline_change_updates_scheduler_only_after_commit(db, student, monkeypatch):
    _settings(monkeypatch)
    application, opportunity = _application(db, student)
    scheduled = []
    removed = []
    retry_removals = []

    def schedule_after_commit(reminder):
        assert not db.in_transaction()
        scheduled.append(reminder.id)

    def remove_after_commit(reminder_id):
        assert not db.in_transaction()
        removed.append(reminder_id)

    def remove_retry_after_commit(application_id):
        assert not db.in_transaction()
        retry_removals.append(application_id)

    monkeypatch.setattr(reminders, "schedule_reminder", schedule_after_commit)
    monkeypatch.setattr(reminders, "remove_reminder_job", remove_after_commit)
    monkeypatch.setattr(reminders, "remove_call_retry_job", remove_retry_after_commit)

    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)
    reminder_ids = set(scheduled)
    scheduled.clear()
    opportunity.deadline += timedelta(days=1)
    db.commit()

    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)

    assert set(removed) == reminder_ids
    assert set(scheduled) == reminder_ids
    assert retry_removals == [application.id]
    assert all(
        row.status == "pending" and row.deadline_snapshot == opportunity.deadline
        for row in db.query(Reminder).filter_by(application_id=application.id).all()
    )


@pytest.mark.parametrize(
    "condition,reason",
    [
        ("applied", "application status is applied"),
        ("not_interested", "application status is not_interested"),
        ("expired", "application status is expired"),
        ("deadline_changed", "deadline changed"),
        ("reminders_disabled", "student reminders disabled"),
        ("not_eligible", "student is not eligible"),
        ("deadline_passed", "deadline has passed"),
    ],
)
def test_execution_rechecks_state_in_database(
    db, student, monkeypatch, condition, reason
):
    settings = _settings(monkeypatch)
    settings.notify_email_enabled = False
    settings.notify_whatsapp_enabled = False
    application, opportunity = _application(db, student)
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=FIXED_NOW,
        deadline_snapshot=opportunity.deadline,
        status="pending",
    )
    db.add(reminder)
    db.commit()
    monkeypatch.setattr(reminders, "remove_reminder_job", lambda _: None)
    if condition in {"applied", "not_interested", "expired"}:
        application.status = condition
    elif condition == "deadline_changed":
        opportunity.deadline += timedelta(hours=1)
    elif condition == "reminders_disabled":
        student.reminders_enabled = False
    elif condition == "not_eligible":
        application.eligibility_result = "not_eligible"
    db.commit()
    execution_time = (
        opportunity.deadline + timedelta(seconds=1)
        if condition == "deadline_passed"
        else FIXED_NOW
    )

    result = reminders.execute_reminder(db, reminder.id, now=execution_time)

    assert result.status == "skipped"
    assert result.skip_reason == reason


def test_already_sent_reminder_is_not_delivered_twice(db, student, monkeypatch):
    _settings(monkeypatch)
    application, opportunity = _application(db, student)
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=FIXED_NOW,
        deadline_snapshot=opportunity.deadline,
        status="sent",
    )
    db.add(reminder)
    db.commit()

    result = reminders.execute_reminder(db, reminder.id, now=FIXED_NOW)
    assert result.status == "skipped"
    assert result.skip_reason == "already sent"


def test_call_reminder_uses_call_hook_and_respects_consent(
    db, student, monkeypatch
):
    settings = _settings(monkeypatch)
    monkeypatch.setattr(
        "applymate.services.voice_calls.get_settings", lambda: settings
    )
    monkeypatch.setattr(reminders, "schedule_reminder", lambda _: None)
    monkeypatch.setattr(reminders, "remove_reminder_job", lambda _: None)
    application, opportunity = _application(db, student)
    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)
    call = (
        db.query(Reminder)
        .filter_by(application_id=application.id, type="call")
        .one()
    )

    due = reminders.execute_reminder(db, call.id, now=call.scheduled_at)
    reminders.recompute_application_reminders(db, application.id, now=FIXED_NOW)

    assert due.status == "skipped"
    assert due.skip_reason == "student call consent is disabled"
    assert due.channel_results["call"]["status"] == "skipped"
    assert db.query(Reminder).filter_by(application_id=application.id).count() == 3
    assert db.query(ActivityLog).filter_by(event_type="reminder.call_processed").count() == 1


def test_mark_applied_cancels_pending_reminders_and_logs(db, student, monkeypatch):
    _settings(monkeypatch)
    application, opportunity = _application(db, student)
    pending = [
        Reminder(
            application_id=application.id,
            type=kind,
            offset_hours=offset,
            scheduled_at=FIXED_NOW + timedelta(hours=1),
            deadline_snapshot=opportunity.deadline,
            status="pending",
        )
        for kind, offset in [("notification", 6), ("call", 2)]
    ]
    db.add_all(pending)
    db.commit()
    removed = []
    monkeypatch.setattr(application_status, "remove_reminder_job", removed.append)
    monkeypatch.setattr(application_status, "remove_call_retry_job", lambda _: None)

    applied = mark_applied(db, application.id, "student_reported")

    assert applied.status == "applied"
    assert applied.status_source == "student_reported"
    assert all(row.status == "cancelled" for row in pending)
    assert len(removed) == 2
    assert db.query(ActivityLog).filter_by(event_type="application.applied").count() == 1


def test_expiry_marks_application_and_cancels_pending_reminder(db, student, monkeypatch):
    _settings(monkeypatch)
    application, opportunity = _application(
        db,
        student,
        deadline=FIXED_NOW - timedelta(minutes=1),
    )
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=FIXED_NOW - timedelta(minutes=5),
        deadline_snapshot=opportunity.deadline,
        status="pending",
    )
    db.add(reminder)
    db.commit()
    removed = []
    monkeypatch.setattr(reminders, "remove_reminder_job", removed.append)

    count = reminders.expire_applications(db, now=FIXED_NOW)

    assert count == 1
    assert application.status == "expired"
    assert reminder.status == "cancelled"
    assert removed == [reminder.id]
    assert db.query(ActivityLog).filter_by(event_type="application.expired").count() == 1


def test_channel_failure_does_not_block_other_channel(db, student, monkeypatch):
    settings = _settings(
        monkeypatch,
        notify_email_enabled=True,
        notify_whatsapp_enabled=True,
    )
    application, opportunity = _application(db, student)
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=FIXED_NOW,
        deadline_snapshot=opportunity.deadline,
        status="pending",
    )
    db.add(reminder)
    db.commit()

    class FakeNotifier:
        def __init__(self, result):
            self.result = result
            self.calls = 0

        def send(self, *_):
            self.calls += 1
            return self.result

    email = FakeNotifier(ChannelResult("failed", "SMTPError"))
    whatsapp = FakeNotifier(ChannelResult("sent", "fake"))
    monkeypatch.setattr(reminders, "get_notifiers", lambda: (email, whatsapp))
    monkeypatch.setattr(reminders, "remove_reminder_job", lambda _: None)

    result = reminders.execute_reminder(db, reminder.id, now=FIXED_NOW)

    assert email.calls == whatsapp.calls == 1
    assert result.status == "sent"
    assert result.channel_results == {
        "email": {"status": "failed", "detail": "SMTPError"},
        "whatsapp": {"status": "sent", "detail": "fake"},
    }


def test_disabled_whatsapp_with_blank_twilio_settings_is_not_configured(
    db, student, monkeypatch
):
    settings = _settings(
        monkeypatch,
        notify_email_enabled=False,
        notify_whatsapp_enabled=False,
        twilio_account_sid="",
        twilio_auth_token="",
        twilio_whatsapp_from="",
    )
    application, opportunity = _application(db, student)
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=FIXED_NOW,
        deadline_snapshot=opportunity.deadline,
        status="pending",
    )
    db.add(reminder)
    db.commit()
    monkeypatch.setattr(
        reminders,
        "get_notifiers",
        lambda: (FakeEmailNotifier(), WhatsAppNotifier(settings)),
    )
    monkeypatch.setattr(reminders, "remove_reminder_job", lambda _: None)

    result = reminders.execute_reminder(db, reminder.id, now=FIXED_NOW)

    assert result.channel_results == {
        "email": {"status": "disabled"},
        "whatsapp": {"status": "not_configured"},
    }


def test_scheduler_reconciles_pending_job_after_restart(tmp_path, db, student, monkeypatch):
    del db
    from applymate.database import Base

    database_path = tmp_path / "scheduler.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    engine = create_engine(database_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)
    with TestSession() as session:
        local_student = Student(
            name="Restart Test",
            email="restart@example.edu",
            phone="+15555550999",
            branch="CSE",
            degree="B.Tech",
            cgpa=8.0,
            graduation_year=2027,
            skills=[],
            timezone="UTC",
        )
        opportunity = Opportunity(
            company="Restart Co",
            role="Engineer",
            deadline=FIXED_NOW + timedelta(days=2),
            application_url=None,
            eligibility={},
            required_documents=[],
            credibility_status="verified",
            credibility_reasons=[],
            missing_fields=[],
            conflicting_fields={},
        )
        session.add_all([local_student, opportunity])
        session.flush()
        application = Application(
            student_id=local_student.id,
            opportunity_id=opportunity.id,
            status="new",
            eligibility_result="eligible",
        )
        session.add(application)
        session.flush()
        reminder = Reminder(
            application_id=application.id,
            type="notification",
            offset_hours=24,
            scheduled_at=FIXED_NOW + timedelta(hours=1),
            deadline_snapshot=opportunity.deadline,
            status="pending",
        )
        session.add(reminder)
        session.commit()
        reminder_id = reminder.id

    monkeypatch.setattr(scheduler, "SessionLocal", TestSession)
    first = scheduler.scheduler_for_tests(database_url)
    monkeypatch.setattr(scheduler, "scheduler", first)
    first.start(paused=True)
    scheduler.reconcile_reminder_jobs()
    job_id = scheduler.reminder_job_id(reminder_id)
    assert first.get_job(job_id) is not None
    first.shutdown(wait=False)

    second = scheduler.scheduler_for_tests(database_url)
    monkeypatch.setattr(scheduler, "scheduler", second)
    second.start(paused=True)
    scheduler.reconcile_reminder_jobs()
    assert second.get_job(job_id) is not None
    assert len([job for job in second.get_jobs() if job.id == job_id]) == 1
    second.shutdown(wait=False)
    engine.dispose()
