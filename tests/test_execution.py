import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from helpers import add_rates
from prometheus_client import REGISTRY
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.currency import Currency
from app.db import get_engine, new_session
from app.errors import AppError
from app.models import LedgerEntry, Quote, Transaction
from app.schemas import TransactionOut
from app.services.balances import adjust_balance
from app.services.customers import create_customer, credit_balance, get_balances
from app.services.quotes import create_quote
from app.services.transactions import execute_quote

USD, KES = Currency.USD, Currency.KES
ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def rates(session):
    add_rates(session, datetime.now(UTC) - timedelta(hours=1))


@pytest.fixture
def customer_id(session):
    """A customer holding 1000.00 USD."""
    return new_customer(session, "1000.00")


def new_customer(session, usd):
    customer_id = create_customer(session).id
    credit_balance(session, customer_id, USD, Decimal(usd))
    return customer_id


def new_quote(session, customer_id, source=USD, destination=KES, amount="100.00"):
    """By default, 100.00 USD to 12870.00 KES (100 * 130 * 0.99)."""
    return create_quote(
        session, customer_id, source, destination, Decimal(amount), "test"
    ).id


@pytest.fixture
def quote_id(session, customer_id):
    return new_quote(session, customer_id)


def post(client, quote_id, customer_id, key="key-1"):
    return client.post(
        f"/quotes/{quote_id}/execute",
        json={"customer_id": str(customer_id), "idempotency_key": key},
    )


def held(session, customer_id):
    session.rollback()  # start a new transaction, so this reads committed data
    session.expire_all()
    amounts = {b.currency: b.amount for b in get_balances(session, customer_id)}
    # Every balance these tests look at must also be explained by the ledger.
    ledger = session.execute(
        select(LedgerEntry.currency, func.sum(LedgerEntry.amount))
        .where(LedgerEntry.customer_id == customer_id)
        .group_by(LedgerEntry.currency)
    ).all()
    assert amounts == dict.fromkeys(amounts, Decimal(0)) | dict(ledger)
    return amounts


def balances(**amounts):
    return {c: Decimal(amounts.get(c, "0.00")) for c in ("EUR", "KES", "NGN", "USD")}


def transaction_count(session):
    session.rollback()
    return session.scalar(select(func.count()).select_from(Transaction))


def is_executed(session, quote_id):
    session.rollback()
    session.expire_all()
    return session.get(Quote, quote_id).executed_at is not None


BEFORE = balances(USD="1000.00")
AFTER = balances(USD="900.00", KES="12870.00")


def assert_untouched(session, customer_id, quote_id, expected=BEFORE):
    assert held(session, customer_id) == expected
    assert transaction_count(session) == 0
    assert not is_executed(session, quote_id)


def assert_executed_once(session, customer_id, quote_id):
    assert held(session, customer_id) == AFTER
    assert transaction_count(session) == 1
    assert is_executed(session, quote_id)


def expire(session, quote_id):
    session.execute(
        text("UPDATE quotes SET expires_at = clock_timestamp() WHERE id = :id"),
        {"id": quote_id},
    )
    session.commit()


# --- One request at a time ---------------------------------------------------


def test_execution_moves_the_quoted_amounts(client, session, customer_id, quote_id):
    response = post(client, quote_id, customer_id)

    assert response.status_code == 200
    body = response.json()
    assert body["quote_id"] == str(quote_id)
    assert body["customer_id"] == str(customer_id)
    assert (body["source_currency"], body["source_amount"]) == ("USD", "100.00")
    assert body["destination_currency"] == "KES"
    assert body["destination_amount"] == "12870.00"
    assert_executed_once(session, customer_id, quote_id)

    read = client.get(f"/transactions/{body['id']}")
    assert read.status_code == 200
    assert read.json() == body


def test_ledger_explains_each_change(client, session, customer_id, quote_id):
    transaction_id = uuid.UUID(post(client, quote_id, customer_id).json()["id"])

    entries = session.execute(
        select(LedgerEntry.currency, LedgerEntry.amount, LedgerEntry.transaction_id)
        .where(LedgerEntry.customer_id == customer_id)
        .order_by(LedgerEntry.id)
    ).all()
    assert entries == [
        ("USD", Decimal("1000.00"), None),  # the manual credit
        ("USD", Decimal("-100.00"), transaction_id),
        ("KES", Decimal("12870.00"), transaction_id),
    ]


def test_whole_balance_can_be_spent(client, session):
    customer_id = new_customer(session, "100.00")
    quote_id = new_quote(session, customer_id)

    assert post(client, quote_id, customer_id).status_code == 200
    assert held(session, customer_id) == balances(KES="12870.00")


def test_issued_quote_executes_at_its_price_after_rates_change_and_expire(
    client, session, customer_id, quote_id
):
    add_rates(session, datetime.now(UTC) - timedelta(minutes=1), kes="500")
    session.execute(
        text(
            "UPDATE rate_snapshots SET provider_as_of = provider_as_of"
            " - interval '40 hours'"
        )
    )
    session.commit()
    with pytest.raises(AppError, match="too old"):
        new_quote(session, customer_id)

    assert post(client, quote_id, customer_id).status_code == 200
    assert_executed_once(session, customer_id, quote_id)


def test_unknown_transaction_returns_404(client):
    response = client.get(f"/transactions/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "transaction_not_found"


# --- Refusals ----------------------------------------------------------------


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_expired_quote(client, session, customer_id, quote_id):
    expire(session, quote_id)

    assert_error(post(client, quote_id, customer_id), 410, "quote_expired")
    assert_untouched(session, customer_id, quote_id)


def test_unknown_quote(client, customer_id):
    assert_error(post(client, uuid.uuid4(), customer_id), 404, "quote_not_found")


def test_another_customers_quote(client, session, customer_id, quote_id):
    thief = new_customer(session, "1000.00")

    assert_error(post(client, quote_id, thief), 404, "quote_not_found")
    assert_untouched(session, customer_id, quote_id)
    assert held(session, thief) == BEFORE


def test_insufficient_funds_leaves_quote_and_key_usable(client, session):
    customer_id = new_customer(session, "99.99")
    quote_id = new_quote(session, customer_id)

    assert_error(post(client, quote_id, customer_id), 409, "insufficient_funds")
    assert_untouched(session, customer_id, quote_id, balances(USD="99.99"))

    credit_balance(session, customer_id, USD, Decimal("0.01"))
    assert post(client, quote_id, customer_id).status_code == 200
    assert held(session, customer_id) == balances(KES="12870.00")


@pytest.mark.parametrize("key", ["", "a" * 256, "a\x00b", "a b", "a\n", "é", 1, None])
def test_invalid_idempotency_key(client, session, customer_id, quote_id, key):
    assert_error(post(client, quote_id, customer_id, key), 422, "invalid_request")
    assert_untouched(session, customer_id, quote_id)


# --- Idempotency -------------------------------------------------------------


def test_retry_returns_the_original_result_even_after_expiry(
    client, session, customer_id, quote_id
):
    first = post(client, quote_id, customer_id)
    expire(session, quote_id)

    retry = post(client, quote_id, customer_id)

    assert (retry.status_code, retry.json()) == (200, first.json())
    assert_executed_once(session, customer_id, quote_id)


def test_second_key_cannot_execute_a_used_quote(client, session, customer_id, quote_id):
    post(client, quote_id, customer_id)

    response = post(client, quote_id, customer_id, "key-2")

    assert_error(response, 409, "quote_already_executed")
    assert_executed_once(session, customer_id, quote_id)


def test_key_cannot_be_reused_for_another_quote(client, session, customer_id, quote_id):
    other = new_quote(session, customer_id)
    post(client, quote_id, customer_id)

    assert_error(post(client, other, customer_id), 409, "idempotency_conflict")
    assert_executed_once(session, customer_id, quote_id)
    assert not is_executed(session, other)


def test_customers_may_use_the_same_key(client, session, customer_id, quote_id):
    neighbour = new_customer(session, "1000.00")
    neighbours_quote = new_quote(session, neighbour)

    assert post(client, quote_id, customer_id).status_code == 200
    assert post(client, neighbours_quote, neighbour).status_code == 200
    assert held(session, customer_id) == held(session, neighbour) == AFTER


# --- Concurrency -------------------------------------------------------------


def in_parallel(*operations):
    """Run each operation on its own open connection, all released together.

    Returns each result, or the error code if it was refused.
    """
    barrier = threading.Barrier(len(operations))

    def run(operation):
        with Session(get_engine()) as own_session:
            own_session.connection()
            barrier.wait(timeout=10)
            try:
                return operation(own_session)
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(len(operations)) as pool:
        return list(pool.map(run, operations))


def execution(quote_id, customer_id, key):
    return lambda session: execute_quote(session, quote_id, customer_id, key).id


N = 12


def test_parallel_retries_with_one_key_execute_once(session, customer_id, quote_id):
    results = in_parallel(*[execution(quote_id, customer_id, "same")] * N)

    assert len(set(results)) == 1
    assert isinstance(results[0], uuid.UUID)
    assert_executed_once(session, customer_id, quote_id)


def test_parallel_requests_with_different_keys_execute_once(
    session, customer_id, quote_id
):
    results = in_parallel(
        *[execution(quote_id, customer_id, f"key-{i}") for i in range(N)]
    )

    refused = [r for r in results if r == "quote_already_executed"]
    succeeded = [r for r in results if isinstance(r, uuid.UUID)]
    assert (len(succeeded), len(refused)) == (1, N - 1)
    assert_executed_once(session, customer_id, quote_id)


def test_one_key_on_parallel_quotes_executes_one(session, customer_id):
    quotes = [new_quote(session, customer_id) for _ in range(N)]

    results = in_parallel(*[execution(q, customer_id, "same") for q in quotes])

    refused = [r for r in results if r == "idempotency_conflict"]
    assert len(refused) == N - 1
    assert held(session, customer_id) == AFTER
    assert transaction_count(session) == 1
    assert sum(is_executed(session, q) for q in quotes) == 1


def test_parallel_quotes_never_overdraw(session):
    customer_id = new_customer(session, "350.00")
    quotes = [new_quote(session, customer_id) for _ in range(N)]

    results = in_parallel(*[execution(q, customer_id, str(q)) for q in quotes])

    assert results.count("insufficient_funds") == N - 3
    assert held(session, customer_id) == balances(USD="50.00", KES="38610.00")
    assert transaction_count(session) == 3


def test_opposite_conversions_and_credits_do_not_deadlock(session, customer_id):
    credit_balance(session, customer_id, KES, Decimal("131300.00"))
    rounds = 5
    for _ in range(rounds):
        out = [new_quote(session, customer_id) for _ in range(4)]
        # 1313 KES to 10.00 USD (1313 / (130 * 1.01))
        back = [new_quote(session, customer_id, KES, USD, "1313.00") for _ in range(4)]
        credits = [
            lambda s: credit_balance(s, customer_id, USD, Decimal("100.00")).currency
        ] * 4
        results = in_parallel(
            *[execution(q, customer_id, str(q)) for q in out + back], *credits
        )
        kinds = Counter(type(r) if isinstance(r, uuid.UUID) else r for r in results)
        assert kinds == {uuid.UUID: 8, USD: 4}

    # Per round: USD -400 +40 +400, KES +51480 -5252.
    assert held(session, customer_id) == balances(
        USD=1000 + 40 * rounds, KES=131300 + 46228 * rounds
    )


def wait_until_blocked(session):
    for _ in range(500):
        blocked = session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                " AND datname = current_database()"
            )
        )
        session.rollback()
        if blocked:
            return
        time.sleep(0.01)
    raise AssertionError("nothing is waiting for a lock")


def test_quote_that_expires_while_waiting_for_its_lock_is_refused(
    session, customer_id, quote_id
):
    with Session(get_engine()) as holder, ThreadPoolExecutor(1) as pool:
        holder.execute(
            text(
                "UPDATE quotes SET expires_at = clock_timestamp() + interval '1 hour'"
                " WHERE id = :id"
            ),
            {"id": quote_id},
        )
        waiting = pool.submit(in_parallel, execution(quote_id, customer_id, "key-1"))
        wait_until_blocked(session)
        # Expires after the waiter's transaction began, but before it gets the lock.
        holder.execute(
            text("UPDATE quotes SET expires_at = clock_timestamp() WHERE id = :id"),
            {"id": quote_id},
        )
        holder.commit()

        assert waiting.result(timeout=10) == ["quote_expired"]
    assert_untouched(session, customer_id, quote_id)


def test_quote_that_expires_while_waiting_for_a_balance_is_refused(
    session, customer_id, quote_id
):
    with Session(get_engine()) as holder, ThreadPoolExecutor(1) as pool:
        holder.execute(text("SELECT 1 FROM balances FOR UPDATE"))
        session.execute(
            text(
                "UPDATE quotes SET expires_at = clock_timestamp() + interval '1 second'"
                " WHERE id = :id"
            ),
            {"id": quote_id},
        )
        session.commit()
        waiting = pool.submit(in_parallel, execution(quote_id, customer_id, "key-1"))
        wait_until_blocked(session)
        time.sleep(1.1)
        holder.rollback()

        assert waiting.result(timeout=10) == ["quote_expired"]
    assert_untouched(session, customer_id, quote_id)


# --- Interrupted executions --------------------------------------------------


def run_until_killed(when, quote_id, customer_id, key):
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tests" / "killed_execution.py"),
            when,
            str(quote_id),
            str(customer_id),
            key,
        ],
        env=os.environ | {"PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == -signal.SIGKILL, result.stderr
    return result.stdout.strip()


def test_process_killed_between_debit_and_credit_changes_nothing(
    client, session, customer_id, quote_id
):
    debited_to = run_until_killed("before-credit", quote_id, customer_id, "key-1")

    assert debited_to == "900.00"  # the debit had happened when the process died
    assert_untouched(session, customer_id, quote_id)

    # Nothing is left locked or used up: the same request now works.
    assert post(client, quote_id, customer_id, "key-1").status_code == 200
    assert_executed_once(session, customer_id, quote_id)


def test_process_killed_after_commit_can_be_retried_safely(
    client, session, customer_id, quote_id
):
    run_until_killed("after-commit", quote_id, customer_id, "key-1")
    assert_executed_once(session, customer_id, quote_id)
    original = session.scalars(select(Transaction)).one().id

    retry = post(client, quote_id, customer_id, "key-1")

    assert (retry.status_code, retry.json()["id"]) == (200, str(original))
    assert_executed_once(session, customer_id, quote_id)


def test_second_leg_going_negative_undoes_the_first(session, customer_id, quote_id):
    """Skips the balance check, to show the database alone prevents an overdraft."""
    with new_session() as own_session:
        credited = adjust_balance(own_session, customer_id, KES, Decimal("500.00"))
        assert credited.amount == Decimal("500.00")  # the first leg worked

        with pytest.raises(IntegrityError) as caught:
            adjust_balance(own_session, customer_id, USD, Decimal("-1000.01"))

    constraint = caught.value.orig.diag.constraint_name
    assert constraint == "ck_balances_amount_non_negative"
    assert_untouched(session, customer_id, quote_id)


def test_error_between_debit_and_credit_changes_nothing(
    client, session, customer_id, quote_id
):
    updates = []

    def fail_on_credit(conn, cursor, statement, *_):
        if statement.startswith("UPDATE balances"):
            updates.append(statement)
            if len(updates) == 2:
                raise RuntimeError("credit failed")

    event.listen(get_engine(), "before_cursor_execute", fail_on_credit)
    try:
        response = post(client, quote_id, customer_id)
    finally:
        event.remove(get_engine(), "before_cursor_execute", fail_on_credit)

    assert_error(response, 500, "internal_error")
    assert len(updates) == 2
    assert_untouched(session, customer_id, quote_id)


def test_nothing_is_read_after_commit(customer_id, quote_id):
    """So a database failing at that point cannot hide that the money moved."""
    after_commit = None

    def on_commit(conn):
        nonlocal after_commit
        after_commit = []

    def on_statement(conn, cursor, statement, *_):
        if after_commit is not None:
            after_commit.append(statement)

    with new_session() as own_session:
        event.listen(get_engine(), "commit", on_commit)
        event.listen(get_engine(), "before_cursor_execute", on_statement)
        try:
            transaction = execute_quote(own_session, quote_id, customer_id, "key-1")
            TransactionOut.model_validate(transaction)
        finally:
            event.remove(get_engine(), "commit", on_commit)
            event.remove(get_engine(), "before_cursor_execute", on_statement)

    assert after_commit == []


def test_waiting_too_long_for_a_lock_changes_nothing(session, customer_id, quote_id):
    with Session(get_engine()) as holder, new_session() as own_session:
        holder.execute(text("SELECT 1 FROM quotes FOR UPDATE"))
        own_session.execute(text("SET LOCAL lock_timeout = '100ms'"))

        with pytest.raises(OperationalError, match="lock timeout"):
            execute_quote(own_session, quote_id, customer_id, "key-1")

    assert_untouched(session, customer_id, quote_id)


def test_connections_have_timeouts(session):
    settings = ("idle_in_transaction_session_timeout", "lock_timeout")
    values = [session.scalar(text(f"SHOW {name}")) for name in settings]
    assert values == ["30s", "10s"]


# --- Database backstops ------------------------------------------------------


@pytest.mark.parametrize(
    ("keep_quote", "key", "constraint"),
    [
        (True, "key-2", "uq_transactions_quote_id"),
        (False, "key-1", "uq_transactions_customer_id_idempotency_key"),
    ],
)
def test_database_rejects_duplicate_transactions(
    session, customer_id, quote_id, keep_quote, key, constraint
):
    execute_quote(session, quote_id, customer_id, "key-1")
    second = quote_id if keep_quote else new_quote(session, customer_id)

    with pytest.raises(IntegrityError) as caught:
        session.execute(
            text(
                "INSERT INTO transactions SELECT gen_random_uuid(), :quote,"
                " customer_id, :key, source_currency, destination_currency,"
                " source_amount, destination_amount, executed_at FROM transactions"
            ),
            {"quote": second, "key": key},
        )
    assert caught.value.orig.diag.constraint_name == constraint


def test_unrecognised_constraint_failure_is_not_reported_as_a_conflict(
    client, session, customer_id, quote_id
):
    session.execute(
        text("ALTER TABLE transactions ADD CONSTRAINT ck_test CHECK (false)")
    )
    session.commit()
    try:
        response = post(client, quote_id, customer_id)
    finally:
        session.execute(text("ALTER TABLE transactions DROP CONSTRAINT ck_test"))
        session.commit()

    assert_error(response, 500, "internal_error")
    assert_untouched(session, customer_id, quote_id)


def test_execution_outcomes_are_counted(client, customer_id, quote_id):
    outcomes = ("executed", "replayed", "quote_already_executed")

    def counts():
        return [
            REGISTRY.get_sample_value("fx_executions_total", {"outcome": o}) or 0
            for o in outcomes
        ]

    before = counts()
    for key in ("key-1", "key-1", "key-2"):
        post(client, quote_id, customer_id, key)

    assert [b - a for a, b in zip(before, counts())] == [1, 1, 1]
