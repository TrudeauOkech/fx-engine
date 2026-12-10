import logging
import uuid
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import AppError, quote_not_found
from app.metrics import EXECUTIONS
from app.models import Balance, Quote, Transaction


logger = logging.getLogger(__name__)


def execute_quote(
    session: Session, quote_id: uuid.UUID, customer_id: uuid.UUID, idempotency_key: str
) -> Transaction:
    """Follows the steps in SPEC.md, "Execution". Their order matters."""
    fields: dict[str, object] = {"quote_id": quote_id, "customer_id": customer_id}
    try:
        quote = _lock_quote(session, quote_id, customer_id)
        fields["quote_correlation_id"] = quote.correlation_id
        transaction, outcome = _execute(session, quote, idempotency_key)
        fields["transaction_id"] = transaction.id
    except AppError as exc:
        _record(logging.INFO, exc.code, fields)
        raise
    except Exception:
        _record(logging.ERROR, "internal_error", fields)
        raise
    _record(logging.INFO, outcome, fields)
    return transaction


def _record(level: int, outcome: str, fields: dict[str, object]) -> None:
    EXECUTIONS.labels(outcome).inc()
    logger.log(level, "execution", extra={"fields": {"outcome": outcome, **fields}})


def _lock_quote(
    session: Session, quote_id: uuid.UUID, customer_id: uuid.UUID
) -> Quote:
    # 1. Lock the quote. Other requests for it wait here until this one finishes.
    quote = session.scalars(
        select(Quote)
        .where(Quote.id == quote_id, Quote.customer_id == customer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if quote is None:
        raise quote_not_found()
    return quote


def _execute(
    session: Session, quote: Quote, idempotency_key: str
) -> tuple[Transaction, str]:
    customer_id = quote.customer_id

    # 2. A retry gets the original result, even once the quote is used or expired.
    previous = session.scalars(
        select(Transaction).where(
            Transaction.customer_id == customer_id,
            Transaction.idempotency_key == idempotency_key,
        )
    ).one_or_none()
    if previous is not None:
        if previous.quote_id != quote.id:
            raise _idempotency_conflict()
        return previous, "replayed"

    # 3. A quote is single-use.
    if quote.executed_at is not None:
        raise _already_executed()

    # 4. Lock balances in a fixed order, so opposite conversions cannot deadlock.
    balances = dict(
        session.execute(
            select(Balance.currency, Balance.amount)
            .where(
                Balance.customer_id == customer_id,
                Balance.currency.in_(
                    [quote.source_currency, quote.destination_currency]
                ),
            )
            .order_by(Balance.currency)
            .with_for_update()
        ).all()
    )
    # Check expiry only now that nothing is left to wait for. clock_timestamp() is the
    # current time; now() would be when the transaction began, before any waiting.
    now = session.scalars(select(func.clock_timestamp())).one()
    if now >= quote.expires_at:
        raise AppError(410, "quote_expired", "The quote has expired.")
    if balances[quote.source_currency] < quote.source_amount:
        raise AppError(409, "insufficient_funds", "The source balance is too low.")

    # 5. Move the money and record it.
    _adjust(session, customer_id, quote.source_currency, -quote.source_amount)
    _adjust(session, customer_id, quote.destination_currency, quote.destination_amount)
    transaction = Transaction(
        quote_id=quote.id,
        customer_id=customer_id,
        idempotency_key=idempotency_key,
        source_currency=quote.source_currency,
        destination_currency=quote.destination_currency,
        source_amount=quote.source_amount,
        destination_amount=quote.destination_amount,
        executed_at=now,
    )
    session.add(transaction)
    quote.executed_at = now
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        conflict = _conflict(exc)
        if conflict is None:
            raise
        raise conflict from exc
    return transaction, "executed"


def _adjust(
    session: Session, customer_id: uuid.UUID, currency: str, amount: Decimal
) -> None:
    session.execute(
        update(Balance)
        .where(Balance.customer_id == customer_id, Balance.currency == currency)
        .values(amount=Balance.amount + amount)
    )


def _conflict(exc: IntegrityError) -> AppError | None:
    match exc.orig.diag.constraint_name:
        case "uq_transactions_quote_id":
            return _already_executed()
        case "uq_transactions_customer_id_idempotency_key":
            # The same key was used on two quotes at once, so step 2 saw neither.
            return _idempotency_conflict()
        case _:
            return None


def _already_executed() -> AppError:
    return AppError(
        409, "quote_already_executed", "The quote has already been executed."
    )


def _idempotency_conflict() -> AppError:
    return AppError(
        409,
        "idempotency_conflict",
        "The idempotency key was already used for a different quote.",
    )


def get_transaction(session: Session, transaction_id: uuid.UUID) -> Transaction:
    transaction = session.get(Transaction, transaction_id)
    if transaction is None:
        raise AppError(404, "transaction_not_found", "Transaction not found.")
    return transaction
