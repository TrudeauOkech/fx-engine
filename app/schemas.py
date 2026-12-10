import re
import uuid
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.currency import Currency

_AMOUNT = re.compile(r"[0-9]{1,13}(\.[0-9]{1,2})?")


def _parse_amount(value: object) -> Decimal:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise ValueError("must be a decimal string with at most 2 decimal places")
    return Decimal(value)


Amount = Annotated[
    Decimal, BeforeValidator(_parse_amount), Field(gt=0, le=Decimal(10**12))
]


class BalanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    currency: Currency
    amount: Decimal


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    balances: list[BalanceOut]


class BalancesOut(BaseModel):
    balances: list[BalanceOut]


class CreditIn(BaseModel):
    currency: Currency
    amount: Amount
