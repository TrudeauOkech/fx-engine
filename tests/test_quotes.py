import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from helpers import add_rates
from prometheus_client import REGISTRY
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.models import Quote
from app.services.customers import create_customer


@pytest.fixture
def snapshot_id(session):
    return add_rates(session, datetime.now(UTC) - timedelta(hours=1))


@pytest.fixture
def customer_id(session):
    return create_customer(session).id


@pytest.fixture
def ask(client, customer_id):
    """Request a quote: 100.00 USD to KES unless overridden."""

    def send(headers=None, **overrides):
        body = {
            "customer_id": str(customer_id),
            "source_currency": "USD",
            "destination_currency": "KES",
            "source_amount": "100.00",
        }
        return client.post("/quotes", json=body | overrides, headers=headers)

    return send


def quote_count(session):
    return session.scalar(select(func.count()).select_from(Quote))


def test_quote_is_priced_stored_and_readable(client, ask, customer_id, snapshot_id):
    # The customer's balance is zero: it is checked at execution, not here.
    response = ask()

    assert response.status_code == 201
    quote = response.json()
    assert quote["customer_id"] == str(customer_id)
    assert quote["rate_snapshot_id"] == str(snapshot_id)
    assert (quote["source_currency"], quote["source_amount"]) == ("USD", "100.00")
    assert quote["destination_currency"] == "KES"
    assert quote["destination_amount"] == "12870.00"  # 100 * 130 * 0.99
    assert Decimal(quote["effective_rate"]) == Decimal("128.7")
    assert Decimal(quote["spread"]) == Decimal("0.01")

    again = client.get(f"/quotes/{quote['id']}")
    assert again.status_code == 200
    assert again.json() == quote


def test_amounts_are_always_shown_with_two_decimals(client, ask, snapshot_id):
    quote = ask(source_amount="100").json()

    assert quote["source_amount"] == "100.00"
    assert client.get(f"/quotes/{quote['id']}").json() == quote


def test_cross_quote_shows_both_legs(ask, snapshot_id):
    quote = ask(
        source_currency="KES", destination_currency="NGN", source_amount="13130"
    ).json()

    assert quote["destination_amount"] == "139986.00"
    legs = [
        (
            x["source"],
            x["destination"],
            x["side"],
            Decimal(x["mid"]),
            Decimal(x["rate"]),
        )
        for x in quote["legs"]
    ]
    assert legs == [
        ("KES", "USD", "mid", Decimal("130"), Decimal("130")),
        ("USD", "NGN", "bid", Decimal("1400"), Decimal("1386")),
    ]


def test_quote_expires_exactly_60_seconds_after_creation(ask, snapshot_id):
    quote = ask().json()
    created, expires = (
        datetime.fromisoformat(quote[k]) for k in ("created_at", "expires_at")
    )

    assert expires - created == timedelta(seconds=60)
    assert abs(datetime.now(UTC) - created) < timedelta(seconds=10)


def test_new_rates_change_new_quotes_but_not_issued_ones(
    client, ask, session, snapshot_id
):
    old = ask().json()
    add_rates(session, datetime.now(UTC), kes="200")

    assert ask().json()["destination_amount"] == "19800.00"
    assert client.get(f"/quotes/{old['id']}").json() == old


def test_quote_saves_its_request_id(ask, session, snapshot_id):
    quote = ask(headers={"X-Request-ID": "quote-trace"}).json()

    stored = session.get(Quote, uuid.UUID(quote["id"]))
    assert stored.correlation_id == "quote-trace"


@pytest.mark.parametrize(
    ("overrides", "status", "code"),
    [
        ({"customer_id": str(uuid.uuid4())}, 404, "customer_not_found"),
        ({"destination_currency": "USD"}, 422, "same_currency"),
        (
            {
                "source_currency": "NGN",
                "destination_currency": "USD",
                "source_amount": "6.95",
            },
            422,
            "amount_too_small",
        ),
        ({"source_currency": "GBP"}, 422, "invalid_request"),
        ({"source_amount": "0"}, 422, "invalid_request"),
        ({"source_amount": "-5"}, 422, "invalid_request"),
        ({"source_amount": "1.001"}, 422, "invalid_request"),
        ({"source_amount": 100}, 422, "invalid_request"),
    ],
)
def test_bad_requests_create_no_quote(
    ask, session, snapshot_id, overrides, status, code
):
    response = ask(**overrides)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert quote_count(session) == 0


def test_no_rates_means_no_quote(ask, session):
    response = ask()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rates_unavailable"
    assert quote_count(session) == 0


def set_rate_age(session, age):
    session.execute(
        text("UPDATE rate_snapshots SET provider_as_of = clock_timestamp() - :age"),
        {"age": age},
    )
    session.commit()


def test_stale_rates_are_quoted_with_the_wider_spread(
    client, ask, session, snapshot_id
):
    issued = ask().json()
    set_rate_age(session, timedelta(hours=30))

    quote = ask().json()

    assert quote["destination_amount"] == "12610.00"  # 100 * 130 * 0.97
    assert Decimal(quote["spread"]) == Decimal("0.03")
    assert client.get(f"/quotes/{issued['id']}").json() == issued


def test_expired_rates_block_new_quotes_but_issued_ones_stay_readable(
    client, ask, session, snapshot_id
):
    issued = ask().json()
    set_rate_age(session, timedelta(hours=37))

    response = ask()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rates_expired"
    assert quote_count(session) == 1
    assert client.get(f"/quotes/{issued['id']}").json() == issued


def test_unknown_quote_returns_404(client):
    response = client.get(f"/quotes/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "quote_not_found"


def test_quote_outcomes_are_counted(ask, snapshot_id):
    def counts():
        return [
            REGISTRY.get_sample_value("fx_quotes_total", {"outcome": o}) or 0
            for o in ("created", "same_currency")
        ]

    before = counts()
    ask()
    ask(destination_currency="USD")

    assert [b - a for a, b in zip(before, counts())] == [1, 1]


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ("source_amount = 0", "ck_quotes_amounts_positive"),
        ("destination_amount = 0", "ck_quotes_amounts_positive"),
        ("source_currency = 'KES'", "ck_quotes_currencies"),
        ("destination_currency = 'GBP'", "ck_quotes_currencies"),
        (f"customer_id = '{uuid.uuid4()}'", "quotes_customer_id_fkey"),
        (f"rate_snapshot_id = '{uuid.uuid4()}'", "quotes_rate_snapshot_id_fkey"),
    ],
)
def test_database_rejects_invalid_quotes(ask, session, snapshot_id, change, constraint):
    ask()
    with pytest.raises(IntegrityError) as caught:
        session.execute(text(f"UPDATE quotes SET {change}"))
    assert caught.value.orig.diag.constraint_name == constraint
