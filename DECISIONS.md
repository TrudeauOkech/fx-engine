# Decisions

## Main trade-offs

| Decision | Why | Cost |
|---|---|---|
| PostgreSQL and FastAPI | I have used both. PostgreSQL has row locks, which make parallel requests safe. | Reviewers need Docker. |
| One database transaction per execution | The debit, the credit and the records are all saved, or none are. | Two conversions that use the same balance cannot run at the same time. |
| Round half up, with a minimum credit of 1.00 | Always rounding down helps us and not the customer. Without a minimum, customers could profit from rounding on very small amounts. | Very small conversions are rejected. |
| KES/NGN goes through USD and pays one spread | The customer should not pay twice because we have no direct rate. | We earn about half as much on this pair. |
| Old rates get a higher spread, then are rejected | 48 hours at the normal price was too long. Rejecting quotes immediately would lose good trades. | A 3% spread does not cover a large, sudden change in rates. |
| Rates from open.er-api.com | It has all four currencies and needs no API key. The free plan of exchangeratesapi.io allows only 100 requests a month. | Rates change only once a day. |

## Who decided what

**Me:** I made the main design choices in a planning document before any code was written. Claude and ChatGPT helped me write it. The choices were the technology, row locks, idempotency, and single-use quotes that last 60 seconds and keep their price. I also made the changes listed below and approved each stage.

**Gemini:** I used it to test my architectural decisions.

**Claude Code:** It wrote `SPEC.md` and `AGENTS.md` from my plan. It then wrote the code, tests, bug review and these documents. It also chose the exact numbers for my changes: the 1.00 minimum, the 3% spread, and the 26-hour and 36-hour limits.

## What I accepted, changed or rejected

| AI suggestion | My decision | Why |
|---|---|---|
| Always round credits down | **Rejected**, after I first accepted it | It helps us on every conversion, not the customer. |
| Use rates up to 48 hours old at the normal price | **Rejected**, after I first accepted it | This is too old for KES and NGN. |
| Reject quotes when rates are old | **Changed** | Use a higher spread first. |
| Charge the spread twice on KES/NGN (also in my plan) | **Changed** | It is unfair to the customer. |
| Check if a quote has expired before waiting for balance locks | **Changed** | A quote could run after its 60 seconds. A new test proved this. |
| Do not record test credits | **Changed** | We should be able to rebuild every balance from its history. |
| Rate the floating-point bug in the review as major | **Changed** to blocker | Money must not be calculated with floats. |
| Check the idempotency key before the quote status | Accepted | With the order in my plan, a retry after a successful request would fail. |
| Wait one hour after a failed rate refresh | Accepted | We can still use the saved rates during that time. |

## One thing the AI got wrong

One important test did not work. It stops the program between the debit and the credit, then checks that no money moved. The test passed, but it could not detect the bug it was written for.

The test stopped the program immediately after the debit. If the code had wrongly saved the debit at that point, the program would have stopped before the save. The test would still have passed.

We found this because `AGENTS.md` has a rule: for each test like this, break the code on purpose and confirm that the test fails. We added the wrong save, and the test still passed. Now the test stops the program just before the credit, and it fails when the bug is present.

This happened again in the final checks. Two new tests passed even after we removed the code they were meant to protect. One test started checking too late, and the other used the wrong input. We corrected both, and now they fail when that code is removed. The lesson: a test that passes is not proof until you have seen it fail.

## What I did not trust without checking

Claude Code ran these checks. I focused on reviewing the decisions.

- **Passing tests:** we removed locks, constraints and checks one at a time, to see if the tests failed.
- **Prices:** we compared them with separate formulas that use exact fractions.
- **Parallel requests:** we tested on a real PostgreSQL database, and over HTTP with four server processes.
- **The rate source:** we checked its limits on the live service.
- **The bug review:** we reproduced every bug. One guess was wrong. Parallel retries with the same key looked like they would move money twice, but they only return errors.

## Time

- **Total time:** about 11 hours, including planning and breaks.
- **Active time:** about 4 hours. Planning took 2.5 hours. Building, reviewing, testing and writing with Claude Code took about 1.5 hours.
