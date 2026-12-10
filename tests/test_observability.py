import io
import json
import logging
import sys
import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import add_rates
from prometheus_client import REGISTRY
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app import scheduler
from app.db import get_engine, get_session
from app.logs import JsonFormatter
from app.main import app
from app.services import customers


@pytest.fixture
def logs():
    """Return a function giving every JSON log entry so far, optionally by event."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)

    def entries(event=None):
        parsed = [json.loads(line) for line in stream.getvalue().splitlines()]
        return [e for e in parsed if event is None or e["event"] == event]

    yield entries
    logging.getLogger().removeHandler(handler)


@pytest.fixture
def quote(client, session):
    add_rates(session, datetime.now(UTC) - timedelta(hours=1))
    customer_id = client.post("/customers").json()["id"]
    client.post(
        f"/customers/{customer_id}/balances/credit",
        json={"currency": "USD", "amount": "1000"},
    )
    return client.post(
        "/quotes",
        headers={"X-Request-ID": "quote-request"},
        json={
            "customer_id": customer_id,
            "source_currency": "USD",
            "destination_currency": "KES",
            "source_amount": "100",
        },
    ).json()


def execute(client, quote, request_id="execute-request", key="secret-key"):
    return client.post(
        f"/quotes/{quote['id']}/execute",
        headers={"X-Request-ID": request_id},
        json={"customer_id": quote["customer_id"], "idempotency_key": key},
    )


# --- Tracing -----------------------------------------------------------------


def test_quote_and_execution_logs_are_linked(client, logs, quote):
    transaction = execute(client, quote).json()

    (quoted,) = logs("quote")
    assert quoted["correlation_id"] == "quote-request"
    assert quoted["outcome"] == "created"
    assert quoted["quote_id"] == quote["id"]
    assert quoted["customer_id"] == quote["customer_id"]

    (executed,) = logs("execution")
    assert executed["correlation_id"] == "execute-request"
    assert executed["quote_correlation_id"] == "quote-request"
    assert executed["outcome"] == "executed"
    assert executed["quote_id"] == quote["id"]
    assert executed["transaction_id"] == transaction["id"]
    assert executed["customer_id"] == quote["customer_id"]


def test_refused_executions_are_linked_too(client, session, logs, quote):
    session.execute(text("UPDATE quotes SET expires_at = clock_timestamp()"))
    session.commit()

    execute(client, quote)

    (entry,) = logs("execution")
    assert entry["outcome"] == "quote_expired"
    assert entry["quote_correlation_id"] == "quote-request"
    assert entry["level"] == "INFO"


def test_replays_are_logged_with_the_original_transaction(client, logs, quote):
    first = execute(client, quote, "first").json()
    execute(client, quote, "second")

    replay = logs("execution")[-1]
    assert (replay["correlation_id"], replay["outcome"]) == ("second", "replayed")
    assert replay["transaction_id"] == first["id"]


def test_unexpected_execution_failure_is_logged_as_an_error(
    client, session, logs, quote
):
    session.execute(
        text("ALTER TABLE transactions ADD CONSTRAINT ck_test CHECK (false)")
    )
    session.commit()
    try:
        execute(client, quote)
    finally:
        session.execute(text("ALTER TABLE transactions DROP CONSTRAINT ck_test"))
        session.commit()

    (entry,) = logs("execution")
    assert (entry["level"], entry["outcome"]) == ("ERROR", "internal_error")
    assert entry["quote_correlation_id"] == "quote-request"


def test_refused_quote_is_logged(client, logs, quote):
    client.post(
        "/quotes",
        json={
            "customer_id": quote["customer_id"],
            "source_currency": "USD",
            "destination_currency": "USD",
            "source_amount": "1",
        },
    )
    assert logs("quote")[-1]["outcome"] == "same_currency"


def test_unexpected_quote_failure_is_counted_and_logged(client, logs, quote):
    before = REGISTRY.get_sample_value("fx_quotes_total", {"outcome": "internal_error"})
    with Session(get_engine()) as session:
        session.execute(text("ALTER TABLE quotes RENAME TO hidden"))
        session.commit()
        try:
            client.post(
                "/quotes",
                json={
                    "customer_id": quote["customer_id"],
                    "source_currency": "USD",
                    "destination_currency": "KES",
                    "source_amount": "1",
                },
            )
        finally:
            session.execute(text("ALTER TABLE hidden RENAME TO quotes"))
            session.commit()

    entry = logs("quote")[-1]
    assert (entry["level"], entry["outcome"]) == ("ERROR", "internal_error")
    after = REGISTRY.get_sample_value("fx_quotes_total", {"outcome": "internal_error"})
    assert after == (before or 0) + 1


def test_idempotency_keys_are_not_logged(client, logs, quote):
    execute(client, quote, key="secret-key")
    assert logs("execution")
    assert "secret-key" not in json.dumps(logs())


def test_each_scheduled_refresh_has_its_own_id(database, logs, monkeypatch):
    twice = threading.Event()
    calls = []

    def broken_provider():
        calls.append(1)
        if len(calls) == 3:
            twice.set()
        raise RuntimeError("bug")

    monkeypatch.setattr(scheduler, "get_providers", broken_provider)
    monkeypatch.setattr(
        "app.main.refresh_forever",
        lambda *_: scheduler.refresh_forever(
            timedelta(milliseconds=10), timedelta(milliseconds=10)
        ),
    )
    with TestClient(app):
        assert twice.wait(timeout=10)

    ids = [e["correlation_id"] for e in logs("scheduled rate refresh crashed")]
    assert len(ids) >= 2
    assert None not in ids
    assert len(set(ids)) == len(ids)


# --- Request logs and metrics ------------------------------------------------


def test_requests_are_logged_by_route_not_by_path(client, logs, quote):
    client.get(f"/quotes/{quote['id']}", headers={"X-Request-ID": "look-up"})

    entry = logs("request")[-1]
    assert entry["correlation_id"] == "look-up"
    assert (entry["method"], entry["status"]) == ("GET", 200)
    assert entry["route"] == "/quotes/{quote_id}"
    assert entry["duration_ms"] > 0


def test_crashed_request_is_logged_as_500(client, logs, monkeypatch):
    def fail(_session):
        raise RuntimeError("bug")

    monkeypatch.setattr(customers, "create_customer", fail)
    client.post("/customers", headers={"X-Request-ID": "crash"})

    (entry,) = logs("request")
    assert (entry["status"], entry["correlation_id"]) == (500, "crash")


def request_count(method, route, status):
    return (
        REGISTRY.get_sample_value(
            "fx_http_request_duration_seconds_count",
            {"method": method, "route": route, "status": str(status)},
        )
        or 0
    )


@pytest.mark.parametrize(
    ("method", "path", "labels"),
    [
        ("GET", "/healthz", ("GET", "/healthz", 200)),
        ("GET", "/quotes/not-a-uuid", ("GET", "/quotes/{quote_id}", 422)),
        ("GET", "/made-up/path", ("GET", "unmatched", 404)),
        ("MADEUP", "/made-up/path", ("OTHER", "unmatched", 404)),
    ],
)
def test_requests_are_timed_with_bounded_labels(client, method, path, labels):
    before = request_count(*labels)
    client.request(method, path)
    assert request_count(*labels) == before + 1


def test_unreachable_database_cause_is_logged(logs):
    def dead_session():
        engine = create_engine("postgresql+psycopg://fx:hunter2@127.0.0.1:1/fx")
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = dead_session
    try:
        response = TestClient(app).get("/healthz")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    (entry,) = logs("database unavailable")
    assert entry["level"] == "ERROR"
    assert "refused" in entry["exception"]
    assert "hunter2" not in json.dumps(logs())


# --- Format ------------------------------------------------------------------


def test_each_entry_is_one_json_line(logs):
    try:
        raise ValueError("two\nlines")
    except ValueError:
        logging.getLogger("test").error("a\nb", exc_info=sys.exc_info())

    (entry,) = logs()  # parsing fails if an entry spans lines
    assert entry["event"] == "a\nb"
    assert "two\nlines" in entry["exception"]
    assert datetime.fromisoformat(entry["time"]).tzinfo is not None
