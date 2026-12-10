# FX Engine: Technical Specification

Quotes and executes conversions between customer balances in USD, EUR, KES and NGN. FastAPI, PostgreSQL. Financial correctness outranks availability and speed.

**Out of scope:** auth, payment rails, settlement, liquidity, streaming rates.

## Money and rounding
- Python `Decimal` and Postgres `NUMERIC` only. JSON amounts are strings; JSON numbers are rejected.
- All four currencies have 2 minor units. Source amounts must be positive, with at most 2 decimals and no more than 10^12.
- Only the final credit is rounded, with **`ROUND_HALF_UP`**. It must be **at least 1.00** before rounding, or the quote is rejected: on tiny amounts rounding beats the spread (6.95 NGN → $0.01 → 13.61 NGN). From 1.00 up, a spread of 0.5% or more (enforced) always costs more than rounding can give.

## Rates, spread and routing
- Sources: open.er-api.com (USD base, updated daily), with FloatRates as backup. Both are fetched on each refresh. The backup is used only if the main source fails, is older than stored, or is > 26 h old. One immutable set of mid rates is stored per provider update, with its source.
- Priced pairs: USD/EUR, USD/KES, USD/NGN, EUR/KES, EUR/NGN. EUR pairs are derived from the USD table.
- `bid = mid × 0.99`, `ask = mid × 1.01` (1% spread, configurable). Selling the base pays `amount × bid`; buying it pays `amount / ask`.
- **Only KES↔NGN crosses, always through USD.** Spreads do not compound: the first leg is at mid, the second pays the spread, with no rounding between: `amount / mid(in) × bid(out)`.

| Rate-source condition | Behaviour |
|---|---|
| One source down, slow (> 5 s), malformed, missing a currency or rate ≤ 0 | Use the other; log and count the failure |
| Both sources unusable, or older than stored | Keep the last snapshot; log and count the failure |
| Any rate moves > 10% from the last snapshot | Use only if the other source agrees within 5% on every rate; otherwise keep the last snapshot |
| No snapshot yet | Both sources must agree within 5%; if only one responds, use it |
| Same provider timestamp | Keep the rates; renew `fetched_at` |
| Stale: `fetched_at` > 2 h or `provider_as_of` > 26 h old | New quotes use a 3% spread |
| Expired: `provider_as_of` > 36 h old, or no snapshot | New quotes return 503; issued quotes still execute |

Refresh runs hourly. After a failure it retries in 1 minute, doubling each time up to an hour. It never runs inside a financial transaction.

## Quotes
A quote stores its customer, amounts, rate, route, snapshot and correlation ID; execution never reprices it. It is single-use and valid while `now < created_at + 60 s`. Balance is checked at execution, not at quote time.

## Execution
One `READ COMMITTED` transaction:
1. Lock the quote (`FOR UPDATE`). Missing or another customer's: 404.
2. Look up `(customer, idempotency key)`. Same quote: return the original result, even if now expired. Different quote: 409.
3. Already executed: 409.
4. Lock both balances in currency-code order. Expired by `clock_timestamp()`, read once every lock is held: 410. Insufficient funds: 409.
5. Insert the transaction, debit, credit, mark the quote executed, commit.

The lookup follows the lock so that concurrent retries see the winner's result. Any failure, including process death, rolls everything back, leaving the quote and key reusable. If a commit's outcome is unknown, the client retries with the same key. Waiting over 10 s for a lock fails the request; a transaction idle for 30 s is ended and its locks released.

**Invariants, with database backstops**
- A quote executes at most once: `UNIQUE(quote_id)` on transactions.
- A key maps to one execution: `UNIQUE(customer_id, idempotency_key)`. A violation returns 409.
- Balances never go negative: `CHECK (amount >= 0)`.
- Every balance change, including test credits, adds a ledger entry in the same transaction, so balances can be rebuilt from history.
- Debit and credit equal the quoted amounts, and both commit or neither does.

## API
| Endpoint | Purpose |
|---|---|
| `POST /customers` | Create, with four zero balances |
| `GET /customers/{id}/balances` · `POST /customers/{id}/balances/credit` | View · test credit |
| `GET /rates` · `POST /rates/refresh` | Inspect · refresh |
| `POST /quotes` · `GET /quotes/{id}` | Create · view |
| `POST /quotes/{id}/execute` | Body: `customer_id`, `idempotency_key` |
| `GET /transactions/{id}` | View |
| `GET /healthz` · `GET /metrics` | Health (503 if the database is down) · Prometheus |

Other errors: 422 invalid input, 404 unknown ID, 500 without internals. Body: `{"error": {"code", "message", "correlation_id"}}`.

**Tracing:** JSON logs carry `X-Request-ID` (accepted or generated). Execute also logs the quote's saved ID, linking the two.

## Acceptance (all against PostgreSQL)
- Hypothesis: all 12 directed pairs match independently computed values, and no round trip on one snapshot profits.
- N parallel executions of one quote, with the same key and with different keys, move money exactly once.
- Parallel quotes on one balance never overdraw it.
- Killing the process between debit and credit leaves balances and quote unchanged.
- Each rate-source condition above is demonstrated.
