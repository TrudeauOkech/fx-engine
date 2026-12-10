import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

import httpx

from app.config import get_settings
from app.currency import Currency
from app.pricing import RATE_SCALE

_MAX_RATE = Decimal(10**12)  # the storage limit of NUMERIC(24, 12)
_CLOCK_SKEW = timedelta(minutes=5)


class ProviderError(Exception):
    """The provider gave no usable rates. The message is for logs, not clients."""


@dataclass(frozen=True)
class ProviderRates:
    as_of: datetime
    usd_rates: dict[Currency, Decimal]


class RateProvider(Protocol):
    def fetch(self) -> ProviderRates:
        """Return current rates or raise ProviderError."""
        ...


class OpenErApi:
    def __init__(self, url: str, timeout: float) -> None:
        self._url = url
        self._timeout = timeout

    def fetch(self) -> ProviderRates:
        return _parse(asyncio.run(self._download()))

    async def _download(self) -> bytes:
        # httpx timeouts apply per read, so a server trickling bytes could hold the
        # connection open indefinitely. asyncio.timeout caps the whole request.
        try:
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(timeout=None) as client,
            ):
                response = await client.get(self._url)
                response.raise_for_status()
                return response.content
        except TimeoutError as exc:
            raise ProviderError(f"no response within {self._timeout}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"request failed: {exc!r}") from exc


def get_provider() -> RateProvider:
    settings = get_settings()
    return OpenErApi(settings.rates_url, settings.rates_timeout)


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _parse(body: bytes) -> ProviderRates:
    try:
        data = json.loads(
            body, parse_float=Decimal, parse_constant=_reject_constant
        )
    except ValueError as exc:
        raise ProviderError("response is not valid JSON") from exc

    if not isinstance(data, dict) or data.get("result") != "success":
        raise ProviderError("response does not report success")
    if data.get("base_code") != "USD":
        raise ProviderError("base currency is not USD")
    rates = data.get("rates")
    if not isinstance(rates, dict):
        raise ProviderError("rates are missing")

    return ProviderRates(
        as_of=_as_of(data.get("time_last_update_unix")),
        usd_rates={
            currency: _rate(currency, rates.get(currency))
            for currency in Currency
            if currency is not Currency.USD
        },
    )


def _as_of(value: Any) -> datetime:
    if type(value) is not int:
        raise ProviderError("update time is missing or not an integer")
    try:
        as_of = datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise ProviderError("update time is out of range") from exc
    # A future time would look fresh for too long and make later real updates look old.
    if as_of > datetime.now(UTC) + _CLOCK_SKEW:
        raise ProviderError("update time is in the future")
    return as_of


def _rate(currency: Currency, value: Any) -> Decimal:
    # type() rather than isinstance(), because bool is an int.
    if type(value) not in (int, Decimal):
        raise ProviderError(f"{currency} rate is missing or not a number")
    rate = Decimal(value)
    if not 0 < rate < _MAX_RATE:
        raise ProviderError(f"{currency} rate is out of range")
    rate = rate.quantize(RATE_SCALE, ROUND_HALF_UP)
    if rate == 0:
        raise ProviderError(f"{currency} rate is too small to store")
    return rate
