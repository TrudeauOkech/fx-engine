import logging
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.currency import Currency
from app.errors import AppError, not_found
from app.metrics import QUOTES
from app.models import Customer, Quote
from app.outcomes import record_outcome
from app.pricing import AmountTooSmallError, SameCurrencyError, price
from app.services.rates import get_quote_terms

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
    with record_outcome(logger, "quote", QUOTES, customer_id=customer_id) as result:
        if session.get(Customer, customer_id) is None:
            raise not_found("customer")
        snapshot, spread, now = get_quote_terms(session)
        try:
            priced = price(source, destination, amount, snapshot.usd_rates, spread)
        except SameCurrencyError as exc:
            raise AppError(
                422, "same_currency", "Source and destination currencies must differ."
            ) from exc
        except AmountTooSmallError as exc:
            raise AppError(
                422,
                "amount_too_small",
                "The converted amount is below the 1.00 minimum.",
            ) from exc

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
            created_at=now,
            expires_at=now + QUOTE_TTL,
        )
        session.add(quote)
        session.commit()
        result |= {"outcome": "created", "quote_id": quote.id, "spread": spread}
        return quote


def get_quote(session: Session, quote_id: uuid.UUID) -> Quote:
    quote = session.get(Quote, quote_id)
    if quote is None:
        raise not_found("quote")
    return quote
