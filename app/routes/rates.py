from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.pricing import all_pair_rates
from app.provider import RateProvider, get_provider
from app.schemas import PairRateOut, RatesOut, RefreshOut
from app.services import rates

router = APIRouter(prefix="/rates")
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("")
def get_rates(session: SessionDep) -> RatesOut:
    snapshot, stale = rates.get_latest_snapshot(session)
    spread = get_settings().spread
    return RatesOut(
        provider_as_of=snapshot.provider_as_of,
        fetched_at=snapshot.fetched_at,
        stale=stale,
        spread=spread,
        pairs=[
            PairRateOut.model_validate(pair)
            for pair in all_pair_rates(snapshot.usd_rates, spread)
        ],
    )


@router.post("/refresh")
def refresh_rates(
    session: SessionDep, provider: Annotated[RateProvider, Depends(get_provider)]
) -> RefreshOut:
    return RefreshOut(outcome=rates.refresh_rates(session, provider))
