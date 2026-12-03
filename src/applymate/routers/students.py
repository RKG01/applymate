from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import Student
from applymate.schemas import StudentCreate, StudentOut, StudentUpdate
from applymate.services import crud

router = APIRouter(prefix="/students", tags=["students"])


@router.post("", response_model=StudentOut)
def create_student(payload: StudentCreate, db: Session = Depends(get_db)) -> Student:
    return crud.create_student(db, payload)


@router.get("", response_model=list[StudentOut])
def list_students(db: Session = Depends(get_db)) -> list[Student]:
    return crud.list_students(db)


@router.get("/{student_id}", response_model=StudentOut)
def get_student(student_id: int, db: Session = Depends(get_db)) -> Student:
    return crud.get_or_404(db, Student, student_id)


@router.patch("/{student_id}", response_model=StudentOut)
def update_student(student_id: int, payload: StudentUpdate, db: Session = Depends(get_db)) -> Student:
    return crud.update_student(db, student_id, payload)
