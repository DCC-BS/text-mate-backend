from collections.abc import Callable
from typing import Any

from fastapi import status
from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse

from text_mate_backend.models.error_codes import FILE_TOO_LARGE
from text_mate_backend.models.error_response import ApiErrorException

_READ_CHUNK_BYTES = 1024 * 1024

# Multipart framing (boundary + part headers) is a few hundred bytes at most; the
# allowance only needs to cover that so legitimate uploads are never rejected here.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024


def transcription_body_limit_bytes(max_upload_bytes: int) -> int:
    """The request-body cap for the transcription route: upload limit + framing overhead."""
    return max_upload_bytes + _MULTIPART_OVERHEAD_BYTES


class _BodyTooLarge(Exception):
    """Internal signal: the streaming body counter exceeded `max_bytes`."""


class BodySizeLimitMiddleware:
    """Reject request bodies over `max_bytes` before any parsing happens.

    Starlette spools multipart uploads to a temp file while parsing the form, before
    the route handler runs — `read_upload_limited` can only bound the in-memory copy
    after that spooling. This middleware answers 413 from the Content-Length header
    when one is declared, and otherwise counts the streamed bytes inside a wrapped
    `receive`, tripping the limit mid-body so an oversized upload never fully reaches
    disk. `read_upload_limited` remains the exact application-level enforcement.
    """

    def __init__(self, app: Callable[..., Any], *, max_bytes: int, path: str) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.path = path

    async def _send_too_large(self, scope: Any, send: Any) -> None:
        response = JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={
                "errorId": FILE_TOO_LARGE,
                "status": status.HTTP_413_CONTENT_TOO_LARGE,
                "debugMessage": f"Request body exceeds the limit of {self.max_bytes} bytes",
            },
        )
        await response(scope, _no_receive, send)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("path") != self.path:
            await self.app(scope, receive, send)
            return

        # Fast path: reject declared oversized bodies before the app runs at all.
        for header_key, header_value in scope.get("headers", []):
            if header_key == b"content-length" and int(header_value) > self.max_bytes:
                await self._send_too_large(scope, send)
                return

        # Chunked bodies have no Content-Length header: count the streamed bytes inside
        # a wrapped receive and trip the limit mid-body, before the parser can spool
        # the whole upload.
        received = 0
        response_started = False

        async def limited_receive() -> Any:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Any) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            # The downstream app was still reading the body and had not started its own
            # response, so the middleware owns the 413 response.
            if response_started:
                raise
            await self._send_too_large(scope, send)


async def _no_receive() -> dict[str, str]:
    raise RuntimeError("BodySizeLimitMiddleware responses do not read the request body")


async def read_upload_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an upload into memory without blocking the event loop, enforcing a size limit.

    `UploadFile.read()` runs the (possibly on-disk) spooled file read in a thread. Reading
    in chunks stops as soon as the limit is exceeded instead of buffering the whole file.

    Raises:
        ApiErrorException: 413 `file_too_large` when the upload exceeds `max_bytes`.
    """
    if upload.size is not None and upload.size > max_bytes:
        raise _too_large(upload.size, max_bytes)

    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(_READ_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise _too_large(total, max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large(size: int, max_bytes: int) -> ApiErrorException:
    return ApiErrorException(
        {
            "errorId": FILE_TOO_LARGE,
            "status": status.HTTP_413_CONTENT_TOO_LARGE,
            "debugMessage": f"Upload of {size} bytes exceeds the limit of {max_bytes} bytes",
        }
    )
