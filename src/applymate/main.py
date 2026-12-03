from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.orm import Session

from applymate.config import get_settings
from applymate.database import SessionLocal, init_db
from applymate.routers import (
    applications,
    activity,
    demo,
    gmail,
    messages,
    opportunities,
    students,
    voice,
    watched_senders,
)
from applymate.schemas import HealthOut
from applymate.services.seed import seed_demo_if_empty
from applymate.services.scheduler import start_scheduler, stop_scheduler


def bootstrap() -> None:
    init_db()
    if get_settings().demo_mode:
        db: Session = SessionLocal()
        try:
            seed_demo_if_empty(db)
        finally:
            db.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    bootstrap()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(title="ApplyMate", version="0.1.0", lifespan=lifespan)
bootstrap()
app.include_router(students.router)
app.include_router(watched_senders.router)
app.include_router(messages.router)
app.include_router(opportunities.router)
app.include_router(applications.router)
app.include_router(activity.router)
app.include_router(demo.router)
app.include_router(voice.router)
app.include_router(gmail.router)


@app.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    return HealthOut(status="ok", demo_mode=get_settings().demo_mode)


def run() -> None:
    import uvicorn

    uvicorn.run("applymate.main:app", host="127.0.0.1", port=8000, reload=True)
