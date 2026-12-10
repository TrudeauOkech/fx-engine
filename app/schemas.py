import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WithJsonSchema,
)

from app.currency import Currency
from app.pricing import CENT, Side
from app.services.rates import Freshness, RefreshOutcome

_AMOUNT = r"[0-9]{1,13}(\.[0-9]{1,2})?"


def _parse_amount(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(_AMOUNT, value):
        raise ValueError("must be a decimal string with at most 2 decimal places")
    return Decimal(value).quantize(CENT)


def _without_trailing_zeros(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


Amount = Annotated[
    Decimal,
    BeforeValidator(_parse_amount),
    Field(gt=0, le=Decimal(10**12)),
    WithJsonSchema(
        {"type": "string", "pattern": f"^{_AMOUNT}$", "examples": ["100.00"]}
    ),
]
Rate = Annotated[Decimal, PlainSerializer(_without_trailing_zeros)]


class ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class BalanceOut(ResponseModel):
    currency: Currency
    amount: Decimal


class BalancesOut(ResponseModel):
    balances: list[BalanceOut]


class CustomerOut(BalancesOut):
    id: uuid.UUID


class CreditIn(BaseModel):
    currency: Currency
    amount: Amount


class PairRateOut(ResponseModel):
    """1 base = mid units of quote. Customers sell base at bid and buy it at ask."""

    base: Currency
    quote: Currency
    mid: Rate
    bid: Rate
    ask: Rate


class RatesOut(ResponseModel):
    provider_as_of: datetime
    fetched_at: datetime
    freshness: Freshness
    spread: Rate
    pairs: list[PairRateOut]


class RefreshOut(ResponseModel):
    outcome: RefreshOutcome


class QuoteIn(BaseModel):
    customer_id: uuid.UUID
    source_currency: Currency
    destination_currency: Currency
    source_amount: Amount


class ConversionOut(ResponseModel):
    id: uuid.UUID
    customer_id: uuid.UUID
    source_currency: Currency
    destination_currency: Currency
    source_amount: Decimal
    destination_amount: Decimal


class LegOut(ResponseModel):
    source: Currency
    destination: Currency
    side: Side
    mid: Rate
    rate: Rate


class QuoteOut(ConversionOut):
    effective_rate: Rate
    spread: Rate
    legs: list[LegOut]
    rate_snapshot_id: uuid.UUID
    created_at: datetime
    expires_at: datetime
    executed_at: datetime | None


class ExecuteIn(BaseModel):
    customer_id: uuid.UUID
    # Visible ASCII only: PostgreSQL text cannot hold a NUL, for one.
    idempotency_key: str = Field(pattern=r"^[!-~]{1,255}$")


class TransactionOut(ConversionOut):
    quote_id: uuid.UUID
    executed_at: datetime


class HealthOut(ResponseModel):
    status: str
    database: str
