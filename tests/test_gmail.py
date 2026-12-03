from datetime import datetime, timedelta, timezone
from io import BytesIO

from docx import Document as DocxDocument

from applymate.models import (
    Application,
    Document,
    IncomingMessage,
    Opportunity,
    Reminder,
    WatchedSender,
)
from applymate.services.gmail import (
    build_sender_query,
    extract_attachment_text,
    sync_student_gmail,
)
from applymate.services.gmail_client import (
    FakeGmailClient,
    GmailAttachment,
    GmailMessage,
)
from applymate.llm import FakeLLMClient
from applymate.services import pipeline


def _watched_sender(db, student):
    row = WatchedSender(
        student_id=student.id,
        kind="email_domain",
        value="college.edu",
        label="Placement Cell",
        trusted_tag=True,
    )
    db.add(row)
    db.commit()
    return row


def _announcement(message_id="gmail-1", *, attachments=None):
    return GmailMessage(
        id=message_id,
        sender="placement@college.edu",
        subject="Software Engineer Intern opening",
        body=(
            "Company: Acme\n"
            "Role: Software Engineer Intern\n"
            "Type: Internship\n"
            "Location: Remote\n"
            "Deadline: in 10 hours\n"
            "Eligible branches: CSE\n"
            "Min CGPA: 7.0\n"
            "Graduation year: 2027\n"
            "Degree: B.Tech\n"
            "Apply: https://careers.acme.com/apply\n"
            "Placement opportunity; apply before the deadline."
        ),
        received_at=datetime.now(timezone.utc),
        attachments=attachments or [],
    )


def test_sender_query_only_contains_valid_watched_senders():
    query = build_sender_query(
        [
            WatchedSender(kind="email_address", value="placement@college.edu"),
            WatchedSender(kind="email_domain", value="@iiitdmj.ac.in"),
            WatchedSender(kind="email_domain", value="from:attacker.com"),
        ]
    )
    assert query == (
        "from:(placement@college.edu OR @iiitdmj.ac.in) newer_than:14d"
    )


def test_sync_skips_previously_processed_gmail_message(db, student, monkeypatch):
    _watched_sender(db, student)
    monkeypatch.setattr(pipeline, "fetch_message_links", lambda *_args, **_kwargs: [])
    client = FakeGmailClient([_announcement()])

    first = sync_student_gmail(db, student.id, client, llm=FakeLLMClient())
    second = sync_student_gmail(db, student.id, client, llm=FakeLLMClient())

    assert first["imported"] == 1
    assert second["skipped"] == 1
    assert db.query(IncomingMessage).filter_by(external_id="gmail-1").count() == 1
    assert client.queries[0][0] == "from:(@college.edu) newer_than:14d"


def test_docx_attachment_is_extracted_and_stored(db, student, monkeypatch):
    _watched_sender(db, student)
    document = DocxDocument()
    document.add_paragraph("Additional sample eligibility details.")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Table contains the interview location."
    output = BytesIO()
    document.save(output)
    attachment = GmailAttachment(
        filename="eligibility.docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        data=output.getvalue(),
    )
    monkeypatch.setattr(pipeline, "fetch_message_links", lambda *_args, **_kwargs: [])
    client = FakeGmailClient([_announcement("gmail-docx", attachments=[attachment])])

    result = sync_student_gmail(db, student.id, client, llm=FakeLLMClient())

    stored = db.query(Document).filter_by(kind="attachment").one()
    assert result["imported"] == 1
    assert stored.fetch_status == "ok"
    assert "Additional sample eligibility details." in stored.extracted_text
    assert "interview location" in stored.extracted_text
    assert "Additional sample" in extract_attachment_text("eligibility.docx", output.getvalue())


def test_confirmation_email_marks_application_applied_and_cancels_reminders(db, student):
    opportunity = Opportunity(
        company="Acme",
        role="Software Engineer Intern",
        deadline=datetime.now(timezone.utc) + timedelta(days=2),
        application_url="https://careers.acme.com/apply",
        eligibility={},
        required_documents=[],
        summary="Sample role",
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
        status="new",
        eligibility_result="eligible",
    )
    db.add(application)
    db.flush()
    reminder = Reminder(
        application_id=application.id,
        type="notification",
        offset_hours=6,
        scheduled_at=datetime.now(timezone.utc) + timedelta(hours=1),
        deadline_snapshot=opportunity.deadline,
        status="pending",
    )
    db.add(reminder)
    db.commit()
    confirmation = GmailMessage(
        id="gmail-confirmation-1",
        sender="no-reply@acme.com",
        subject="Application received",
        body="Thank you for applying to Acme for Software Engineer Intern.",
        received_at=datetime.now(timezone.utc),
    )

    result = sync_student_gmail(
        db,
        student.id,
        FakeGmailClient([confirmation]),
        llm=FakeLLMClient(),
    )

    assert result["confirmations"] == 1
    assert application.status == "applied"
    assert application.status_source == "email_evidence"
    assert reminder.status == "cancelled"
