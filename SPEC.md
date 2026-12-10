# FX Engine: Technical Specification

The service gives customers a price (a quote) to convert money between USD, EUR, KES and NGN. It then executes the quote on their balances. It uses FastAPI and PostgreSQL. Correct money is more important than uptime or speed.

**Not included:** login, payments to or from banks, settlement, our own currency supply, live rates.

## Money and rounding
- Python `Decimal` and Postgres `NUMERIC` only. In JSON, amounts must be strings. Numbers are rejected.
- All four currencies have 2 decimal places. The amount to convert must be more than 0 and at most 10^12, with at most 2 decimals.
- Round only the final credit, with **`ROUND_HALF_UP`**.
- The credit must be **at least 1.00** before rounding. If not, reject the quote. On very small amounts, rounding can give more than the spread takes (6.95 NGN → $0.01 → 13.61 NGN). From 1.00, a spread of at least 0.5% always takes more than rounding gives. The service does not allow a lower spread.

## Rates, spread and routing
- The main source is open.er-api.com (USD base, updated daily). The backup is FloatRates. Each refresh fetches both. Use the backup only if the main source fails, is older than the stored rates, or is > 26 h old.
- Each source update is stored as one snapshot: its mid rates, its source and its time. The rates in a snapshot never change.
- Priced pairs: USD/EUR, USD/KES, USD/NGN, EUR/KES, EUR/NGN. EUR pairs are calculated from the USD rates.
- `bid = mid × 0.99`, `ask = mid × 1.01` (1% spread, configurable). Selling the base pays `amount × bid`; buying it pays `amount / ask`.
- **Only KES↔NGN is a cross pair. It always goes through USD.** The customer pays the spread once: the first step uses the mid rate, and the second step pays the spread. Do not round between the steps: `amount / mid(in) × bid(out)`.

| Rate condition | What the service does |
|---|---|
| One source is down, slow (> 5 s), sends bad data, misses a currency, or sends a rate ≤ 0 | Use the other source. Log and count the failure |
| Neither source can be used, or both are older than the stored rates | Keep the last snapshot. Log and count the failure |
| Any rate moves > 10% from the last snapshot | Use the new rates only if the other source is within 5% for every currency. If not, keep the last snapshot |
| No snapshot yet | Both sources must be within 5% of each other. If only one responds, use it |
| The source time is the same as in the last snapshot | Keep the rates. Update `fetched_at` |
| Old: `fetched_at` > 2 h ago, or `provider_as_of` (the source time) > 26 h ago | New quotes use a 3% spread |
| Too old: `provider_as_of` > 36 h ago, or no snapshot | New quotes return 503. Existing quotes still execute |

Rates refresh every hour. After a failure, try again after 1 minute, then double the wait each time, up to 1 hour. Never refresh rates inside a transaction that moves money.

## Quotes
A quote stores its customer, amounts, rate, route, snapshot and correlation ID. After that, execution never reprices it. A quote works once, and only while `now < created_at + 60 s`. The balance is checked at execution, not when the quote is made.

## Execution
Use one `READ COMMITTED` transaction, with the steps in this order:
1. Lock the quote (`FOR UPDATE`). If it does not exist or belongs to another customer: 404.
2. Look up `(customer, idempotency key)`. Same quote: return the original result, even if the quote has expired. Different quote: 409.
3. If the quote is already executed: 409.
4. Lock both balances, in order of currency code. Then read `clock_timestamp()`, after all locks are held. If the quote has expired: 410. If there is not enough money: 409.
5. Save the transaction, debit, credit, mark the quote as executed, then commit.

- **Why step 2 is after step 1:** parallel retries wait for the lock, then see the result of the first request.
- **Failures:** any failure, including a stopped process, undoes everything. The quote and key can be used again. If the client does not know the result, it sends the same key again.
- **Timeouts:** a request that waits over 10 s for a lock fails. PostgreSQL ends a transaction that is idle for 30 s and releases its locks.

**Invariants (rules that must always be true), and the database rules that protect them**
- A quote executes at most once: `UNIQUE(quote_id)` on transactions.
- A customer's key belongs to one execution: `UNIQUE(customer_id, idempotency_key)`. Breaking this returns 409.
- A balance is never below zero: `CHECK (amount >= 0)`.
- Every balance change, including test credits, adds a ledger entry in the same transaction. The ledger can always be used to calculate the balances again.
- Debit and credit equal the quoted amounts, and both commit or neither does.

## API
| Endpoint | Purpose |
|---|---|
| `POST /customers` | Create a customer, with four zero balances |
| `GET /customers/{id}/balances` · `POST /customers/{id}/balances/credit` | View balances · add test money |
| `GET /rates` · `POST /rates/refresh` | View rates · refresh rates |
| `POST /quotes` · `GET /quotes/{id}` | Create a quote · view a quote |
| `POST /quotes/{id}/execute` | Execute a quote. Body: `customer_id`, `idempotency_key` |
| `GET /transactions/{id}` | View a transaction |
| `GET /healthz` · `GET /metrics` | Health (503 if the database is down) · numbers for Prometheus |

Other errors: 422 invalid input, 404 unknown ID, 500 for an internal error, with no internal details. Body: `{"error": {"code", "message", "correlation_id"}}`.

**Tracing:** JSON logs include the `X-Request-ID` header. If the client does not send one, the service makes one. An execution also logs the ID saved with the quote, to connect the two.

## Required tests (all on PostgreSQL)
- Hypothesis: all 12 currency directions match values calculated separately, and no round trip on one snapshot profits.
- N parallel executions of one quote, with the same key and with different keys, move money exactly once.
- Parallel quotes on one balance never take it below zero.
- If the process stops between the debit and the credit, the balances and quote do not change.
- Each rate condition above has a test.
