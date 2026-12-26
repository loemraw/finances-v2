"""What the HTTP routers share: the books, and answers to errors."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..books import Books
from ..config import Settings
from ..services.errors import (
    ConflictError,
    DomainError,
    DomainValidationError,
    NotFoundError,
    ServiceUnavailableError,
    UpstreamProviderError,
)

_STATUS_CODES: dict[type[DomainError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    DomainValidationError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ServiceUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
    UpstreamProviderError: status.HTTP_502_BAD_GATEWAY,
}


def _get_books(request: Request) -> Books:
    books: Books = request.app.state.books
    return books


def _get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


OpenBooks = Annotated[Books, Depends(_get_books)]
AppSettings = Annotated[Settings, Depends(_get_settings)]


def answer_errors(app: FastAPI) -> None:
    """Turn every error into {"detail": "why"}."""

    @app.exception_handler(DomainError)
    def domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        codes = (code for kind, code in _STATUS_CODES.items() if isinstance(exc, kind))
        return JSONResponse({"detail": str(exc)}, next(codes, status.HTTP_400_BAD_REQUEST))

    @app.exception_handler(RequestValidationError)
    def bad_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = []
        for error in exc.errors():
            message = str(error["msg"]).removeprefix("Value error, ")
            field = ".".join(str(part) for part in error["loc"][1:])
            is_ours = error["type"] == "value_error"
            problems.append(message if is_ours or not field else f"{field}: {message}")
        return JSONResponse({"detail": "; ".join(problems)}, status.HTTP_422_UNPROCESSABLE_CONTENT)
