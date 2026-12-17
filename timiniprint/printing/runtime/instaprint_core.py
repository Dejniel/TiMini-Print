from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from .base import RuntimeController, RuntimeSessionApi

if TYPE_CHECKING:
    from ...protocol import ProtocolJob

# Estimates from CTP500BL truncation tests, not a firmware-reported buffer
# size or a physical-completion acknowledgement.
_PRINTER_BUFFER_BYTES = 12 * 1024
_DRAIN_BYTES_PER_SEC = 2 * 1024
_DRAIN_MARGIN_SEC = 1.0


def drain_seconds(pending_bytes: int) -> float:
    """Bounded passive drain estimate based on the CTP500BL hardware report."""
    if pending_bytes <= 0:
        return 0.0
    return min(pending_bytes, _PRINTER_BUFFER_BYTES) / _DRAIN_BYTES_PER_SEC + _DRAIN_MARGIN_SEC


class InstaPrintCoreRuntimeController(RuntimeController):
    """Passive completion: hold the link without sending status queries."""

    def __init__(self, *, sleep: Callable[[float], Awaitable[None]] | None = None) -> None:
        self._sleep = sleep or asyncio.sleep
        self._pending_bytes = 0
        self._job_active = False
        self._closing = False

    @asynccontextmanager
    async def job_scope(
        self, session: RuntimeSessionApi, job: ProtocolJob, *, timeout: float,
    ) -> AsyncIterator[None]:
        self._require_not_closing()
        if self._job_active:
            raise RuntimeError("An InstaPrint job is already active")
        self._job_active = True
        try:
            self._pending_bytes = min(_PRINTER_BUFFER_BYTES, self._pending_bytes + len(job.payload))
            yield
            self._require_not_closing()
        except BaseException:
            self._pending_bytes = 0
            raise
        finally:
            self._job_active = False

    def _require_not_closing(self) -> None:
        if self._closing:
            raise ConnectionError("InstaPrint connection is closing")

    async def before_write(self, session: RuntimeSessionApi, *, size: int, timeout: float) -> None:
        self._require_not_closing()

    async def wait_for_completion(self, session: RuntimeSessionApi, *, timeout: float) -> None:
        await self._drain(session)

    async def before_disconnect(self, session: RuntimeSessionApi) -> None:
        self._closing = True
        if self._job_active:
            # Do not consume tentative accounting or race the active wait.
            # Let transport disconnect abort the current write instead.
            self._pending_bytes = 0
            return
        # Jobs without a completion wait, such as paper feeds, still need it.
        await self._drain(session)

    async def _drain(self, session: RuntimeSessionApi) -> None:
        seconds = drain_seconds(self._pending_bytes)
        self._pending_bytes = 0
        if seconds <= 0:
            return
        await session.check_connection()
        session.report_debug(f"InstaPrint passive drain: wait_s={seconds:.3f} completion=estimated")
        if session.can_wait_for_reply():
            # Only transport failure can end this early; an arbitrary printer
            # response is not evidence that physical printing has completed.
            await session.wait_for_reply(
                "InstaPrint passive drain", lambda _data: False,
                timeout=seconds, required=False,
            )
        else:
            await self._sleep(seconds)
        await session.check_connection()
