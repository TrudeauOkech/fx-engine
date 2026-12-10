import uuid

from fastapi import APIRouter, Request

from app.models import Quote, Transaction
from app.routes.deps import SessionDep
from app.schemas import ExecuteIn, QuoteIn, QuoteOut, TransactionOut
from app.services import quotes, transactions

router = APIRouter(prefix="/quotes")


@router.post("", status_code=201, response_model=QuoteOut)
def create_quote(body: QuoteIn, request: Request, session: SessionDep) -> Quote:
    return quotes.create_quote(
        session,
        body.customer_id,
        body.source_currency,
        body.destination_currency,
        body.source_amount,
        request.state.correlation_id,
    )


@router.get("/{quote_id}", response_model=QuoteOut)
def get_quote(quote_id: uuid.UUID, session: SessionDep) -> Quote:
    return quotes.get_quote(session, quote_id)


@router.post("/{quote_id}/execute", response_model=TransactionOut)
def execute_quote(
    quote_id: uuid.UUID, body: ExecuteIn, session: SessionDep
) -> Transaction:
    return transactions.execute_quote(
        session, quote_id, body.customer_id, body.idempotency_key
    )
