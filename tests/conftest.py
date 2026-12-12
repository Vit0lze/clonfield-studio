import asyncio
from contextlib import suppress

import pytest


@pytest.fixture
async def asgi_loop_tick(anyio_backend):
    # Keep the in-process client polling while Starlette's workers finish file operations.
    async def poll():
        while True:
            await asyncio.sleep(0.02)

    task = asyncio.create_task(poll())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
