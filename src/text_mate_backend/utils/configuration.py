import os
from typing import override

from dcc_backend_common.config import get_env_or_throw, log_secret
from dcc_backend_common.config.app_config import LlmConfig
from pydantic import Field


class Configuration(LlmConfig):
    client_url: str = Field(description="The URL for client application", default="http://localhost:3000")

    docling_url: str = Field(description="The URL for Docling service", default="http://localhost:5001/v1")
    docling_api_key: str = Field(
        description="The API key for Docling service, set it to none if none is required", default="none"
    )
    docling_poll_interval_seconds: float = Field(
        description="Interval in seconds between Docling task status polling requests",
        default=1.0,
    )
    docling_conversion_timeout_seconds: float = Field(
        description="Maximum seconds to wait for Docling conversion task to complete",
        default=480.0,
    )
    docling_http_timeout_seconds: float = Field(
        description="Per-request HTTP timeout in seconds for Docling API calls",
        default=30.0,
    )

    image_max_bytes: int = Field(
        description="Maximum size in bytes for uploaded images",
        default=10 * 1024 * 1024,
    )
    image_max_pixels: int = Field(
        description="Maximum pixel count (width times height) for uploaded images",
        default=25_000_000,
    )

    llm_health_check_url: str = Field(
        description="The URL for LLM health check API", default="http://localhost:8001/health"
    )

    whisper_url: str = Field(description="The URL for Whisper speech-to-text API", default="http://localhost:50001/v1")

    max_upload_size_mb: float = Field(
        description="Maximum upload size in MB, enforced on audio transcription uploads",
        default=50.0,
        gt=0,
    )

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_size_mb * 1024 * 1024)

    azure_client_id: str = Field(description="The client ID for Azure AD application")
    azure_tenant_id: str = Field(description="The tenant ID for Azure AD application")
    azure_frontend_client_id: str = Field(description="The client ID for Azure AD frontend application")

    hmac_secret: str = Field(description="Used to pseudonymize user id. Create with openssl rand 32 | base64")
    azure_scope_description: str = Field(
        description="The scope description for Azure AD authentication", default="user_impersonation"
    )

    disable_auth: bool = Field(description="Flag to disable authentication", default=True)

    environment: str = Field(description="The application environment", default="development")

    @classmethod
    @override
    def from_env(cls) -> "Configuration":
        llm_api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        # Fail closed: a missing AUTH_MODE must never silently disable authentication.
        disable_auth = get_env_or_throw("AUTH_MODE").lower().strip() == "none"
        app_mode = os.getenv("APP_MODE", "prod")

        if disable_auth and app_mode == "prod":
            raise ValueError(
                "AUTH_MODE=none is not allowed when APP_MODE=prod: "
                "refusing to start with authentication disabled in production"
            )

        if not llm_api_key:
            raise ValueError("LLM_API_KEY environment variable must be set")

        return cls(
            client_url=get_env_or_throw("CLIENT_URL"),
            llm_api_key=llm_api_key,
            llm_url=get_env_or_throw("LLM_URL"),
            llm_model=get_env_or_throw("LLM_MODEL"),
            llm_timeout=60 * 5,
            llm_max_retries=2,
            docling_url=get_env_or_throw("DOCLING_URL"),
            docling_api_key=get_env_or_throw("DOCLING_API_KEY"),
            docling_poll_interval_seconds=float(os.getenv("DOCLING_POLL_INTERVAL_SECONDS", "1.0")),
            docling_conversion_timeout_seconds=float(os.getenv("DOCLING_CONVERSION_TIMEOUT_SECONDS", "480.0")),
            docling_http_timeout_seconds=float(os.getenv("DOCLING_HTTP_TIMEOUT_SECONDS", "30.0")),
            whisper_url=os.getenv("WHISPER_URL", "http://localhost:50001/v1"),
            max_upload_size_mb=float(os.getenv("MAX_UPLOAD_SIZE_MB", "50")),
            image_max_bytes=int(os.getenv("IMAGE_MAX_BYTES", str(10 * 1024 * 1024))),
            image_max_pixels=int(os.getenv("IMAGE_MAX_PIXELS", str(25_000_000))),
            llm_health_check_url=get_env_or_throw("LLM_HEALTH_CHECK_URL"),
            azure_client_id="" if disable_auth else get_env_or_throw("AZURE_CLIENT_ID"),
            azure_tenant_id="" if disable_auth else get_env_or_throw("AZURE_TENANT_ID"),
            azure_frontend_client_id="" if disable_auth else get_env_or_throw("AZURE_FRONTEND_CLIENT_ID"),
            azure_scope_description="" if disable_auth else get_env_or_throw("AZURE_SCOPE_DESCRIPTION"),
            hmac_secret=get_env_or_throw("HMAC_SECRET"),
            disable_auth=disable_auth,
            environment="production" if app_mode == "prod" else "development",
        )

    @override
    def __str__(self) -> str:
        return f"""
        Configuration(
            client_url={self.client_url},
            llm_api_key={log_secret(self.llm_api_key)},
            llm_url={self.llm_url},
            llm_model={self.llm_model},
            docling_url={self.docling_url},
            docling_api_key={log_secret(self.docling_api_key)},
            docling_poll_interval_seconds={self.docling_poll_interval_seconds},
            docling_conversion_timeout_seconds={self.docling_conversion_timeout_seconds},
            docling_http_timeout_seconds={self.docling_http_timeout_seconds},
            image_max_bytes={self.image_max_bytes},
            image_max_pixels={self.image_max_pixels},
            llm_health_check_url={self.llm_health_check_url},
            whisper_url={self.whisper_url},
            max_upload_size_mb={self.max_upload_size_mb},
            azure_client_id={log_secret(self.azure_client_id)},
            azure_tenant_id={log_secret(self.azure_tenant_id)},
            azure_frontend_client_id={log_secret(self.azure_frontend_client_id)},
            azure_scope_description={self.azure_scope_description},
            hmac_secret={log_secret(self.hmac_secret)}
            disable_auth={self.disable_auth}
            environment={self.environment}
        )
        """
