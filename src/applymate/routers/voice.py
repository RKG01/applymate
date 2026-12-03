from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from twilio.request_validator import RequestValidator

from applymate.config import get_settings
from applymate.database import get_db
from applymate.models import CallRecord
from applymate.schemas import CallRecordOut
from applymate.services.telephony import public_webhook_base
from applymate.services.voice_calls import (
    answer_speech,
    call_intro,
    handle_keypad,
    no_input_count,
    process_call_status,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["voice"])


def validate_twilio_signature(
    public_url: str,
    params: dict[str, str],
    signature: str | None,
    auth_token: str,
) -> bool:
    if not auth_token or not signature:
        return False
    try:
        return RequestValidator(auth_token).validate(public_url, params, signature)
    except Exception as exc:
        logger.warning("Twilio signature validation failed (%s)", type(exc).__name__)
        return False


async def _validated_form(request: Request) -> dict[str, str]:
    form = await request.form()
    params = {str(key): str(value) for key, value in form.items()}
    settings = get_settings()
    base = public_webhook_base(settings)
    path = request.url.path
    query = request.url.query
    public_url = f"{base}{path}" + (f"?{query}" if query else "")
    signature = request.headers.get("X-Twilio-Signature")
    if not validate_twilio_signature(
        public_url,
        params,
        signature,
        settings.twilio_auth_token,
    ):
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")
    return params


def _twiml(
    text: str,
    *,
    language: str = "en-IN",
    gather: bool = False,
    gather_prompt: str = "",
    gather_action: str = "",
) -> Response:
    root = ET.Element("Response")
    ET.SubElement(root, "Say", {"language": language}).text = text
    if gather:
        node = ET.SubElement(
            root,
            "Gather",
            {
                "input": "speech dtmf",
                "numDigits": "1",
                "speechTimeout": "auto",
                "language": language,
                "action": gather_action,
                "method": "POST",
                "actionOnEmptyResult": "true",
            },
        )
        ET.SubElement(node, "Say", {"language": language}).text = gather_prompt
    else:
        ET.SubElement(root, "Hangup")
    xml = ET.tostring(root, encoding="unicode")
    return Response(content=xml, media_type="application/xml")


def _call_language(record: CallRecord) -> str:
    language = record.application.student.language
    return language if language in {"en-IN", "hi-IN"} else "en-IN"


def _respond_action(call_id: int) -> str:
    return f"{public_webhook_base()}/voice/respond?call_id={call_id}"


@router.post("/voice/answer")
async def voice_answer(
    request: Request,
    call_id: int,
    db: Session = Depends(get_db),
) -> Response:
    await _validated_form(request)
    call = db.get(CallRecord, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if (
        call.application.status in {"applied", "not_interested", "expired"}
        or not call.application.student.calls_enabled
    ):
        return _twiml("This application no longer needs a reminder. Goodbye.")
    intro, language = call_intro(db, call_id)
    return _twiml(
        intro,
        language=language,
        gather=True,
        gather_prompt="Press 1 if you applied, 2 if not yet, 3 for the link, or 9 to stop calls. You may also ask a question.",
        gather_action=_respond_action(call_id),
    )


@router.post("/voice/respond")
async def voice_respond(
    request: Request,
    call_id: int,
    db: Session = Depends(get_db),
) -> Response:
    params = await _validated_form(request)
    call = db.get(CallRecord, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    language = _call_language(call)
    digits = params.get("Digits", "").strip()
    speech = params.get("SpeechResult", "").strip()
    action = _respond_action(call_id)
    if digits:
        reply, gather = handle_keypad(db, call_id, digits)
        return _twiml(
            reply,
            language=language,
            gather=gather,
            gather_prompt="Ask your question now, or press 3 for the application link.",
            gather_action=action,
        )
    if speech:
        reply, gather = answer_speech(db, call_id, speech)
        return _twiml(
            reply,
            language=language,
            gather=gather,
            gather_prompt="You can ask one more question, or press 3 for the application link.",
            gather_action=action,
        )
    count = no_input_count(db, call_id)
    if count == 1:
        return _twiml(
            "I didn't hear a response. I'll repeat the options once.",
            language=language,
            gather=True,
            gather_prompt="Press 1 if applied, 2 if not yet, 3 for the link, or 9 to stop calls.",
            gather_action=action,
        )
    return _twiml("I still didn't hear you. Goodbye.", language=language)


@router.post("/voice/status", status_code=204)
async def voice_status(
    request: Request,
    call_id: int,
    db: Session = Depends(get_db),
) -> Response:
    params = await _validated_form(request)
    call = db.get(CallRecord, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    call_sid = params.get("CallSid")
    if call.twilio_call_sid and call_sid and call_sid != call.twilio_call_sid:
        raise HTTPException(status_code=403, detail="Call SID does not match")
    process_call_status(
        db,
        call_id,
        params.get("CallStatus", ""),
        params.get("AnsweredBy"),
    )
    return Response(status_code=204)


@router.get("/calls", response_model=list[CallRecordOut])
def list_calls(db: Session = Depends(get_db)) -> list[CallRecord]:
    return list(db.scalars(select(CallRecord).order_by(CallRecord.created_at.desc())).all())


@router.get("/calls/{call_id}", response_model=CallRecordOut)
def get_call(call_id: int, db: Session = Depends(get_db)) -> CallRecord:
    call = db.get(CallRecord, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return call
