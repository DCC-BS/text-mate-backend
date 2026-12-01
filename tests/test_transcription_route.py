"""Tests for POST /transcription/audio router endpoint.

Covers:
- Successful transcript streaming (headers, body, usage tracking)
- Explicit language passthrough
- Oversized upload rejection (413 JSON)
- Invalid language form value (422)
- Whisper failure before the first chunk (5xx JSON, never a streamed error)
- Client disconnect during the peek phase (499)
- Failure / disconnect after streaming started (silent end, no error trailer)
"""

import asyncio
import json
import os
from collections.abc import AsyncGenerator
from io import BytesIO
from types import SimpleNamespace
from typing import Any, final
from unittest.mock import AsyncMock, patch

import pytest
from dcc_backend_common.fastapi_error_handling import inject_api_error_handler
from dcc_backend_common.usage_tracking import UsageTrackingService
from fastapi import FastAPI
from fastapi_azure_auth.user import User
from httpx import ASGITransport, AsyncClient

from text_mate_backend.models.error_response import ApiErrorException
from text_mate_backend.services.transcription_service import AUTO_LANGUAGE
from text_mate_backend.utils.configuration import Configuration
from text_mate_backend.utils.uploads import BodySizeLimitMiddleware

TEST_ENV = {
    "AUTH_MODE": "none",
    "APP_MODE": "dev",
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

AUDIO_BYTES = b"fake-webm-opus-audio"


@final
class StubUsageTracking(UsageTrackingService):
    def __init__(self) -> None:
        super().__init__(hmac_secret="test-secret")
        self.events: list[tuple[str | None, str | None, dict[str, Any]]] = []

    def log_event(
        self,
        action: str | None = None,
        user_id: str | None = None,
        *,
        module: str | None = None,
        func: str | None = None,
        **kwargs: str | int | float | bool | None,
    ) -> None:
        self.events.append((action, user_id, dict(kwargs)))


def no_auth() -> User | None:
    return None


def route_config(max_upload_size_mb: float = 50.0) -> Configuration:
    return Configuration(
        environment="test",
        llm_model="test-model",
        llm_url="http://localhost:8001/v1",
        llm_api_key="test-key",
        docling_url="http://localhost:5001/v1",
        docling_api_key="none",
        whisper_url="http://whisper/v1",
        azure_client_id="",
        azure_tenant_id="",
        azure_frontend_client_id="",
        hmac_secret="test-secret",
        max_upload_size_mb=max_upload_size_mb,
    )


def build_app(
    transcribe: Any,
    config: Configuration | None = None,
    usage: StubUsageTracking | None = None,
) -> FastAPI:
    # Imported here, not at module scope, so TEST_ENV is in place before the
    # container is constructed as a side effect of the import.
    from text_mate_backend.routers.transcription_route import create_router

    app = FastAPI()
    # The real app installs this handler in create_app(); needed here so ApiErrorException
    # raised before the first chunk becomes a proper JSON error response.
    inject_api_error_handler(app)
    app.include_router(
        create_router(
            transcription_service=SimpleNamespace(transcribe=transcribe),
            auth_scheme=no_auth,
            usage_tracking_service=usage or StubUsageTracking(),
            config=config or route_config(),
        )
    )
    return app


def recording_transcribe(
    chunks: tuple[str, ...] = (),
    fail_after: Exception | None = None,
    hang_after: bool = False,
) -> tuple[Any, list[tuple[BytesIO, str]]]:
    """A fake TranscriptionService.transcribe that records its calls."""
    calls: list[tuple[BytesIO, str]] = []

    def transcribe(audio_file: Any, language: str) -> AsyncGenerator[str, None]:
        calls.append((audio_file, language))

        async def gen() -> AsyncGenerator[str, None]:
            for chunk in chunks:
                yield chunk
            if fail_after is not None:
                raise fail_after
            if hang_after:
                await asyncio.sleep(10.0)

        return gen()

    return transcribe, calls


async def post_audio(ac: AsyncClient, **kwargs: Any) -> Any:
    kwargs.setdefault("files", {"audio_file": ("audio.webm", AUDIO_BYTES, "audio/webm")})
    return await ac.post("/transcription/audio", **kwargs)


@pytest.mark.anyio
async def test_transcription_route_success_stream():
    transcribe, calls = recording_transcribe(("Guten ", "Morgen"))
    usage = StubUsageTracking()
    app = build_app(transcribe, usage=usage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac)

    assert response.status_code == 200
    assert response.text == "Guten Morgen"
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "no-cache, no-store, must-revalidate"
    assert response.headers["x-accel-buffering"] == "no"

    assert len(calls) == 1
    audio, language = calls[0]
    assert isinstance(audio, BytesIO)
    assert audio.read() == AUDIO_BYTES
    assert language == AUTO_LANGUAGE

    assert len(usage.events) == 1
    action, user_id, fields = usage.events[0]
    assert action == "transcription.audio"
    assert user_id is None
    assert fields["file_size"] == len(AUDIO_BYTES)
    assert fields["language"] == "auto"


@pytest.mark.anyio
async def test_transcription_route_explicit_language_passthrough():
    transcribe, calls = recording_transcribe(("Hola",))
    usage = StubUsageTracking()
    app = build_app(transcribe, usage=usage)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac, data={"language": "es"})

    assert response.status_code == 200
    assert response.text == "Hola"
    assert calls[0][1] == "es"
    assert usage.events[0][2]["language"] == "es"


@pytest.mark.anyio
async def test_transcription_route_rejects_oversized_upload():
    transcribe, calls = recording_transcribe(("never",))
    # 0.001 MB = 1048 bytes; the 2000-byte upload exceeds it.
    app = build_app(transcribe, config=route_config(max_upload_size_mb=0.001))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac, files={"audio_file": ("audio.webm", b"x" * 2000, "audio/webm")})

    assert response.status_code == 413
    body = response.json()
    assert body["errorId"] == "file_too_large"
    assert body["status"] == 413
    assert "1048" in body["debugMessage"]
    assert not calls


@pytest.mark.anyio
async def test_transcription_route_rejects_invalid_language():
    transcribe, calls = recording_transcribe(("never",))
    app = build_app(transcribe)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac, data={"language": "xxl"})

    assert response.status_code == 422
    assert not calls


@pytest.mark.anyio
async def test_transcription_route_provider_failure_before_first_chunk_is_json_error():
    # Whisper fails before producing any text: the peek must turn this into a JSON
    # error response, since the client would render streamed bytes as transcript text.
    transcribe, calls = recording_transcribe(
        fail_after=ApiErrorException(
            {
                "errorId": "transcription_service_unavailable",
                "status": 503,
                "debugMessage": "Whisper request failed: ConnectError",
            }
        )
    )
    app = build_app(transcribe)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac)

    assert response.status_code == 503
    body = response.json()
    assert body["errorId"] == "transcription_service_unavailable"
    assert body["status"] == 503
    assert calls  # the service was reached; the failure came from it


@pytest.mark.anyio
async def test_transcription_route_client_disconnect_during_peek_returns_499():
    task_was_cancelled = False

    def transcribe(audio_file: Any, language: str) -> AsyncGenerator[str, None]:
        nonlocal task_was_cancelled

        async def gen() -> AsyncGenerator[str, None]:
            nonlocal task_was_cancelled
            try:
                await asyncio.sleep(10.0)
                yield "never delivered"
            except asyncio.CancelledError:
                task_was_cancelled = True
                raise

        return gen()

    app = build_app(transcribe)

    with patch("fastapi.Request.is_disconnected", new_callable=AsyncMock) as mock_disconnect:
        mock_disconnect.return_value = True
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await post_audio(ac)

    # Allow cancellation to propagate in event loop
    await asyncio.sleep(0.01)

    # nginx status for "client closed request"
    assert response.status_code == 499
    assert task_was_cancelled is True


@pytest.mark.anyio
async def test_transcription_route_failure_after_streaming_ends_silently():
    # Headers (200) are already sent: the client renders every byte as transcript text,
    # so the stream must just end with the partial text — never an error trailer.
    transcribe, _ = recording_transcribe(
        ("Teil-",),
        fail_after=ApiErrorException({"errorId": "transcription_failed", "status": 422, "debugMessage": "boom"}),
    )
    app = build_app(transcribe)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await post_audio(ac)

    assert response.status_code == 200
    assert response.text == "Teil-"
    assert "\x1e" not in response.text


@pytest.mark.anyio
async def test_transcription_route_disconnect_after_streaming_ends_silently():
    # The client disconnects after the first chunk: the route polls before yielding the
    # SECOND chunk, so the stream must end with only the partial text — no error, no
    # trailer. Two chunks make this assertion protective: without the disconnect check
    # the body would contain "Teil-weiter".
    transcribe, calls = recording_transcribe(("Teil-", "weiter"))
    app = build_app(transcribe)

    disconnect_polls = {"n": 0}

    def disconnect_after_first() -> bool:
        disconnect_polls["n"] += 1
        return disconnect_polls["n"] > 1

    with patch("fastapi.Request.is_disconnected", new_callable=AsyncMock) as mock_disconnect:
        mock_disconnect.side_effect = disconnect_after_first
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await post_audio(ac)

    assert response.status_code == 200
    assert response.text == "Teil-"
    assert "\x1e" not in response.text


# --- BodySizeLimitMiddleware: rejects oversized bodies before multipart spooling ---


def _limit_app_with_flag(max_bytes: int, path: str = "/transcription/audio"):
    state = {"called": False}

    async def downstream(scope: Any, receive: Any, send: Any) -> None:
        state["called"] = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    return BodySizeLimitMiddleware(downstream, max_bytes=max_bytes, path=path), state


async def _call_middleware(app: Any, path: str, content_length: bytes | None = None) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    headers = [(b"content-length", content_length)] if content_length is not None else []
    scope = {"type": "http", "path": path, "headers": headers}
    await app(scope, receive, send)
    return sent


@pytest.mark.anyio
async def test_body_size_limit_middleware_rejects_oversized_content_length():
    app, state = _limit_app_with_flag(max_bytes=1000)

    sent = await _call_middleware(app, "/transcription/audio", content_length=b"5000")

    assert state["called"] is False
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 413
    body = next(m for m in sent if m["type"] == "http.response.body")
    assert json.loads(body["body"])["errorId"] == "file_too_large"


@pytest.mark.anyio
async def test_body_size_limit_middleware_allows_content_length_within_limit():
    app, state = _limit_app_with_flag(max_bytes=1000)

    sent = await _call_middleware(app, "/transcription/audio", content_length=b"1000")

    assert state["called"] is True
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 200


@pytest.mark.anyio
async def test_body_size_limit_middleware_rejects_oversized_chunked_body():
    """No Content-Length header (chunked upload): the limit trips inside receive.

    The middleware counts the streamed bytes as they pass through, so only the first
    overflowing chunk is consumed — the full body is never spooled to the parser.
    """
    chunks = [b"x" * 800, b"x" * 800, b"x" * 800]  # 2400 bytes total vs max 1000
    delivered = {"n": 0}

    async def upstream_receive() -> dict[str, Any]:
        if delivered["n"] < len(chunks):
            delivered["n"] += 1
            return {
                "type": "http.request",
                "body": chunks[delivered["n"] - 1],
                "more_body": delivered["n"] < len(chunks),
            }
        return {"type": "http.disconnect"}

    async def downstream(scope: Any, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message.get("more_body") is False:
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"ok"})
                return

    middleware = BodySizeLimitMiddleware(downstream, max_bytes=1000, path="/transcription/audio")
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "path": "/transcription/audio", "headers": []}
    await middleware(scope, upstream_receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 413
    # only the chunks up to (and including) the first overflowing one were consumed
    assert delivered["n"] < len(chunks)


@pytest.mark.anyio
async def test_body_size_limit_middleware_ignores_other_paths():
    app, state = _limit_app_with_flag(max_bytes=1000)

    sent = await _call_middleware(app, "/convert/doc", b"99999999")

    assert state["called"] is True
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 200
