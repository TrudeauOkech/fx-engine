import asyncio
import logging
import uuid

from sqlalchemy.orm import Session

from app.correlation import current_correlation_id
from app.db import get_engine
from app.errors import AppError
from app.provider import get_provider
from app.services.rates import refresh_rates

logger = logging.getLogger(__name__)


async def refresh_forever(interval: float) -> None:
    while True:
        current_correlation_id.set(str(uuid.uuid4()))
        try:
            await asyncio.to_thread(_refresh_once)
        except Exception:
            # One failed run must not end all future refreshes.
            logger.exception("scheduled rate refresh crashed")
        await asyncio.sleep(interval)


def _refresh_once() -> None:
    try:
        with Session(get_engine()) as session:
            refresh_rates(session, get_provider())
    except AppError:
        pass  # refresh_rates has already logged the cause
