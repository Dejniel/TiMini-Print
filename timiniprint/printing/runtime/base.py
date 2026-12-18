from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any, Protocol

from ...protocol.runtime import RuntimePrintCapabilities
from ._rx_logging import RuntimeRxLog

if TYPE_CHECKING:
    from ...devices import PrinterDevice
    from ...protocol import ProtocolJob, ProtocolStep


@dataclass(frozen=True)
class PreparedPrinter:
    """Complete result of connection preparation, never a provisional device.

    The device and capability snapshot are immutable print inputs. The
    controller owns mutable session state and may be absent for stateless
    protocols. A preparation which selects another family must also supply its
    prepared controller, including any negotiated state needed by that family.
    """

    device: "PrinterDevice"
    runtime_controller: "RuntimeController | None" = None
    capabilities: RuntimePrintCapabilities | None = None


class RuntimeSessionApi(Protocol):
    def is_ble_transport(self) -> bool: ...

    async def check_connection(self) -> None:
        """Raise an observed transport failure without probing or writing."""
        ...

    def report_status(self, message: str) -> None: ...

    def report_debug(self, message: str) -> None: ...

    def report_trace(self, message: str) -> None: ...

    def report_warning(self, *, short: str, detail: str) -> None: ...

    def set_flow_paused(self, paused: bool, *, payload: bytes = b"") -> None: ...

    def can_send_control_packet(self) -> bool: ...
    def can_observe_replies(self) -> bool: ...
    def can_observe_control_notifications(self) -> bool: ...
    def can_query_control_packet(self) -> bool: ...
    def can_wait_for_reply(self) -> bool: ...
    def can_wait_for_notification(self) -> bool: ...
    def can_send_control_packet_wait_notification(self) -> bool: ...
    def can_send_standard_payload(self) -> bool: ...
    def can_send_bulk_payload(self) -> bool: ...

    async def send_control_packet(self, packet: bytes, *, timeout: float = 1.0) -> bool: ...

    async def query_control_packet(
        self,
        packet: bytes,
        *,
        timeout: float = 1.0,
        reply_complete: Callable[[bytes], bool] | None = None,
    ) -> bytes | None: ...

    async def wait_for_reply(
        self,
        label: str,
        match: Callable[[bytes], bool],
        *,
        timeout: float,
        required: bool = True,
    ) -> bytes | None: ...

    async def wait_for_notification(
        self,
        label: str,
        match: Callable[[bytes], bool],
        *,
        timeout: float,
        required: bool = True,
    ) -> bytes | None: ...

    async def send_control_packet_wait_notification(
        self,
        packet: bytes,
        *,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool = True,
    ) -> bytes | None: ...

    async def send_standard_payload(self, data: bytes) -> None: ...

    async def send_bulk_payload(
        self, data: bytes, *, chunk_cap: int | None = None, timeout: float = 1.0,
    ) -> bool:
        """Send bulk data with an optional per-transfer ceiling in bytes.

        The transport also enforces its profile and actual writer limits.
        """
        ...


class RuntimeController:
    @cached_property
    def _rx_log(self) -> RuntimeRxLog:
        return RuntimeRxLog()

    def _log_rx(self, session: RuntimeSessionApi, label: str, payload: bytes, *, changes: bool = True) -> bool:
        return self._rx_log.record(session, label, payload, changes=changes)

    def _set_flow_paused(self, session: RuntimeSessionApi, paused: bool, *, payload: bytes = b"") -> None:
        session.set_flow_paused(paused, payload=payload)
        self._rx_log.flow(session, paused, payload)

    @asynccontextmanager
    async def job_scope(
        self, session: RuntimeSessionApi, job: ProtocolJob, *, timeout: float,
    ) -> AsyncIterator[None]:
        """Scope runtime state around one send and its completion, including failures."""
        yield

    async def initialize_connection(
        self,
        session: RuntimeSessionApi,
        *,
        mtu_size: int,
        timeout: float,
    ) -> None:
        return None

    async def after_initialize(self, session: RuntimeSessionApi, *, timeout: float) -> None:
        return None

    async def after_prepare(self, session: RuntimeSessionApi, *, timeout: float) -> None:
        """Activate the final prepared controller, after validation and attachment.

        Runs in the application loop. Background work started here must be
        stopped by ``stop()``, which an adapter may call from another loop.
        """
        return None

    async def stop(self, session: RuntimeSessionApi) -> None:
        return None

    async def before_disconnect(self, session: RuntimeSessionApi) -> None:
        """Drain application-loop work before the adapter closes its I/O loop.

        Paired with ``after_prepare()``. This does not replace adapter-owned
        ``stop()``, which still releases the receiver in its owning loop.
        """
        return None

    async def wait_for_completion(self, session: RuntimeSessionApi, *, timeout: float) -> None:
        """Wait for the device to finish the job before the caller disconnects.

        Default is a no-op. Families whose hardware keeps working after the last
        byte is sent (e.g. V5X, which keeps printing for several seconds) override
        this to hold the link until the device reports done, so closing the
        transport early does not truncate the output.
        """
        return None

    async def send_protocol_steps(
        self,
        session: RuntimeSessionApi,
        steps: tuple["ProtocolStep", ...],
        *,
        timeout: float,
    ) -> bool:
        return False

    async def prepare(
        self,
        device: "PrinterDevice",
        session: RuntimeSessionApi,
        *,
        timeout: float,
    ) -> PreparedPrinter:
        """Resolve all print inputs and select the controller for this connection.

        Called once before publishing a ConnectedPrinter, not during sending.
        Family-specific bootstrap may return a different family/controller;
        the open transport must remain compatible with the selected device.
        """
        return PreparedPrinter(device, self)

    def handle_notification(self, session: RuntimeSessionApi, payload: bytes) -> None:
        return None

    def handle_ble_notification(self, session: RuntimeSessionApi, payload: bytes, *, source: str) -> None:
        """Receive one BLE channel's bytes; ``source`` is an opaque session-local ID.

        Stream-oriented controllers share their ordinary receive handler.
        Controllers subscribing to independent channels can override this hook
        to keep partial frames separate. Preserve the ID during early replay.
        Dedicated control notifications use their separate hook instead.
        """
        self.handle_notification(session, payload)

    def handle_control_notification(self, session: RuntimeSessionApi, payload: bytes) -> None:
        """Receive a dedicated BLE control channel, separate from printer replies."""
        return None

    async def before_write(
        self, session: RuntimeSessionApi, *, size: int, timeout: float,
    ) -> int | None:
        """Reserve permission immediately before each physical BLE write.

        Called for standard, control-packet and bulk sends. ``size`` is the
        maximum next write, already bounded by the host and transport profile.
        Return None to permit that size, or a positive integer no larger than
        ``size`` to shorten it using a limit negotiated while awaiting permission.
        The writer must advance by the actual permitted size, without dropping
        the remaining bytes. Returning permits one write; raising prevents it.
        A failed physical write must abort sending, not refund/retry a credit.
        """
        return None

    def debug_snapshot(self) -> dict[str, Any]:
        return {}

    def debug_update(self, **changes: Any) -> None:
        if changes:
            unknown = ", ".join(sorted(changes.keys()))
            raise KeyError(f"Runtime controller does not support debug_update fields: {unknown}")
