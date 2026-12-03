from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from applymate.database import get_db
from applymate.models import Opportunity, OpportunitySource
from applymate.schemas import OpportunityCreate, OpportunityOut, OpportunitySourceCreate, OpportunitySourceOut
from applymate.services import crud

router = APIRouter(tags=["opportunities"])


@router.post("/opportunities", response_model=OpportunityOut)
def create_opportunity(payload: OpportunityCreate, db: Session = Depends(get_db)) -> Opportunity:
    return crud.create_opportunity(db, payload)


@router.get("/opportunities", response_model=list[OpportunityOut])
def list_opportunities(db: Session = Depends(get_db)) -> list[Opportunity]:
    return crud.list_opportunities(db)


@router.get("/opportunities/{opportunity_id}", response_model=OpportunityOut)
def get_opportunity(opportunity_id: int, db: Session = Depends(get_db)) -> Opportunity:
    return crud.get_or_404(db, Opportunity, opportunity_id)


@router.post("/opportunity-sources", response_model=OpportunitySourceOut)
def attach_source(payload: OpportunitySourceCreate, db: Session = Depends(get_db)) -> OpportunitySource:
    return crud.attach_source(db, payload.opportunity_id, payload.message_id)
