# Code review: `planted_bugs/`

**Recommendation: request changes.** Four bugs each lose money or break a price we promised, and two of them (1 and 3) affect ordinary single requests. All 8 existing tests pass, because none checks an amount against an independent value or runs two requests at once.

**Also blocking, as missing work rather than a bug:** there are no customers or balances. Executing a quote records a transaction but moves no money, and anyone with a quote ID can execute it. This breaks the spec's core rule, "Debit and credit equal the quoted amounts, and both commit or neither does." `/healthz` and `/metrics` are missing too. Below, "loses money" means once these transactions drive real balances.

**How I reviewed it:** I used Claude Code to read the code and write reproductions, run against an unmodified copy over real HTTP where timing matters. Every numbered finding was reproduced. Of the fixes, I tested 1, 2 and 3.

`uv run --with flask==3.0.0 pytest review -s`

| # | Severity | Finding |
|---|---|---|
| 1 | Blocker | KES/NGN pays thousands to millions of times too much |
| 2 | Blocker | Parallel requests execute one quote several times |
| 3 | Blocker | The spread is paid to the customer, so round trips profit |
| 4 | Blocker | Execution ignores the quoted price |
| 5 | Major | Reusing an idempotency key reports success for a quote that never ran |
| 6 | Major | Stale rates are quoted, and refresh hides it |
| 7 | Major | Parallel retries with one key get errors |
| 8 | Major | Quotes are calculated in floating point |
| 9–12 | Minor | Amount validation, tests delete the database, lost request IDs, debug mode |

## Blockers

### 1. KES/NGN pays thousands to millions of times too much
`fx.py:193-200`

There is no `KES/USD` rate, so the code falls back to `USD/KES` and multiplies by it instead of dividing. KES→NGN becomes 129.5 × 1480 instead of 1480 ÷ 129.5.

**Impact:** 100 KES (under $1) pays 19,358,139 NGN (about $13,000); the fair amount is 1,143 NGN. 100 NGN pays 19,358,139 KES instead of 8.75. One ordinary request does this, so the first customer to try it can drain the account.

**Fix:** build the cross from two correctly directed conversions. This keeps the existing error for unknown currencies:
```python
if "USD" not in (from_ccy, to_ccy):
    return self._effective_rate(from_ccy, "USD") * self._effective_rate("USD", to_ccy)
```
This charges the spread on both legs. Our spec charges it once, so agree the price before merging.

**Breaks `SPEC.md`:** KES↔NGN must be `amount / mid(in) × bid(out)`.

### 2. Parallel requests execute one quote several times
`fx.py:112-159`, `db.py:41`

`executed` is read on line 123, before the lock on line 134, and not checked again. Every request that reads it before the first commit goes on to execute. The lock can't help: it covers only the writes, is released before the commit, and works in only one process.

**Impact:** with 20 simultaneous requests, all 40 quotes tested executed more than once, up to 10 times each. A double-click or client retry is enough.

**Fix:** let the database decide, then remove the lock:
```sql
UPDATE quotes SET executed = 1, executed_at = ? WHERE id = ? AND executed = 0
```
If no row changes, reject the request. Add `UNIQUE` to `transactions.quote_id` as a backstop. With both, 20 of 20 quotes executed once.

**Breaks `SPEC.md`:** "A quote executes at most once", backed by `UNIQUE(quote_id)`.

### 3. The spread is paid to the customer, so round trips profit
`fx.py:185, 189-190`

Direct pairs use `sell` (mid + 0.5%), so the customer receives *more* than mid. Inverse pairs use mid with no spread.

**Impact:** we lose money or break even on every trade. USD→EUR→USD gains 1.0% each time, and 70 round trips doubled $1,000. This needs no bug-hunting: anyone converting both ways would notice.

**Fix:** `direct["buy"]`, and `1 / inverse["sell"]`. With fixes 1 and 3, every round trip loses money as it should. `test_rate_lookup_uses_provider` asserts the wrong side and must change too.

**Breaks `SPEC.md`:** "Selling the base pays `amount × bid`; buying it pays `amount / ask`", and "no round trip on one snapshot profits".

### 4. Execution ignores the quoted price
`fx.py:126-132`

Execution recalculates the amount from current rates instead of using the stored quote.

**Impact:** a customer quoted 13,014.75 KES received 12,060.00 after a rate change. The customer agreed to one price and got another. It's invisible today only because the stub rates never change, so it would appear the day a real feed is connected.

**Fix:** use the stored `rate` and `final_amount`. **Fix 8 first or together:** this makes the floating-point quote the amount actually paid.

**Breaks `SPEC.md`:** "execution never reprices it".

## Majors

### 5. Reusing an idempotency key reports success for a quote that never ran
`fx.py:102-110`

The lookup uses the key alone, without checking which quote it belongs to.

**Impact:** executing quote B with quote A's key returns 200 and A's transaction. The client believes B ran, but it didn't. Keys are shared by all callers, so two clients choosing the same key collide, and one sees the other's transaction. Even a made-up quote ID returns 200.

**Fix:** store the quote and customer with the key, unique per customer. Return 409 if the quote differs.

**Breaks `SPEC.md`:** Execution step 2, "Different quote: 409".

### 6. Stale rates are quoted, and refresh hides it
`rates.py:36-40`, `fx.py:51`

`refresh()` re-applies hard-coded rates, stamps them as new and returns `ok`. The stub is labelled, but nothing checks rate age either, so a real feed could fail unnoticed.

**Impact:** we'd keep selling at old prices while monitoring shows fresh ones. After a sharp NGN or KES move, customers could trade against us at the old rate.

**Fix:** connect the feed, update the timestamp only after a successful fetch, and check rate age on every quote.

**Breaks `SPEC.md`:** stale rates (over 26 h) must be quoted at a 3% spread, and expired rates (over 36 h) refused.

### 7. Parallel retries with one key get errors
`fx.py:102-110, 172-177`

The key is checked in one transaction and saved in another. Parallel retries all miss the check, then collide when saving.

**Impact:** of 400 parallel retries, 105 got a 500 and 49 got "already executed", although the conversion had succeeded. **It does not double-execute:** the failed insert rolls the duplicate back. But a client told its payment failed may request a new quote and convert twice.

**Fix:** with fix 2 in place, look the key up again after losing the update, and return the saved response.

**Breaks `SPEC.md`:** Execution step 2, "Same quote: return the original result".

### 8. Quotes are calculated in floating point
`fx.py:60`

The module says it uses only `Decimal`, but this line converts both values to `float`.

**Impact:** the engine computes one price two ways. 38,975 USD→EUR is quoted 36,036.28 but executes at 36,036.29. It's rare: about 1 quote in 100,000 for USD→EUR, and none in four other pairs tested, so it isn't a blocker. It's still major, because fixing 4 turns this number into the amount paid, and a ledger that's off by unexplained cents can't be reconciled.

**Fix:** `(amount * rate).quantize(QUANTUM, rounding=ROUND_HALF_UP)`

**Breaks `SPEC.md`:** "Python `Decimal` and Postgres `NUMERIC` only".

## Minors

**9. Amount validation** (`app.py:48`, `fx.py:54`). `"abc"`, `"NaN"` and `"1e30"` return 500, because `InvalidOperation` is not a `ValueError`. Separately, 0.60 KES is quoted as 0.00 USD, taking the customer's money for nothing. Validate the amount, and set a minimum. *Breaks `SPEC.md`:* at most 2 decimals, and a credit of at least 1.00.

**10. Running the tests deletes the app's database** (`db.py:8, 24-28`). Tests use the same `fx.db` and delete it before each one, so running `pytest` on a deployed machine erases the transaction history. Use a separate path.

**11. Request IDs are lost** (`app.py:26-30, 57, 74`). They're only logged on a crash, so a quote can't be traced to its execution. Log and return them. *Breaks `SPEC.md`:* Tracing.

**12. Debug mode is on** (`app.py:95`). `python app.py`, the documented way to run it, serves Flask's interactive console. It's PIN-protected and local-only, so this is minor unless the app is exposed. Turn it off by default. Findings 10 and 12 are outside the spec.

## Looked at and not flagged
- **`ROUND_HALF_UP`:** a valid, documented choice, and the one my engine uses.
- **Crash during execution** (checked by reading only): the quote, transaction and key are saved in one SQLite transaction, so a crash leaves nothing half-written.
- **SQLite and amounts stored as text:** acceptable here; the assignment allows SQLite.
