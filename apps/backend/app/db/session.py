from collections.abc import Generator
from sqlite3 import Connection

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


def enable_sqlite_foreign_keys(connection: Connection, _record: object) -> None:
    connection.execute("PRAGMA foreign_keys=ON")


def check_sqlite_integrity(engine: Engine) -> None:
    if engine.dialect.name == "sqlite":
        with engine.connect() as connection:
            violation = connection.exec_driver_sql("PRAGMA foreign_key_check").first()
        if violation is not None:
            raise RuntimeError(
                f"SQLite foreign key violation in {violation[0]!r} referencing {violation[2]!r}. "
                "Check a backup with PRAGMA foreign_key_check before starting the API."
            )


engine = create_engine(settings.database_url, future=True, pool_pre_ping=True, hide_parameters=True)
if engine.dialect.name == "sqlite":
    event.listen(engine, "connect", enable_sqlite_foreign_keys)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, class_=Session)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
