from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row, func, select
from sqlalchemy.orm import Session

from app.models import Balance, LedgerEntry


def find_mismatches(session: Session) -> Sequence[Row[Any]]:
    """Balances that differ from the sum of their ledger entries."""
    ledger = (
        select(
            LedgerEntry.customer_id,
            LedgerEntry.currency,
            func.sum(LedgerEntry.amount).label("total"),
        )
        .group_by(LedgerEntry.customer_id, LedgerEntry.currency)
        .subquery()
    )
    expected = func.coalesce(ledger.c.total, 0)
    # One statement sees one moment in time, so conversions can carry on meanwhile.
    # Every ledger entry has a balance row (foreign key), so none is missed.
    return session.execute(
        select(
            Balance.customer_id,
            Balance.currency,
            Balance.amount,
            expected.label("ledger_total"),
        )
        .outerjoin(
            ledger,
            (ledger.c.customer_id == Balance.customer_id)
            & (ledger.c.currency == Balance.currency),
        )
        .where(Balance.amount != expected)
        .order_by(Balance.customer_id, Balance.currency)
    ).all()
