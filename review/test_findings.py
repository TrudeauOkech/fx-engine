"""Evidence for REVIEW.md. A passing test here means the bug is confirmed.

Tests named test_fix_* apply the fix REVIEW.md recommends and check that it works.

    uv run --with flask==3.0.0 pytest review -s
"""

from collections import Counter
from decimal import Decimal

import pytest

D = Decimal


def quote(code, source="USD", destination="KES", amount="100"):
    response = code.client.post(
        "/quotes",
        json={"from_currency": source, "to_currency": destination, "amount": amount},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def convert(code, source, destination, amount):
    body = quote(code, source, destination, str(amount))
    result = code.client.post(f"/quotes/{body['quote_id']}/execute").get_json()
    return D(result["final_amount"])


def transactions(code, quote_id):
    with code.db.get_db() as connection:
        return connection.execute(
            "SELECT count(*) FROM transactions WHERE quote_id = ?", (quote_id,)
        ).fetchone()[0]


# --- 1. KES/NGN is priced by multiplying rates that point in opposite directions ---


def test_kes_ngn_cross_rate_is_wildly_wrong(load):
    code = load()
    ngn = convert(code, "KES", "NGN", 100)
    kes = convert(code, "NGN", "KES", 100)
    print(
        f"\n100 KES pays {ngn} NGN (fair: 1142.86); 100 NGN pays {kes} KES (fair: 8.75)"
    )

    assert ngn > 16_000 * D("1142.86")
    assert kes > 2_000_000 * D("8.75")


# --- 2. One quote executes many times -----------------------------------------------


def race(code, url, execute_together, keys, rounds=20):
    executed = []
    statuses = Counter()
    for _ in range(rounds):
        quote_id = quote(code)["quote_id"]
        responses = execute_together(url, quote_id, keys(quote_id))
        statuses.update(r.status_code for r in responses)
        executed.append(transactions(code, quote_id))
    return executed, statuses


NO_KEYS = lambda _: [None] * 20
DIFFERENT_KEYS = lambda q: [f"{q}-{i}" for i in range(20)]
SAME_KEY = lambda q: [q] * 20


@pytest.mark.parametrize("keys", [NO_KEYS, DIFFERENT_KEYS], ids=["none", "different"])
def test_parallel_requests_execute_one_quote_repeatedly(
    load, serve, execute_together, keys
):
    code = load()
    executed, statuses = race(code, serve(code), execute_together, keys)
    print(f"\nexecutions per quote: {executed}; {dict(statuses)}")

    assert max(executed) > 1


ONE_EXECUTION = [
    (
        "fx",
        """                conn.execute(
                    "UPDATE quotes SET executed = 1, executed_at = ? "
                    "WHERE id = ?",
                    (now.isoformat(), quote_id),
                )
""",
        """                updated = conn.execute(
                    "UPDATE quotes SET executed = 1, executed_at = ? "
                    "WHERE id = ? AND executed = 0",
                    (now.isoformat(), quote_id),
                ).rowcount
                if updated == 0:
                    raise ValueError("quote already executed")
""",
    ),
    (
        "db",
        "                quote_id TEXT NOT NULL,\n",
        "                quote_id TEXT NOT NULL UNIQUE,\n",
    ),
]


def test_fix_conditional_update_executes_once(load, serve, execute_together):
    code = load(*ONE_EXECUTION)
    executed, statuses = race(code, serve(code), execute_together, NO_KEYS)
    print(f"\nexecutions per quote: {executed}; {dict(statuses)}")

    assert set(executed) == {1}
    assert statuses == {200: 20, 400: 380}


# --- 3. Every conversion is at or better than mid, so round trips profit ------------


@pytest.mark.parametrize(
    "path", ["USD EUR USD", "USD KES USD", "EUR NGN EUR", "NGN USD NGN"]
)
def test_round_trips_profit(load, path):
    code = load()
    first, second, _ = path.split()
    back = convert(code, second, first, convert(code, first, second, 1000))
    print(f"\n1000 {first} -> {second} -> {back} {first}")

    assert back > 1004


def test_repeating_a_round_trip_compounds(load):
    code = load()
    usd = D(1000)
    for _ in range(70):
        usd = convert(code, "EUR", "USD", convert(code, "USD", "EUR", usd))
    print(f"\n1000 USD after 70 USD/EUR round trips: {usd}")

    assert usd > 2000


PRICING = [
    ("fx", 'return direct["sell"]', 'return direct["buy"]'),
    (
        "fx",
        """            mid = (inverse["buy"] + inverse["sell"]) / 2
            return Decimal("1") / mid
""",
        """            return Decimal("1") / inverse["sell"]
""",
    ),
    (
        "fx",
        """        leg1 = self.rates.get(f"{from_ccy}/USD") or self.rates.get(
            f"USD/{from_ccy}"
        )
        leg2 = self.rates.get(f"USD/{to_ccy}") or self.rates.get(
            f"{to_ccy}/USD"
        )
        if leg1 and leg2:
            return leg1["sell"] * leg2["sell"]
""",
        """        if "USD" not in (from_ccy, to_ccy):
            return self._effective_rate(from_ccy, "USD") * self._effective_rate(
                "USD", to_ccy
            )
""",
    ),
]


def test_fix_pricing_charges_the_spread_both_ways(load):
    code = load(*PRICING)
    currencies = ("USD", "EUR", "KES", "NGN")
    for first in currencies:
        for second in currencies:
            if first != second:
                there = convert(code, first, second, 10_000)
                back = convert(code, second, first, there)
                assert D(9_750) < back < D(9_910), (first, second, back)

    assert D("11.2") < convert(code, "KES", "NGN", 1000) / 1000 < D("11.43")
    unknown = code.client.post(
        "/quotes", json={"from_currency": "GBP", "to_currency": "KES", "amount": "1"}
    )
    assert unknown.status_code == 400


# --- 4. Execution reprices instead of honouring the quote ----------------------------


def test_execution_ignores_the_quoted_price(load):
    code = load()
    quoted = quote(code)
    code.rates._SEED_MID["USD/KES"] = D("120.00")
    code.client.post("/rates/refresh")

    result = code.client.post(f"/quotes/{quoted['quote_id']}/execute").get_json()
    print(f"\nquoted {quoted['final_amount']}, executed {result['final_amount']}")

    assert quoted["final_amount"] == "13014.75"
    assert result["final_amount"] == "12060.00"


# --- 5. Quotes are calculated in floating point ----------------------------------------


def test_float_changes_the_quoted_amount(load):
    code = load()
    body = quote(code, "USD", "EUR", "38975")
    exact = D("38975") * D(body["rate"])
    print(f"\nexact {exact}, quoted {body['final_amount']}")

    assert exact == D("36036.285")
    assert body["final_amount"] == "36036.28"  # HALF_UP should give 36036.29
    result = code.client.post(f"/quotes/{body['quote_id']}/execute").get_json()
    assert result["final_amount"] == "36036.29"


def test_float_error_grows_with_the_amount(load):
    code = load()
    body = quote(code, "USD", "NGN", "123456789012345.67")
    exact = (D(body["amount"]) * D(body["rate"])).quantize(D("0.01"))
    error = abs(D(body["final_amount"]) - exact)
    print(f"\nfloat error on a huge quote: {error} NGN")

    assert error > 1


# --- 6. An idempotency key is not tied to its quote ------------------------------------


def test_reused_key_reports_success_for_a_quote_that_never_ran(load):
    code = load()
    first, second = quote(code), quote(code, "USD", "EUR", "5000")
    key = {"Idempotency-Key": "payment-1"}

    code.client.post(f"/quotes/{first['quote_id']}/execute", headers=key)
    response = code.client.post(f"/quotes/{second['quote_id']}/execute", headers=key)

    assert response.status_code == 200
    assert response.get_json()["quote_id"] == first["quote_id"]
    assert transactions(code, second["quote_id"]) == 0


def test_key_returns_a_result_for_a_quote_that_does_not_exist(load):
    code = load()
    key = {"Idempotency-Key": "payment-1"}
    code.client.post(f"/quotes/{quote(code)['quote_id']}/execute", headers=key)

    assert code.client.post("/quotes/made-up/execute", headers=key).status_code == 200


# --- 8. Parallel retries with one key get errors ----------------------------------------


def test_parallel_retries_with_one_key_get_errors(load, serve, execute_together):
    code = load()
    executed, statuses = race(code, serve(code), execute_together, SAME_KEY)
    print(f"\nexecutions per quote: {executed}; {dict(statuses)}")

    # The key's primary key rolls the duplicates back, so money moves once.
    assert set(executed) == {1}
    assert statuses[500] + statuses[400] > 0


# --- 7. Refresh reports success without fetching anything --------------------------------


def test_old_rates_are_still_quoted(load):
    code = load()
    provider = code.engine.rates
    provider._last_updated = provider._last_updated.replace(year=2020)

    assert quote(code)["final_amount"] == "13014.75"


def test_refresh_claims_fresh_rates_without_fetching(load):
    code = load()
    before = code.client.get("/rates").get_json()
    code.engine.rates._last_updated = code.engine.rates._last_updated.replace(year=2020)

    response = code.client.post("/rates/refresh").get_json()

    assert response["status"] == "ok"
    assert not response["updated_at"].startswith("2020")
    assert code.client.get("/rates").get_json() == before


# --- 9. Bad amounts ----------------------------------------------------------------------


@pytest.mark.parametrize("amount", ["abc", "NaN", "Infinity", "1e30"])
def test_malformed_amount_is_a_server_error(load, amount):
    response = load().client.post(
        "/quotes",
        json={"from_currency": "USD", "to_currency": "KES", "amount": amount},
    )
    assert response.status_code == 500


def test_customer_can_be_quoted_nothing(load):
    assert quote(load(), "KES", "USD", "0.60")["final_amount"] == "0.00"


# --- 10. Running the tests deletes the application's database -------------------------


def test_test_fixture_deletes_the_real_database(load):
    code = load()
    quote_id = quote(code)["quote_id"]
    code.client.post(f"/quotes/{quote_id}/execute")
    assert transactions(code, quote_id) == 1

    code.db.reset_db()  # what planted_bugs/tests/test_fx.py runs before every test

    assert transactions(code, quote_id) == 0


# --- 11. Request IDs are dropped ---------------------------------------------------------


def test_request_id_is_not_logged(load, caplog):
    code = load()
    caplog.set_level("INFO")
    response = code.client.post(
        "/quotes",
        headers={"X-Request-Id": "trace-me"},
        json={"from_currency": "USD", "to_currency": "KES", "amount": "1"},
    )

    assert "created quote" in caplog.text
    assert "trace-me" not in caplog.text
    assert "trace-me" not in str(response.headers)
