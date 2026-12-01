import asyncio
import contextlib
from collections.abc import Awaitable
from types import TracebackType

from dcc_backend_common.logger import get_logger
from fastapi import Request

logger = get_logger("cancel_on_disconnect")

DISCONNECT_POLL_INTERVAL_SECONDS = 0.25


class ClientDisconnectedError(Exception):
    """Raised when the client went away while the server was still working on its request."""


async def run_until_disconnected[T](
    request: Request,
    awaitable: Awaitable[T],
    poll_interval: float = DISCONNECT_POLL_INTERVAL_SECONDS,
) -> T:
    """Await `awaitable`, cancelling it as soon as the client disconnects.

    Uvicorn does not cancel a handler when the client goes away, so long-running work
    (e.g. waiting for the transcription service's first chunk) would otherwise keep
    running — and burning provider usage — for a response nobody reads. The work runs
    as its own task; this coroutine polls `request.is_disconnected()` alongside it.

    Raises:
        ClientDisconnectedError: the client disconnected before the work finished.
            The work task has been cancelled and awaited by then.

    If the caller itself is cancelled, the work task is cancelled and awaited too, so it
    never outlives the request (e.g. keeps using an HTTP client that is being closed).
    """
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=poll_interval)
            if done:
                return task.result()
            if await request.is_disconnected():
                logger.info(
                    "Client disconnected, cancelling request",
                    method=request.method,
                    path=request.url.path,
                )
                raise ClientDisconnectedError
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def _monitor_disconnect(request: Request, task: asyncio.Task[None]) -> None:
    logger.debug("Starting disconnect monitor")
    try:
        while not task.done():
            try:
                message = await request.receive()
                if message["type"] == "http.disconnect":
                    task.cancel()
                    break
            except Exception:
                logger.warning("Error receiving message in disconnect monitor", exc_info=True)
                break
            await asyncio.sleep(0.1)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Unexpected error in disconnect monitor")


class CancelOnDisconnect:
    def __init__(self, request: Request) -> None:
        self.request = request
        self.task: asyncio.Task[None] | None = None
        self.disconnect_monitor: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "CancelOnDisconnect":
        task = asyncio.current_task()

        if task is None:
            raise RuntimeError("CancelOnDisconnect must be used within a task")

        self.disconnect_monitor = asyncio.create_task(_monitor_disconnect(self.request, task))

        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self.disconnect_monitor is not None:
            self.disconnect_monitor.cancel()
            try:
                # Wait a short time for graceful cancellation
                await asyncio.wait_for(self.disconnect_monitor, timeout=0.1)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                # Expected when cancelling
                pass
            except Exception:
                logger.warning("Error during disconnect monitor cleanup", exc_info=True)
            finally:
                self.disconnect_monitor = None
