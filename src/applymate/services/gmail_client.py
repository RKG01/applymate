"""Google Gmail API adapter and an in-memory client for tests and demos."""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

logger = logging.getLogger(__name__)
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


@dataclass(frozen=True)
class GmailAttachment:
    filename: str
    mime_type: str
    attachment_id: str | None = None
    data: bytes = b""


@dataclass(frozen=True)
class GmailMessage:
    id: str
    sender: str
    subject: str
    body: str
    received_at: datetime
    attachments: list[GmailAttachment] = field(default_factory=list)


class GmailClient(Protocol):
    source: str

    def list_messages(self, query: str, max_results: int) -> list[str]: ...

    def get_message(self, message_id: str) -> GmailMessage: ...

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes: ...


class FakeGmailClient:
    source = "fake"

    def __init__(self, messages: list[GmailMessage] | None = None) -> None:
        self.messages = {message.id: message for message in messages or []}
        self.queries: list[tuple[str, int]] = []

    def list_messages(self, query: str, max_results: int) -> list[str]:
        self.queries.append((query, max_results))
        return list(self.messages)[:max_results]

    def get_message(self, message_id: str) -> GmailMessage:
        return self.messages[message_id]

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        message = self.get_message(message_id)
        for attachment in message.attachments:
            if attachment.attachment_id == attachment_id:
                return attachment.data
        raise KeyError(f"Unknown fake Gmail attachment for message {message_id}")


class GoogleGmailClient:
    source = "google"

    def __init__(self, credentials) -> None:
        from googleapiclient.discovery import build

        self.service = build("gmail", "v1", credentials=credentials, cache_discovery=False)

    def list_messages(self, query: str, max_results: int) -> list[str]:
        response = (
            self.service.users()
            .messages()
            .list(userId="me", q=query or None, maxResults=max_results)
            .execute()
        )
        return [row["id"] for row in response.get("messages", []) if row.get("id")]

    def get_message(self, message_id: str) -> GmailMessage:
        from email.utils import parsedate_to_datetime
        from datetime import timezone

        response = (
            self.service.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )
        headers = {
            item.get("name", "").lower(): item.get("value", "")
            for item in response.get("payload", {}).get("headers", [])
        }
        try:
            received_at = parsedate_to_datetime(headers.get("date", ""))
            if received_at.tzinfo is None:
                received_at = received_at.replace(tzinfo=timezone.utc)
            received_at = received_at.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            from applymate.services.hashes import utcnow

            received_at = utcnow()
        body_parts: list[str] = []
        attachments: list[GmailAttachment] = []
        self._walk_parts(response.get("payload", {}), body_parts, attachments)
        return GmailMessage(
            id=message_id,
            sender=headers.get("from", ""),
            subject=headers.get("subject", ""),
            body="\n".join(part for part in body_parts if part),
            received_at=received_at,
            attachments=attachments,
        )

    def _walk_parts(
        self,
        part: dict,
        body_parts: list[str],
        attachments: list[GmailAttachment],
    ) -> None:
        mime_type = part.get("mimeType", "")
        filename = part.get("filename", "")
        body = part.get("body", {})
        attachment_id = body.get("attachmentId")
        if filename:
            if attachment_id:
                attachments.append(
                    GmailAttachment(
                        filename=filename,
                        mime_type=mime_type,
                        attachment_id=attachment_id,
                    )
                )
            elif body.get("data"):
                attachments.append(
                    GmailAttachment(
                        filename=filename,
                        mime_type=mime_type,
                        data=_decode_data(body["data"]),
                    )
                )
        elif mime_type in {"text/plain", "text/html"} and body.get("data"):
            decoded = _decode_data(body["data"]).decode("utf-8", errors="replace")
            if mime_type == "text/html":
                from bs4 import BeautifulSoup

                decoded = BeautifulSoup(decoded, "html.parser").get_text("\n")
            body_parts.append(decoded)
        for child in part.get("parts", []):
            self._walk_parts(child, body_parts, attachments)

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        response = (
            self.service.users()
            .messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=attachment_id)
            .execute()
        )
        return _decode_data(response.get("data", ""))


def _decode_data(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def get_gmail_client(credentials) -> GmailClient:
    if credentials is None:
        logger.warning("Gmail OAuth token is missing; using an empty fake Gmail client")
        return FakeGmailClient()
    try:
        return GoogleGmailClient(credentials)
    except Exception as exc:
        logger.warning("Gmail client initialization failed (%s)", type(exc).__name__)
        raise
