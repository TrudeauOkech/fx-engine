"""Check every balance against the ledger. Exits with 1 if any differ.

Run on a schedule: uv run python -m app.reconcile
"""

import logging
import sys

from app.db import new_session
from app.logs import configure_logging
from app.services.reconciliation import find_mismatches

logger = logging.getLogger(__name__)


def main() -> int:
    with new_session() as session:
        mismatches = find_mismatches(session)
    for row in mismatches:
        fields = {
            "customer_id": str(row.customer_id),
            "currency": row.currency,
            "balance": str(row.amount),
            "ledger_total": str(row.ledger_total),
        }
        logger.error("balance mismatch", extra={"fields": fields})
    logger.info("reconciliation", extra={"fields": {"mismatches": len(mismatches)}})
    return 1 if mismatches else 0


if __name__ == "__main__":
    configure_logging()
    sys.exit(main())
