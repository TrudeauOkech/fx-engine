import uuid
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.currency import Currency
from app.errors import customer_not_found
from app.models import Balance, Customer


def create_customer(session: Session) -> Customer:
    # All balance rows exist from the start, so execution always has rows to lock.
    customer = Customer(
        balances=[Balance(currency=c, amount=Decimal("0.00")) for c in Currency]
    )
    session.add(customer)
    session.commit()
    return customer


def get_balances(session: Session, customer_id: uuid.UUID) -> list[Balance]:
    balances = session.scalars(
        select(Balance)
        .where(Balance.customer_id == customer_id)
        .order_by(Balance.currency)
    ).all()
    if not balances:
        raise customer_not_found()
    return list(balances)


def credit_balance(
    session: Session, customer_id: uuid.UUID, currency: Currency, amount: Decimal
) -> Balance:
    # Adding in SQL keeps parallel credits from overwriting each other.
    balance = session.scalars(
        update(Balance)
        .where(Balance.customer_id == customer_id, Balance.currency == currency)
        .values(amount=Balance.amount + amount)
        .returning(Balance)
    ).one_or_none()
    if balance is None:
        raise customer_not_found()
    # Load before commit: the default expire-on-commit would re-read a later value.
    session.expunge(balance)
    session.commit()
    return balance
