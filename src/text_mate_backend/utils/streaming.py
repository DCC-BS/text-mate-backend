"""Helpers for plain-text streaming responses."""

from collections.abc import AsyncGenerator


async def peek_first[T](
    source: AsyncGenerator[T, None],
) -> tuple[T, AsyncGenerator[T, None]] | None:
    """Pull the first item out of `source`, handing back a generator that still yields it.

    Awaiting the first item here - before the route returns a `StreamingResponse` - means
    a failure that happens immediately (e.g. the transcription service is down) raises
    inside the route handler itself, where the API error handler still applies and can
    turn it into a proper status code + JSON body. Once headers are sent, as they are for
    every later item, an error can only end the stream: the TextMate client renders every
    streamed byte as transcript text, so no error payload may follow the partial text.

    Returns `None` if `source` was empty.
    """
    try:
        first = await source.__anext__()
    except StopAsyncIteration:
        return None

    async def _rest() -> AsyncGenerator[T, None]:
        # `source` is only ever iterated from here on, so closing `_rest()` (the only
        # generator the caller sees from this point) must close `source` too.
        try:
            yield first
            async for item in source:
                yield item
        finally:
            await source.aclose()

    return first, _rest()
