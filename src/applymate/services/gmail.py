"""Read-only Gmail OAuth, sender-filtered ingestion, and confirmation matching."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

# Allow OAuth over HTTP for local development
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")

from applymate.config import Settings, get_settings
from applymate.llm import FakeLLMClient, GeminiClient, LLMClient, get_llm
from applymate.models import (
    Application,
    Document,
    IncomingMessage,
    Opportunity,
    Student,
    WatchedSender,
)
from applymate.schemas import MessageCreate
from applymate.services import crud
from applymate.services.activity import log_event
from applymate.services.gmail_client import (
    GMAIL_READONLY_SCOPE,
    FakeGmailClient,
    GmailAttachment,
    GmailClient,
    GmailMessage,
    get_gmail_client,
)
from applymate.services.hashes import utcnow
from applymate.services.pipeline import process_message
from applymate.services.application_status import mark_applied

logger = logging.getLogger(__name__)
CONFIRMATION_PHRASES = (
    "thank you for applying",
    "thanks for applying",
    "application received",
    "we received your application",
    "your application has been submitted",
)
_oauth_states: dict[str, int] = {}


class GmailReconnectRequired(RuntimeError):
    """The stored Gmail grant is expired or revoked."""


def _sync_llm(llm: LLMClient | None) -> LLMClient:
    if llm is not None:
        return llm
    client = get_llm()
    if isinstance(client, GeminiClient) and not get_settings().gemini_api_key:
        logger.warning("Gemini key is missing for Gmail processing; using FakeLLMClient")
        return FakeLLMClient()
    return client


def build_sender_query(watched_senders: list[WatchedSender]) -> str:
    senders: list[str] = []
    for watcher in watched_senders:
        value = watcher.value.strip().lower()
        if watcher.kind == "email_address":
            address = parseaddr(value)[1].lower()
            if address == value and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
                senders.append(value)
        elif watcher.kind == "email_domain":
            domain = value.removeprefix("@").rstrip(".")
            if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
                senders.append(f"@{domain}")
    if not senders:
        return ""
    unique = list(dict.fromkeys(senders))
    return f"from:({' OR '.join(unique)}) newer_than:14d"


def _oauth_config(settings: Settings) -> dict[str, Any]:
    return {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }


def start_gmail_oauth(
    student_id: int,
    settings: Settings | None = None,
) -> str:
    from google_auth_oauthlib.flow import Flow

    settings = settings or get_settings()
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET before connecting Gmail.",
        )
    flow = Flow.from_client_config(
        _oauth_config(settings),
        scopes=[GMAIL_READONLY_SCOPE],
        redirect_uri=settings.google_redirect_uri,
        autogenerate_code_verifier=True,
    )
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    _oauth_states[state] = (student_id, flow.code_verifier)
    return authorization_url


def _token_file(settings: Settings) -> Path:
    return Path(settings.gmail_token_path).expanduser()


def _write_token(student_id: int, credentials, settings: Settings) -> None:
    path = _token_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "student_id": student_id,
                "credentials": json.loads(credentials.to_json()),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def complete_gmail_oauth(
    state: str,
    code: str,
    settings: Settings | None = None,
) -> int:
    from google_auth_oauthlib.flow import Flow

    settings = settings or get_settings()
    student_id, code_verifier = _oauth_states.pop(state, (None, None))
    if student_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Gmail authorization state is missing or expired. Start the connect flow again.",
        )
    flow = Flow.from_client_config(
        _oauth_config(settings),
        scopes=[GMAIL_READONLY_SCOPE],
        state=state,
        redirect_uri=settings.google_redirect_uri,
    )
    if code_verifier:
        flow.code_verifier = code_verifier
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        logger.warning("Gmail OAuth exchange failed (%s): %s", type(exc).__name__, str(exc))
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Gmail authorization failed: {type(exc).__name__}: {str(exc)}",
        ) from exc
    _write_token(student_id, flow.credentials, settings)
    return student_id


def load_gmail_credentials(settings: Settings | None = None):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    settings = settings or get_settings()
    path = _token_file(settings)
    if not path.exists():
        return None, None
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        credentials = Credentials.from_authorized_user_info(
            stored["credentials"],
            scopes=[GMAIL_READONLY_SCOPE],
        )
        if credentials.expired:
            if not credentials.refresh_token:
                raise GmailReconnectRequired("Reconnect Gmail to continue syncing.")
            credentials.refresh(Request())
            _write_token(int(stored["student_id"]), credentials, settings)
        if not credentials.valid:
            raise GmailReconnectRequired("Reconnect Gmail to continue syncing.")
        return int(stored["student_id"]), credentials
    except GmailReconnectRequired:
        raise
    except Exception as exc:
        logger.warning("Stored Gmail authorization is unavailable (%s)", type(exc).__name__)
        raise GmailReconnectRequired("Reconnect Gmail to continue syncing.") from exc


def disconnect_gmail(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    path = _token_file(settings)
    if not path.exists():
        return
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        token = (
            stored.get("credentials", {}).get("refresh_token")
            or stored.get("credentials", {}).get("token")
        )
        if token:
            response = httpx.post(
                "https://oauth2.googleapis.com/revoke",
                data={"token": token},
                timeout=10,
            )
            if response.status_code == 400:
                logger.info("Google reports the Gmail grant is already revoked")
            else:
                response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Gmail token revocation failed (%s)", type(exc).__name__)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Google could not revoke the Gmail grant. Retry disconnect.",
        ) from exc
    except (OSError, ValueError, KeyError) as exc:
        logger.warning("Gmail token file could not be read (%s)", type(exc).__name__)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "The Gmail token file could not be removed.",
        ) from exc
    path.unlink(missing_ok=True)


def _sender_matches(sender: str, watchers: list[WatchedSender]) -> WatchedSender | None:
    address = parseaddr(sender)[1].lower()
    domain = address.split("@", 1)[1] if "@" in address else ""
    for watcher in watchers:
        value = watcher.value.strip().lower().removeprefix("@")
        if watcher.kind == "email_address" and address == value:
            return watcher
        if watcher.kind == "email_domain" and domain == value:
            return watcher
    return None


def _received_at(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def extract_attachment_text(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        from io import BytesIO
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)
    if suffix == ".docx":
        from docx import Document as DocxDocument
        from io import BytesIO

        document = DocxDocument(BytesIO(data))
        parts = [paragraph.text for paragraph in document.paragraphs]
        parts.extend(
            cell.text
            for table in document.tables
            for row in table.rows
            for cell in row.cells
        )
        return "\n".join(parts)
    raise ValueError("Only PDF and DOCX attachments are supported")


def _download_attachment(
    client: GmailClient,
    message: GmailMessage,
    attachment: GmailAttachment,
) -> bytes:
    if attachment.data:
        return attachment.data
    if not attachment.attachment_id:
        return b""
    return client.get_attachment(message.id, attachment.attachment_id)


def _extractable_filename(attachment: GmailAttachment) -> str | None:
    suffix = Path(attachment.filename).suffix.lower()
    if suffix in {".pdf", ".docx"}:
        return attachment.filename
    if attachment.mime_type.lower() == "application/pdf":
        return f"{attachment.filename}.pdf"
    if attachment.mime_type.lower() == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ):
        return f"{attachment.filename}.docx"
    return None


def _existing_message(db: Session, student_id: int, external_id: str) -> IncomingMessage | None:
    return db.scalar(
        select(IncomingMessage).where(
            IncomingMessage.student_id == student_id,
            IncomingMessage.external_id == external_id,
        )
    )


def _create_or_get_message(
    db: Session,
    student_id: int,
    email_message: GmailMessage,
    source_label: str,
) -> tuple[IncomingMessage, bool]:
    existing = _existing_message(db, student_id, email_message.id)
    if existing is not None:
        return existing, False
    row = crud.create_message(
        db,
        MessageCreate(
            student_id=student_id,
            platform="gmail",
            source_label=source_label,
            sender=email_message.sender,
            subject=email_message.subject,
            body=email_message.body,
            received_at=_received_at(email_message.received_at),
            external_id=email_message.id,
        ),
    )
    return row, row.external_id == email_message.id


def _save_attachments(
    db: Session,
    client: GmailClient,
    message: IncomingMessage,
    email_message: GmailMessage,
) -> None:
    existing_names = {
        row.url_or_filename
        for row in db.scalars(
            select(Document).where(
                Document.message_id == message.id,
                Document.kind == "attachment",
            )
        ).all()
    }
    for attachment in email_message.attachments:
        extractable_filename = _extractable_filename(attachment)
        if extractable_filename is None:
            continue
        if attachment.filename in existing_names:
            continue
        try:
            data = _download_attachment(client, email_message, attachment)
            text = extract_attachment_text(extractable_filename, data)
            fetch_status = "ok"
        except Exception as exc:
            logger.warning("Gmail attachment extraction failed (%s)", type(exc).__name__)
            text = None
            fetch_status = "failed"
        db.add(
            Document(
                message_id=message.id,
                kind="attachment",
                url_or_filename=attachment.filename[:2000],
                extracted_text=text,
                fetch_status=fetch_status,
            )
        )
    db.commit()


def _normalized_company_match(company: str, text: str) -> bool:
    company_words = " ".join(re.findall(r"[a-z0-9]+", company.lower()))
    text_words = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
    return bool(company_words and f" {company_words} " in f" {text_words} ")


def _is_confirmation(email_message: GmailMessage) -> bool:
    text = f"{email_message.subject}\n{email_message.body}".lower()
    return any(phrase in text for phrase in CONFIRMATION_PHRASES)


def _process_confirmation(
    db: Session,
    student: Student,
    email_message: GmailMessage,
) -> int:
    if not _is_confirmation(email_message):
        return 0
    text = f"{email_message.subject}\n{email_message.body}"
    opportunities = db.scalars(
        select(Opportunity)
        .join(Application, Application.opportunity_id == Opportunity.id)
        .where(Application.student_id == student.id)
    ).all()
    matched = [
        opportunity
        for opportunity in opportunities
        if _normalized_company_match(opportunity.company, text)
    ]
    if not matched:
        return 0
    message, created = _create_or_get_message(
        db, student.id, email_message, "Gmail application confirmation"
    )
    if not created and message.processing_status == "processed":
        return 0
    message.processing_status = "processed"
    log_event(
        db,
        student_id=student.id,
        event_type="gmail.confirmation_detected",
        details={"message_id": message.id, "matched_opportunities": len(matched)},
    )
    db.commit()
    for opportunity in matched:
        application = db.scalar(
            select(Application).where(
                Application.student_id == student.id,
                Application.opportunity_id == opportunity.id,
            )
        )
        if application is not None and application.status != "applied":
            mark_applied(db, application.id, "email_evidence")
    return len(matched)


def sync_student_gmail(
    db: Session,
    student_id: int,
    client: GmailClient,
    *,
    llm: LLMClient | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    llm = _sync_llm(llm)
    student = crud.get_or_404(db, Student, student_id)
    watchers = list(
        db.scalars(
            select(WatchedSender)
            .where(WatchedSender.student_id == student.id)
            .order_by(WatchedSender.id)
        ).all()
    )
    sender_query = build_sender_query(watchers)
    watched_ids = client.list_messages(sender_query, 20) if sender_query else []
    recent_ids = client.list_messages("newer_than:14d", 20)
    ordered_ids: list[str] = []
    for index in range(20):
        for rows in (watched_ids, recent_ids):
            if index < len(rows) and rows[index] not in ordered_ids:
                ordered_ids.append(rows[index])
            if len(ordered_ids) >= 20:
                break
        if len(ordered_ids) >= 20:
            break

    imported = skipped = confirmations = failed = 0
    errors: list[str] = []
    for message_id in ordered_ids:
        existing = _existing_message(db, student.id, message_id)
        if existing is not None and existing.processing_status == "processed":
            skipped += 1
            continue
        try:
            email_message = client.get_message(message_id)
            matched_watcher = _sender_matches(email_message.sender, watchers)
            confirmation_count = _process_confirmation(db, student, email_message)
            if confirmation_count:
                confirmations += confirmation_count
                continue
            if matched_watcher is None:
                continue
            message, _ = _create_or_get_message(
                db,
                student.id,
                email_message,
                matched_watcher.label,
            )
            _save_attachments(db, client, message, email_message)
            if message.processing_status != "processed":
                process_message(
                    db,
                    message.id,
                    llm=llm,
                    http_client=http_client,
                )
                db.refresh(message)
                if message.processing_status == "failed":
                    failed += 1
                    errors.append("pipeline processing failed")
                else:
                    imported += 1
            else:
                skipped += 1
        except Exception as exc:
            failed += 1
            errors.append(type(exc).__name__)
            logger.warning("Gmail message processing failed (%s)", type(exc).__name__)
    log_event(
        db,
        student_id=student.id,
        event_type="gmail.sync_completed",
        details={
            "imported": imported,
            "skipped": skipped,
            "confirmations": confirmations,
            "failed": failed,
        },
    )
    db.commit()
    return {
        "source": client.source,
        "sender_query": sender_query,
        "emails_considered": len(ordered_ids),
        "imported": imported,
        "skipped": skipped,
        "confirmations": confirmations,
        "failed": failed,
        "errors": errors,
    }


def sync_from_oauth(
    db: Session,
    student_id: int | None,
    *,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    stored_student_id, credentials = load_gmail_credentials(settings)
    if credentials is None:
        if student_id is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Connect Gmail first with GET /gmail/connect?student_id=<id>.",
            )
        logger.warning("No Gmail OAuth token; running an empty fake sync")
        return sync_student_gmail(db, student_id, FakeGmailClient(), llm=llm)
    target_student_id = student_id or stored_student_id
    if stored_student_id != target_student_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Gmail is connected to student {stored_student_id}; connect the requested student first.",
        )
    try:
        client = get_gmail_client(credentials)
        return sync_student_gmail(db, target_student_id, client, llm=llm)
    except HTTPException:
        raise
    except Exception as exc:
        status_code = getattr(getattr(exc, "resp", None), "status", None)
        if status_code in {401, 403}:
            logger.warning("Gmail access was rejected (%s); reconnect is required", status_code)
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Gmail access expired or was revoked. Reconnect Gmail and try again.",
            ) from exc
        logger.warning("Gmail sync failed (%s)", type(exc).__name__)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Gmail sync failed ({type(exc).__name__}).",
        ) from exc


def sample_gmail_message(sender: str) -> GmailMessage:
    deadline = (utcnow().replace(microsecond=0) + timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    return GmailMessage(
        id=f"sample-{uuid4()}",
        sender=sender,
        subject="[SAMPLE] SampleCo Software Engineer Intern",
        body=(
            "SAMPLE PLACEMENT ANNOUNCEMENT — not a real job.\n"
            "Company: SampleCo\n"
            "Role: Software Engineer Intern\n"
            "Type: Internship\n"
            "Location: Remote\n"
            f"Deadline: {deadline}\n"
            "Eligible branches: CSE, Computer Science\n"
            "Min CGPA: 7.0\n"
            "Graduation year: 2027\n"
            "Degree: B.Tech\n"
            "This is sample data for ApplyMate Gmail import testing."
        ),
        received_at=utcnow(),
    )


def import_sample_gmail(db: Session, student_id: int) -> dict[str, Any]:
    student = crud.get_or_404(db, Student, student_id)
    watchers = list(
        db.scalars(
            select(WatchedSender)
            .where(WatchedSender.student_id == student_id)
            .order_by(WatchedSender.id)
        ).all()
    )
    temporary_watcher = None
    if not watchers:
        temporary_watcher = WatchedSender(
            student_id=student_id,
            kind="email_address",
            value="sample-placement@sampleco.invalid",
            label="Sample Placement Cell",
            trusted_tag=True,
        )
        db.add(temporary_watcher)
        db.flush()
        watchers = [temporary_watcher]
    watcher = watchers[0]
    sender = (
        watcher.value
        if watcher.kind == "email_address"
        else f"placement@{watcher.value.lstrip('@')}"
    )
    client = FakeGmailClient([sample_gmail_message(sender)])
    try:
        result = sync_student_gmail(
            db,
            student.id,
            client,
            llm=FakeLLMClient(),
        )
    finally:
        if temporary_watcher is not None:
            db.delete(temporary_watcher)
            db.commit()
    result["sample"] = True
    return result
