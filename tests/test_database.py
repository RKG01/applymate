from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from applymate.database import _engine_kwargs, configure_sqlite_engine
from applymate.services.scheduler import _jobstore, _jobstore_url


def _sqlite_pragmas(engine):
    with engine.connect() as connection:
        journal_mode = connection.execute(text("PRAGMA journal_mode")).scalar_one()
        busy_timeout = connection.execute(text("PRAGMA busy_timeout")).scalar_one()
    return journal_mode, busy_timeout


def test_app_sqlite_engine_uses_wal_busy_timeout_and_connection_timeout(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'applymate.db').as_posix()}"
    engine = create_engine(database_url, **_engine_kwargs(database_url))
    configure_sqlite_engine(engine)

    assert _engine_kwargs(database_url)["connect_args"]["timeout"] == 15
    assert _sqlite_pragmas(engine) == ("wal", 15000)

    engine.dispose()


def test_scheduler_uses_separate_sqlite_jobstore_with_wal(tmp_path):
    app_database_url = f"sqlite:///{(tmp_path / 'applymate.db').as_posix()}"
    jobstore_url = _jobstore_url(app_database_url)
    jobstore_path = make_url(jobstore_url).database
    jobstore = _jobstore(jobstore_url)

    try:
        assert jobstore_path == (tmp_path / "applymate_jobs.sqlite3").as_posix()
        assert jobstore_path != make_url(app_database_url).database
        assert jobstore.engine.url == make_url(jobstore_url)
        assert _sqlite_pragmas(jobstore.engine) == ("wal", 15000)
    finally:
        jobstore.shutdown()
