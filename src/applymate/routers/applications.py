from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import Application, CallRecord, Reminder
from applymate.schemas import (
    ApplicationCreate,
    ApplicationOut,
    ApplicationUpdate,
    CallRecordOut,
    ReminderCreate,
    ReminderOut,
)
from applymate.services import crud

router = APIRouter(tags=["applications"])


@router.post("/applications", response_model=ApplicationOut)
def create_application(payload: ApplicationCreate, db: Session = Depends(get_db)) -> Application:
    return crud.create_application(db, payload)


@router.get("/applications", response_model=list[ApplicationOut])
def list_applications(
    student_id: int | None = Query(default=None), db: Session = Depends(get_db)
) -> list[Application]:
    return crud.list_applications(db, student_id)


@router.get("/applications/{application_id}", response_model=ApplicationOut)
def get_application(application_id: int, db: Session = Depends(get_db)) -> Application:
    return crud.get_or_404(db, Application, application_id)


@router.patch("/applications/{application_id}", response_model=ApplicationOut)
def update_application(
    application_id: int, payload: ApplicationUpdate, db: Session = Depends(get_db)
) -> Application:
    return crud.update_application(db, application_id, payload)


@router.post("/reminders", response_model=ReminderOut)
def create_reminder(payload: ReminderCreate, db: Session = Depends(get_db)) -> Reminder:
    return crud.create_reminder(db, payload)


@router.get("/applications/{application_id}/reminders", response_model=list[ReminderOut])
def list_reminders(application_id: int, db: Session = Depends(get_db)) -> list[Reminder]:
    return crud.list_reminders(db, application_id)


@router.get("/applications/{application_id}/calls", response_model=list[CallRecordOut])
def list_calls(application_id: int, db: Session = Depends(get_db)) -> list[CallRecord]:
    return crud.list_calls(db, application_id)
