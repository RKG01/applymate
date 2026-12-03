from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from applymate.config import get_settings
from applymate.database import get_db
from applymate.models import Student
from applymate.services.gmail import (
    GmailReconnectRequired,
    complete_gmail_oauth,
    disconnect_gmail,
    start_gmail_oauth,
    sync_from_oauth,
)

router = APIRouter(prefix="/gmail", tags=["gmail"])


@router.get("/connect")
def connect_gmail(
    student_id: int = Query(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    if db.get(Student, student_id) is None:
        raise HTTPException(status_code=404, detail="Student not found")
    return RedirectResponse(start_gmail_oauth(student_id), status_code=307)


@router.get("/callback")
def gmail_callback(
    state: str,
    code: str | None = None,
    error: str | None = None,
) -> dict:
    if error:
        raise HTTPException(status_code=400, detail="Gmail authorization was not granted")
    if not code:
        raise HTTPException(status_code=400, detail="Google did not return an authorization code")
    student_id = complete_gmail_oauth(state, code)
    return {
        "status": "connected",
        "student_id": student_id,
        "scope": "gmail.readonly",
    }


@router.post("/sync")
def gmail_sync(
    student_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    try:
        result = sync_from_oauth(db, student_id)
    except GmailReconnectRequired as exc:
        raise HTTPException(
            status_code=409,
            detail="Gmail access expired or was revoked. Reconnect Gmail and try again.",
        ) from exc
    if result["source"] == "fake":
        result["warning"] = "No Gmail token is stored; no live mailbox was read."
    return result


@router.post("/disconnect")
def gmail_disconnect() -> dict:
    disconnect_gmail()
    return {"status": "disconnected"}


