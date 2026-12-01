from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dcc_backend_common.fastapi_error_handling import inject_api_error_handler
from dcc_backend_common.fastapi_health_probes import health_probe_router
from dcc_backend_common.fastapi_health_probes.router import ServiceDependency
from dcc_backend_common.fastapi_logging_middleware import add_logging_middleware
from dcc_backend_common.logger import get_logger, init_logger
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from structlog.stdlib import BoundLogger

from text_mate_backend.container import Container
from text_mate_backend.routers import (
    advisor,
    convert_route,
    quick_action,
    sentence_rewrite,
    simplify,
    text_analysis,
    transcription_route,
    user_action_route,
    word_synonym,
)
from text_mate_backend.utils.uploads import BodySizeLimitMiddleware, transcription_body_limit_bytes


def create_app() -> FastAPI:
    init_logger(app_name="textmate")

    logger: BoundLogger = get_logger("app")
    logger.info("Starting Text Mate API application")

    logger.debug("Configuring dependency injection container")
    container = Container()
    container.wire(
        modules=[
            advisor,
            quick_action,
            word_synonym,
            sentence_rewrite,
            convert_route,
            user_action_route,
            text_analysis,
            simplify,
            transcription_route,
        ]
    )
    container.check_dependencies()
    logger.debug("Dependency injection configured")

    config = container.config()
    logger.info(f"Running with configuration: {config}")

    if config.disable_auth:
        logger.warning(
            "Authentication is DISABLED - all requests are treated as anonymous",
            environment=config.environment,
        )

    if config.environment == "development":
        import logfire
        from logfire.exceptions import LogfireConfigError

        # Logfire is a dev-only nice-to-have: an unauthenticated machine (no `logfire
        # auth`, no LOGFIRE_TOKEN) must still be able to run the API locally.
        try:
            logfire.configure()
            logfire.instrument_pydantic_ai()
        except LogfireConfigError:
            logger.warning(
                "Logfire is not configured, continuing without Logfire telemetry. "
                "Run 'uv run logfire auth' or set LOGFIRE_TOKEN to enable it."
            )

    service_dependencies: list[ServiceDependency] = [
        {"name": "llm", "health_check_url": config.llm_health_check_url, "api_key": config.llm_api_key},
    ]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        """
        Load OpenID configuration on application startup and yield control for the application's runtime.

        This lifecycle context ensures the OpenID discovery/configuration is loaded before the application begins
        serving requests.
        """

        logger.info("Authentication mode configured", disable_auth=config.disable_auth)

        if not config.disable_auth:
            await container.azure_service().load_config()
        yield

        # Release the transcription service's HTTP client.
        await container.transcription_service().aclose()

    app = FastAPI(
        title="Text Mate API",
        description="API for text rewriting, quick actions, and other text-related services",
        version="0.1.0",
        swagger_ui_oauth2_redirect_url="/oauth2-redirect",
        swagger_ui_init_oauth={
            "usePkceWithAuthorizationCodeGrant": True,
            "clientId": config.azure_frontend_client_id,
        },
        lifespan=lifespan,
    )

    app.include_router(health_probe_router(service_dependencies))
    inject_api_error_handler(app)

    logger.debug("Setting up CORS middleware")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[config.client_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    logger.debug("CORS configured", origin=config.client_url)

    # Reject oversized transcription uploads before Starlette spools the multipart body
    # to a temp file — read_upload_limited only bounds the in-memory copy after parsing.
    # The allowance covers multipart framing overhead; the exact application-level 413
    # still lives in read_upload_limited.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=transcription_body_limit_bytes(config.max_upload_bytes),
        path="/transcription/audio",
    )

    # Binds a per-request request_id into the structlog context so every log line
    # emitted while handling a request carries the same id.
    add_logging_middleware(app)

    logger.debug("Registering API routers")
    app.include_router(advisor.create_router())
    app.include_router(quick_action.create_router())
    app.include_router(word_synonym.create_router())
    app.include_router(sentence_rewrite.create_router())
    app.include_router(convert_route.create_router())
    app.include_router(user_action_route.create_router())
    app.include_router(text_analysis.create_router())
    app.include_router(simplify.create_router())
    app.include_router(transcription_route.create_router())
    logger.debug("All routers registered")

    logger.info("API setup complete")
    return app


app = create_app()
