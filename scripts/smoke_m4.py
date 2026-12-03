from __future__ import annotations

import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from applymate.config import Settings
from applymate.database import Base
from applymate.models import Application, Opportunity, Reminder, Student
from applymate.services.hashes import utcnow
from applymate.services.telephony import FakeTelephonyClient
from applymate.services.voice_calls import attempt_call, call_intro, handle_keypad


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="applymate-m4-") as temp_dir:
        db_path = Path(temp_dir) / "smoke.sqlite"
        engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(engine)
        settings = Settings(
            _env_file=None,
            demo_mode=True,
            notify_email_enabled=False,
            notify_whatsapp_enabled=False,
        )
        with Session(engine, expire_on_commit=False) as db, patch(
            "applymate.services.voice_calls.get_settings", return_value=settings
        ):
            student = Student(
                name="ApplyMate M4 Sample",
                email="m4.sample@example.invalid",
                phone="+15555550199",
                branch="CSE",
                degree="B.Tech",
                cgpa=8.0,
                graduation_year=2027,
                skills=[],
                timezone="Asia/Kolkata",
                call_consent=True,
                calls_enabled=True,
            )
            opportunity = Opportunity(
                company="SampleCo",
                role="Software Engineer Intern",
                deadline=utcnow() + timedelta(hours=3),
                application_url="https://careers.sampleco.example/apply",
                eligibility={},
                required_documents=["resume"],
                summary="Sample-only M4 voice call test.",
                credibility_status="verified",
                credibility_reasons=[],
                missing_fields=[],
                conflicting_fields={},
            )
            db.add_all([student, opportunity])
            db.flush()
            application = Application(
                student_id=student.id,
                opportunity_id=opportunity.id,
                status="new",
                eligibility_result="eligible",
            )
            db.add(application)
            db.flush()
            reminders = [
                Reminder(
                    application_id=application.id,
                    type="notification",
                    offset_hours=6,
                    scheduled_at=utcnow() + timedelta(minutes=5),
                    deadline_snapshot=opportunity.deadline,
                    status="pending",
                ),
                Reminder(
                    application_id=application.id,
                    type="call",
                    offset_hours=2,
                    scheduled_at=utcnow() + timedelta(minutes=10),
                    deadline_snapshot=opportunity.deadline,
                    status="pending",
                ),
            ]
            db.add_all(reminders)
            db.commit()

            telephony = FakeTelephonyClient()
            result = attempt_call(db, application.id, demo=True, client=telephony)
            assert result.call_record is not None
            intro, _ = call_intro(db, result.call_record.id)
            assert "AI assistant" in intro
            handle_keypad(db, result.call_record.id, "2")
            handle_keypad(db, result.call_record.id, "1")
            db.refresh(application)
            assert application.status == "applied"
            assert all(row.status == "cancelled" for row in reminders)
            print(
                "fake call:",
                result.status,
                "AI disclosure: present",
                "keypad outcome:",
                application.status,
                "remaining reminders:",
                [row.status for row in reminders],
            )
        engine.dispose()


if __name__ == "__main__":
    main()
