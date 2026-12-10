from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.config import database_url

# Release locks that would otherwise be held by a machine that has lost power, and
# stop requests queueing behind a lock for ever. Either way the request rolls back.
_TIMEOUTS = "-c idle_in_transaction_session_timeout=30s -c lock_timeout=10s"


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        database_url(),
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        # Per server process. Keep processes x 15 below PostgreSQL's 100 connections.
        pool_size=15,
        max_overflow=0,
        connect_args={"connect_timeout": 3, "options": _TIMEOUTS},
    )


def new_session() -> Session:
    # Without expire_on_commit=False, reading a result after commit would query again:
    # slower, and able to fail after the money has already moved.
    return Session(get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with new_session() as session:
        yield session
