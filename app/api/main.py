"""FastAPI application. Run: uvicorn app.api.main:app --reload"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routers import admin, auth, bookings, companions, identity, payments
from app.api.schemas import ErrorBody
from app.core.config import get_settings
from app.core.errors import HTTP_STATUS, AppError, ErrorCode
from app.infra.wiring import build_mongo_container

log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    container, client = build_mongo_container(settings)
    app.state.container = container
    app.state.razorpay_key_id = settings.razorpay_key_id
    app.state.kyc_webhook_secret = settings.kyc_webhook_secret.get_secret_value()
    try:
        yield
    finally:
        await client.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Social Companionship Platform API",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url=None if settings.is_production else "/api/v1/openapi.json",
        docs_url=None if settings.is_production else "/api/v1/docs",
        redoc_url=None,
    )

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        body = ErrorBody(
            code=exc.code.value,
            message=exc.message,
            details=exc.details,
            request_id=getattr(request.state, "request_id", None),
        )
        return JSONResponse(status_code=HTTP_STATUS[exc.code], content=body.model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        body = ErrorBody(
            code=ErrorCode.VALIDATION_ERROR.value,
            message="Invalid request",
            details={"fields": fields},
            request_id=getattr(request.state, "request_id", None),
        )
        return JSONResponse(status_code=400, content=body.model_dump())

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    for r in (
        auth.router,
        identity.router,
        companions.router,
        bookings.router,
        payments.router,
        admin.router,
    ):
        app.include_router(r, prefix="/api/v1")
    return app


app = create_app()
