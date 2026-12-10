import re

import pytest
from alembic import command

from app.services import customers


def test_migrations_match_models(migrated_database, alembic_config):
    command.check(alembic_config)


def test_healthz_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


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


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/nope", 404, "not_found"),
        ("DELETE", "/customers", 405, "method_not_allowed"),
        ("GET", "/quotes/not-a-uuid", 422, "invalid_request"),
        ("POST", "/quotes", 422, "invalid_request"),
    ],
)
def test_every_error_has_the_same_shape(client, method, path, status, code):
    response = client.request(method, path, headers={"X-Request-ID": "abc"})

    assert response.status_code == status
    error = response.json()["error"]
    assert set(error) == {"code", "message", "correlation_id"}
    assert (error["code"], error["correlation_id"]) == (code, "abc")


def test_unreadable_body_is_an_invalid_request(client):
    response = client.post(
        "/quotes", content=b"\x00" * 5, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_api_docs_describe_what_the_api_does(client):
    schema = client.get("/openapi.json").json()

    assert "HTTPValidationError" not in schema["components"]["schemas"]
    for path, operations in schema["paths"].items():
        for operation in operations.values():
            for status in ("4XX", "5XX"):
                error = operation["responses"][status]["content"]["application/json"]
                assert error["schema"]["$ref"].endswith("/ErrorOut"), path
    amount = schema["components"]["schemas"]["QuoteIn"]["properties"]["source_amount"]
    assert amount["type"] == "string"
