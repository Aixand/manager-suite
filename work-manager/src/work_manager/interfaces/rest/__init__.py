from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from work_manager.application.errors import ErrorCode, WorkManagerError
from work_manager.core.shared import JsonValue
from work_manager.interfaces.contracts import AUTH_ERRORS, error_status, public_error
from work_manager.interfaces.execution import open_public_application
from work_manager.interfaces.http_limits import RequestLimits
from work_manager.interfaces.requests import Health, InterfaceVersion
from work_manager.interfaces.rest.accountability import router as accountability_router
from work_manager.interfaces.rest.boundary import (
    ERROR_RESPONSES,
    get_gateway,
    request_id,
)
from work_manager.interfaces.rest.dependencies import router as dependencies_router
from work_manager.interfaces.rest.discovery import router as discovery_router
from work_manager.interfaces.rest.docs import DESCRIPTION, describe_operation
from work_manager.interfaces.rest.events import router as events_router
from work_manager.interfaces.rest.history import router as history_router
from work_manager.interfaces.rest.history_views import router as history_views_router
from work_manager.interfaces.rest.intake import router as intake_router
from work_manager.interfaces.rest.knowledge import router as knowledge_router
from work_manager.interfaces.rest.labels import router as labels_router
from work_manager.interfaces.rest.lifecycle import router as lifecycle_router
from work_manager.interfaces.rest.navigation import router as navigation_router
from work_manager.interfaces.rest.organization import router as organization_router
from work_manager.interfaces.rest.outcome_views import router as outcome_views_router
from work_manager.interfaces.rest.outcomes import router as outcomes_router
from work_manager.interfaces.rest.planning import router as planning_router
from work_manager.interfaces.rest.planning_views import router as planning_views_router
from work_manager.interfaces.rest.portability import router as portability_router
from work_manager.interfaces.rest.recurrences import router as recurrences_router
from work_manager.interfaces.rest.references import router as references_router
from work_manager.interfaces.rest.relationships import router as relationships_router
from work_manager.interfaces.rest.reporting import router as reporting_router
from work_manager.interfaces.rest.saved_views import router as views_router
from work_manager.interfaces.rest.templates import router as templates_router
from work_manager.interfaces.rest.work import router as work_router
from work_manager.interfaces.settings import ServerSettings, load_server_settings

API_VERSION = "v1"

VERSIONED_ROUTERS = (
    work_router,
    accountability_router,
    dependencies_router,
    discovery_router,
    events_router,
    history_router,
    history_views_router,
    intake_router,
    knowledge_router,
    labels_router,
    lifecycle_router,
    navigation_router,
    organization_router,
    outcomes_router,
    outcome_views_router,
    planning_router,
    planning_views_router,
    portability_router,
    recurrences_router,
    references_router,
    relationships_router,
    reporting_router,
    views_router,
    templates_router,
)


def _failure(request: Request, error: WorkManagerError) -> JSONResponse:
    status = error_status(
        error,
        http_precondition=bool(getattr(request.state, "http_precondition", False)),
    )
    identifier = request_id(request)
    headers = {"X-Request-ID": str(identifier), "Cache-Control": "no-store"}
    if error.code in AUTH_ERRORS:
        headers["WWW-Authenticate"] = (
            "Bearer"
            if error.code is ErrorCode.AUTHENTICATION_REQUIRED
            else 'Bearer error="invalid_token"'
        )
    return JSONResponse(
        public_error(error, identifier), status_code=status, headers=headers
    )


async def _work_manager_error(
    request: Request, error: WorkManagerError
) -> JSONResponse:
    return _failure(request, error)


async def _invalid_request(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    errors = error.errors()[:25]
    if any(entry.get("type") == "json_invalid" for entry in errors):
        return _failure(
            request,
            WorkManagerError(ErrorCode.INVALID_REQUEST, "Malformed JSON request"),
        )
    locations: list[JsonValue] = [
        {
            "location": [str(part) for part in entry.get("loc", ())],
            "type": str(entry.get("type", "invalid")),
        }
        for entry in errors
    ]
    return _failure(
        request,
        WorkManagerError(
            ErrorCode.VALIDATION_ERROR,
            "Request validation failed",
            {"errors": locations},
        ),
    )


async def _framework_error(request: Request, error: HTTPException) -> JSONResponse:
    if error.status_code == 404:
        return _failure(
            request,
            WorkManagerError(ErrorCode.RESOURCE_NOT_FOUND, "Route was not found"),
        )
    if error.status_code == 405:
        response = _failure(
            request,
            WorkManagerError(
                ErrorCode.UNSUPPORTED_INTERFACE_OPERATION,
                "HTTP method is unavailable for this route",
            ),
        )
        response.status_code = 405
        if (
            error.headers is not None
            and (allow := error.headers.get("Allow")) is not None
        ):
            response.headers["Allow"] = allow
        return response
    return _failure(
        request, WorkManagerError(ErrorCode.INVALID_REQUEST, "Invalid HTTP request")
    )


async def _unexpected_error(request: Request, _: Exception) -> JSONResponse:
    return _failure(
        request, WorkManagerError(ErrorCode.INTERNAL_ERROR, "Internal error")
    )


def create_app(
    settings: ServerSettings | None = None, *, web_dist: Path | None = None
) -> FastAPI:
    configuration = load_server_settings() if settings is None else settings
    release = version("aixand-work-manager")
    if web_dist is not None:
        web_dist = web_dist.resolve()
        if not (web_dist / "index.html").is_file():
            raise WorkManagerError(
                ErrorCode.INVALID_SERVER_CONFIGURATION,
                "The web build directory must contain index.html. Build the app first.",
            )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        with open_public_application(
            configuration.database,
            maximum_bulk_commands=configuration.maximum_bulk_commands,
        ) as gateway:
            if not gateway.ready():
                raise WorkManagerError(
                    ErrorCode.PERSISTENCE_NOT_READY,
                    "Initialize or migrate the database before serving",
                )
            app.state.gateway = gateway
            yield

    app = FastAPI(
        title="Work Manager",
        version=API_VERSION,
        lifespan=lifespan,
        summary="Versioned, workspace-scoped access to Work Manager.",
        description=DESCRIPTION,
        responses={code: ERROR_RESPONSES[code] for code in (413, 415, 429, 500, 503)},
        exception_handlers={
            WorkManagerError: _work_manager_error,
            RequestValidationError: _invalid_request,
            HTTPException: _framework_error,
            Exception: _unexpected_error,
        },
    )
    app.state.settings = configuration
    app.add_middleware(
        RequestLimits, settings=configuration, serve_web=web_dist is not None
    )
    if configuration.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(configuration.cors_origins),
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "If-Match",
                "Idempotency-Key",
                "X-Correlation-ID",
                "X-Change-Reason",
            ],
            expose_headers=["ETag", "Location", "X-Request-ID"],
        )

    @app.get("/health/live", operation_id="get_liveness", tags=["Operations"])
    def live() -> Health:
        return {"status": "live"}

    @app.get("/health/ready", operation_id="get_readiness", tags=["Operations"])
    def ready(request: Request) -> Health:
        if not get_gateway(request).ready():
            raise WorkManagerError(
                ErrorCode.PERSISTENCE_NOT_READY, "Database unavailable"
            )
        return {"status": "ready"}

    @app.get("/version", operation_id="get_interface_version", tags=["Operations"])
    def versions() -> InterfaceVersion:
        return {"api": API_VERSION, "package": release}

    for route in app.routes:
        if isinstance(route, APIRoute):
            describe_operation(route)
    for router in VERSIONED_ROUTERS:
        for route in router.routes:
            if isinstance(route, APIRoute):
                describe_operation(route)
        app.include_router(router, prefix=f"/api/{API_VERSION}")

    if web_dist is not None:
        app.mount("/app", StaticFiles(directory=web_dist, html=True), name="web_app")

        @app.get("/", include_in_schema=False)
        def web_home(request: Request) -> RedirectResponse:
            return RedirectResponse(request.url_for("web_app", path="/").path)

    return app
