import os
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache

from app.pricing import MIN_SPREAD


@dataclass(frozen=True)
class Settings:
    database_url: str
    log_level: str
    spread: Decimal
    stale_spread: Decimal
    rates_url: str
    backup_rates_url: str
    rates_timeout: timedelta
    refresh_interval: timedelta
    max_fetch_age: timedelta
    max_provider_age: timedelta
    rate_cutoff: timedelta
    first_retry: timedelta
    max_rate_jump: Decimal
    max_source_gap: Decimal

    def __post_init__(self) -> None:
        if self.stale_spread < self.spread:
            raise ValueError("FX_STALE_SPREAD must not be below FX_SPREAD")


@lru_cache
def get_settings() -> Settings:
    """Read the environment. Defaults come from SPEC.md."""
    return Settings(
        database_url=os.environ.get(
            "DATABASE_URL", "postgresql+psycopg://fx:fx@localhost:5544/fx"
        ),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        spread=_spread("FX_SPREAD", "0.01"),
        stale_spread=_spread("FX_STALE_SPREAD", "0.03"),
        rates_url=os.environ.get(
            "FX_RATES_URL", "https://open.er-api.com/v6/latest/USD"
        ),
        backup_rates_url=os.environ.get(
            "FX_BACKUP_RATES_URL", "https://www.floatrates.com/daily/usd.json"
        ),
        rates_timeout=_seconds("FX_RATES_TIMEOUT_SECONDS", 5),
        refresh_interval=_seconds("FX_REFRESH_INTERVAL_SECONDS", 60 * 60),
        max_fetch_age=_seconds("FX_MAX_FETCH_AGE_SECONDS", 2 * 60 * 60),
        max_provider_age=_seconds("FX_MAX_PROVIDER_AGE_SECONDS", 26 * 60 * 60),
        rate_cutoff=_seconds("FX_RATE_CUTOFF_SECONDS", 36 * 60 * 60),
        first_retry=_seconds("FX_FIRST_RETRY_SECONDS", 60),
        max_rate_jump=_fraction("FX_MAX_RATE_JUMP", "0.10"),
        max_source_gap=_fraction("FX_MAX_SOURCE_GAP", "0.05"),
    )


def _seconds(name: str, default: int) -> timedelta:
    value = float(os.environ.get(name, default))
    if not 0 < value < float("inf"):
        raise ValueError(f"{name} must be a positive number of seconds")
    return timedelta(seconds=value)


def _spread(name: str, default: str) -> Decimal:
    return _fraction(name, default, MIN_SPREAD)


def _fraction(name: str, default: str, minimum: Decimal = Decimal(0)) -> Decimal:
    value = Decimal(os.environ.get(name, default))
    if not value.is_finite() or not minimum <= value < 1:
        raise ValueError(f"{name} must be at least {minimum} and below 1")
    return value
