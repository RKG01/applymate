from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import Document, IncomingMessage
from applymate.schemas import DocumentCreate, DocumentOut, MessageCreate, MessageOut
from applymate.services import crud
from applymate.services.pipeline import ingest_message, reprocess_message

router = APIRouter(tags=["messages"])


@router.post("/messages", response_model=MessageOut)
def create_message(payload: MessageCreate, db: Session = Depends(get_db)) -> IncomingMessage:
    return ingest_message(db, payload)


@router.post("/messages/{message_id}/reprocess", response_model=MessageOut)
def reprocess(message_id: int, db: Session = Depends(get_db)) -> IncomingMessage:
    return reprocess_message(db, message_id)


@router.get("/messages", response_model=list[MessageOut])
def list_messages(
    student_id: int | None = Query(default=None), db: Session = Depends(get_db)
) -> list[IncomingMessage]:
    return crud.list_messages(db, student_id)


@router.get("/messages/{message_id}", response_model=MessageOut)
def get_message(message_id: int, db: Session = Depends(get_db)) -> IncomingMessage:
    return crud.get_or_404(db, IncomingMessage, message_id)


@router.post("/messages/{message_id}/documents", response_model=DocumentOut)
def add_document(message_id: int, payload: DocumentCreate, db: Session = Depends(get_db)) -> Document:
    return crud.add_document(db, message_id, payload)


@router.get("/messages/{message_id}/documents", response_model=list[DocumentOut])
def list_documents(message_id: int, db: Session = Depends(get_db)) -> list[Document]:
    return crud.list_documents(db, message_id)
