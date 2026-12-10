import logging

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.errors import AppError
from app.routes.deps import SessionDep
from app.schemas import HealthOut

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/healthz")
def healthz(session: SessionDep) -> HealthOut:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.exception("database unavailable")
        raise AppError(
            503, "database_unavailable", "The database is unavailable."
        ) from exc
    return HealthOut(status="ok", database="ok")
