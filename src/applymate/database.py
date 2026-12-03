from collections.abc import Generator
from datetime import datetime, timezone

from sqlalchemy import DateTime, TypeDecorator, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from applymate.config import get_settings


class TZDateTime(TypeDecorator):
    """Store datetimes in UTC; restore tzinfo on read (SQLite is naive)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class Base(DeclarativeBase):
    pass


def _engine_kwargs(url: str) -> dict:
    if url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False, "timeout": 15}}
    return {}


def configure_sqlite_engine(sqlite_engine) -> None:
    if sqlite_engine.dialect.name != "sqlite":
        return

    def set_sqlite_pragmas(connection, _record) -> None:
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
        finally:
            cursor.close()

    event.listen(sqlite_engine, "connect", set_sqlite_pragmas)


settings = get_settings()
engine = create_engine(settings.database_url, **_engine_kwargs(settings.database_url))
configure_sqlite_engine(engine)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from applymate import models  # noqa: F401 — register metadata

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()


def _ensure_sqlite_columns() -> None:
    if not settings.database_url.startswith("sqlite"):
        return
    additions = {
        "students": [("language", "VARCHAR(10) DEFAULT 'en-IN'")],
        "incoming_messages": [("classification", "VARCHAR(40)")],
        "opportunities": [("reminders_stale", "BOOLEAN DEFAULT 0")],
        "applications": [("priority_label", "VARCHAR(16) DEFAULT 'low'")],
        "reminders": [
            ("offset_hours", "INTEGER"),
            ("deadline_snapshot", "DATETIME"),
            ("channel_results", "JSON NOT NULL DEFAULT '{}'"),
        ],
        "call_records": [("deadline_snapshot", "DATETIME")],
    }
    with engine.begin() as conn:
        for table, columns in additions.items():
            rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            names = {row[1] for row in rows}
            for column, ddl in columns:
                if names and column not in names:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                    names.add(column)
        reminder_columns = {
            row[1] for row in conn.execute(text("PRAGMA table_info(reminders)")).fetchall()
        }
        if {"application_id", "type", "offset_hours"} <= reminder_columns:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_reminders_application_type_offset "
                    "ON reminders(application_id, type, offset_hours) "
                    "WHERE offset_hours IS NOT NULL"
                )
            )
