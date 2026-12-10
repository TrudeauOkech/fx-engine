# FX Engine

Quotes and executes conversions between USD, EUR, KES and NGN customer balances. FastAPI and PostgreSQL.

- [SPEC.md](SPEC.md): behaviour and invariants
- [DECISIONS.md](DECISIONS.md): trade-offs, and how AI was used
- [REVIEW.md](REVIEW.md): review of `planted_bugs/`
- [AGENTS.md](AGENTS.md): instructions given to the coding agent

## Run it

You need Docker and [uv](https://docs.astral.sh/uv/). PostgreSQL runs on port 5544 to avoid clashing with a local one.

```bash
docker compose up -d --wait db
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app
```

API docs are at http://127.0.0.1:8000/docs. Rates are fetched at startup, so this needs internet access.

### Try it

```bash
B=http://127.0.0.1:8000; J='content-type: application/json'
id() { python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }

C=$(curl -s -X POST $B/customers | id)
curl -s -X POST $B/customers/$C/balances/credit -H "$J" -d '{"currency":"USD","amount":"1000"}'
Q=$(curl -s -X POST $B/quotes -H "$J" -d "{\"customer_id\":\"$C\",\"source_currency\":\"USD\",\"destination_currency\":\"KES\",\"source_amount\":\"100\"}" | id)
curl -s -X POST $B/quotes/$Q/execute -H "$J" -d "{\"customer_id\":\"$C\",\"idempotency_key\":\"k1\"}"
curl -s $B/customers/$C/balances
```

## Tests

```bash
uv run pytest
```

222 tests, about 11 seconds, run against a separate `fx_test` database that is recreated each time.

| Requirement | Evidence |
|---|---|
| Decimal precision | [test_pricing.py](tests/test_pricing.py): Hypothesis compares all 12 currency directions with exact fractions, and checks that rounding never beats the mid rate and no round trip profits |
| Concurrency | [test_execution.py](tests/test_execution.py), `-k parallel`: 12 connections on one quote, one key across quotes, and overdrawing one balance |
| Idempotency | `test_execution.py`, `-k "retry or key"` |
| Atomicity | `test_execution.py`, `-k "killed or between or second_leg or insufficient"`: a real process killed with `SIGKILL` after the debit and before the credit, and a second leg that would go negative |
| Rate-source failure | [test_provider.py](tests/test_provider.py) and [test_rates.py](tests/test_rates.py): down, slow, malformed, older, stale, implausible jumps and the backup source, using a real HTTP server |
| Balances match the ledger | [test_reconciliation.py](tests/test_reconciliation.py) |
| Observability | [test_observability.py](tests/test_observability.py) |

While building, I broke the code on purpose (removing locks, constraints and checks) to confirm these tests fail. [DECISIONS.md](DECISIONS.md) covers what that found.

### Concurrency against a live server

```bash
uv run uvicorn app.main:app --workers 4
uv run python scripts/parallel_execute.py   # in another terminal
```

Sends 50 simultaneous executions of one quote to four server processes:

```
same key      : statuses {200: 50}, transactions 1, USD 900.00, KES 12877.25 (quoted 12877.25)
different keys: statuses {200: 1, 409: 49}, transactions 1, USD 900.00, KES 12877.25 (quoted 12877.25)
```

### Speed

On a laptop, with 50 clients at once:

| Server processes | Quotes | Executions |
|---|---|---|
| 1 | 760/s, p99 160 ms | 420/s, p99 220 ms |
| 4 | 1,210/s, p99 80 ms | 730/s, p99 140 ms |

Each process opens up to 15 database connections, so with PostgreSQL's default limit of 100, run at most six.

A longer test ran quotes and executions together for 13 minutes against four processes:

```bash
uv run --script scripts/load_test.py   # [base-url] [minutes] [clients]
```

It made about 340,000 conversions with no errors, usually 440 to 510 a second. Speed fell to 180 for a short time while the laptop was busy, then recovered. Afterwards, every balance matched the ledger.

## When things fail

| Failure | Result |
|---|---|
| Process dies before commit | The database undoes everything; the same request can be retried |
| Response lost after commit | Retrying with the same key returns the original transaction |
| Not enough money | 409; quote and key stay usable until the quote expires |
| Main rate source down or not updating | Uses the backup, [FloatRates](https://www.floatrates.com) |
| A rate moves more than 10% | Used only if the other source agrees within 5%; otherwise keeps the last good rates |
| Both rate sources down | Keeps the last good rates, logs the cause, and retries after 1 minute, then 2, 4 and so on, up to an hour |
| Rates stale (source updated > 26 h ago, or no fetch for 2 h) | New quotes use a 3% spread instead of 1% |
| Rates expired (source updated > 36 h ago) | New quotes get 503; issued quotes still execute at their price |
| Request waits over 10 s for a lock | 500; nothing changes, and the same request can be retried |
| Machine loses power mid-request | PostgreSQL releases its locks after 30 s |
| Database down | `/healthz` returns 503 |

## Observability

`/healthz` checks the database. `/metrics` exposes Prometheus counts for quotes, executions and rate refreshes by outcome, plus request counts and latency by endpoint.

[ops/alerts.yml](ops/alerts.yml) has Prometheus alerts for old rates, a failing rate source and a stopped server. They have their own [tests](ops/alerts_test.yml).

This checks every balance against the ledger, logs any difference, and exits with 1 if it finds one. Run it on a schedule:

```bash
uv run python -m app.reconcile
```

Logs are one JSON object per line. An execution carries its quote's request ID as `quote_correlation_id`, linking the two requests. Here, a quote, its execution and a retry:

```json
{"time": "2026-12-10T11:36:49.830396+00:00", "level": "INFO", "logger": "app.services.quotes", "event": "quote", "correlation_id": "demo-quote", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "outcome": "created", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "spread": "0.01"}
{"time": "2026-12-10T11:36:49.856307+00:00", "level": "INFO", "logger": "app.services.transactions", "event": "execution", "correlation_id": "demo-execute", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "quote_correlation_id": "demo-quote", "outcome": "executed", "transaction_id": "b9a3433e-49c7-4605-8bc5-cf4badae1496"}
{"time": "2026-12-10T11:36:49.864994+00:00", "level": "INFO", "logger": "app.services.transactions", "event": "execution", "correlation_id": "demo-retry", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "quote_correlation_id": "demo-quote", "outcome": "replayed", "transaction_id": "b9a3433e-49c7-4605-8bc5-cf4badae1496"}
```

Send `X-Request-ID` to choose the ID; otherwise one is generated and returned.

## Configuration

All optional environment variables:

| Variable | Default |
|---|---|
| `DATABASE_URL` | the Docker database |
| `FX_SPREAD` | `0.01` |
| `FX_STALE_SPREAD` | `0.03` |
| `FX_RATES_URL` | `https://open.er-api.com/v6/latest/USD` |
| `FX_BACKUP_RATES_URL` | `https://www.floatrates.com/daily/usd.json` |
| `FX_RATES_TIMEOUT_SECONDS` | `5` |
| `FX_REFRESH_INTERVAL_SECONDS` | `3600` |
| `FX_FIRST_RETRY_SECONDS` | `60` |
| `FX_MAX_RATE_JUMP` | `0.10` |
| `FX_MAX_SOURCE_GAP` | `0.05` |
| `FX_MAX_FETCH_AGE_SECONDS` | `7200` |
| `FX_MAX_PROVIDER_AGE_SECONDS` | `93600` |
| `FX_RATE_CUTOFF_SECONDS` | `129600` |
| `LOG_LEVEL` | `INFO` |

## Known limitations

- **Daily rates.** The main source updates once a day, so prices can lag the market by a day, or 36 hours during an outage. A 3% spread won't cover a sharp devaluation. A real product needs a faster source.
- **A real jump needs two sources.** If one source is down when a currency moves more than 10%, the engine keeps the old rates. They expire after 36 hours, unless someone raises `FX_MAX_RATE_JUMP`.
- **Metrics are per process.** With several workers, each scrape sees only one.
- **Nothing is deployed.** The alert rules and ledger check are ready, but still need a Prometheus server and a scheduler.

## With another day

The first list here was a ledger check, rate protection, quicker retries and a longer load test. Those are done. Next, most important first:

1. **Log in and limit use.** Anyone can call every endpoint now. Give each customer access only to their own money, restrict test credits and rate refreshes to staff, and limit request rates.
2. **Track our own money.** Record the other side of each conversion, so we know how much of each currency we hold and what we earn. Stop quoting a currency when we hold too little.
3. **Faster rates, and a spread per currency.** Use a paid live source, and charge more for NGN and KES, which move more than EUR.
4. **Limits and reversals.** Set daily limits per customer, and let staff reverse a conversion by adding new ledger entries, never by editing old ones.
5. **Deployment.** Run the tests on every push, build a Docker image, and combine metrics from all workers.
6. **Tests on real hardware.** Repeat the load test on production-like machines, including cutting the network and the power.
7. **Remove old quotes.** Delete quotes that expired unused, so the table stays small.
