import uuid
from decimal import Decimal

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import Balance, LedgerEntry


def adjust_balance(
    session: Session,
    customer_id: uuid.UUID,
    currency: str,
    amount: Decimal,
    transaction_id: uuid.UUID | None = None,
) -> Balance | None:
    """Change a balance and record why. The only place balances change.

    Does not commit. Returns None if the customer does not exist.
    """
    # Adding in SQL keeps parallel changes from overwriting each other.
    balance = session.scalars(
        update(Balance)
        .where(Balance.customer_id == customer_id, Balance.currency == currency)
        .values(amount=Balance.amount + amount)
        .returning(Balance)
        # Let both ledger entries of a conversion be inserted together at commit.
        .execution_options(autoflush=False)
    ).one_or_none()
    if balance is not None:
        session.add(
            LedgerEntry(
                customer_id=customer_id,
                currency=currency,
                amount=amount,
                transaction_id=transaction_id,
            )
        )
    return balance
