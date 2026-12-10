import uuid

from fastapi import APIRouter

from app.models import Transaction
from app.routes.deps import SessionDep
from app.schemas import TransactionOut
from app.services import transactions

router = APIRouter(prefix="/transactions")


@router.get("/{transaction_id}", response_model=TransactionOut)
def get_transaction(transaction_id: uuid.UUID, session: SessionDep) -> Transaction:
    return transactions.get_transaction(session, transaction_id)
