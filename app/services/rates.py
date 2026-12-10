import logging
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.currency import Currency
from app.errors import AppError
from app.metrics import RATE_REFRESHES
from app.models import RateSnapshot
from app.outcomes import record_outcome
from app.provider import ProviderError, ProviderRates, RateProvider

logger = logging.getLogger(__name__)


class Freshness(StrEnum):
    FRESH = "fresh"
    STALE = "stale"  # quoted with a wider spread
    EXPIRED = "expired"  # not quoted


class QuoteTerms(NamedTuple):
    snapshot: RateSnapshot
    spread: Decimal
    now: datetime  # the database's clock, so app server clocks never matter


class RefreshOutcome(StrEnum):
    STORED = "stored"
    RENEWED = "renewed"


def refresh_rates(session: Session, provider: RateProvider) -> RefreshOutcome:
    """Store the provider's latest rates, or keep the last snapshot if that fails."""
    with record_outcome(logger, "rate refresh", RATE_REFRESHES) as result:
        try:
            # Fetch before touching the session, so no transaction spans the HTTP call.
            fetched = provider.fetch()
            outcome = _store(session, fetched)
        except ProviderError as exc:
            result["reason"] = str(exc)
            raise AppError(
                503, "rate_refresh_failed", "Exchange rates could not be refreshed."
            ) from exc
        result["outcome"] = outcome
        return outcome


def _store(session: Session, fetched: ProviderRates) -> RefreshOutcome:
    latest = session.scalar(select(func.max(RateSnapshot.provider_as_of)))
    if latest is not None and fetched.as_of < latest:
        raise ProviderError(f"rates from {fetched.as_of} are older than {latest}")

    # Two refreshes may store the same update at once; the conflict clause makes the
    # second one a renewal. Rates are deliberately left out of it: they never change.
    session.execute(
        insert(RateSnapshot)
        .values(
            provider_as_of=fetched.as_of,
            eur=fetched.usd_rates[Currency.EUR],
            kes=fetched.usd_rates[Currency.KES],
            ngn=fetched.usd_rates[Currency.NGN],
        )
        .on_conflict_do_update(
            index_elements=[RateSnapshot.provider_as_of],
            set_={"fetched_at": func.clock_timestamp()},
        )
    )
    session.commit()
    return RefreshOutcome.RENEWED if fetched.as_of == latest else RefreshOutcome.STORED


def get_latest_snapshot(session: Session) -> tuple[RateSnapshot, Freshness, datetime]:
    row = session.execute(
        select(RateSnapshot, func.clock_timestamp())
        .order_by(RateSnapshot.provider_as_of.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        raise AppError(503, "rates_unavailable", "No exchange rates are available yet.")
    snapshot, now = row
    return snapshot, _freshness(snapshot, now), now


def get_quote_terms(session: Session) -> QuoteTerms:
    """Return what to quote with, or refuse if rates have expired."""
    snapshot, freshness, now = get_latest_snapshot(session)
    if freshness is Freshness.EXPIRED:
        raise AppError(503, "rates_expired", "Exchange rates are too old to use.")
    return QuoteTerms(snapshot, spread_for(freshness), now)


def spread_for(freshness: Freshness) -> Decimal:
    settings = get_settings()
    return settings.spread if freshness is Freshness.FRESH else settings.stale_spread


def _freshness(snapshot: RateSnapshot, now: datetime) -> Freshness:
    settings = get_settings()
    rate_age = now - snapshot.provider_as_of
    if rate_age > settings.rate_cutoff:
        return Freshness.EXPIRED
    if (
        rate_age > settings.max_provider_age
        or now - snapshot.fetched_at > settings.max_fetch_age
    ):
        return Freshness.STALE
    return Freshness.FRESH
