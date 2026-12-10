import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.currency import Currency
from app.errors import AppError
from app.metrics import RATE_REFRESHES, RATE_SOURCE_ERRORS, RATES_AS_OF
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


def refresh_rates(
    session: Session, providers: Sequence[RateProvider]
) -> RefreshOutcome:
    """Store plausible new rates, or keep the last snapshot if there are none."""
    with record_outcome(logger, "rate refresh", RATE_REFRESHES) as result:
        # Fetch before touching the session, so no transaction spans the HTTP calls.
        fetched, errors = _fetch_all(providers)
        if errors:
            result["source_errors"] = errors
        try:
            rates = _choose(session, fetched)
        except ProviderError as exc:
            result["reason"] = str(exc)
            raise AppError(
                503, "rate_refresh_failed", "Exchange rates could not be refreshed."
            ) from exc
        outcome = _store(session, rates)
        RATES_AS_OF.set(rates.as_of.timestamp())
        result |= {"outcome": outcome, "source": rates.source}
        return outcome


def _fetch_all(
    providers: Sequence[RateProvider],
) -> tuple[list[ProviderRates], dict[str, str]]:
    fetched = []
    errors = {}
    for provider in providers:
        try:
            fetched.append(provider.fetch())
        except ProviderError as exc:
            RATE_SOURCE_ERRORS.labels(provider.source).inc()
            errors[provider.source] = str(exc)
    return fetched, errors


def _choose(session: Session, fetched: list[ProviderRates]) -> ProviderRates:
    """Pick the first source that is up to date, and check that it is plausible.

    The order matters more than which is newest. If a source that updates more often
    were preferred, losing it would leave only rates older than those stored.
    """
    if not fetched:
        raise ProviderError("no source returned rates")
    latest = _latest_snapshot(session)
    usable = [
        rates
        for rates in fetched
        if latest is None or rates.as_of >= latest.provider_as_of
    ]
    if not usable:
        raise ProviderError("every source is older than the stored rates")

    settings = get_settings()
    oldest = datetime.now(UTC) - settings.max_provider_age
    chosen = next(
        (rates for rates in usable if rates.as_of >= oldest),
        max(usable, key=lambda rates: rates.as_of),
    )
    if latest is not None and chosen.as_of == latest.provider_as_of:
        return chosen  # already stored, so nothing new to check

    others = [rates for rates in fetched if rates is not chosen]
    # A real market move shows up in both sources. A faulty feed shows up in one.
    if any(
        _gap(chosen.usd_rates, other.usd_rates) <= settings.max_source_gap
        for other in others
    ):
        return chosen
    if latest is None and not others:
        return chosen
    if (
        latest is not None
        and _gap(chosen.usd_rates, latest.usd_rates) <= settings.max_rate_jump
    ):
        return chosen
    raise ProviderError(f"rates from {chosen.source} are implausible and unconfirmed")


def _gap(new: Mapping[Currency, Decimal], old: Mapping[Currency, Decimal]) -> Decimal:
    """The largest relative difference in any currency."""
    return max(abs(new[currency] / old[currency] - 1) for currency in new)


def _store(session: Session, fetched: ProviderRates) -> RefreshOutcome:
    latest = _latest_snapshot(session)
    # Two refreshes may store the same update at once; the conflict clause makes the
    # second one a renewal. Rates are deliberately left out of it: they never change.
    session.execute(
        insert(RateSnapshot)
        .values(
            source=fetched.source,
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
    if latest is not None and fetched.as_of == latest.provider_as_of:
        return RefreshOutcome.RENEWED
    return RefreshOutcome.STORED


def _latest_snapshot(session: Session) -> RateSnapshot | None:
    return session.scalars(
        select(RateSnapshot).order_by(RateSnapshot.provider_as_of.desc()).limit(1)
    ).one_or_none()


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
