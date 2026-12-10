# Agent instructions

You are building the FX engine described in `SPEC.md`. Read `SPEC.md` before every task. It says what the engine must do. This file says how to work.

## When to stop and ask
Stop and ask if:
- `SPEC.md` is unclear, contradicts itself, or cannot be built as written. Explain the problem and suggest a solution. Do not use a different approach without asking.
- A change would affect an invariant, a constraint, the API or a dependency choice.
- You need to edit `SPEC.md`. Never edit it without approval.

In all other cases, continue. Put any small assumptions in your report.

## Stack
Python 3.12, FastAPI, Pydantic, SQLAlchemy 2.0, Alembic, PostgreSQL, HTTPX, pytest, Hypothesis, Docker Compose. Ask before you add anything else.

## Code structure
- Routes read the input, call a service and return the result. Do not put business logic or queries in routes.
- Pricing (spread, routing, rounding) uses pure functions only: no database, clock or network.
- Services control transactions. Each operation commits once, in the service.
- Put the rate provider behind one small interface, so that tests can make it fail.
- Use Alembic for all schema changes. Never use `create_all`, including in tests.
- Do not add code for possible future needs, dead code or placeholders.

## Rules that are easy to break
**Money**
- Never use `float` for an amount or a rate. This includes JSON: read provider responses with `parse_float=Decimal`.
- Never make a `Decimal` from a `float`. Quantize only the final credit.
- Save the rates and amounts used. Never reprice a quote after it is issued.

**Transactions**
- Follow the steps in the Execution section of `SPEC.md` in the exact order. If you move the idempotency lookup or the expiry check, a known bug comes back.
- Lock balance rows first, then read them. SQLAlchemy can return an old cached object, so use `populate_existing()` when you lock a row that is already loaded.
- Use `clock_timestamp()` for expiry. Do not use `now()`, because it stays fixed at the start of the transaction.
- Application checks give clear errors. Database constraints give the guarantee. Keep both.
- Catch `IntegrityError` by constraint name. Never return 409 for an unknown one.
- Do not make network calls inside a transaction.

**Errors and logs**
- Never hide an exception or return a fallback rate.
- Never send error text from the database or provider to clients. Never log secrets.

## Tests
- Write the tests with the feature, in the same commit.
- Use PostgreSQL. Never mock the database, or a lock or race that you are testing.
- Concurrency tests need real parallel connections that start together, not one shared session.
- Check final balances and transaction rows, not only status codes.
- Calculate expected prices separately. Do not use the function you are testing to get the expected value.
- For each concurrency or atomicity test, remove the protection once and make sure that the test fails. Then restore the protection and report what you saw.
- Never delete, skip or weaken a failing test to make it pass.

## Workflow
1. Write a plan in a few lines: files, tests, risks.
2. Build one small, complete part.
3. Run all the tests. Do not start the next part while any test fails.
4. Report what changed, the real test output, and anything you did not test or are not sure about.

Commit only when asked. Make one logical change in each commit.

## `planted_bugs/`
This is code from someone else that we are reviewing. Never edit it, import it or copy from it. Put tests that show its bugs in a different folder.

Report a bug only if you can show a real failure that it causes. Mark anything you have not proved as unconfirmed. Do not report style preferences.

## Honesty
- Never say that a test passed, or that something works, if you did not run it.
- Never invent output, times or history for `README.md`, `DECISIONS.md` or `REVIEW.md`.
- If you find that your earlier work was wrong, say so clearly. Put these mistakes in `DECISIONS.md`.
