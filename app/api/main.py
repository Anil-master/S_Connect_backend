"""FastAPI application. Run: uvicorn app.api.main:app --reload"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, iter_route_contexts

from app.api.docs import API_DESCRIPTION, openapi_tags, operation_id, polish_openapi
from app.api.routers import admin, auth, bookings, companions, dev, identity, payments
from app.api.schemas import ErrorBody
from app.container import Container, build_memory_container
from app.core.clock import SystemClock
from app.core.config import STATIC_OTP, Settings, get_settings
from app.core.errors import HTTP_STATUS, AppError, ErrorCode
from app.infra.wiring import build_mongo_container, secrets_from

log = logging.getLogger("app")


def _configure_logging() -> None:
    """uvicorn only configures its own loggers; give ours a handler so startup info is visible."""
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     [%(name)s] %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.razorpay_key_id = settings.razorpay_key_id
    app.state.kyc_webhook_secret = settings.kyc_webhook_secret.get_secret_value()
    if settings.storage_backend == "memory":
        app.state.container = await _memory_container(app, settings)
        yield
        return
    container, client = build_mongo_container(settings)
    app.state.container = container
    if settings.seed_demo_data:
        log.warning("SEED_DEMO_DATA is only applied in memory mode; for Mongo run: python -m app.dev.seed")
    try:
        yield
    finally:
        await client.close()


async def _memory_container(app: FastAPI, settings: Settings) -> Container:
    if settings.is_production:
        raise RuntimeError("STORAGE_BACKEND=memory is not allowed when APP_ENV=production")
    container = build_memory_container(SystemClock(), secrets_from(settings), static_otp=settings.static_otp)

    async def log_audit(event: dict[str, Any]) -> None:
        log.info("AUDIT %s", event)

    container.events.subscribe("audit", log_audit)
    log.warning("In-memory storage: all data is lost when the server stops")
    if settings.seed_demo_data:
        from app.dev.seed import seed

        app.state.demo = await seed(container)
    return container


def _openapi(app: FastAPI) -> dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = polish_openapi(FastAPI.openapi(app))
    # Keep operations in registration order. FastAPI's PathItem model always emits `get` before
    # `post` on a shared path, which would put "list" before "create" in Swagger.
    paths: dict[str, dict[str, Any]] = {}
    for ctx in iter_route_contexts(app.routes):
        route = ctx.original_route
        if isinstance(route, APIRoute) and route.include_in_schema and ctx.path_format:
            for method in sorted(route.methods or ()):
                op = schema["paths"].get(ctx.path_format, {}).get(method.lower())
                if op is not None:
                    paths.setdefault(ctx.path_format, {})[method.lower()] = op
    schema["paths"] = paths
    demo = getattr(app.state, "demo", None)
    components = schema["components"]["schemas"]
    if demo is not None and "BookingRequest" in components:
        # Seeded memory mode: make "Try it out" on POST /bookings work without editing ids.
        ids = {"companion_id": demo.by_label("companion").user_id, "listing_id": demo.listing_id}
        target = components["BookingRequest"]
        target["examples"] = [{**example, **ids} for example in target.get("examples", [])]
    app.openapi_schema = schema
    return schema


def create_app() -> FastAPI:
    settings = get_settings()
    _configure_logging()
    app = FastAPI(
        title="Social Companionship Platform API",
        version="0.1.0",
        summary="Companion onboarding, bookings, payments and payouts.",
        description=API_DESCRIPTION,
        openapi_tags=openapi_tags(include_dev=settings.dev_tools_enabled),
        generate_unique_id_function=operation_id,
        lifespan=lifespan,
        openapi_url=None if settings.is_production else "/api/v1/openapi.json",
        docs_url=None if settings.is_production else "/api/v1/docs",
        redoc_url=None,
        swagger_ui_parameters={
            "docExpansion": "none",  # everything collapsed
            "filter": True,  # search box
            "persistAuthorization": True,
            "displayRequestDuration": True,
            "tryItOutEnabled": True,
            "defaultModelsExpandDepth": -1,  # hide the schema list at the bottom
            # null = keep the server's order: tags as in openapi_tags, operations as registered
            "operationsSorter": None,
            "tagsSorter": None,
        },
    )
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]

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

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        rid = getattr(request.state, "request_id", None) or uuid.uuid4().hex
        log.exception("Unhandled error (request_id=%s)", rid)
        body = ErrorBody(code="INTERNAL_ERROR", message="Something went wrong", request_id=rid)
        return JSONResponse(status_code=500, content=body.model_dump(), headers={"x-request-id": rid})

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
    if settings.dev_tools_enabled:
        app.include_router(dev.router, prefix="/api/v1")
    if settings.bypass_otp:
        log.warning("BYPASS_OTP=true: every OTP is %s. Testing only.", STATIC_OTP)
    return app


app = create_app()
