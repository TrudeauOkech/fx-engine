import os
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache

from app.pricing import MIN_SPREAD

DEFAULT_DATABASE_URL = "postgresql+psycopg://fx:fx@localhost:5544/fx"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def _seconds(name: str, default: int) -> float:
    value = float(os.environ.get(name, default))
    if not 0 < value < float("inf"):
        raise ValueError(f"{name} must be a positive number of seconds")
    return value


def _age(name: str, default: int) -> timedelta:
    return timedelta(seconds=_seconds(name, default))


def _spread(name: str, default: str) -> Decimal:
    spread = Decimal(os.environ.get(name, default))
    if not spread.is_finite() or not MIN_SPREAD <= spread < 1:
        raise ValueError(f"{name} must be at least {MIN_SPREAD} and below 1")
    return spread


@dataclass(frozen=True)
class Settings:
    """Defaults come from SPEC.md; each can be overridden by environment variable."""

    spread: Decimal = field(default_factory=lambda: _spread("FX_SPREAD", "0.01"))
    stale_spread: Decimal = field(
        default_factory=lambda: _spread("FX_STALE_SPREAD", "0.03")
    )
    rates_url: str = field(
        default_factory=lambda: os.environ.get(
            "FX_RATES_URL", "https://open.er-api.com/v6/latest/USD"
        )
    )
    rates_timeout: float = field(
        default_factory=lambda: _seconds("FX_RATES_TIMEOUT_SECONDS", 5)
    )
    refresh_interval: float = field(
        default_factory=lambda: _seconds("FX_REFRESH_INTERVAL_SECONDS", 3600)
    )
    max_fetch_age: timedelta = field(
        default_factory=lambda: _age("FX_MAX_FETCH_AGE_SECONDS", 2 * 3600)
    )
    max_provider_age: timedelta = field(
        default_factory=lambda: _age("FX_MAX_PROVIDER_AGE_SECONDS", 26 * 3600)
    )
    rate_cutoff: timedelta = field(
        default_factory=lambda: _age("FX_RATE_CUTOFF_SECONDS", 36 * 3600)
    )

    def __post_init__(self) -> None:
        if self.stale_spread < self.spread:
            raise ValueError("FX_STALE_SPREAD must not be below FX_SPREAD")


@lru_cache
def get_settings() -> Settings:
    return Settings()
