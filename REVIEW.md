# Code review: `planted_bugs/`

**Recommendation: do not merge yet.** Four bugs lose money or break a price we promised. Two of them (1 and 3) happen on normal, single requests. All 8 existing tests pass, because they do not check any amount against a separate calculation, and they never run two requests at once.

**Missing work also blocks the merge:** there are no customers or balances. Executing a quote saves a transaction, but no money moves. Anyone who has a quote ID can execute it. This breaks the main rule in our spec: "Debit and credit equal the quoted amounts, and both commit or neither does." `/healthz` and `/metrics` are also missing. Below, "we lose money" means after these transactions are connected to real balances.

**How I reviewed it:** I used Claude Code to read the code and write tests that show each bug. The tests run on an unchanged copy of the code. Where timing matters, they use real HTTP requests. We reproduced every numbered bug. We tested fixes 1, 2 and 3, but not the others.

To run the tests: `uv run --with flask==3.0.0 pytest review -s`

| # | Severity | Problem |
|---|---|---|
| 1 | Blocker | KES/NGN pays thousands to millions of times too much |
| 2 | Blocker | Parallel requests execute one quote several times |
| 3 | Blocker | We pay the spread to the customer, so converting there and back makes a profit |
| 4 | Blocker | Execution does not use the quoted price |
| 5 | Major | Using an idempotency key again reports success for a quote that did not run |
| 6 | Major | Old rates are used, and refresh hides this |
| 7 | Major | Parallel retries with one key get errors |
| 8 | Major | Quotes use floating-point numbers |
| 9–12 | Minor | Amount checks, tests that delete the database, lost request IDs, debug mode |

## Blockers

### 1. KES/NGN pays thousands to millions of times too much
`fx.py:193-200`

**Cause:** there is no `KES/USD` rate, so the code uses `USD/KES` instead. But it multiplies by this rate when it should divide. KES→NGN becomes 129.5 × 1480. It should be 1480 ÷ 129.5.

**Impact:** 100 KES (less than $1) pays 19,358,139 NGN (about $13,000). The fair amount is 1,143 NGN. 100 NGN pays 19,358,139 KES instead of 8.75. It takes only one normal request, so the first customer who tries it can empty the account.

**Fix:** convert to USD first, then from USD. Unknown currencies still give the same error as before:
```python
if "USD" not in (from_ccy, to_ccy):
    return self._effective_rate(from_ccy, "USD") * self._effective_rate("USD", to_ccy)
```
This charges the spread twice. Our spec charges it once, so agree on the price before you merge.

**Breaks `SPEC.md`:** KES↔NGN must be `amount / mid(in) × bid(out)`.

### 2. Parallel requests execute one quote several times
`fx.py:112-159`, `db.py:41`

**Cause:** the code reads `executed` on line 123, before it takes the lock on line 134. It does not check again after that. So every request that reads it before the first commit also executes the quote. The lock does not help: it protects only the writes, it is released before the commit, and it works inside one process only.

**Impact:** we sent 20 requests at once for each of 40 quotes. Every quote executed more than once, up to 10 times. A double-click or an automatic retry can cause this.

**Fix:** let the database decide, then remove the lock:
```sql
UPDATE quotes SET executed = 1, executed_at = ? WHERE id = ? AND executed = 0
```
If no row changes, reject the request. Also add `UNIQUE` to `transactions.quote_id`, as a second protection. With both, all 20 quotes we tested executed once.

**Breaks `SPEC.md`:** "A quote executes at most once", protected by `UNIQUE(quote_id)`.

### 3. We pay the spread to the customer, so converting there and back makes a profit
`fx.py:185, 189-190`

**Cause:** direct pairs use `sell` (mid + 0.5%), so the customer gets *more* than the mid rate. Inverse pairs use the mid rate with no spread.

**Impact:** we lose money or earn nothing on every conversion. USD→EUR→USD gains 1.0% each time, and 70 of these doubled $1,000. Customers do not need to look for this bug. Anyone who converts both ways will see it.

**Fix:** use `direct["buy"]` and `1 / inverse["sell"]`. With fixes 1 and 3, customers lose a little on every conversion there and back, as they should. `test_rate_lookup_uses_provider` expects the wrong rate, so change it too.

**Breaks `SPEC.md`:** "Selling the base pays `amount × bid`; buying it pays `amount / ask`", and "no round trip on one snapshot profits".

### 4. Execution does not use the quoted price
`fx.py:126-132`

**Cause:** execution calculates the amount again from the current rates. It does not use the saved quote.

**Impact:** a customer was quoted 13,014.75 KES. After a rate change, they got 12,060.00. They agreed to one price and got a different one. Nobody sees this today, because the test rates never change. It will start on the day we connect real rates.

**Fix:** use the saved `rate` and `final_amount`. **Do fix 8 first, or at the same time:** after fix 4, the floating-point quote is the amount we pay.

**Breaks `SPEC.md`:** "execution never reprices it".

## Majors

### 5. Using an idempotency key again reports success for a quote that did not run
`fx.py:102-110`

**Cause:** the code looks up the key, but does not check which quote it belongs to.

**Impact:** execute quote B with quote A's key, and you get 200 and A's transaction. The client thinks that B ran, but it did not. All clients share the same keys, so if two choose the same key, one sees the other's transaction. Even a quote ID that does not exist returns 200.

**Fix:** save the quote and customer with the key. Make the key unique for each customer. Return 409 if the quote is different.

**Breaks `SPEC.md`:** Execution step 2, "Different quote: 409".

### 6. Old rates are used, and refresh hides this
`rates.py:36-40`, `fx.py:51`

**Cause:** `refresh()` loads the same fixed rates, marks them as new and returns `ok`. The code says this is a stub. But nothing checks the age of the rates, so a real source could also fail without anyone knowing.

**Impact:** we would keep selling at old prices while monitoring shows new ones. After a large NGN or KES change, customers could profit from the old rate.

**Fix:** connect a real source. Update the timestamp only after a successful fetch. Check the age of the rates for every quote.

**Breaks `SPEC.md`:** rates over 26 hours old need a 3% spread, and rates over 36 hours old must be refused.

### 7. Parallel retries with one key get errors
`fx.py:102-110, 172-177`

**Cause:** the code checks the key in one transaction and saves it in another. Parallel retries all find no key, then all try to save it, and only one can.

**Impact:** of 400 parallel retries, 105 got a 500 error and 49 got "already executed", although the conversion had worked. **It does not execute twice:** when the save fails, the database cancels the duplicate. But a client that sees an error may ask for a new quote and convert twice.

**Fix:** do fix 2 first. Then, if the update changes no row, look up the key again and return the saved response.

**Breaks `SPEC.md`:** Execution step 2, "Same quote: return the original result".

### 8. Quotes use floating-point numbers
`fx.py:60`

**Cause:** the module says it uses only `Decimal`, but this line changes both values to `float`.

**Impact:** the code can calculate two different amounts for one price. 38,975 USD→EUR is quoted as 36,036.28 but executes as 36,036.29. This is rare: about 1 in 100,000 quotes for USD→EUR, and none in the four other pairs we tested. So it is not a blocker. It is still major, because after fix 4 this is the amount we pay. If cents are wrong for no clear reason, we cannot check our records.

**Fix:** `(amount * rate).quantize(QUANTUM, rounding=ROUND_HALF_UP)`

**Breaks `SPEC.md`:** "Python `Decimal` and Postgres `NUMERIC` only".

## Minors

**9. Amount checks** (`app.py:48`, `fx.py:54`). `"abc"`, `"NaN"` and `"1e30"` return 500, because `InvalidOperation` is not a `ValueError`. Also, 0.60 KES is quoted as 0.00 USD, so the customer pays and gets nothing. Check the amount, and set a minimum. *Breaks `SPEC.md`:* at most 2 decimals, and a credit of at least 1.00.

**10. Running the tests deletes the app's database** (`db.py:8, 24-28`). The tests use the same `fx.db` file as the app, and delete it before each test. If someone runs `pytest` on a live server, all transaction history is lost. Use a different file for tests. This is not in the spec.

**11. Request IDs are lost** (`app.py:26-30, 57, 74`). The code logs them only after a crash, so you cannot connect a quote to its execution. Log them and return them. *Breaks `SPEC.md`:* Tracing.

**12. Debug mode is on** (`app.py:95`). The documentation says to run `python app.py`, which starts Flask's interactive console. The console needs a PIN and is only on the local machine, so this is minor unless others can reach the app. Turn it off by default. This is not in the spec.

## Checked, with no problem found
- **`ROUND_HALF_UP`:** a correct choice, and it is documented. My engine uses it too.
- **A crash during execution** (we only read the code): the quote, transaction and key are saved in one SQLite transaction. After a crash, either all are saved or none are.
- **SQLite, and amounts saved as text:** fine here. The assignment allows SQLite.
