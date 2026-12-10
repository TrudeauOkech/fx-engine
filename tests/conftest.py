import os
from collections.abc import Iterator
from pathlib import Path

# Set before any app import: tests truncate tables, so never use the app database.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://fx:fx@localhost:5544/fx_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.orm import Session

from app.db import get_engine
from app.main import app
from app.models import Base


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return Config(Path(__file__).parent.parent / "alembic.ini")


@pytest.fixture(scope="session")
def migrated_database(alembic_config: Config) -> Iterator[None]:
    url = make_url(TEST_DATABASE_URL)
    if not url.database or not url.database.endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test")

    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(
            text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')
        )
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()

    command.upgrade(alembic_config, "head")
    yield
    get_engine().dispose()


@pytest.fixture
def database(migrated_database: None) -> None:
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {tables}"))


@pytest.fixture
def session(database: None) -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session


@pytest.fixture
def client(database: None) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)
