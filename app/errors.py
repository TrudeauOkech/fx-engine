from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.correlation import HEADER


class AppError(Exception):
    """An expected failure whose message is safe to show to clients."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def customer_not_found() -> AppError:
    return AppError(404, "customer_not_found", "Customer not found.")


def quote_not_found() -> AppError:
    return AppError(404, "quote_not_found", "Quote not found.")


def _response(request: Request, status: int, code: str, message: str) -> JSONResponse:
    correlation_id = request.state.correlation_id
    return JSONResponse(
        {"error": {"code": code, "message": message, "correlation_id": correlation_id}},
        status_code=status,
        # The 500 handler runs outside CorrelationMiddleware, so set it here too.
        headers={HEADER: correlation_id},
    )


def _app_error(request: Request, exc: AppError) -> JSONResponse:
    return _response(request, exc.status, exc.code, exc.message)


def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    message = "; ".join(
        f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}" for e in exc.errors()
    )
    return _response(request, 422, "invalid_request", message)


def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    return _response(request, exc.status_code, "http_error", str(exc.detail))


def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    return _response(request, 500, "internal_error", "An unexpected error occurred.")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected_error)
