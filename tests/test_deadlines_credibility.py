from datetime import datetime
from zoneinfo import ZoneInfo

from applymate.config import Settings
from applymate.models import WatchedSender
from applymate.services.credibility import assess_credibility
from applymate.services.deadlines import resolve_deadline


def test_deadline_resolution_uses_received_at_and_student_timezone():
    received_at = datetime(2026, 12, 3, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    tomorrow, missing = resolve_deadline("tomorrow 5 PM", None, received_at, "Asia/Kolkata")
    assert tomorrow.astimezone(ZoneInfo("Asia/Kolkata")).isoformat() == "2026-12-04T17:00:00+05:30"
    assert missing == []

    friday, missing = resolve_deadline("Friday 5 PM", None, received_at, "Asia/Kolkata")
    assert friday.astimezone(ZoneInfo("Asia/Kolkata")).isoformat() == "2026-12-04T17:00:00+05:30"
    assert missing == []

    in_a_day, missing = resolve_deadline("in 24 hours", None, received_at, "Asia/Kolkata")
    assert in_a_day.astimezone(ZoneInfo("Asia/Kolkata")).isoformat() == "2026-12-04T10:00:00+05:30"
    assert missing == []


def test_ambiguous_deadline_is_not_guessed():
    received_at = datetime(2026, 12, 3, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    deadline, missing = resolve_deadline("soon", "2026-12-10", received_at, "Asia/Kolkata")
    assert deadline is None
    assert missing == ["deadline"]


def test_trusted_sender_and_company_domain_can_be_verified():
    watcher = WatchedSender(
        student_id=1,
        kind="email_domain",
        value="college.edu",
        label="Placement Cell",
        trusted_tag=True,
    )
    status, reasons = assess_credibility(
        sender="placement@college.edu",
        source_label=None,
        watchers=[watcher],
        application_url="https://careers.acme.com/job",
        company="Acme",
        text="Campus hiring for software interns.",
        settings=Settings(_env_file=None),
    )
    assert status == "verified"
    assert "trusted_sender" in reasons
    assert "company_domain_match" in reasons


def test_hard_credibility_warnings_always_mean_suspicious():
    watcher = WatchedSender(
        student_id=1,
        kind="email_address",
        value="placement@college.edu",
        label="Placement Cell",
        trusted_tag=True,
    )
    for text, url in [
        ("Pay a registration fee to apply.", "https://careers.acme.com"),
        ("Submit your Aadhaar and bank details.", "https://careers.acme.com"),
        ("Apply through https://bit.ly/offer", "https://careers.acme.com"),
        ("Apply now.", "https://acmee.com/job"),
    ]:
        status, _ = assess_credibility(
            sender="placement@college.edu",
            source_label="Placement Cell",
            watchers=[watcher],
            application_url=url,
            company="Acme",
            text=text,
            settings=Settings(_env_file=None),
        )
        assert status == "suspicious"


def test_unknown_sender_and_domain_need_review():
    status, reasons = assess_credibility(
        sender="someone@unknown.example",
        source_label=None,
        watchers=[],
        application_url="https://jobs.unknown.example/apply",
        company="Unknown Corp",
        text="Hiring announcement.",
        settings=Settings(_env_file=None),
    )
    assert status == "needs_review"
    assert reasons
