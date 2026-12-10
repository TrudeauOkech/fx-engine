import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.currency import Currency
from app.pricing import CENT, Side
from app.services.rates import Freshness, RefreshOutcome

_AMOUNT = re.compile(r"[0-9]{1,13}(\.[0-9]{1,2})?")


def _parse_amount(value: object) -> Decimal:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise ValueError("must be a decimal string with at most 2 decimal places")
    return Decimal(value).quantize(CENT)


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


class PairRateOut(BaseModel):
    """1 base = mid units of quote. Customers sell base at bid and buy it at ask."""

    model_config = ConfigDict(from_attributes=True)

    base: Currency
    quote: Currency
    mid: Decimal
    bid: Decimal
    ask: Decimal


class RatesOut(BaseModel):
    provider_as_of: datetime
    fetched_at: datetime
    freshness: Freshness
    spread: Decimal
    pairs: list[PairRateOut]


class RefreshOut(BaseModel):
    outcome: RefreshOutcome


class QuoteIn(BaseModel):
    customer_id: uuid.UUID
    source_currency: Currency
    destination_currency: Currency
    source_amount: Amount


class LegOut(BaseModel):
    source: Currency
    destination: Currency
    side: Side
    mid: Decimal
    rate: Decimal


class QuoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: uuid.UUID
    source_currency: Currency
    destination_currency: Currency
    source_amount: Decimal
    destination_amount: Decimal
    effective_rate: Decimal
    spread: Decimal
    legs: list[LegOut]
    rate_snapshot_id: uuid.UUID
    created_at: datetime
    expires_at: datetime
    executed_at: datetime | None


class ExecuteIn(BaseModel):
    customer_id: uuid.UUID
    # Visible ASCII only: PostgreSQL text cannot hold a NUL, for one.
    idempotency_key: str = Field(pattern=r"^[!-~]{1,255}$")


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    quote_id: uuid.UUID
    customer_id: uuid.UUID
    source_currency: Currency
    destination_currency: Currency
    source_amount: Decimal
    destination_amount: Decimal
    executed_at: datetime
