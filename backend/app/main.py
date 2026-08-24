"""FastAPI application entrypoint. Run with: uvicorn app.main:app"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import ApiError, router

app = FastAPI(title="Résumé-to-Roles", docs_url="/api/docs", openapi_url="/api/openapi.json")

# The Next.js dev server proxies /api/* here, but direct browser calls from the
# frontend origin must also work.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3010"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


def _error_response(status_code: int, code: str, message: str,
                    extra: dict[str, Any] | None = None) -> JSONResponse:
    """Every error leaves this API as {"error": {"code", "message"}, ...extra}."""
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if extra:
        payload.update(extra)
    # jsonable_encoder: extras (e.g. next_best) may carry datetimes
    return JSONResponse(status_code=status_code, content=jsonable_encoder(payload))


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    return _error_response(exc.status_code, exc.code, exc.message, exc.extra)


@app.exception_handler(StarletteHTTPException)
async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    # Framework-raised errors (404 route, 405 method, ...) get the same envelope.
    return _error_response(exc.status_code, f"http_{exc.status_code}", str(exc.detail))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    return _error_response(422, "invalid_request", str(first.get("msg", "Invalid request.")))


@app.exception_handler(Exception)
async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    # Never leak internals; details stay in server logs.
    return _error_response(500, "internal_error", "Something went wrong. Please try again.")
