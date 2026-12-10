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

188 tests, about 10 seconds, run against a separate `fx_test` database that is recreated each time.

| Requirement | Evidence |
|---|---|
| Decimal precision | [test_pricing.py](tests/test_pricing.py): Hypothesis compares all 12 currency directions with exact fractions, and checks that rounding never beats the mid rate and no round trip profits |
| Concurrency | [test_execution.py](tests/test_execution.py), `-k parallel`: 12 connections on one quote, one key across quotes, and overdrawing one balance |
| Idempotency | `test_execution.py`, `-k "retry or key"` |
| Atomicity | `test_execution.py`, `-k "killed or between or second_leg or insufficient"`: a real process killed with `SIGKILL` after the debit and before the credit, and a second leg that would go negative |
| Rate-source failure | [test_provider.py](tests/test_provider.py) and [test_rates.py](tests/test_rates.py): down, slow, malformed, older and stale, using a real HTTP server |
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

## When things fail

| Failure | Result |
|---|---|
| Process dies before commit | The database undoes everything; the same request can be retried |
| Response lost after commit | Retrying with the same key returns the original transaction |
| Not enough money | 409; quote and key stay usable until the quote expires |
| Rate source down or wrong | Keeps the last good rates and logs the cause |
| Rates stale (source updated > 26 h ago, or no fetch for 2 h) | New quotes use a 3% spread instead of 1% |
| Rates expired (source updated > 36 h ago) | New quotes get 503; issued quotes still execute at their price |
| Request waits over 10 s for a lock | 500; nothing changes, and the same request can be retried |
| Machine loses power mid-request | PostgreSQL releases its locks after 30 s |
| Database down | `/healthz` returns 503 |

## Observability

`/healthz` checks the database. `/metrics` exposes Prometheus counts for quotes, executions and rate refreshes by outcome, plus request counts and latency by endpoint.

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
| `FX_RATES_TIMEOUT_SECONDS` | `5` |
| `FX_REFRESH_INTERVAL_SECONDS` | `3600` |
| `FX_MAX_FETCH_AGE_SECONDS` | `7200` |
| `FX_MAX_PROVIDER_AGE_SECONDS` | `93600` |
| `FX_RATE_CUTOFF_SECONDS` | `129600` |
| `LOG_LEVEL` | `INFO` |

## Known limitations

- **Daily rates.** The free source updates once a day, so prices can lag the market by a day, or 36 hours during an outage. A 3% spread won't cover a sharp devaluation. A real product needs a faster source.
- **No check for implausible rates.** If the source sent a rate 10 times too high, the engine would use it.
- **Startup refresh isn't retried.** If it fails on a new install, quotes return 503 for an hour or until `POST /rates/refresh`.
- **The ledger isn't checked automatically.** Balances can be rebuilt from it, and tests confirm they match, but nothing compares them in production.
- **Metrics are per process.** With several workers, each scrape sees only one.

## With another day

1. Add a job that checks balances against the ledger.
2. Reject rates that jump implausibly, and add a second rate source.
3. Retry failed refreshes sooner, and alert on rate age.
4. Run sustained load tests on production-like hardware.
