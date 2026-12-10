# /// script
# requires-python = ">=3.12"
# dependencies = ["aiohttp"]
# ///
"""Quote and execute continuously against a running server.

uv run --script scripts/load_test.py [base-url] [minutes] [clients]
"""

import asyncio
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime

import aiohttp

REPORTS = 10


class Results:
    def __init__(self) -> None:
        self.milliseconds: dict[str, list[float]] = {"quote": [], "execute": []}
        self.errors: Counter[str] = Counter()

    def line(self, seconds: float) -> str:
        parts = []
        for name, taken in self.milliseconds.items():
            taken.sort()
            p50, p99 = (taken[int(len(taken) * p)] for p in (0.5, 0.99))
            rate = len(taken) / seconds
            parts.append(f"{name} {rate:.0f}/s p50 {p50:.0f} p99 {p99:.0f} ms")
        return ", ".join([*parts, f"errors {dict(self.errors)}"])


async def main(base: str, minutes: float, clients: int) -> None:
    results = Results()
    failed = False
    end = time.perf_counter() + minutes * 60

    async def post(http: aiohttp.ClientSession, path: str, body: object = None) -> dict:
        async with http.post(path, json=body) as response:
            if response.status >= 300:
                raise RuntimeError(f"{path.split('/')[-1]} {response.status}")
            return await response.json()

    async def timed(http: aiohttp.ClientSession, name: str, path: str, body: object):
        start = time.perf_counter()
        answer = await post(http, path, body)
        results.milliseconds[name].append((time.perf_counter() - start) * 1000)
        return answer

    async def customer(http: aiohttp.ClientSession) -> None:
        customer_id = (await post(http, "/customers"))["id"]
        await post(
            http,
            f"/customers/{customer_id}/balances/credit",
            {"currency": "USD", "amount": "10000000"},
        )
        while time.perf_counter() < end:
            try:
                quote = await timed(
                    http,
                    "quote",
                    "/quotes",
                    {
                        "customer_id": customer_id,
                        "source_currency": "USD",
                        "destination_currency": "KES",
                        "source_amount": "1",
                    },
                )
                await timed(
                    http,
                    "execute",
                    f"/quotes/{quote['id']}/execute",
                    {"customer_id": customer_id, "idempotency_key": str(uuid.uuid4())},
                )
            except Exception as exc:  # count every failure, and keep the load going
                results.errors[str(exc) or type(exc).__name__] += 1
                await asyncio.sleep(0.1)

    async def report() -> None:
        nonlocal results, failed
        for _ in range(REPORTS):
            await asyncio.sleep(minutes * 60 / REPORTS)
            done, results = results, Results()
            failed = failed or bool(done.errors)
            print(f"{datetime.now(UTC):%H:%M:%S}", done.line(minutes * 60 / REPORTS))

    async with aiohttp.ClientSession(
        base, connector=aiohttp.TCPConnector(limit=clients)
    ) as http:
        await asyncio.gather(report(), *[customer(http) for _ in range(clients)])
    sys.exit(1 if failed or results.errors else 0)


if __name__ == "__main__":
    args = sys.argv[1:]
    asyncio.run(
        main(
            args[0] if args else "http://127.0.0.1:8000",
            float(args[1]) if len(args) > 1 else 5,
            int(args[2]) if len(args) > 2 else 50,
        )
    )
