from sqlalchemy import select
from sqlalchemy.orm import Session

from applymate.models import Student, WatchedSender
from applymate.services.activity import log_event


SAMPLE_STUDENT = {
    "name": "Demo Student (sample data)",
    "email": "demo.student@example.edu",
    "phone": "+15555550100",
    "branch": "CSE",
    "degree": "B.Tech",
    "cgpa": 8.2,
    "graduation_year": 2027,
    "skills": ["python", "sql"],
    "timezone": "Asia/Kolkata",
    "call_consent": True,
    "calls_enabled": True,
}


def seed_demo_if_empty(db: Session) -> None:
    if db.scalar(select(Student.id).limit(1)) is not None:
        return
    student = Student(**SAMPLE_STUDENT)
    db.add(student)
    db.flush()
    db.add(
        WatchedSender(
            student_id=student.id,
            kind="email_domain",
            value="college.edu",
            label="Placement Cell (sample)",
        )
    )
    log_event(db, student_id=student.id, event_type="demo.seeded", details={"sample": True})
    db.commit()
