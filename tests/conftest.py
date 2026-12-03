import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from applymate.database import Base
from applymate.models import Student


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def student(db):
    row = Student(
        name="Test Student",
        email="student@example.edu",
        phone="+15555550123",
        branch="CSE",
        degree="B.Tech",
        cgpa=8.2,
        graduation_year=2027,
        skills=[],
        timezone="Asia/Kolkata",
        call_consent=False,
        calls_enabled=False,
    )
    db.add(row)
    db.commit()
    return row
