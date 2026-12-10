# Decisions

## Main choices

| Decision | Why | Cost |
|---|---|---|
| PostgreSQL and FastAPI | I have used both. PostgreSQL row locks make parallel requests safe. | Reviewers need Docker. |
| One database transaction per execution | We save the debit, the credit and the records together, or save nothing. | Conversions that use the same balance wait for each other. |
| Round half up, with a minimum credit of 1.00 | Rounding down every time helps only us. The minimum stops customers from making a profit from rounding. | Very small conversions are rejected. |
| KES/NGN goes through USD and pays one spread | We have no direct rate, but the customer should not pay twice for that. | We earn about half as much on this pair. |
| Use a higher spread for old rates, and refuse very old ones | 48 hours at the normal price was too long. If we refuse too early, we lose good business. | 3% does not cover a large, sudden rate change. |
| Rates from open.er-api.com | It has all four currencies, and it is free without an API key. | Rates change only once a day. |
| Use the backup rate source only when the main one fails | Claude's first version always used the newest rates. Then, if the backup failed, the main source would look too old to use. | The backup may have newer rates that we do not use. |

## Who decided what

**Me:** I wrote a plan before any code, with help from Claude and ChatGPT. In it I chose the technology, row locks, idempotency, and quotes that keep their price, last 60 seconds and work once. I also made the changes below and approved each stage.

**Gemini:** I used it to test my design decisions.

**Claude Code:** It wrote `SPEC.md` and `AGENTS.md` from my plan, then the code, tests, review and documents. It also chose the 1.00, 3%, 26-hour and 36-hour values, and the limits on rate jumps (10%, or 5% between sources).

## What I accepted, changed or rejected

| AI suggestion | My decision | Why |
|---|---|---|
| Always round credits down | **Rejected**, after first accepting it | It helps us, not the customer. |
| Use 48-hour-old rates at the normal price | **Rejected**, after first accepting it | Too old for KES and NGN. |
| Reject quotes when rates are old | **Changed** | Use a higher spread first. |
| Charge the spread twice on KES/NGN (also in my plan) | **Changed** | Unfair to the customer. |
| Check expiry before waiting for balance locks | **Changed** | A quote could run after its 60 seconds. A new test proved this. |
| Do not record test credits | **Changed** | We must be able to rebuild balances from history. |
| Rate the review's floating-point bug as major | Accepted, after first choosing blocker | The error is rare: one cent in about 1 of 100,000 quotes. |
| Check the idempotency key before the quote status | Accepted | With my plan's order, a retry after success would fail. |

## One thing the AI got wrong

The most important test did not work. It stops the program between the debit and the credit, then checks that no money moved. But it stopped the program too early. If the code had a bug that saved the debit too soon, the program would stop before that save, so the test would miss the bug.

We found this because `AGENTS.md` has a rule: break the code on purpose, and make sure that the test fails. Now the test stops the program just before the credit, and it finds the bug. Later, this rule found three more tests that passed when the code was broken. You cannot trust a test until you have seen it fail.

## What I did not trust without checking

Claude Code ran these checks. I reviewed the decisions.

- **Passing tests:** we removed one protection at a time, to see if the tests failed.
- **Prices:** we compared them with separate calculations that use exact fractions.
- **Parallel requests:** we tested them on real PostgreSQL, and over HTTP with four server processes.
- **The bug review:** we reproduced every bug. One guess was wrong: parallel retries with the same key do not move money twice. They only return errors.

## Time

- **Total time:** about 15.5 hours, including long breaks.
- **Active time:** about 4.5 hours:
  - **Planning:** about 2.5 hours, before the first commit.
  - **Building:** about 2 hours with Claude Code. The first version took about 45 minutes. After that, I changed several design decisions, and we did more testing, speed work and fixes. The last half hour added a backup rate source, quicker retries, a ledger check and a longer load test.
