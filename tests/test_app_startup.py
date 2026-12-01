"""App startup must not depend on Logfire being configured.

`create_app()` enables Logfire telemetry in development. On a machine without
`logfire auth` / LOGFIRE_TOKEN that used to crash the whole API; it must degrade to a
warning instead.
"""

import os
from unittest.mock import patch

from logfire.exceptions import LogfireConfigError

TEST_ENV = {
    "AUTH_MODE": "none",
    "APP_MODE": "dev",
    "IS_PROD": "false",
    "CLIENT_URL": "http://localhost:3000",
    "LLM_API_KEY": "test",
    "LLM_URL": "http://localhost:8001/v1",
    "LLM_MODEL": "test-model",
    "DOCLING_URL": "http://localhost:5001/v1",
    "DOCLING_API_KEY": "none",
    "LLM_HEALTH_CHECK_URL": "http://localhost:8001/health",
    "HMAC_SECRET": "test-secret",
}
for _key, _value in TEST_ENV.items():
    os.environ.setdefault(_key, _value)


def test_create_app_without_logfire_auth_starts_with_warning():
    def unauthenticated(*args: object, **kwargs: object) -> None:
        raise LogfireConfigError("not authenticated")

    with patch("logfire.configure", side_effect=unauthenticated):
        # Imported here, not at module scope, so TEST_ENV is in place before the
        # container is constructed as a side effect of the import.
        from text_mate_backend.app import create_app

        app = create_app()

    spec = app.openapi()
    assert "/transcription/audio" in spec["paths"]
