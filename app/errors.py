from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app.correlation import HEADER


class ErrorDetail(BaseModel):
    code: str
    message: str
    correlation_id: str


class ErrorOut(BaseModel):
    error: ErrorDetail


class AppError(Exception):
    """An expected failure whose message is safe to show to clients."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def not_found(thing: str) -> AppError:
    return AppError(404, f"{thing}_not_found", f"{thing.capitalize()} not found.")


def _response(request: Request, status: int, code: str, message: str) -> JSONResponse:
    correlation_id = request.state.correlation_id
    detail = ErrorDetail(code=code, message=message, correlation_id=correlation_id)
    return JSONResponse(
        ErrorOut(error=detail).model_dump(),
        status_code=status,
        # The 500 handler runs outside CorrelationMiddleware, so set it here too.
        headers={HEADER: correlation_id},
    )


def _app_error(request: Request, exc: AppError) -> JSONResponse:
    return _response(request, exc.status, exc.code, exc.message)


def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    message = "; ".join(
        f"{'.'.join(str(part) for part in e['loc'])}: "
        f"{e['msg'].removeprefix('Value error, ')}"
        for e in exc.errors()
    )
    return _response(request, 422, "invalid_request", message)


def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    if exc.status_code == 400:  # the body could not be parsed
        return _response(request, 422, "invalid_request", str(exc.detail))
    status = HTTPStatus(exc.status_code)
    return _response(request, status, status.name.lower(), f"{status.phrase}.")


def _unexpected_error(request: Request, _: Exception) -> JSONResponse:
    return _response(request, 500, "internal_error", "An unexpected error occurred.")


def register_error_handlers(app: FastAPI) -> None:
    app.exception_handler(AppError)(_app_error)
    app.exception_handler(RequestValidationError)(_validation_error)
    app.exception_handler(HTTPException)(_http_error)
    app.exception_handler(Exception)(_unexpected_error)
