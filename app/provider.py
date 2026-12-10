import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx

from app.config import get_settings
from app.currency import Currency
from app.pricing import RATE_SCALE

_MAX_RATE = Decimal(10**12)  # the storage limit of NUMERIC(24, 12)
_CLOCK_SKEW = timedelta(minutes=5)
_QUOTED = [currency for currency in Currency if currency is not Currency.USD]


class ProviderError(Exception):
    """The provider gave no usable rates. The message is for logs, not clients."""


@dataclass(frozen=True)
class ProviderRates:
    source: str
    as_of: datetime
    usd_rates: dict[Currency, Decimal]


class RateProvider(Protocol):
    @property
    def source(self) -> str: ...

    def fetch(self) -> ProviderRates:
        """Return current rates or raise ProviderError."""
        ...


@dataclass(frozen=True)
class HttpProvider:
    source: str
    url: str
    timeout: timedelta
    parse: Callable[[dict[str, Any]], tuple[datetime, dict[Currency, Decimal]]]

    def fetch(self) -> ProviderRates:
        as_of, usd_rates = self.parse(_json_object(asyncio.run(self._download())))
        # A future time would look fresh for too long and make real updates look old.
        if as_of > datetime.now(UTC) + _CLOCK_SKEW:
            raise ProviderError("update time is in the future")
        return ProviderRates(self.source, as_of, usd_rates)

    async def _download(self) -> bytes:
        # httpx timeouts apply per read, so a server trickling bytes could hold the
        # connection open indefinitely. asyncio.timeout caps the whole request.
        try:
            async with (
                asyncio.timeout(self.timeout.total_seconds()),
                httpx.AsyncClient(timeout=None) as client,
            ):
                response = await client.get(self.url)
                response.raise_for_status()
                return response.content
        except TimeoutError as exc:
            raise ProviderError(f"no response within {self.timeout}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"request failed: {exc!r}") from exc


def open_er_api(url: str, timeout: timedelta) -> HttpProvider:
    return HttpProvider("open.er-api.com", url, timeout, _parse_open_er_api)


def float_rates(url: str, timeout: timedelta) -> HttpProvider:
    return HttpProvider("floatrates.com", url, timeout, _parse_float_rates)


def get_providers() -> list[RateProvider]:
    settings = get_settings()
    return [
        open_er_api(settings.rates_url, settings.rates_timeout),
        float_rates(settings.backup_rates_url, settings.rates_timeout),
    ]


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _json_object(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body, parse_float=Decimal, parse_constant=_reject_constant)
    except ValueError as exc:
        raise ProviderError("response is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderError("response is not a JSON object")
    return data


def _parse_open_er_api(
    data: dict[str, Any],
) -> tuple[datetime, dict[Currency, Decimal]]:
    if data.get("result") != "success":
        raise ProviderError("response does not report success")
    if data.get("base_code") != "USD":
        raise ProviderError("base currency is not USD")
    rates = data.get("rates")
    if not isinstance(rates, dict):
        raise ProviderError("rates are missing")
    return _as_of(data.get("time_last_update_unix")), {
        currency: _rate(currency, rates.get(currency)) for currency in _QUOTED
    }


def _parse_float_rates(
    data: dict[str, Any],
) -> tuple[datetime, dict[Currency, Decimal]]:
    """One entry per currency, each with its own rate and update time."""
    times = []
    usd_rates: dict[Currency, Decimal] = {}
    for currency in _QUOTED:
        entry = data.get(currency.lower())
        if not isinstance(entry, dict):
            raise ProviderError(f"{currency} is missing")
        rate = entry.get("rate")
        if isinstance(rate, str):  # sometimes sent as text
            try:
                rate = Decimal(rate)
            except InvalidOperation as exc:
                raise ProviderError(f"{currency} rate is not a number") from exc
        usd_rates[currency] = _rate(currency, rate)
        try:
            times.append(parsedate_to_datetime(entry["date"]).astimezone(UTC))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise ProviderError(f"{currency} update time is invalid") from exc
    return min(times), usd_rates


def _as_of(value: Any) -> datetime:
    if type(value) is not int:
        raise ProviderError("update time is missing or not an integer")
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise ProviderError("update time is out of range") from exc


def _rate(currency: Currency, value: Any) -> Decimal:
    # type() rather than isinstance(), because bool is an int.
    if type(value) not in (int, Decimal):
        raise ProviderError(f"{currency} rate is missing or not a number")
    rate = Decimal(value)
    if not rate.is_finite() or not 0 < rate < _MAX_RATE:
        raise ProviderError(f"{currency} rate is out of range")
    rate = rate.quantize(RATE_SCALE, ROUND_HALF_UP)
    if rate == 0:
        raise ProviderError(f"{currency} rate is too small to store")
    return rate
