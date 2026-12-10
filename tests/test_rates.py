import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import scheduler
from app.config import get_settings
from app.currency import Currency
from app.db import get_engine
from app.errors import AppError
from app.main import app
from app.models import RateSnapshot
from app.provider import ProviderError, ProviderRates, get_providers
from app.services.rates import RefreshOutcome, get_quote_terms, refresh_rates

NOW = datetime.now(UTC).replace(microsecond=0)


class FakeProvider:
    def __init__(self, result, source="main"):
        self.result = result
        self.source = source

    def fetch(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def rates(as_of=NOW, ngn="1400"):
    return ProviderRates(
        "main",
        as_of,
        {
            Currency.EUR: Decimal("0.8"),
            Currency.KES: Decimal("130"),
            Currency.NGN: Decimal(ngn),
        },
    )


def refresh(session, *results):
    return refresh_rates(
        session, [FakeProvider(r, f"source-{i}") for i, r in enumerate(results)]
    )


def snapshots(session):
    session.expire_all()
    return session.scalars(
        select(RateSnapshot).order_by(RateSnapshot.provider_as_of)
    ).all()


def set_age(session, column, age):
    session.execute(
        text(f"UPDATE rate_snapshots SET {column} = clock_timestamp() - :age"),
        {"age": age},
    )
    session.commit()


def test_new_update_becomes_the_latest(session):
    assert refresh(session, rates(NOW - timedelta(days=1))) == RefreshOutcome.STORED
    assert refresh(session, rates(NOW, ngn="1500")) == RefreshOutcome.STORED

    assert [s.ngn for s in snapshots(session)] == [Decimal("1400"), Decimal("1500")]
    assert get_quote_terms(session).snapshot.ngn == Decimal("1500")


def test_same_timestamp_renews_fetch_time_without_changing_rates(session):
    refresh(session, rates())
    set_age(session, "fetched_at", timedelta(hours=3))
    assert get_quote_terms(session).spread == Decimal("0.03")

    assert refresh(session, rates(ngn="9999")) == RefreshOutcome.RENEWED

    (only,) = snapshots(session)
    assert only.ngn == Decimal("1400")
    terms = get_quote_terms(session)
    assert (terms.snapshot, terms.spread) == (only, Decimal("0.01"))


@pytest.mark.parametrize(
    "failure", [ProviderError("down"), rates(NOW - timedelta(seconds=1), ngn="1")]
)
def test_failed_or_older_update_keeps_the_last_snapshot(session, caplog, failure):
    refresh(session, rates())
    (before,) = snapshots(session)
    fetched_at = before.fetched_at

    with pytest.raises(AppError) as caught:
        refresh(session, failure)

    assert (caught.value.status, caught.value.code) == (503, "rate_refresh_failed")
    assert caplog.records[-1].fields["outcome"] == "rate_refresh_failed"
    assert caplog.records[-1].levelname == "WARNING"
    assert caplog.records[-1].fields["reason"]
    (after,) = snapshots(session)
    assert (after.ngn, after.fetched_at) == (Decimal("1400"), fetched_at)
    assert get_quote_terms(session).snapshot.ngn == Decimal("1400")


# --- Several sources ---------------------------------------------------------


def test_backup_is_used_when_the_main_source_is_down(session, caplog):
    caplog.set_level("INFO")
    refresh(session, ProviderError("down"), rates(ngn="1410"))

    assert get_quote_terms(session).snapshot.ngn == Decimal("1410")
    assert caplog.records[-1].fields["source_errors"] == {"source-0": "down"}
    errors = REGISTRY.get_sample_value(
        "fx_rate_source_errors_total", {"source": "source-0"}
    )
    assert errors >= 1


def test_main_source_is_used_even_if_the_backup_is_newer(session):
    refresh(session, rates(NOW - timedelta(hours=9)), rates(NOW, ngn="1410"))
    assert get_quote_terms(session).snapshot.ngn == Decimal("1400")


def test_backup_is_used_when_the_main_source_stops_updating(session):
    frozen = rates(NOW - timedelta(hours=27))
    refresh(session, frozen)
    refresh(session, frozen, rates(NOW, ngn="1410"))

    assert get_quote_terms(session).snapshot.ngn == Decimal("1410")


def test_source_older_than_the_stored_rates_is_skipped(session):
    refresh(session, rates(NOW - timedelta(hours=2)))
    # The same rates, so that the limit on jumps cannot be what refuses them.
    older = rates(NOW - timedelta(hours=9))
    with pytest.raises(AppError):
        refresh(session, older)
    refresh(session, older, rates(NOW, ngn="1410"))

    stored = [s.ngn for s in snapshots(session)]
    assert stored == [Decimal("1400"), Decimal("1410")]


def test_losing_the_backup_does_not_stop_the_main_source(session):
    main = rates(NOW - timedelta(hours=9))
    refresh(session, main, rates(NOW))
    set_age(session, "fetched_at", timedelta(hours=3))

    assert refresh(session, main, ProviderError("down")) == RefreshOutcome.RENEWED
    assert get_quote_terms(session).spread == Decimal("0.01")


JUMP = rates(NOW, ngn="2100")  # 50% above what is stored


@pytest.fixture
def stored(session):
    refresh(session, rates(NOW - timedelta(hours=9)))


@pytest.mark.parametrize(
    "other",
    [
        [],
        [ProviderError("down")],
        [rates(NOW - timedelta(hours=1), ngn="1400")],  # still shows the old rate
        [rates(NOW - timedelta(hours=1), ngn="1990")],  # 5.5% lower: too far
    ],
)
def test_unconfirmed_jump_is_refused(session, stored, other):
    with pytest.raises(AppError) as caught:
        refresh(session, JUMP, *other)

    assert caught.value.code == "rate_refresh_failed"
    assert get_quote_terms(session).snapshot.ngn == Decimal("1400")


def test_jump_confirmed_by_another_source_is_accepted(session, stored):
    refresh(session, JUMP, rates(NOW - timedelta(hours=1), ngn="2000"))
    assert get_quote_terms(session).snapshot.ngn == Decimal("2100")


@pytest.mark.parametrize(
    ("ngn", "accepted"),
    [("1540", True), ("1541", False), ("1260", True), ("1259", False)],
)
def test_moves_up_to_ten_percent_need_no_confirmation(session, stored, ngn, accepted):
    try:
        refresh(session, rates(NOW, ngn=ngn))
    except AppError:
        assert not accepted
    assert (get_quote_terms(session).snapshot.ngn == Decimal(ngn)) is accepted


def test_first_rates_are_refused_if_the_sources_disagree(session):
    with pytest.raises(AppError):
        refresh(session, rates(), rates(NOW - timedelta(hours=1), ngn="14"))
    assert snapshots(session) == []


def test_snapshot_records_its_source_and_age(session):
    refresh_rates(session, [FakeProvider(rates())])

    assert get_quote_terms(session).snapshot.source == "main"
    as_of = REGISTRY.get_sample_value("fx_rates_as_of_timestamp_seconds")
    assert as_of == NOW.timestamp()


def test_no_transaction_is_open_during_the_fetch(session):
    class Spy(FakeProvider):
        def fetch(self):
            self.in_transaction = session.in_transaction()
            return super().fetch()

    spy = Spy(rates())
    refresh_rates(session, [spy])
    assert spy.in_transaction is False


def test_parallel_refreshes_store_one_snapshot(session):
    workers = 8
    barrier = threading.Barrier(workers)

    class Together(FakeProvider):
        def fetch(self):
            barrier.wait(timeout=10)
            return super().fetch()

    def run(_):
        with Session(get_engine()) as own:
            refresh_rates(own, [Together(rates())])

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(run, range(workers)))

    assert session.scalar(select(func.count()).select_from(RateSnapshot)) == 1


def test_no_snapshot_is_unavailable(session):
    with pytest.raises(AppError) as caught:
        get_quote_terms(session)
    assert (caught.value.status, caught.value.code) == (503, "rates_unavailable")


@pytest.mark.parametrize(
    ("column", "limit"),
    [("fetched_at", timedelta(hours=2)), ("provider_as_of", timedelta(hours=26))],
)
def test_old_rates_cost_more(session, column, limit):
    refresh(session, rates())

    set_age(session, column, limit - timedelta(minutes=1))
    assert get_quote_terms(session).spread == Decimal("0.01")

    set_age(session, column, limit + timedelta(seconds=1))
    assert get_quote_terms(session).spread == Decimal("0.03")


def test_rates_past_the_cutoff_are_refused(session):
    refresh(session, rates())

    set_age(session, "provider_as_of", timedelta(hours=35, minutes=59))
    assert get_quote_terms(session).spread == Decimal("0.03")

    set_age(session, "provider_as_of", timedelta(hours=36, seconds=1))
    with pytest.raises(AppError) as caught:
        get_quote_terms(session)
    assert (caught.value.status, caught.value.code) == (503, "rates_expired")


@pytest.mark.parametrize("column", ["eur", "kes", "ngn"])
def test_database_rejects_non_positive_rates(session, column):
    refresh(session, rates())
    with pytest.raises(IntegrityError) as caught:
        session.execute(text(f"UPDATE rate_snapshots SET {column} = 0"))
    assert caught.value.orig.diag.constraint_name == "ck_rate_snapshots_positive"


@pytest.fixture
def provider():
    fake = FakeProvider(rates())
    app.dependency_overrides[get_providers] = lambda: [fake]
    yield fake
    app.dependency_overrides.clear()


def test_rates_api(client, provider):
    assert client.get("/rates").status_code == 503

    assert client.post("/rates/refresh").json() == {"outcome": "stored"}
    assert client.post("/rates/refresh").json() == {"outcome": "renewed"}

    data = client.get("/rates").json()
    assert (data["freshness"], data["spread"]) == ("fresh", "0.01")
    pairs = {p["base"] + p["quote"]: p for p in data["pairs"]}
    assert set(pairs) == {"USDEUR", "USDKES", "USDNGN", "EURKES", "EURNGN"}
    usd_kes = pairs["USDKES"]
    assert usd_kes == {
        "base": "USD",
        "quote": "KES",
        "mid": "130",
        "bid": "128.7",
        "ask": "131.3",
    }
    assert Decimal(pairs["EURKES"]["mid"]) == Decimal("162.5")


def test_refresh_failure_hides_provider_details(client, provider):
    provider.result = ProviderError("secret-host refused")

    response = client.post("/rates/refresh")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rate_refresh_failed"
    assert "secret-host" not in response.text


def test_refresh_outcomes_are_counted(client, provider):
    def counts():
        return [
            REGISTRY.get_sample_value("fx_rate_refreshes_total", {"outcome": o}) or 0
            for o in ("stored", "renewed", "rate_refresh_failed")
        ]

    before = counts()
    client.post("/rates/refresh")
    client.post("/rates/refresh")
    provider.result = ProviderError("down")
    client.post("/rates/refresh")

    assert [b - a for a, b in zip(before, counts())] == [1, 1, 1]
    assert (
        'fx_rate_refreshes_total{outcome="rate_refresh_failed"}'
        in client.get("/metrics").text
    )


@pytest.mark.parametrize(
    ("age", "freshness"),
    [(timedelta(hours=30), "stale"), (timedelta(hours=40), "expired")],
)
def test_old_rates_are_visible_and_flagged(client, provider, session, age, freshness):
    client.post("/rates/refresh")
    set_age(session, "provider_as_of", age)

    response = client.get("/rates")

    assert response.status_code == 200
    data = response.json()
    assert (data["freshness"], data["spread"]) == (freshness, "0.03")
    assert Decimal(data["pairs"][1]["bid"]) == Decimal("126.10")  # 130 * 0.97


def test_stale_spread_cannot_be_cheaper_than_normal():
    with pytest.raises(ValueError):
        replace(get_settings(), stale_spread=Decimal("0.009"))


def test_scheduler_runs_at_startup_and_survives_failures(database, monkeypatch):
    calls = []
    third_call = threading.Event()

    def next_providers():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected bug")
        if len(calls) == 2:
            return [FakeProvider(ProviderError("down"))]
        third_call.set()
        return [FakeProvider(rates())]

    monkeypatch.setattr(scheduler, "get_providers", next_providers)
    monkeypatch.setattr(
        "app.main.refresh_forever",
        # Hourly, so only the quick retries can reach the third call in time.
        lambda *_: scheduler.refresh_forever(
            timedelta(hours=1), timedelta(milliseconds=10)
        ),
    )

    with TestClient(app):
        assert third_call.wait(timeout=10)


def test_failed_refreshes_wait_longer_each_time_up_to_the_interval(monkeypatch):
    results = iter([False, False, False, False, True, False])
    waits = []

    async def record(seconds):
        waits.append(seconds)
        if len(waits) == 6:
            raise asyncio.CancelledError

    monkeypatch.setattr(scheduler, "_refresh_once", lambda: next(results))
    monkeypatch.setattr(scheduler.asyncio, "sleep", record)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            scheduler.refresh_forever(timedelta(seconds=300), timedelta(seconds=60))
        )

    assert waits == [60, 120, 240, 300, 300, 60]
