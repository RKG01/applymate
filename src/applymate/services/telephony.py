"""Telephony providers used by deadline call reminders."""

from __future__ import annotations

import logging
from typing import Protocol

from applymate.config import Settings, get_settings

logger = logging.getLogger(__name__)


class TelephonyClient(Protocol):
    def create_call(
        self,
        *,
        to: str,
        from_: str,
        answer_url: str,
        status_callback: str,
    ) -> str: ...


class TwilioTelephonyClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def create_call(
        self,
        *,
        to: str,
        from_: str,
        answer_url: str,
        status_callback: str,
    ) -> str:
        from twilio.rest import Client

        call = Client(
            self.settings.twilio_account_sid,
            self.settings.twilio_auth_token,
        ).calls.create(
            to=to,
            from_=from_,
            url=answer_url,
            status_callback=status_callback,
            status_callback_method="POST",
            status_callback_event=["initiated", "ringing", "answered", "completed"],
            machine_detection="Enable",
        )
        return str(call.sid)


class FakeTelephonyClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def create_call(
        self,
        *,
        to: str,
        from_: str,
        answer_url: str,
        status_callback: str,
    ) -> str:
        self.calls.append(
            {
                "to": to,
                "from": from_,
                "answer_url": answer_url,
                "status_callback": status_callback,
            }
        )
        return f"CAFAKE{len(self.calls):032d}"


def public_webhook_base(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return (
        settings.twilio_webhook_base_url or settings.public_base_url
    ).rstrip("/")


def get_telephony_client(settings: Settings | None = None) -> TelephonyClient:
    settings = settings or get_settings()
    if not all(
        (
            settings.twilio_account_sid,
            settings.twilio_auth_token,
            settings.twilio_voice_from,
            settings.twilio_webhook_base_url or settings.public_base_url,
        )
    ):
        logger.warning(
            "Twilio voice credentials or public webhook URL are missing; using fake telephony"
        )
        return FakeTelephonyClient()
    return TwilioTelephonyClient(settings)
