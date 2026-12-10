"""Send 50 simultaneous executions of one quote to a running server.

uv run python scripts/parallel_execute.py [base-url]
"""

import asyncio
import sys
from collections import Counter

import httpx

REQUESTS = 50


async def check(client: httpx.AsyncClient, label: str, keys: list[str]) -> None:
    customer_id = (await client.post("/customers")).json()["id"]
    await client.post(
        f"/customers/{customer_id}/balances/credit",
        json={"currency": "USD", "amount": "1000"},
    )
    response = await client.post(
        "/quotes",
        json={
            "customer_id": customer_id,
            "source_currency": "USD",
            "destination_currency": "KES",
            "source_amount": "100",
        },
    )
    response.raise_for_status()
    quote = response.json()

    responses = await asyncio.gather(
        *[
            client.post(
                f"/quotes/{quote['id']}/execute",
                json={"customer_id": customer_id, "idempotency_key": key},
            )
            for key in keys
        ]
    )

    statuses = Counter(r.status_code for r in responses)
    transactions = {r.json()["id"] for r in responses if r.status_code == 200}
    rows = (await client.get(f"/customers/{customer_id}/balances")).json()["balances"]
    balances = {row["currency"]: row["amount"] for row in rows}
    print(
        f"{label}: statuses {dict(statuses)}, transactions {len(transactions)},"
        f" USD {balances['USD']}, KES {balances['KES']}"
        f" (quoted {quote['destination_amount']})"
    )
    if (
        len(transactions) != 1
        or balances["USD"] != "900.00"
        or balances["KES"] != quote["destination_amount"]
    ):
        sys.exit("FAILED: the quote did not execute exactly once")


async def main() -> None:
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    limits = httpx.Limits(max_connections=REQUESTS)
    async with httpx.AsyncClient(
        base_url=base_url, timeout=30, limits=limits
    ) as client:
        await check(client, "same key      ", ["key"] * REQUESTS)
        await check(client, "different keys", [f"key-{i}" for i in range(REQUESTS)])


asyncio.run(main())
