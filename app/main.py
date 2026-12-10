import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.config import get_settings
from app.correlation import CorrelationMiddleware
from app.errors import ErrorOut, register_error_handlers
from app.logs import configure_logging
from app.request_log import RequestLogMiddleware
from app.routes import customers, health, metrics, quotes, rates, transactions
from app.scheduler import refresh_forever

configure_logging()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    task = asyncio.create_task(
        refresh_forever(settings.refresh_interval, settings.first_retry)
    )
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


app = FastAPI(
    title="FX Engine",
    lifespan=lifespan,
    responses={"4XX": {"model": ErrorOut}, "5XX": {"model": ErrorOut}},
)
app.add_middleware(RequestLogMiddleware)
app.add_middleware(CorrelationMiddleware)
register_error_handlers(app)
app.include_router(customers.router)
app.include_router(health.router)
app.include_router(metrics.router)
app.include_router(quotes.router)
app.include_router(rates.router)
app.include_router(transactions.router)
