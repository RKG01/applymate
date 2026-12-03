from datetime import datetime, time, timedelta, timezone

import pytest
from twilio.request_validator import RequestValidator

from applymate.config import Settings
from applymate.models import Application, CallRecord, Opportunity, Reminder, Student
from applymate.routers.voice import _twiml, validate_twilio_signature
from applymate.services.telephony import FakeTelephonyClient
from applymate.services.voice_calls import (
    _apply_outcome,
    attempt_call,
    call_intro,
    handle_keypad,
    process_call_status,
)

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)


def _call_app(db, student, *, credibility="verified"):
    opportunity = Opportunity(
        company="Acme",
        role="Software Engineer",
        deadline=NOW + timedelta(days=2),
        application_url="https://careers.acme.example/apply",
        eligibility={},
        required_documents=[],
        summary="Engineering role",
        credibility_status=credibility,
        credibility_reasons=[],
        missing_fields=[],
        conflicting_fields={},
    )
    db.add(opportunity)
    db.flush()
    application = Application(
        student_id=student.id,
        opportunity_id=opportunity.id,
        status="new",
        eligibility_result="eligible",
    )
    db.add(application)
    db.commit()
    return application, opportunity


def _record(db, application):
    row = CallRecord(
        application_id=application.id,
        status="initiated",
        deadline_snapshot=application.opportunity.deadline,
        transcript=[],
        outcome=None,
    )
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize(
    "gate,reason",
    [
        ("consent", "student call consent is disabled"),
        ("calls", "student calls are disabled"),
        ("credibility", "opportunity credibility is not verified"),
    ],
)
def test_call_gates_prevent_transport_use(db, student, monkeypatch, gate, reason):
    settings = Settings(_env_file=None)
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    application, opportunity = _call_app(
        db, student, credibility="needs_review" if gate == "credibility" else "verified"
    )
    student.call_consent = gate != "consent"
    student.calls_enabled = gate != "calls"
    db.commit()
    client = FakeTelephonyClient()

    result = attempt_call(db, application.id, now=NOW, client=client)

    assert result.status == "skipped"
    assert result.reason == reason
    assert client.calls == []
    assert db.query(CallRecord).filter_by(application_id=application.id).count() == 0


def test_allowed_call_creates_record_and_uses_fake_transport(db, student, monkeypatch):
    settings = Settings(_env_file=None, public_base_url="https://applymate.example")
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    application, _ = _call_app(db, student)
    student.call_consent = True
    student.calls_enabled = True
    db.commit()
    client = FakeTelephonyClient()

    result = attempt_call(db, application.id, now=NOW, client=client)

    assert result.status == "initiated"
    assert result.call_record is not None
    assert result.call_record.status == "initiated"
    assert result.call_record.deadline_snapshot == application.opportunity.deadline
    assert client.calls[0]["to"] == student.phone
    assert client.calls[0]["answer_url"].endswith(
        f"/voice/answer?call_id={result.call_record.id}"
    )


def test_call_is_skipped_when_deadline_snapshot_is_stale(db, student, monkeypatch):
    settings = Settings(_env_file=None)
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    application, opportunity = _call_app(db, student)
    old_deadline = opportunity.deadline
    opportunity.deadline += timedelta(hours=1)
    db.commit()
    client = FakeTelephonyClient()

    result = attempt_call(
        db,
        application.id,
        expected_deadline=old_deadline,
        now=NOW,
        client=client,
    )

    assert result.status == "skipped"
    assert result.reason == "deadline changed"
    assert client.calls == []


def test_call_outside_window_is_scheduled_before_deadline(db, student, monkeypatch):
    settings = Settings(_env_file=None)
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    application, opportunity = _call_app(db, student)
    student.call_consent = True
    student.calls_enabled = True
    student.call_window_start = time(18, 0)
    student.call_window_end = time(21, 0)
    scheduled = []
    monkeypatch.setattr(
        "applymate.services.voice_calls.schedule_call_attempt",
        lambda app_id, deadline, run_at: scheduled.append((app_id, deadline, run_at)) or True,
    )
    db.commit()

    result = attempt_call(db, application.id, now=NOW, client=FakeTelephonyClient())

    assert result.status == "scheduled"
    assert scheduled[0][0] == application.id
    assert scheduled[0][2].astimezone(timezone(timedelta(hours=5, minutes=30))).time() == time(
        18, 0
    )
    assert scheduled[0][2] < opportunity.deadline


def test_twilio_signature_and_answer_twiml_disclosure():
    url = "https://applymate.example/voice/answer?call_id=42"
    params = {"CallSid": "CA123", "CallStatus": "ringing"}
    token = "test-token"
    validator = RequestValidator(token)
    signature = validator.compute_signature(url, params)
    assert validate_twilio_signature(url, params, signature, token)
    assert not validate_twilio_signature(url, params, "invalid", token)


def test_call_intro_has_ai_disclosure(db, student):
    application, _ = _call_app(db, student)
    call = _record(db, application)

    intro, language = call_intro(db, call.id, now=NOW)
    response = _twiml(intro, language=language)

    assert "ApplyMate, an AI assistant" in intro
    assert "not your college or a recruiter" in intro
    assert "ApplyMate, an AI assistant" in response.body.decode()


@pytest.mark.parametrize(
    "digit,expected_outcome",
    [
        ("1", "already_applied"),
        ("2", "will_apply"),
        ("3", "needs_link"),
        ("9", "no_more_calls"),
    ],
)
def test_keypad_routes_expected_actions(
    db, student, monkeypatch, digit, expected_outcome
):
    settings = Settings(_env_file=None, notify_email_enabled=False, notify_whatsapp_enabled=False)
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    class QuietNotifier:
        is_configured = False

        def send(self, *_):
            raise AssertionError("disabled notifier must not send")

    monkeypatch.setattr(
        "applymate.services.voice_calls.get_notifiers",
        lambda: (QuietNotifier(), QuietNotifier()),
    )
    application, opportunity = _call_app(db, student)
    call = _record(db, application)
    if digit == "1":
        db.add(
            Reminder(
                application_id=application.id,
                type="notification",
                offset_hours=6,
                scheduled_at=NOW + timedelta(hours=1),
                deadline_snapshot=opportunity.deadline,
                status="pending",
            )
        )
        db.commit()

    reply, gather = handle_keypad(db, call.id, digit)

    assert reply
    assert gather is False
    if expected_outcome:
        assert call.outcome["outcome"] == expected_outcome
        process_call_status(db, call.id, "completed", "human", now=NOW)
        assert call.status == "completed"
        assert call.outcome["source"] == "keypad"
    if digit == "1":
        assert application.status == "applied"
        assert all(reminder.status == "cancelled" for reminder in application.reminders)
    elif digit == "9":
        assert student.calls_enabled is False


@pytest.mark.parametrize(
    "outcome,expected_status,expected_action",
    [
        ("already_applied", "applied", "application_marked_applied"),
        ("not_interested", "not_interested", "application_marked_not_interested"),
        ("no_more_calls", "new", "calls_disabled"),
        ("will_apply", "new", "link_sent:email=not_configured,whatsapp=not_configured"),
    ],
)
def test_outcome_orchestrator_maps_actions(
    db, student, monkeypatch, outcome, expected_status, expected_action
):
    settings = Settings(_env_file=None, notify_email_enabled=False, notify_whatsapp_enabled=False)
    monkeypatch.setattr("applymate.services.voice_calls.get_settings", lambda: settings)
    monkeypatch.setattr(
        "applymate.services.voice_calls.get_notifiers",
        lambda: (
            type("N", (), {"is_configured": False})(),
            type("N", (), {"is_configured": False})(),
        ),
    )
    application, _ = _call_app(db, student)
    call = _record(db, application)

    _apply_outcome(db, call, outcome, "Test summary")

    assert application.status == expected_status
    assert call.outcome["action"] == expected_action
