from decimal import Decimal
from fractions import Fraction
from itertools import permutations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from app.currency import Currency
from app.pricing import AmountTooSmallError, SameCurrencyError, price

USD, EUR, KES, NGN = Currency.USD, Currency.EUR, Currency.KES, Currency.NGN
SPREAD = Decimal("0.01")
RATES = {EUR: Decimal("0.8"), KES: Decimal("130"), NGN: Decimal("1400")}

ALL_PAIRS = list(permutations(Currency, 2))
ONE_WAY, ASK = Fraction(99, 100), Fraction(101, 100)

amounts = st.decimals("0.01", "1000000000000", places=2)
usd_rates = st.fixed_dictionaries(
    {
        EUR: st.decimals("0.5", "1.5", places=6),
        KES: st.decimals("50", "500", places=6),
        NGN: st.decimals("500", "5000", places=6),
    }
)


def expected_rate(source, destination, rates) -> Fraction:
    """The spec written out pair by pair in exact fractions, sharing no app code."""
    e, k, n = (Fraction(rates[c]) for c in (EUR, KES, NGN))
    ek, en = (Fraction(round(x * 10**12), 10**12) for x in (k / e, n / e))
    return {
        (USD, EUR): e * ONE_WAY,
        (EUR, USD): 1 / (e * ASK),
        (USD, KES): k * ONE_WAY,
        (KES, USD): 1 / (k * ASK),
        (USD, NGN): n * ONE_WAY,
        (NGN, USD): 1 / (n * ASK),
        (EUR, KES): ek * ONE_WAY,
        (KES, EUR): 1 / (ek * ASK),
        (EUR, NGN): en * ONE_WAY,
        (NGN, EUR): 1 / (en * ASK),
        (KES, NGN): 1 / (k * ASK) * n * ONE_WAY,
        (NGN, KES): 1 / (n * ASK) * k * ONE_WAY,
    }[source, destination]


def credited(source, destination, amount, rates) -> Decimal:
    try:
        return price(source, destination, amount, rates, SPREAD).destination_amount
    except AmountTooSmallError:
        return Decimal(0)


def test_all_twelve_pairs_are_covered():
    assert len(ALL_PAIRS) == 12


@settings(max_examples=1000)
@given(st.sampled_from(ALL_PAIRS), amounts, usd_rates)
def test_credit_is_the_exact_value_rounded_down_to_the_cent(pair, amount, rates):
    exact_cents = Fraction(amount) * expected_rate(*pair, rates) * 100
    expected = Decimal(exact_cents.numerator // exact_cents.denominator) / 100

    assert credited(*pair, amount, rates) == expected


@settings(max_examples=1000)
@given(st.sampled_from(ALL_PAIRS), amounts, usd_rates)
def test_round_trip_never_profits(pair, amount, rates):
    source, destination = pair
    there = credited(source, destination, amount, rates)
    assume(there > 0)

    assert credited(destination, source, there, rates) <= amount


@settings(max_examples=1000)
@given(st.permutations(list(Currency)), st.integers(3, 4), amounts, usd_rates)
def test_longer_cycles_never_profit(order, length, amount, rates):
    cycle = order[:length]
    held = amount
    for source, destination in zip(cycle, cycle[1:] + cycle[:1]):
        held = credited(source, destination, held, rates)
        assume(held > 0)

    assert held <= amount


@pytest.mark.parametrize(
    ("source", "destination", "amount", "expected"),
    [
        (USD, KES, "100", "12870.00"),  # 100 * 130 * 0.99
        (KES, USD, "13130", "100.00"),  # 13130 / (130 * 1.01)
        (EUR, KES, "100", "16087.50"),  # 100 * (130 / 0.8) * 0.99
        (KES, NGN, "13130", "138600.00"),  # 100 USD, then * 1400 * 0.99
        (NGN, KES, "141400", "12870.00"),  # 100 USD, then * 130 * 0.99
    ],
)
def test_worked_examples(source, destination, amount, expected):
    result = price(source, destination, Decimal(amount), RATES, SPREAD)
    assert result.destination_amount == Decimal(expected)


def test_credit_just_below_a_cent_is_not_rounded_up():
    # 0.14 * 0.8 * 0.99 = 0.11088; 0.15 * 0.8 * 0.99 = 0.1188
    assert credited(USD, EUR, Decimal("0.14"), RATES) == Decimal("0.11")
    assert credited(USD, EUR, Decimal("0.15"), RATES) == Decimal("0.11")


def test_tiny_conversion_cannot_be_farmed():
    # SPEC.md's example: half-up rounding would credit $0.01 here.
    rates = RATES | {NGN: Decimal("1374.60111")}
    with pytest.raises(AmountTooSmallError):
        price(NGN, USD, Decimal("6.95"), rates, SPREAD)


def test_only_kes_ngn_is_routed_and_always_through_usd():
    for source, destination in ALL_PAIRS:
        legs = price(source, destination, Decimal("10000"), RATES, SPREAD).legs
        path = [legs[0].source, *(leg.destination for leg in legs)]
        if {source, destination} == {KES, NGN}:
            assert path == [source, USD, destination]
        else:
            assert path == [source, destination]


def test_same_currency_is_rejected():
    with pytest.raises(SameCurrencyError):
        price(USD, USD, Decimal("1"), RATES, SPREAD)
