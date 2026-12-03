from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from docx import Document as DocxDocument
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from applymate.database import Base
from applymate.llm import FakeLLMClient
from applymate.models import Application, Document, Reminder, Student, WatchedSender
from applymate.services import pipeline
from applymate.services.gmail import sample_gmail_message, sync_student_gmail
from applymate.services.gmail_client import (
    FakeGmailClient,
    GmailAttachment,
    GmailMessage,
)
from applymate.services.hashes import utcnow


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="applymate-m5-") as temp_dir:
        db_path = Path(temp_dir) / "smoke.sqlite"
        engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as db, patch.object(
            pipeline, "fetch_message_links", lambda *_args, **_kwargs: []
        ):
            student = Student(
                name="ApplyMate M5 Sample",
                email="m5.sample@example.invalid",
                phone="+15555550198",
                branch="CSE",
                degree="B.Tech",
                cgpa=8.0,
                graduation_year=2027,
                skills=[],
                timezone="Asia/Kolkata",
            )
            db.add(student)
            db.flush()
            db.add(
                WatchedSender(
                    student_id=student.id,
                    kind="email_address",
                    value="placement@sampleco.invalid",
                    label="Sample Placement Cell",
                    trusted_tag=True,
                )
            )
            db.commit()

            generated_doc = DocxDocument()
            generated_doc.add_paragraph("SAMPLE attachment: include a resume.")
            docx_data = Path(temp_dir) / "sample.docx"
            generated_doc.save(docx_data)
            sample = sample_gmail_message("placement@sampleco.invalid")
            announcement = GmailMessage(
                id=sample.id,
                sender=sample.sender,
                subject=sample.subject,
                body=sample.body,
                received_at=sample.received_at,
                attachments=[
                    GmailAttachment(
                        filename="sample.docx",
                        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        data=docx_data.read_bytes(),
                    )
                ],
            )
            imported = sync_student_gmail(
                db,
                student.id,
                FakeGmailClient([announcement]),
                llm=FakeLLMClient(),
            )
            application = db.scalar(select(Application).where(Application.student_id == student.id))
            assert imported["imported"] == 1
            assert application is not None
            attachment = db.scalar(select(Document).where(Document.kind == "attachment"))
            assert attachment is not None and attachment.fetch_status == "ok"

            confirmation = GmailMessage(
                id="sample-confirmation-1",
                sender="no-reply@sampleco.invalid",
                subject="Application received",
                body="Thank you for applying to SampleCo.",
                received_at=utcnow(),
            )
            confirmed = sync_student_gmail(
                db,
                student.id,
                FakeGmailClient([confirmation]),
                llm=FakeLLMClient(),
            )
            db.refresh(application)
            reminders = list(
                db.scalars(
                    select(Reminder).where(Reminder.application_id == application.id)
                ).all()
            )
            assert confirmed["confirmations"] == 1
            assert application.status == "applied"
            assert reminders and all(row.status == "cancelled" for row in reminders)
            print(
                "sample Gmail import:",
                imported["imported"],
                "attachment:",
                attachment.fetch_status,
                "confirmation:",
                application.status,
                "reminders:",
                [row.status for row in reminders],
            )
        engine.dispose()


if __name__ == "__main__":
    main()
