from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import WatchedSender
from applymate.schemas import WatchedSenderCreate, WatchedSenderOut
from applymate.services import crud

router = APIRouter(tags=["watched-senders"])


@router.post("/students/{student_id}/watched-senders", response_model=WatchedSenderOut)
def add_sender(
    student_id: int, payload: WatchedSenderCreate, db: Session = Depends(get_db)
) -> WatchedSender:
    return crud.add_watched_sender(db, student_id, payload)


@router.get("/students/{student_id}/watched-senders", response_model=list[WatchedSenderOut])
def list_senders(student_id: int, db: Session = Depends(get_db)) -> list[WatchedSender]:
    return crud.list_watched_senders(db, student_id)


@router.delete("/watched-senders/{sender_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_sender(sender_id: int, db: Session = Depends(get_db)) -> None:
    crud.delete_watched_sender(db, sender_id)
