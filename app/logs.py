import json
import logging
import logging.config
from datetime import UTC, datetime

from app.config import get_settings
from app.correlation import current_correlation_id


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Pass extra={"fields": {...}} to add fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            "correlation_id": current_correlation_id.get(),
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging() -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {"json": {"()": JsonFormatter}},
            "handlers": {
                "stdout": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": "json",
                }
            },
            "root": {
                "handlers": ["stdout"],
                "level": get_settings().log_level,
            },
            "loggers": {
                # Send uvicorn's own logs through the JSON handler, except its access
                # log, which RequestLogMiddleware replaces.
                "uvicorn": {"handlers": [], "propagate": True},
                "uvicorn.error": {"handlers": [], "propagate": True},
                "uvicorn.access": {"handlers": [], "propagate": False},
                # Logs full URLs, which can hold provider credentials.
                "httpx": {"level": "WARNING"},
            },
        }
    )
