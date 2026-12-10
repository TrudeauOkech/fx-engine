# Agent instructions

You are implementing the FX engine defined in `SPEC.md`. Read it before any task. It is the source of truth for behaviour; this file covers how to work.

## When to stop and ask
- `SPEC.md` is ambiguous, contradicts itself, or cannot be implemented as written. Explain the problem and propose an option; do not substitute another approach.
- A change would alter an invariant, a constraint, the API or a dependency choice.
- You would need to edit `SPEC.md`. Never do so without approval.

Otherwise proceed, and state any small assumption in your report.

## Stack
Python 3.12, FastAPI, Pydantic, SQLAlchemy 2.0, Alembic, PostgreSQL, HTTPX, pytest, Hypothesis, Docker Compose. Ask before adding anything else.

## Code structure
- Routes parse input, call a service and return the result. No business logic or queries in routes.
- Pricing (spread, routing, rounding) is pure functions: no database, clock or network.
- Services own transaction boundaries. Commit once per operation, in the service.
- The rate provider sits behind one small interface so tests can make it fail.
- Schema changes go through Alembic. Never use `create_all`, including in tests.
- No speculative abstractions, dead code or placeholders.

## Rules that are easy to break
**Money**
- No `float` anywhere near an amount or rate, including JSON parsing: decode provider responses with `parse_float=Decimal`.
- Never build a `Decimal` from a `float`. Quantize only the final credit.
- Persist the rates and amounts used; never reprice an issued quote.

**Transactions**
- Follow the step order in the Execution section of `SPEC.md` exactly. Moving the idempotency lookup or the expiry check reintroduces a known bug.
- Read balances after locking their rows. SQLAlchemy can return a stale cached object, so use `populate_existing()` when locking a row already loaded.
- Use `clock_timestamp()` for expiry, not `now()`, which is fixed at transaction start.
- Application checks give good errors; database constraints are the guarantee. Keep both.
- Catch `IntegrityError` by constraint name. Never turn an unknown one into a 409.
- No network calls inside a transaction.

**Errors and logs**
- Never swallow an exception or return a fallback rate.
- Never send database or provider error text to clients, or log secrets.

## Tests
- Write tests with the feature, in the same commit.
- Run against PostgreSQL. Never mock the database, a lock or a race under test.
- Concurrency tests need real parallel connections released together, not one shared session.
- Assert on final balances and transaction rows, not just status codes.
- Compute expected prices independently. Do not call the function under test to get the expected value.
- For each concurrency or atomicity test, remove the protection once and confirm the test fails. Restore it and report what you saw.
- Never delete, skip or loosen a failing test to get a pass.

## Workflow
1. State the plan in a few lines: files, tests, risks.
2. Implement one vertical slice.
3. Run the full test suite. Do not start the next slice while anything fails.
4. Report what changed, the actual test output, and anything unverified or uncertain.

Commit only when asked, one logical change per commit.

## `planted_bugs/`
Third-party code under review. Never edit it, import it or copy from it. Put reproduction tests elsewhere.

When reviewing it, report only defects you can trace to a concrete failure. Label anything unproven as unconfirmed, and leave out style preferences.

## Honesty
- Never claim a test passed, or a behaviour works, without running it.
- Never invent output, timings or history for `README.md`, `DECISIONS.md` or `REVIEW.md`.
- If you find your own earlier work was wrong, say so plainly; those mistakes belong in `DECISIONS.md`.
