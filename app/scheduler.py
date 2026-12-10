import asyncio
import logging
import uuid
from datetime import timedelta

from app.correlation import current_correlation_id
from app.db import new_session
from app.errors import AppError
from app.provider import get_providers
from app.services.rates import refresh_rates

logger = logging.getLogger(__name__)


async def refresh_forever(interval: timedelta, first_retry: timedelta) -> None:
    """Refresh every interval. After a failure, retry sooner, doubling each wait."""
    retry = first_retry
    while True:
        current_correlation_id.set(str(uuid.uuid4()))
        if await asyncio.to_thread(_refresh_once):
            retry = first_retry
            wait = interval
        else:
            wait = min(retry, interval)
            retry = min(retry * 2, interval)
        await asyncio.sleep(wait.total_seconds())


def _refresh_once() -> bool:
    try:
        with new_session() as session:
            refresh_rates(session, get_providers())
    except AppError:
        return False  # refresh_rates has already logged the cause
    except Exception:
        # One failed run must not end all future refreshes.
        logger.exception("scheduled rate refresh crashed")
        return False
    return True
