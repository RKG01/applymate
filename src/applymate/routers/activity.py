from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import ActivityLog
from applymate.schemas import ActivityLogOut
from applymate.services import crud

router = APIRouter(tags=["activity"])


@router.get("/students/{student_id}/activity", response_model=list[ActivityLogOut])
def list_activity(student_id: int, db: Session = Depends(get_db)) -> list[ActivityLog]:
    return crud.list_activity(db, student_id)
