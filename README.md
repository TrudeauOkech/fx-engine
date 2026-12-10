# FX Engine

This service gives customers a price to change money between USD, EUR, KES and NGN, and then makes the conversion. It uses FastAPI and PostgreSQL.

- [SPEC.md](SPEC.md): what the service must do
- [DECISIONS.md](DECISIONS.md): our choices, and how we used AI
- [REVIEW.md](REVIEW.md): review of `planted_bugs/`
- [AGENTS.md](AGENTS.md): instructions for the AI coding agent

## Run it

You need Docker and [uv](https://docs.astral.sh/uv/). PostgreSQL uses port 5544, so it does not conflict with one you already run.

```bash
docker compose up -d --wait db
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app
```

API docs are at http://127.0.0.1:8000/docs. The service gets exchange rates when it starts, so you need an internet connection.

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

There are 222 tests. They take about 11 seconds. They use a separate database, `fx_test`, which is created again for each run.

| Requirement | Evidence |
|---|---|
| Decimal precision | [test_pricing.py](tests/test_pricing.py): tests all 12 currency directions with many random amounts. Prices must match exact fractions, and customers must not profit from rounding or from converting back |
| Concurrency | [test_execution.py](tests/test_execution.py), `-k parallel`: 12 connections at once use the same quote, the same key for different quotes, or the same balance |
| Idempotency | `test_execution.py`, `-k "retry or key"` |
| Atomicity | `test_execution.py`, `-k "killed or between or second_leg or insufficient"`: we stop a real process between the debit and the credit. We also test a second step that fails because there is not enough money |
| Rate-source failure | [test_provider.py](tests/test_provider.py) and [test_rates.py](tests/test_rates.py): the source is down, slow or old, sends bad data, or sends a rate that changes too much. We also test the backup source |
| Balances match the ledger | [test_reconciliation.py](tests/test_reconciliation.py) |
| Observability | [test_observability.py](tests/test_observability.py) |

We removed locks, database rules and checks on purpose, to make sure that the tests fail without them. [DECISIONS.md](DECISIONS.md) says what we found.

### Test parallel requests on a running server

```bash
uv run uvicorn app.main:app --workers 4
uv run python scripts/parallel_execute.py   # in another terminal
```

This sends 50 requests at the same time to execute one quote. The server has four processes. Only one conversion is made:

```
same key      : statuses {200: 50}, transactions 1, USD 900.00, KES 12877.25 (quoted 12877.25)
different keys: statuses {200: 1, 409: 49}, transactions 1, USD 900.00, KES 12877.25 (quoted 12877.25)
```

### Speed

We tested on a laptop, with 50 clients at the same time. 99% of requests were faster than the p99 time.

| Server processes | Quotes | Executions |
|---|---|---|
| 1 | 760/s, p99 160 ms | 420/s, p99 220 ms |
| 4 | 1,210/s, p99 80 ms | 730/s, p99 140 ms |

Each process can open 15 database connections. PostgreSQL allows 100 by default, so do not run more than six processes.

We also ran a longer test: quotes and executions together for 13 minutes, with four processes.

```bash
uv run --script scripts/load_test.py   # [base-url] [minutes] [clients]
```

It made about 340,000 conversions with no errors. The usual speed was 440 to 510 conversions per second. It fell to 180 for a short time while the laptop was busy, then became normal again. After the test, every balance matched the ledger.

## When things fail

| Problem | What happens |
|---|---|
| The server stops during a conversion | The database cancels the whole conversion. Send the same request again. |
| The conversion is done, but the response is lost | Send the same key again to get the original transaction. No money moves twice. |
| Not enough money | Returns 409. The customer can try again until the quote expires. |
| Main rate source down or not updating | We use the backup source, [FloatRates](https://www.floatrates.com). |
| A rate moves more than 10% | We use the new rate only if the other source is within 5% of it. If not, we keep the last good rates. |
| Both rate sources down | We keep the last good rates and log the cause. We try again after 1 minute, then 2, then 4, up to one hour. |
| Rates are old: the source updated them over 26 hours ago, or our last good check was over 2 hours ago | New quotes use a 3% spread instead of 1%. |
| Rates are too old: the source updated them over 36 hours ago | New quotes return 503. Existing quotes keep their price and still work. |
| A request waits over 10 seconds for a database lock | Returns 500. Nothing changes. Send the same request again. |
| The server machine loses power during a request | PostgreSQL releases the locks after 30 seconds. |
| The database is down | `/healthz` returns 503. |

## Monitoring

`/healthz` checks the database. `/metrics` gives numbers to Prometheus: the results of quotes, executions and rate updates, the age of the rates, and the count and speed of requests.

[ops/alerts.yml](ops/alerts.yml) has Prometheus alerts. They warn you when rates are old, a rate source fails, or the server stops. The alerts have [tests](ops/alerts_test.yml) too.

The ledger is the history of every balance change. This command compares every balance with it. If it finds a difference, it logs it and exits with code 1. Run it regularly:

```bash
uv run python -m app.reconcile
```

Each log line is one JSON object. An execution log also has the ID of the request that made the quote (`quote_correlation_id`), so you can connect the two. This example shows a quote, its execution and a retry:

```json
{"time": "2026-12-10T11:36:49.830396+00:00", "level": "INFO", "logger": "app.services.quotes", "event": "quote", "correlation_id": "demo-quote", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "outcome": "created", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "spread": "0.01"}
{"time": "2026-12-10T11:36:49.856307+00:00", "level": "INFO", "logger": "app.services.transactions", "event": "execution", "correlation_id": "demo-execute", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "quote_correlation_id": "demo-quote", "outcome": "executed", "transaction_id": "b9a3433e-49c7-4605-8bc5-cf4badae1496"}
{"time": "2026-12-10T11:36:49.864994+00:00", "level": "INFO", "logger": "app.services.transactions", "event": "execution", "correlation_id": "demo-retry", "quote_id": "e51c011b-e9ee-4fa1-9342-8577dbe958d1", "customer_id": "5c18d807-cce4-490e-b22a-859fa34cde91", "quote_correlation_id": "demo-quote", "outcome": "replayed", "transaction_id": "b9a3433e-49c7-4605-8bc5-cf4badae1496"}
```

To choose the request ID, send an `X-Request-ID` header. If you do not, the server makes one and returns it.

## Settings

You can change these with environment variables. All are optional. Names that end in `SECONDS` are times in seconds.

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

- **Rates change once a day.** Our prices can be one day behind the market, or 36 hours if the source fails. The 3% spread does not cover a large, sudden change. A real product needs faster rates.
- **A large change needs both sources.** If a rate moves more than 10% while one source is down, we keep the old rates. After 36 hours, new quotes stop. To accept the new rates sooner, increase `FX_MAX_RATE_JUMP`.
- **Each server process has its own metrics.** With more than one process, Prometheus sees only one at a time.
- **The service is not deployed.** The alerts need a Prometheus server. The ledger check needs a scheduler.

## With another day

We would do these next, most important first:

1. **Security.** Add login. Customers could then use only their own money, and only staff could add test money or update rates. Limit how many requests each user can send.
2. **Our own money.** Record how much of each currency we have and how much we earn. Stop quotes for a currency when we have too little of it.
3. **Better rates.** Pay for live rates. Use a higher spread for currencies that change more, such as NGN.
4. **Limits and reversals.** Set a daily limit for each customer. Let staff reverse a conversion by adding new ledger entries, not by changing old ones.
5. **Deployment.** Run the tests on every push. Build a Docker image. Combine the metrics from all processes.
6. **Tests on real servers.** Run the load test on servers like those in production. Cut the network and the power during the test.
7. **Cleanup.** Delete expired quotes that nobody used.
