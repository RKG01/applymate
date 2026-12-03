"""Notification transports with isolated channel results."""

from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from applymate.config import Settings, get_settings
from applymate.models import Student

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChannelResult:
    status: str
    detail: str = ""


class Notifier(Protocol):
    @property
    def is_configured(self) -> bool: ...

    def send(self, student: Student, subject: str, body: str) -> ChannelResult: ...


class EmailNotifier:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def is_configured(self) -> bool:
        settings = self.settings
        has_auth = bool(settings.smtp_user) == bool(settings.smtp_password)
        return bool(settings.smtp_host and settings.smtp_from and has_auth)

    def send(self, student: Student, subject: str, body: str) -> ChannelResult:
        settings = self.settings
        if not self.is_configured:
            logger.warning("Email notification not configured")
            return ChannelResult("not_configured")
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = student.email
        message["Subject"] = subject
        message.set_content(body)
        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
                smtp.starttls()
                if settings.smtp_user:
                    smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(message)
        except Exception as exc:
            logger.warning("Email notification failed (%s)", type(exc).__name__)
            return ChannelResult("failed", type(exc).__name__)
        return ChannelResult("sent")


class WhatsAppNotifier:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def is_configured(self) -> bool:
        return bool(
            self.settings.twilio_account_sid
            and self.settings.twilio_auth_token
            and self.settings.twilio_whatsapp_from
        )

    def send(self, student: Student, subject: str, body: str) -> ChannelResult:
        settings = self.settings
        if not self.is_configured or not student.phone:
            logger.warning("WhatsApp notification not configured")
            return ChannelResult("not_configured")
        try:
            from twilio.rest import Client

            response = Client(
                settings.twilio_account_sid,
                settings.twilio_auth_token,
            ).messages.create(
                from_=settings.twilio_whatsapp_from,
                to=f"whatsapp:{student.phone}",
                body=f"{subject}\n\n{body}",
            )
        except Exception as exc:
            logger.warning("WhatsApp notification failed (%s)", type(exc).__name__)
            return ChannelResult("failed", type(exc).__name__)
        return ChannelResult("sent", str(response.sid))


class FakeEmailNotifier:
    def __init__(self, result: ChannelResult | None = None) -> None:
        self.result = result or ChannelResult("sent", "fake")
        self.messages: list[tuple[str, str, str]] = []

    @property
    def is_configured(self) -> bool:
        return True

    def send(self, student: Student, subject: str, body: str) -> ChannelResult:
        self.messages.append((student.email, subject, body))
        return self.result


class FakeWhatsAppNotifier:
    def __init__(self, result: ChannelResult | None = None) -> None:
        self.result = result or ChannelResult("sent", "fake")
        self.messages: list[tuple[str, str, str]] = []

    @property
    def is_configured(self) -> bool:
        return True

    def send(self, student: Student, subject: str, body: str) -> ChannelResult:
        self.messages.append((student.phone, subject, body))
        return self.result


_email_override: Notifier | None = None
_whatsapp_override: Notifier | None = None


def set_notifier_clients(
    email: Notifier | None = None,
    whatsapp: Notifier | None = None,
) -> None:
    global _email_override, _whatsapp_override
    _email_override = email
    _whatsapp_override = whatsapp


def get_notifiers() -> tuple[Notifier, Notifier]:
    if _email_override is not None or _whatsapp_override is not None:
        return (
            _email_override or EmailNotifier(),
            _whatsapp_override or WhatsAppNotifier(),
        )
    settings = get_settings()
    if settings.notifier_backend.strip().lower() == "fake":
        return FakeEmailNotifier(), FakeWhatsAppNotifier()
    return EmailNotifier(settings), WhatsAppNotifier(settings)
