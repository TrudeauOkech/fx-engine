import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.config import get_settings
from app.correlation import CorrelationMiddleware
from app.errors import register_error_handlers
from app.routes import customers, health, metrics, quotes, rates, transactions
from app.scheduler import refresh_forever


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(refresh_forever(get_settings().refresh_interval))
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


app = FastAPI(title="FX Engine", lifespan=lifespan)
app.add_middleware(CorrelationMiddleware)
register_error_handlers(app)
app.include_router(customers.router)
app.include_router(health.router)
app.include_router(metrics.router)
app.include_router(quotes.router)
app.include_router(rates.router)
app.include_router(transactions.router)
