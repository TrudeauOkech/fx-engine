import logging
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.currency import Currency
from app.errors import AppError
from app.metrics import RATE_REFRESHES
from app.models import RateSnapshot
from app.provider import ProviderError, ProviderRates, RateProvider

logger = logging.getLogger(__name__)


class RefreshOutcome(StrEnum):
    STORED = "stored"
    RENEWED = "renewed"


def refresh_rates(session: Session, provider: RateProvider) -> RefreshOutcome:
    try:
        # Fetch before touching the session, so no transaction spans the HTTP call.
        fetched = provider.fetch()
        outcome = _store(session, fetched)
    except ProviderError as exc:
        RATE_REFRESHES.labels("failed").inc()
        logger.warning("rate refresh failed, keeping last snapshot: %s", exc)
        raise AppError(
            503, "rate_refresh_failed", "Exchange rates could not be refreshed."
        ) from exc
    RATE_REFRESHES.labels(outcome).inc()
    logger.info("rate refresh", extra={"fields": {"outcome": outcome}})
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


def get_latest_snapshot(session: Session) -> tuple[RateSnapshot, bool]:
    """Return the newest snapshot and whether it is too old to quote from."""
    row = session.execute(
        select(RateSnapshot, func.clock_timestamp())
        .order_by(RateSnapshot.provider_as_of.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        raise AppError(503, "rates_unavailable", "No exchange rates are available yet.")
    snapshot, now = row
    return snapshot, _is_stale(snapshot, now)


def get_fresh_snapshot(session: Session) -> RateSnapshot:
    snapshot, stale = get_latest_snapshot(session)
    if stale:
        raise AppError(503, "rates_stale", "Exchange rates are too old to quote from.")
    return snapshot


def _is_stale(snapshot: RateSnapshot, now: datetime) -> bool:
    settings = get_settings()
    return (
        now - snapshot.fetched_at > settings.max_fetch_age
        or now - snapshot.provider_as_of > settings.max_provider_age
    )
