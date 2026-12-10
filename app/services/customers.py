import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.currency import Currency
from app.errors import not_found
from app.models import Balance, Customer
from app.services.balances import adjust_balance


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
        raise not_found("customer")
    return list(balances)


def credit_balance(
    session: Session, customer_id: uuid.UUID, currency: Currency, amount: Decimal
) -> Balance:
    balance = adjust_balance(session, customer_id, currency, amount)
    if balance is None:
        raise not_found("customer")
    session.commit()
    return balance
