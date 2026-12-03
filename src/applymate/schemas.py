from datetime import datetime, time
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class StudentCreate(BaseModel):
    name: str
    email: EmailStr
    phone: str
    branch: str
    degree: str
    cgpa: float
    graduation_year: int
    skills: list[str] = Field(default_factory=list)
    timezone: str = "Asia/Kolkata"
    language: str = "en-IN"
    call_consent: bool = False
    calls_enabled: bool = True
    call_window_start: time = time(9, 0)
    call_window_end: time = time(21, 0)
    reminders_enabled: bool = True


class StudentUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    branch: Optional[str] = None
    degree: Optional[str] = None
    cgpa: Optional[float] = None
    graduation_year: Optional[int] = None
    skills: Optional[list[str]] = None
    timezone: Optional[str] = None
    language: Optional[str] = None
    call_consent: Optional[bool] = None
    calls_enabled: Optional[bool] = None
    call_window_start: Optional[time] = None
    call_window_end: Optional[time] = None
    reminders_enabled: Optional[bool] = None


class StudentOut(ORMModel):
    id: int
    name: str
    email: EmailStr
    phone: str
    branch: str
    degree: str
    cgpa: float
    graduation_year: int
    skills: list[Any]
    timezone: str
    language: str
    call_consent: bool
    calls_enabled: bool
    call_window_start: time
    call_window_end: time
    reminders_enabled: bool
    created_at: datetime


class WatchedSenderCreate(BaseModel):
    kind: str
    value: str
    label: str = "Placement Cell"
    trusted_tag: bool = True


class WatchedSenderOut(ORMModel):
    id: int
    student_id: int
    kind: str
    value: str
    label: str
    trusted_tag: bool


class MessageCreate(BaseModel):
    student_id: int
    platform: str = "manual"
    source_label: Optional[str] = None
    sender: Optional[str] = None
    subject: Optional[str] = None
    body: str
    received_at: Optional[datetime] = None
    external_id: Optional[str] = None


class MessageOut(ORMModel):
    id: int
    student_id: int
    platform: str
    source_label: Optional[str]
    sender: Optional[str]
    subject: Optional[str]
    body: str
    received_at: datetime
    external_id: Optional[str]
    content_hash: str
    processing_status: str
    classification: Optional[str] = None


class DocumentCreate(BaseModel):
    kind: str
    url_or_filename: str
    extracted_text: Optional[str] = None
    fetch_status: str = "pending"


class DocumentOut(ORMModel):
    id: int
    message_id: int
    kind: str
    url_or_filename: str
    extracted_text: Optional[str]
    fetch_status: str


class OpportunityCreate(BaseModel):
    company: str
    role: str
    type: Optional[str] = None
    location: Optional[str] = None
    deadline: Optional[datetime] = None
    application_url: Optional[str] = None
    eligibility: dict[str, Any] = Field(default_factory=dict)
    required_documents: list[Any] = Field(default_factory=list)
    summary: Optional[str] = None
    credibility_status: str = "needs_review"
    credibility_reasons: list[Any] = Field(default_factory=list)
    missing_fields: list[Any] = Field(default_factory=list)
    conflicting_fields: dict[str, Any] = Field(default_factory=dict)


class OpportunityOut(ORMModel):
    id: int
    company: str
    role: str
    type: Optional[str]
    location: Optional[str]
    deadline: Optional[datetime]
    application_url: Optional[str]
    eligibility: dict[str, Any]
    required_documents: list[Any]
    summary: Optional[str]
    credibility_status: str
    credibility_reasons: list[Any]
    missing_fields: list[Any]
    conflicting_fields: dict[str, Any]
    reminders_stale: bool = False
    created_at: datetime


class OpportunitySourceCreate(BaseModel):
    opportunity_id: int
    message_id: int


class OpportunitySourceOut(ORMModel):
    id: int
    opportunity_id: int
    message_id: int


class ApplicationCreate(BaseModel):
    student_id: int
    opportunity_id: int
    status: str = "new"
    status_source: Optional[str] = None
    eligibility_result: str = "insufficient_info"
    priority: int = 0


class ApplicationUpdate(BaseModel):
    status: Optional[str] = None
    status_source: Optional[str] = None
    eligibility_result: Optional[str] = None
    priority: Optional[int] = None


class ApplicationOut(ORMModel):
    id: int
    student_id: int
    opportunity_id: int
    status: str
    status_source: Optional[str]
    eligibility_result: str
    priority: int
    priority_label: str = "low"
    applied_at: Optional[datetime]


class EligibilitySpec(BaseModel):
    branches: list[str] = Field(default_factory=list)
    min_cgpa: Optional[float] = None
    graduation_years: list[int] = Field(default_factory=list)
    degree: list[str] = Field(default_factory=list)


class ExtractionResult(BaseModel):
    company: Optional[str] = None
    role: Optional[str] = None
    type: Optional[str] = None
    location: Optional[str] = None
    deadline_text: Optional[str] = None
    deadline_iso: Optional[str] = None
    eligibility: EligibilitySpec = Field(default_factory=EligibilitySpec)
    required_documents: list[str] = Field(default_factory=list)
    application_url: Optional[str] = None
    summary: Optional[str] = None
    missing_fields: list[str] = Field(default_factory=list)
    confidence: float = 0.0


class ClassificationResult(BaseModel):
    label: Literal[
        "placement_opportunity",
        "internship",
        "application_update",
        "interview_notification",
        "rejection",
        "newsletter",
        "unrelated",
        "suspicious",
    ]
    reason: str = ""


class ReminderCreate(BaseModel):
    application_id: int
    scheduled_at: datetime
    type: str
    status: str = "pending"
    offset_hours: Optional[int] = None
    deadline_snapshot: Optional[datetime] = None


class ReminderOut(ORMModel):
    id: int
    application_id: int
    scheduled_at: datetime
    type: str
    status: str
    skip_reason: Optional[str]
    offset_hours: Optional[int] = None
    deadline_snapshot: Optional[datetime] = None
    channel_results: dict[str, Any] = Field(default_factory=dict)


class CallRecordOut(ORMModel):
    id: int
    application_id: int
    twilio_call_sid: Optional[str]
    status: str
    deadline_snapshot: Optional[datetime] = None
    transcript: list[Any]
    outcome: Optional[dict[str, Any]]
    created_at: datetime


class CallOutcome(BaseModel):
    outcome: Literal[
        "already_applied",
        "will_apply",
        "needs_link",
        "not_interested",
        "needs_info",
        "no_more_calls",
        "unclear",
    ]
    summary: str = ""


class ActivityLogOut(ORMModel):
    id: int
    student_id: int
    application_id: Optional[int]
    event_type: str
    details: dict[str, Any]
    created_at: datetime


class HealthOut(BaseModel):
    status: str
    demo_mode: bool
