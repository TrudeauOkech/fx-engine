"""Pure pricing: spread, routing and rounding. See SPEC.md, "Rates, spread and routing"."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Context, Decimal, localcontext
from enum import StrEnum

from app.currency import Currency

CENT = Decimal("0.01")
RATE_SCALE = Decimal("1E-12")
# Wide enough that every product is exact. Truncating then means the one division
# can never push a credit up across a cent boundary.
_CONTEXT = Context(prec=80, rounding=ROUND_DOWN)

# (base, quote): the mid is how many units of quote one unit of base buys.
_PAIRS = frozenset(
    {
        (Currency.USD, Currency.EUR),
        (Currency.USD, Currency.KES),
        (Currency.USD, Currency.NGN),
        (Currency.EUR, Currency.KES),
        (Currency.EUR, Currency.NGN),
    }
)


class PricingError(ValueError):
    pass


class SameCurrencyError(PricingError):
    pass


class AmountTooSmallError(PricingError):
    pass


class Side(StrEnum):
    BID = "bid"  # the customer sells the base: multiply
    ASK = "ask"  # the customer buys the base: divide


@dataclass(frozen=True)
class Leg:
    source: Currency
    destination: Currency
    mid: Decimal
    side: Side
    rate: Decimal


@dataclass(frozen=True)
class Price:
    destination_amount: Decimal
    # For display and audit only; destination_amount is not computed from it.
    effective_rate: Decimal
    legs: tuple[Leg, ...]


def price(
    source: Currency,
    destination: Currency,
    amount: Decimal,
    usd_rates: Mapping[Currency, Decimal],
    spread: Decimal,
) -> Price:
    """Price a conversion. `usd_rates` maps EUR, KES and NGN to units per 1 USD."""
    if source == destination:
        raise SameCurrencyError

    with localcontext(_CONTEXT):
        legs = tuple(
            _leg(a, b, usd_rates, spread) for a, b in _route(source, destination)
        )
        multiplier = divisor = Decimal(1)
        for leg in legs:
            if leg.side is Side.BID:
                multiplier *= leg.rate
            else:
                divisor *= leg.rate

        credit = (amount * multiplier / divisor).quantize(CENT, ROUND_DOWN)
        effective_rate = (multiplier / divisor).quantize(RATE_SCALE, ROUND_DOWN)

    if credit == 0:
        raise AmountTooSmallError
    return Price(credit, effective_rate, legs)


def _route(
    source: Currency, destination: Currency
) -> tuple[tuple[Currency, Currency], ...]:
    if {(source, destination), (destination, source)} & _PAIRS:
        return ((source, destination),)
    return ((source, Currency.USD), (Currency.USD, destination))


def _leg(
    source: Currency,
    destination: Currency,
    usd_rates: Mapping[Currency, Decimal],
    spread: Decimal,
) -> Leg:
    if (source, destination) in _PAIRS:
        mid = _mid(source, destination, usd_rates)
        return Leg(source, destination, mid, Side.BID, mid * (1 - spread))
    mid = _mid(destination, source, usd_rates)
    return Leg(source, destination, mid, Side.ASK, mid * (1 + spread))


def _mid(
    base: Currency, quote: Currency, usd_rates: Mapping[Currency, Decimal]
) -> Decimal:
    if base == Currency.USD:
        return usd_rates[quote]
    return (usd_rates[quote] / usd_rates[base]).quantize(RATE_SCALE, ROUND_HALF_UP)
