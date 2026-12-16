from datetime import timezone
import hashlib
from typing import Optional, TypeVar

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from applymate.models import (
    Application,
    ApplicationStatus,
    CallRecord,
    Document,
    IncomingMessage,
    Opportunity,
    OpportunitySource,
    Reminder,
    ReminderStatus,
    Student,
    WatchedSender,
)
from applymate.schemas import (
    ApplicationCreate,
    ApplicationUpdate,
    DocumentCreate,
    MessageCreate,
    OpportunityCreate,
    ReminderCreate,
    StudentCreate,
    StudentUpdate,
    WatchedSenderCreate,
)
from applymate.services.activity import log_event
from applymate.services.hashes import content_hash, utcnow

T = TypeVar("T")


def get_or_404(db: Session, model: type[T], id_: int) -> T:
    row = db.get(model, id_)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{model.__name__} {id_} not found")
    return row


def create_student(db: Session, data: StudentCreate) -> Student:
    student = Student(**data.model_dump())
    db.add(student)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "email or phone already exists") from exc
    db.refresh(student)
    log_event(db, student_id=student.id, event_type="student.created", details={"name": student.name})
    db.commit()
    return student


def list_students(db: Session) -> list[Student]:
    return list(db.scalars(select(Student).order_by(Student.id)).all())


def update_student(db: Session, student_id: int, data: StudentUpdate) -> Student:
    student = get_or_404(db, Student, student_id)
    changes = data.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(student, key, value)
    log_event(db, student_id=student.id, event_type="student.updated", details={"fields": list(changes)})
    db.commit()
    if changes.get("reminders_enabled") is True:
        from applymate.services.reminders import recompute_application_reminders

        for application in student.applications:
            recompute_application_reminders(db, application.id)
    db.refresh(student)
    return student


def add_watched_sender(db: Session, student_id: int, data: WatchedSenderCreate) -> WatchedSender:
    get_or_404(db, Student, student_id)
    if data.kind not in {"email_address", "email_domain"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "kind must be email_address or email_domain")
    row = WatchedSender(student_id=student_id, **data.model_dump())
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "watched sender already exists") from exc
    db.refresh(row)
    log_event(
        db,
        student_id=student_id,
        event_type="watched_sender.added",
        details={"kind": row.kind, "label": row.label},
    )
    db.commit()
    return row


def list_watched_senders(db: Session, student_id: int) -> list[WatchedSender]:
    get_or_404(db, Student, student_id)
    return list(
        db.scalars(
            select(WatchedSender).where(WatchedSender.student_id == student_id).order_by(WatchedSender.id)
        ).all()
    )


def delete_watched_sender(db: Session, sender_id: int) -> None:
    row = get_or_404(db, WatchedSender, sender_id)
    student_id = row.student_id
    db.delete(row)
    log_event(db, student_id=student_id, event_type="watched_sender.removed", details={"id": sender_id})
    db.commit()


def create_message(db: Session, data: MessageCreate) -> IncomingMessage:
    get_or_404(db, Student, data.student_id)
    if data.platform not in {"gmail", "whatsapp", "manual"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid platform")
    digest = content_hash(
        platform=data.platform, sender=data.sender, subject=data.subject, body=data.body
    )
    if data.external_id:
        existing_ext = db.scalar(
            select(IncomingMessage).where(
                IncomingMessage.student_id == data.student_id,
                IncomingMessage.external_id == data.external_id,
            )
        )
        if existing_ext:
            return existing_ext
    if data.platform == "whatsapp":
        existing = db.scalar(
            select(IncomingMessage).where(
                IncomingMessage.student_id == data.student_id,
                IncomingMessage.content_hash == digest,
            )
        )
        if existing:
            return existing
    if data.platform == "gmail" and data.external_id:
        digest = hashlib.sha256(f"{digest}:{data.external_id}".encode("utf-8")).hexdigest()
    received = data.received_at or utcnow()
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    row = IncomingMessage(
        student_id=data.student_id,
        platform=data.platform,
        source_label=data.source_label,
        sender=data.sender,
        subject=data.subject,
        body=data.body,
        received_at=received,
        external_id=data.external_id,
        content_hash=digest,
        processing_status="pending",
    )
    db.add(row)
    db.flush()
    log_event(
        db,
        student_id=data.student_id,
        event_type="message.stored",
        details={"message_id": row.id, "platform": row.platform, "subject": row.subject},
    )
    db.commit()
    db.refresh(row)
    return row


def list_messages(db: Session, student_id: Optional[int] = None) -> list[IncomingMessage]:
    stmt = select(IncomingMessage).order_by(IncomingMessage.received_at.desc())
    if student_id is not None:
        get_or_404(db, Student, student_id)
        stmt = stmt.where(IncomingMessage.student_id == student_id)
    return list(db.scalars(stmt).all())


def add_document(db: Session, message_id: int, data: DocumentCreate) -> Document:
    message = get_or_404(db, IncomingMessage, message_id)
    row = Document(message_id=message_id, **data.model_dump())
    db.add(row)
    db.flush()
    log_event(
        db,
        student_id=message.student_id,
        event_type="document.added",
        details={"message_id": message_id, "kind": row.kind, "fetch_status": row.fetch_status},
    )
    db.commit()
    db.refresh(row)
    return row


def list_documents(db: Session, message_id: int) -> list[Document]:
    get_or_404(db, IncomingMessage, message_id)
    return list(
        db.scalars(select(Document).where(Document.message_id == message_id).order_by(Document.id)).all()
    )


def create_opportunity(db: Session, data: OpportunityCreate) -> Opportunity:
    row = Opportunity(**data.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_opportunities(db: Session) -> list[Opportunity]:
    return list(db.scalars(select(Opportunity).order_by(Opportunity.id.desc())).all())


def attach_source(db: Session, opportunity_id: int, message_id: int) -> OpportunitySource:
    get_or_404(db, Opportunity, opportunity_id)
    get_or_404(db, IncomingMessage, message_id)
    existing = db.scalar(
        select(OpportunitySource).where(
            OpportunitySource.opportunity_id == opportunity_id,
            OpportunitySource.message_id == message_id,
        )
    )
    if existing:
        return existing
    row = OpportunitySource(opportunity_id=opportunity_id, message_id=message_id)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def create_application(db: Session, data: ApplicationCreate) -> Application:
    get_or_404(db, Student, data.student_id)
    get_or_404(db, Opportunity, data.opportunity_id)
    existing = db.scalar(
        select(Application).where(
            Application.student_id == data.student_id,
            Application.opportunity_id == data.opportunity_id,
        )
    )
    if existing:
        from applymate.services.reminders import recompute_application_reminders

        recompute_application_reminders(db, existing.id)
        return existing
    row = Application(**data.model_dump())
    db.add(row)
    db.flush()
    log_event(
        db,
        student_id=row.student_id,
        application_id=row.id,
        event_type="application.created",
        details={"status": row.status, "eligibility": row.eligibility_result},
    )
    db.commit()
    db.refresh(row)
    from applymate.services.reminders import recompute_application_reminders

    recompute_application_reminders(db, row.id)
    db.refresh(row)
    return row


def list_applications(db: Session, student_id: Optional[int] = None) -> list[Application]:
    stmt = select(Application).order_by(Application.id.desc())
    if student_id is not None:
        get_or_404(db, Student, student_id)
        stmt = stmt.where(Application.student_id == student_id)
    return list(db.scalars(stmt).all())


def update_application(db: Session, application_id: int, data: ApplicationUpdate) -> Application:
    row = get_or_404(db, Application, application_id)
    changes = data.model_dump(exclude_unset=True)
    new_status = changes.pop("status", None)
    cancelled_reminder_ids: list[int] = []
    if new_status is not None:
        if new_status not in {s.value for s in ApplicationStatus}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid status")
    for key, value in changes.items():
        setattr(row, key, value)
    if new_status == ApplicationStatus.applied.value:
        from applymate.services.application_status import mark_applied

        return mark_applied(db, row.id, changes.get("status_source") or "manual")
    if new_status == ApplicationStatus.not_interested.value:
        from applymate.services.application_status import mark_not_interested

        return mark_not_interested(db, row.id, changes.get("status_source") or "manual")
    if new_status is not None:
        row.status = new_status
        if new_status == ApplicationStatus.expired.value:
            from applymate.services.reminders import _cancel_pending

            cancelled_reminder_ids = _cancel_pending(db, row, "application expired")
    log_event(
        db,
        student_id=row.student_id,
        application_id=row.id,
        event_type="application.updated",
        details={"fields": list(changes), "status": row.status},
    )
    db.commit()
    if cancelled_reminder_ids:
        from applymate.services.scheduler import (
            remove_call_retry_job,
            remove_reminder_job,
        )

        remove_call_retry_job(row.id)
        for reminder_id in cancelled_reminder_ids:
            remove_reminder_job(reminder_id)
    if "eligibility_result" in changes or new_status in {
        ApplicationStatus.new.value,
        ApplicationStatus.interested.value,
    }:
        from applymate.services.reminders import recompute_application_reminders

        recompute_application_reminders(db, row.id)
    db.refresh(row)
    return row


def create_reminder(db: Session, data: ReminderCreate) -> Reminder:
    application = get_or_404(db, Application, data.application_id)
    values = data.model_dump()
    values["deadline_snapshot"] = values["deadline_snapshot"] or application.opportunity.deadline
    row = Reminder(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    from applymate.services.scheduler import schedule_reminder

    if row.status == ReminderStatus.pending.value:
        schedule_reminder(row)
    return row


def list_reminders(db: Session, application_id: Optional[int] = None) -> list[Reminder]:
    stmt = select(Reminder).order_by(Reminder.scheduled_at)
    if application_id is not None:
        get_or_404(db, Application, application_id)
        stmt = stmt.where(Reminder.application_id == application_id)
    return list(db.scalars(stmt).all())


def list_calls(db: Session, application_id: int) -> list[CallRecord]:
    get_or_404(db, Application, application_id)
    return list(
        db.scalars(
            select(CallRecord).where(CallRecord.application_id == application_id).order_by(CallRecord.id)
        ).all()
    )


def list_activity(db: Session, student_id: int) -> list:
    from applymate.models import ActivityLog

    get_or_404(db, Student, student_id)
    return list(
        db.scalars(
            select(ActivityLog)
            .where(ActivityLog.student_id == student_id)
            .order_by(ActivityLog.created_at.desc())
        ).all()
    )
