import re

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import get_session
from app.main import app
from app.services import customers


def test_migrations_match_models(migrated_database, alembic_config):
    command.check(alembic_config)


def test_healthz_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_healthz_reports_unreachable_database():
    def dead_session():
        engine = create_engine("postgresql+psycopg://fx:fx@127.0.0.1:1/fx")
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = dead_session
    try:
        response = TestClient(app).get("/healthz")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"


def test_supplied_request_id_is_returned(client):
    response = client.get("/healthz", headers={"X-Request-ID": "abc-123"})
    assert response.headers["X-Request-ID"] == "abc-123"


def test_unsafe_request_id_is_replaced(client):
    response = client.get("/healthz", headers={"X-Request-ID": "bad id {}"})
    assert re.fullmatch(r"[0-9a-f-]{36}", response.headers["X-Request-ID"])


def test_unexpected_error_hides_details_but_is_traceable(client, monkeypatch):
    def fail(_session):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(customers, "create_customer", fail)
    response = client.post("/customers", headers={"X-Request-ID": "trace-me"})

    assert response.status_code == 500
    assert "hunter2" not in response.text
    assert response.json()["error"]["correlation_id"] == "trace-me"
    assert response.headers.get_list("X-Request-ID") == ["trace-me"]


def test_unknown_path_uses_the_error_format(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert set(response.json()["error"]) == {"code", "message", "correlation_id"}
