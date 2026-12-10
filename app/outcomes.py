import logging
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import Counter

from app.errors import AppError


@contextmanager
def record_outcome(
    logger: logging.Logger, event: str, counter: Counter, **fields: object
) -> Iterator[dict[str, object]]:
    """Count and log one operation exactly once, however it ends.

    On success the caller must set result["outcome"], and may add other fields. On
    failure the outcome is the error code.
    """
    result = dict(fields)
    level = logging.INFO
    try:
        yield result
    except AppError as exc:
        result["outcome"] = exc.code
        level = logging.WARNING if exc.status >= 500 else logging.INFO
        raise
    except Exception:
        result["outcome"] = "internal_error"
        level = logging.ERROR
        raise
    finally:
        counter.labels(result["outcome"]).inc()
        logger.log(level, event, extra={"fields": result})
