"""Run by test_execution.py as a separate process, which kills itself with SIGKILL."""

import os
import signal
import sys
import uuid

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db import get_engine
from app.services.transactions import execute_quote

when, quote_id, customer_id, key = sys.argv[1:]


def die():
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGKILL)


balance_updates = 0


def before_statement(connection, cursor, statement, *_):
    global balance_updates
    if statement.startswith("UPDATE balances"):
        balance_updates += 1
        if balance_updates == 2:
            # Prove the debit really ran, then die as the credit is about to. Any
            # later than the debit itself, so a commit between the two is caught.
            source = connection.exec_driver_sql(
                "SELECT amount FROM balances"
                " WHERE customer_id = %s AND currency = 'USD'",
                (uuid.UUID(customer_id),),
            ).scalar_one()
            print(source)
            die()


if when == "before-credit":
    event.listen(get_engine(), "before_cursor_execute", before_statement)

with Session(get_engine()) as session:
    execute_quote(session, uuid.UUID(quote_id), uuid.UUID(customer_id), key)
    die()  # committed, but the caller never hears back
