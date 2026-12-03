from datetime import datetime, time
from enum import Enum
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from applymate.database import Base, TZDateTime


class SenderKind(str, Enum):
    email_address = "email_address"
    email_domain = "email_domain"


class MessagePlatform(str, Enum):
    gmail = "gmail"
    whatsapp = "whatsapp"
    manual = "manual"


class ProcessingStatus(str, Enum):
    pending = "pending"
    processed = "processed"
    failed = "failed"


class DocumentKind(str, Enum):
    attachment = "attachment"
    linked_page = "linked_page"
    linked_pdf = "linked_pdf"


class FetchStatus(str, Enum):
    pending = "pending"
    ok = "ok"
    failed = "failed"
    blocked = "blocked"
    too_short_or_js_shell = "too_short_or_js_shell"


class CredibilityStatus(str, Enum):
    verified = "verified"
    needs_review = "needs_review"
    suspicious = "suspicious"


class ApplicationStatus(str, Enum):
    new = "new"
    interested = "interested"
    applied = "applied"
    not_interested = "not_interested"
    expired = "expired"


class StatusSource(str, Enum):
    student_reported = "student_reported"
    email_evidence = "email_evidence"
    manual = "manual"


class EligibilityResult(str, Enum):
    eligible = "eligible"
    potentially_eligible = "potentially_eligible"
    not_eligible = "not_eligible"
    insufficient_info = "insufficient_info"


class ReminderType(str, Enum):
    notification = "notification"
    call = "call"


class ReminderStatus(str, Enum):
    pending = "pending"
    pending_call = "pending_call"
    sent = "sent"
    failed = "failed"
    cancelled = "cancelled"
    skipped = "skipped"


class Student(Base):
    __tablename__ = "students"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320), unique=True)
    phone: Mapped[str] = mapped_column(String(32), unique=True)
    branch: Mapped[str] = mapped_column(String(80))
    degree: Mapped[str] = mapped_column(String(80))
    cgpa: Mapped[float] = mapped_column(Float)
    graduation_year: Mapped[int] = mapped_column(Integer)
    skills: Mapped[list[Any]] = mapped_column(JSON, default=list)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    language: Mapped[str] = mapped_column(String(10), default="en-IN")
    call_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    calls_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    call_window_start: Mapped[time] = mapped_column(Time, default=time(9, 0))
    call_window_end: Mapped[time] = mapped_column(Time, default=time(21, 0))
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())

    watched_senders: Mapped[list["WatchedSender"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )
    messages: Mapped[list["IncomingMessage"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )
    applications: Mapped[list["Application"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )
    activity_logs: Mapped[list["ActivityLog"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )


class WatchedSender(Base):
    __tablename__ = "watched_senders"
    __table_args__ = (UniqueConstraint("student_id", "kind", "value", name="uq_watched_sender"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    value: Mapped[str] = mapped_column(String(320))
    label: Mapped[str] = mapped_column(String(120), default="Placement Cell")
    trusted_tag: Mapped[bool] = mapped_column(Boolean, default=True)

    student: Mapped[Student] = relationship(back_populates="watched_senders")


class IncomingMessage(Base):
    __tablename__ = "incoming_messages"
    __table_args__ = (
        UniqueConstraint("student_id", "external_id", name="uq_message_external"),
        UniqueConstraint("student_id", "content_hash", name="uq_message_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    source_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sender: Mapped[Optional[str]] = mapped_column(String(320), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    body: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(TZDateTime)
    external_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    processing_status: Mapped[str] = mapped_column(String(16), default=ProcessingStatus.pending.value)
    classification: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)

    student: Mapped[Student] = relationship(back_populates="messages")
    documents: Mapped[list["Document"]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )
    opportunity_sources: Mapped[list["OpportunitySource"]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("incoming_messages.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    url_or_filename: Mapped[str] = mapped_column(String(2000))
    extracted_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fetch_status: Mapped[str] = mapped_column(String(32), default=FetchStatus.pending.value)

    message: Mapped[IncomingMessage] = relationship(back_populates="documents")


class Opportunity(Base):
    __tablename__ = "opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company: Mapped[str] = mapped_column(String(200), index=True)
    role: Mapped[str] = mapped_column(String(200))
    type: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    location: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    deadline: Mapped[Optional[datetime]] = mapped_column(TZDateTime, nullable=True)
    application_url: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    eligibility: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    required_documents: Mapped[list[Any]] = mapped_column(JSON, default=list)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    credibility_status: Mapped[str] = mapped_column(
        String(32), default=CredibilityStatus.needs_review.value
    )
    credibility_reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)
    missing_fields: Mapped[list[Any]] = mapped_column(JSON, default=list)
    conflicting_fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    reminders_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())

    sources: Mapped[list["OpportunitySource"]] = relationship(
        back_populates="opportunity", cascade="all, delete-orphan"
    )
    applications: Mapped[list["Application"]] = relationship(back_populates="opportunity")


class OpportunitySource(Base):
    __tablename__ = "opportunity_sources"
    __table_args__ = (UniqueConstraint("opportunity_id", "message_id", name="uq_opp_source"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id"), index=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("incoming_messages.id"), index=True)

    opportunity: Mapped[Opportunity] = relationship(back_populates="sources")
    message: Mapped[IncomingMessage] = relationship(back_populates="opportunity_sources")


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("student_id", "opportunity_id", name="uq_student_opp"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default=ApplicationStatus.new.value)
    status_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    eligibility_result: Mapped[str] = mapped_column(
        String(32), default=EligibilityResult.insufficient_info.value
    )
    priority: Mapped[int] = mapped_column(Integer, default=0)
    priority_label: Mapped[str] = mapped_column(String(16), default="low")
    applied_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime, nullable=True)

    student: Mapped[Student] = relationship(back_populates="applications")
    opportunity: Mapped[Opportunity] = relationship(back_populates="applications")
    reminders: Mapped[list["Reminder"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    call_records: Mapped[list["CallRecord"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    activity_logs: Mapped[list["ActivityLog"]] = relationship(back_populates="application")


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        UniqueConstraint(
            "application_id",
            "type",
            "offset_hours",
            name="uq_reminder_application_type_offset",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    scheduled_at: Mapped[datetime] = mapped_column(TZDateTime, index=True)
    type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default=ReminderStatus.pending.value)
    skip_reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    offset_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    deadline_snapshot: Mapped[Optional[datetime]] = mapped_column(TZDateTime, nullable=True)
    channel_results: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    application: Mapped[Application] = relationship(back_populates="reminders")


class CallRecord(Base):
    __tablename__ = "call_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    twilio_call_sid: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="queued")
    deadline_snapshot: Mapped[Optional[datetime]] = mapped_column(TZDateTime, nullable=True)
    transcript: Mapped[list[Any]] = mapped_column(JSON, default=list)
    outcome: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())

    application: Mapped[Application] = relationship(back_populates="call_records")


class ActivityLog(Base):
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    application_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("applications.id"), nullable=True, index=True
    )
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, server_default=func.now())

    student: Mapped[Student] = relationship(back_populates="activity_logs")
    application: Mapped[Optional[Application]] = relationship(back_populates="activity_logs")
