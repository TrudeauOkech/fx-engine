import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Balance, Customer
from app.schemas import BalanceOut, BalancesOut, CreditIn, CustomerOut
from app.services import customers

router = APIRouter(prefix="/customers")
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("", status_code=201, response_model=CustomerOut)
def create_customer(session: SessionDep) -> Customer:
    return customers.create_customer(session)


@router.get("/{customer_id}/balances", response_model=BalancesOut)
def get_balances(
    customer_id: uuid.UUID, session: SessionDep
) -> dict[str, list[Balance]]:
    return {"balances": customers.get_balances(session, customer_id)}


@router.post("/{customer_id}/balances/credit", response_model=BalanceOut)
def credit_balance(
    customer_id: uuid.UUID, body: CreditIn, session: SessionDep
) -> Balance:
    return customers.credit_balance(session, customer_id, body.currency, body.amount)
