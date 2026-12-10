"""Pure pricing: spread, routing and rounding. See SPEC.md, "Rates, spread and routing"."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Context, Decimal, localcontext
from enum import StrEnum

from app.currency import Currency

CENT = Decimal("0.01")
# Rounding half up can give the customer half a cent too much. From 1.00 upwards, a
# spread of at least 0.5% always costs more than that, so rounding never beats mid.
MIN_CREDIT = Decimal("1.00")
MIN_SPREAD = Decimal("0.005")
RATE_SCALE = Decimal("1E-12")
# Wide enough that every product is exact, leaving one division per price.
_CONTEXT = Context(prec=80, rounding=ROUND_DOWN)

# (base, quote): the mid is how many units of quote one unit of base buys.
_PAIRS = (
    (Currency.USD, Currency.EUR),
    (Currency.USD, Currency.KES),
    (Currency.USD, Currency.NGN),
    (Currency.EUR, Currency.KES),
    (Currency.EUR, Currency.NGN),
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
    MID = "mid"  # the first leg of a routed pair: divide, with no spread


@dataclass(frozen=True)
class PairRate:
    base: Currency
    quote: Currency
    mid: Decimal
    bid: Decimal
    ask: Decimal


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
        legs = _legs(source, destination, usd_rates, spread)
        multiplier = divisor = Decimal(1)
        for leg in legs:
            if leg.side is Side.BID:
                multiplier *= leg.rate
            else:
                divisor *= leg.rate

        exact = amount * multiplier / divisor
        credit = exact.quantize(CENT, ROUND_HALF_UP)
        effective_rate = (multiplier / divisor).quantize(RATE_SCALE, ROUND_DOWN)

    if exact < MIN_CREDIT:
        raise AmountTooSmallError
    return Price(credit, effective_rate, legs)


def all_pair_rates(
    usd_rates: Mapping[Currency, Decimal], spread: Decimal
) -> list[PairRate]:
    with localcontext(_CONTEXT):
        return [_pair_rate(base, quote, usd_rates, spread) for base, quote in _PAIRS]


def _legs(
    source: Currency,
    destination: Currency,
    usd_rates: Mapping[Currency, Decimal],
    spread: Decimal,
) -> tuple[Leg, ...]:
    if (source, destination) in _PAIRS or (destination, source) in _PAIRS:
        return (_leg(source, destination, usd_rates, spread),)
    # KES/NGN goes through USD and pays the spread once, on the second leg.
    mid = usd_rates[source]
    return (
        Leg(source, Currency.USD, mid, Side.MID, mid),
        _leg(Currency.USD, destination, usd_rates, spread),
    )


def _leg(
    source: Currency,
    destination: Currency,
    usd_rates: Mapping[Currency, Decimal],
    spread: Decimal,
) -> Leg:
    if (source, destination) in _PAIRS:
        pair = _pair_rate(source, destination, usd_rates, spread)
        return Leg(source, destination, pair.mid, Side.BID, pair.bid)
    pair = _pair_rate(destination, source, usd_rates, spread)
    return Leg(source, destination, pair.mid, Side.ASK, pair.ask)


def _pair_rate(
    base: Currency,
    quote: Currency,
    usd_rates: Mapping[Currency, Decimal],
    spread: Decimal,
) -> PairRate:
    if base == Currency.USD:
        mid = usd_rates[quote]
    else:
        mid = (usd_rates[quote] / usd_rates[base]).quantize(RATE_SCALE, ROUND_HALF_UP)
    return PairRate(base, quote, mid, mid * (1 - spread), mid * (1 + spread))
