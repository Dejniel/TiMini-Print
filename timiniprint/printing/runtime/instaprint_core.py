from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from .base import RuntimeController, RuntimeSessionApi

if TYPE_CHECKING:
    from ...protocol import ProtocolJob

# The printer discards buffered, unprinted data when the link closes and sends
# no completion status, so the link stays open while that buffer can drain.
_PRINTER_BUFFER_BYTES = 12 * 1024
_DRAIN_BYTES_PER_SEC = 2 * 1024
_DRAIN_MARGIN_SEC = 1.0


def drain_seconds(pending_bytes: int) -> float:
    """Worst-case time for the printer to print the bytes still in its buffer."""
    if pending_bytes <= 0:
        return 0.0
    return min(pending_bytes, _PRINTER_BUFFER_BYTES) / _DRAIN_BYTES_PER_SEC + _DRAIN_MARGIN_SEC


class InstaPrintCoreRuntimeController(RuntimeController):
    """Passive completion: hold the link without sending status queries."""

    def __init__(self, *, sleep: Callable[[float], Awaitable[None]] | None = None) -> None:
        self._sleep = sleep or asyncio.sleep
        self._pending_bytes = 0

    @asynccontextmanager
    async def job_scope(
        self, session: RuntimeSessionApi, job: ProtocolJob, *, timeout: float,
    ) -> AsyncIterator[None]:
        self._pending_bytes += len(job.payload)
        yield

    async def wait_for_completion(self, session: RuntimeSessionApi, *, timeout: float) -> None:
        await self._drain(session)

    async def before_disconnect(self, session: RuntimeSessionApi) -> None:
        # Jobs without a completion wait, such as paper feeds, still need it.
        await self._drain(session)

    async def _drain(self, session: RuntimeSessionApi) -> None:
        seconds = drain_seconds(self._pending_bytes)
        self._pending_bytes = 0
        if seconds <= 0:
            return
        session.report_debug(f"InstaPrint holding link {seconds:.1f}s for the printer buffer to drain")
        await self._sleep(seconds)
