"""``POST /transcription/audio`` — speech-to-text for the TextMate dictation feature.

The TextMate client sends MediaRecorder WebM/Opus blobs and renders every streamed byte
as transcript text, so unlike bs-translator there is no in-stream error trailer: all
errors must surface as non-2xx JSON responses BEFORE streaming starts. The route
therefore awaits the transcription service's first chunk (`peek_first`) while watching
for client disconnects — failures become JSON error responses, a gone-away client
becomes 499. If the stream breaks later, the response just ends and the client keeps
the partial text.
"""

import io
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Annotated

from dcc_backend_common.logger import get_logger
from dcc_backend_common.usage_tracking import UsageTrackingService
from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Form, Request, Response, Security, UploadFile
from fastapi.responses import StreamingResponse
from fastapi_azure_auth.user import User

from text_mate_backend.container import Container
from text_mate_backend.models.error_response import ApiErrorException
from text_mate_backend.services.transcription_service import AUTO_LANGUAGE, TranscriptionService
from text_mate_backend.utils.auth import AuthSchema
from text_mate_backend.utils.cancel_on_disconnect import ClientDisconnectedError, run_until_disconnected
from text_mate_backend.utils.configuration import Configuration
from text_mate_backend.utils.streaming import peek_first
from text_mate_backend.utils.uploads import read_upload_limited
from text_mate_backend.utils.usage_tracking import get_user_id

logger = get_logger("transcription_router")

# nginx closes the connection without a response; used when the client went away.
CLIENT_CLOSED_REQUEST = 499


async def _stream_transcript(
    request: Request, peeked: tuple[str, AsyncGenerator[str, None]] | None
) -> AsyncGenerator[str, None]:
    """Stream transcript chunks, ending the response silently on any later failure.

    Headers (status 200) are already sent at this point, and the client renders every
    byte as transcript text: an error here can only end the stream, so the client keeps
    the partial transcript and never sees an error payload.
    """
    if peeked is None:
        return
    _, chunks = peeked
    async with aclosing(chunks) as chunks:
        try:
            async for chunk in chunks:
                if await request.is_disconnected():
                    logger.info("Client disconnected, stopping transcription stream")
                    return
                yield chunk
        except ApiErrorException as e:
            logger.warning("Transcription failed mid-stream", error_id=e.error_response.get("errorId"))
        except Exception:
            logger.exception("Transcription failed mid-stream")


@inject
def create_router(
    transcription_service: TranscriptionService = Provide[Container.transcription_service],
    auth_scheme: AuthSchema = Provide[Container.auth_scheme],
    usage_tracking_service: UsageTrackingService = Provide[Container.usage_tracking_service],
    config: Configuration = Provide[Container.config],
) -> APIRouter:
    """Create and configure the transcription API router."""
    logger.debug("Creating transcription router")
    router: APIRouter = APIRouter(prefix="/transcription", tags=["transcription"])

    @router.post("/audio", summary="Transcribe audio", dependencies=[Security(auth_scheme)])
    async def transcribe_audio(
        request: Request,
        audio_file: UploadFile,
        current_user: Annotated[User, Depends(auth_scheme)],
        language: Annotated[
            str,
            Form(
                title="Language",
                description="ISO-639-1 code of the spoken language, or 'auto' to detect it",
                examples=["de"],
                pattern="^(auto|[a-z]{2})$",
            ),
        ] = AUTO_LANGUAGE,
    ) -> Response:
        """Transcribe the uploaded WebM/Opus audio blob and stream the transcript."""
        usage_tracking_service.log_event(
            "transcription.audio",
            get_user_id(current_user),
            file_size=audio_file.size,
            language=language,
        )

        content = await read_upload_limited(audio_file, config.max_upload_bytes)

        # Wait for Whisper's first chunk before committing to a 200, so a connect error,
        # timeout or Whisper error status still becomes a proper JSON error response.
        try:
            peeked = await run_until_disconnected(
                request, peek_first(transcription_service.transcribe(io.BytesIO(content), language))
            )
        except ClientDisconnectedError:
            return Response(status_code=CLIENT_CLOSED_REQUEST)

        return StreamingResponse(
            _stream_transcript(request, peeked),
            media_type="text/plain; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "X-Accel-Buffering": "no",
            },
        )

    logger.debug("Transcription router configured")
    return router
