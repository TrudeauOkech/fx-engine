import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.currency import Currency
from app.db import get_engine
from app.services.customers import create_customer, credit_balance, get_balances

ZERO = {"EUR": "0.00", "KES": "0.00", "NGN": "0.00", "USD": "0.00"}


def balances(client, customer_id):
    response = client.get(f"/customers/{customer_id}/balances")
    assert response.status_code == 200
    return {b["currency"]: b["amount"] for b in response.json()["balances"]}


def test_new_customer_has_four_zero_balances(client):
    response = client.post("/customers")

    assert response.status_code == 201
    assert {b["currency"]: b["amount"] for b in response.json()["balances"]} == ZERO
    assert balances(client, response.json()["id"]) == ZERO


def test_credit_changes_only_that_customer_and_currency(client):
    first, second = (client.post("/customers").json()["id"] for _ in range(2))

    client.post(
        f"/customers/{first}/balances/credit", json={"currency": "USD", "amount": "10"}
    )
    response = client.post(
        f"/customers/{first}/balances/credit",
        json={"currency": "USD", "amount": "0.05"},
    )

    assert response.status_code == 200
    assert response.json() == {"currency": "USD", "amount": "10.05"}
    assert balances(client, first) == ZERO | {"USD": "10.05"}
    assert balances(client, second) == ZERO


@pytest.mark.parametrize(
    "amount",
    [
        10, 10.5, True, None, "0", "0.00", "-1", "+1", "1.001", "1.", ".5", "1e3",
        "NaN", "Infinity", "", " 1", "1\n", "١", "1000000000000.01",
        "99999999999999",
    ],
)  # fmt: skip
def test_invalid_credit_amounts_are_rejected(client, amount):
    customer_id = client.post("/customers").json()["id"]

    response = client.post(
        f"/customers/{customer_id}/balances/credit",
        json={"currency": "USD", "amount": amount},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert balances(client, customer_id) == ZERO


def test_largest_credit_is_accepted(client):
    customer_id = client.post("/customers").json()["id"]
    response = client.post(
        f"/customers/{customer_id}/balances/credit",
        json={"currency": "NGN", "amount": "1000000000000.00"},
    )
    assert response.status_code == 200


def test_unsupported_currency_is_rejected(client):
    customer_id = client.post("/customers").json()["id"]
    response = client.post(
        f"/customers/{customer_id}/balances/credit",
        json={"currency": "GBP", "amount": "1"},
    )
    assert response.status_code == 422


def test_unknown_customer_returns_404(client):
    url = f"/customers/{uuid.uuid4()}/balances"

    for response in (
        client.get(url),
        client.post(f"{url}/credit", json={"currency": "USD", "amount": "1"}),
    ):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "customer_not_found"


def test_parallel_credits_are_all_kept(session):
    customer_id = create_customer(session).id
    workers = 10
    barrier = threading.Barrier(workers)

    def credit(_: int) -> None:
        with Session(get_engine()) as own_session:
            own_session.connection()
            barrier.wait(timeout=10)
            credit_balance(own_session, customer_id, Currency.USD, Decimal("1.10"))

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(credit, range(workers)))

    amounts = {b.currency: b.amount for b in get_balances(session, customer_id)}
    assert amounts["USD"] == Decimal("11.00")


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        ("UPDATE balances SET amount = -0.01", "ck_balances_amount_non_negative"),
        (
            "UPDATE balances SET currency = 'GBP' WHERE currency = 'USD'",
            "ck_balances_currency",
        ),
        (
            "INSERT INTO balances SELECT * FROM balances WHERE currency = 'USD'",
            "balances_pkey",
        ),
    ],
)
def test_database_rejects_invalid_balances(session, statement, constraint):
    create_customer(session)

    with pytest.raises(IntegrityError) as caught:
        session.execute(text(statement))

    assert caught.value.orig.diag.constraint_name == constraint
