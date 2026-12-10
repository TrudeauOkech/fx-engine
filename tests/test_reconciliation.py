import pytest
from sqlalchemy import text

from app import reconcile
from app.services.reconciliation import find_mismatches


@pytest.fixture
def customer_id(client):
    created = client.post("/customers").json()["id"]
    for amount in ("100", "0.25"):
        client.post(
            f"/customers/{created}/balances/credit",
            json={"currency": "USD", "amount": amount},
        )
    return created


def test_matching_balances_pass(session, customer_id):
    assert find_mismatches(session) == []
    assert reconcile.main() == 0


@pytest.mark.parametrize(
    ("currency", "balance", "ledger_total"),
    [("USD", "100.26", "100.25"), ("KES", "5.00", "0")],  # KES has no ledger entries
)
def test_balance_changed_outside_the_ledger_is_reported(
    session, customer_id, caplog, currency, balance, ledger_total
):
    session.execute(
        text("UPDATE balances SET amount = :amount WHERE currency = :currency"),
        {"amount": balance, "currency": currency},
    )
    session.commit()

    assert reconcile.main() == 1
    (record,) = [r for r in caplog.records if r.message == "balance mismatch"]
    assert record.fields == {
        "customer_id": customer_id,
        "currency": currency,
        "balance": balance,
        "ledger_total": ledger_total,
    }


def test_missing_ledger_entry_is_reported(session, customer_id):
    session.execute(text("DELETE FROM ledger_entries WHERE amount = 0.25"))
    session.commit()
    assert reconcile.main() == 1
