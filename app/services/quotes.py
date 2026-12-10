import logging
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.currency import Currency
from app.errors import AppError, customer_not_found, quote_not_found
from app.metrics import QUOTES
from app.models import Customer, Quote
from app.pricing import AmountTooSmallError, SameCurrencyError, price
from app.services.rates import get_fresh_snapshot

logger = logging.getLogger(__name__)

QUOTE_TTL = timedelta(seconds=60)


def create_quote(
    session: Session,
    customer_id: uuid.UUID,
    source: Currency,
    destination: Currency,
    amount: Decimal,
    correlation_id: str,
) -> Quote:
    try:
        quote = _price_and_store(
            session, customer_id, source, destination, amount, correlation_id
        )
    except AppError as exc:
        _record(exc.code, customer_id=customer_id)
        raise
    _record("created", customer_id=customer_id, quote_id=quote.id)
    return quote


def _record(outcome: str, **fields: object) -> None:
    QUOTES.labels(outcome).inc()
    logger.info("quote", extra={"fields": {"outcome": outcome, **fields}})


def _price_and_store(
    session: Session,
    customer_id: uuid.UUID,
    source: Currency,
    destination: Currency,
    amount: Decimal,
    correlation_id: str,
) -> Quote:
    if session.get(Customer, customer_id) is None:
        raise customer_not_found()
    snapshot = get_fresh_snapshot(session)
    spread = get_settings().spread
    try:
        priced = price(source, destination, amount, snapshot.usd_rates, spread)
    except SameCurrencyError as exc:
        raise AppError(
            422, "same_currency", "Source and destination currencies must differ."
        ) from exc
    except AmountTooSmallError as exc:
        raise AppError(
            422, "amount_too_small", "The converted amount is below the 1.00 minimum."
        ) from exc

    # The database clock also decides expiry, so app server clocks never matter.
    created_at = session.scalars(select(func.clock_timestamp())).one()
    quote = Quote(
        customer_id=customer_id,
        source_currency=source,
        destination_currency=destination,
        source_amount=amount,
        destination_amount=priced.destination_amount,
        effective_rate=priced.effective_rate,
        spread=spread,
        legs=[
            {
                "source": leg.source,
                "destination": leg.destination,
                "side": leg.side,
                "mid": str(leg.mid),
                "rate": str(leg.rate),
            }
            for leg in priced.legs
        ],
        rate_snapshot_id=snapshot.id,
        correlation_id=correlation_id,
        created_at=created_at,
        expires_at=created_at + QUOTE_TTL,
    )
    session.add(quote)
    session.commit()
    return quote


def get_quote(session: Session, quote_id: uuid.UUID) -> Quote:
    quote = session.get(Quote, quote_id)
    if quote is None:
        raise quote_not_found()
    return quote
