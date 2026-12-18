from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import List, Optional, Tuple

from .adapters import _get_ble_adapter, _get_classic_adapter
from .._stream_receive import StreamReceiveHub
from ..base import ConnectionCleanupError
from .._stream_session import StreamRuntimeSession, run_blocking
from .constants import IS_MACOS, IS_WINDOWS, RFCOMM_CHANNELS
from .types import DeviceInfo, DeviceTransport, ScanFailure, SocketLike
from .device_information import BleDeviceInformation
from ... import reporting

_MACOS_FALLBACK_COOLDOWN_SEC = 0.35
_MACOS_BLE_REFRESH_TIMEOUT_SEC = 3.0
_CONNECT_TIMEOUT_SEC = 12.0
_CLASSIC_FLOW_RESUME_TIMEOUT_SEC = 600.0


class SppBackend:
    def __init__(
        self,
        reporter: reporting.Reporter = reporting.DUMMY_REPORTER,
        *,
        classic_flow_resume_timeout_s: float = _CLASSIC_FLOW_RESUME_TIMEOUT_SEC,
    ) -> None:
        self._sock: Optional[SocketLike] = None
        self._lock = threading.Lock()
        self._connect_cancelled = threading.Event()
        self._classic_receive_lock = threading.Lock()
        self._connected = False
        self._channel: Optional[int] = None
        self._transport: Optional[DeviceTransport] = None
        self._reporter = reporter
        self._classic_receive_hub: StreamReceiveHub | None = None
        self._classic_runtime_controller = None
        self._classic_runtime_session = StreamRuntimeSession(
            reporter,
            label="Classic Bluetooth",
            flow_resume_timeout_s=classic_flow_resume_timeout_s,
        )

    @staticmethod
    async def scan(timeout: float = 5.0) -> List[DeviceInfo]:
        devices, _failures = await SppBackend.scan_with_failures(timeout=timeout)
        return devices

    @staticmethod
    async def scan_with_failures(
        timeout: float = 5.0,
        include_classic: bool = True,
        include_ble: bool = True,
    ) -> Tuple[List[DeviceInfo], List[ScanFailure]]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            _scan_blocking,
            timeout,
            include_classic,
            include_ble,
        )

    @staticmethod
    def scan_with_failures_blocking(
        timeout: float = 5.0,
        include_classic: bool = True,
        include_ble: bool = True,
    ) -> Tuple[List[DeviceInfo], List[ScanFailure]]:
        return _scan_blocking(timeout, include_classic, include_ble)

    async def connect(
        self,
        device: DeviceInfo,
        pairing_hint: Optional[bool] = None,
    ) -> None:
        await self.connect_attempts([device], pairing_hint=pairing_hint)

    async def connect_attempts(
        self,
        attempts: List[DeviceInfo],
        pairing_hint: Optional[bool] = None,
    ) -> None:
        """Try endpoints in order, deriving pairing from each endpoint's state.

        ``pairing_hint=None`` requests pairing only for an endpoint explicitly
        marked unpaired. A supplied bool overrides that automatic decision for
        all attempts. False does not forbid security pairing by the platform;
        it only avoids requesting explicit pairing through the adapter hint.
        """
        self._connect_cancelled.clear()
        try:
            await run_blocking(self._connect_attempts_blocking, attempts, pairing_hint,
                               cancel_event=self._connect_cancelled)
        except BaseException as error:
            try:
                await self.disconnect()
            except (Exception, asyncio.CancelledError) as exc:
                self._reporter.warning(short="Connection cleanup failed", detail=reporting.exception_summary(exc))
                self._reporter.trace(short="Connection cleanup exception", exc=exc)
                raise error from ConnectionCleanupError(exc)
            raise

    def is_connected(self) -> bool:
        return self._connected

    async def check_connection(self) -> None:
        """Check stored transport state, independent of printer reply support."""
        await run_blocking(self._check_connection_blocking)

    def _check_connection_blocking(self) -> None:
        with self._lock:
            if self._transport == DeviceTransport.CLASSIC:
                self._classic_runtime_session.check_error()
            if self._sock is None or not self._connected:
                raise ConnectionError("Bluetooth connection is closed")
            check = getattr(self._sock, "check_connection", None)
            if callable(check):
                check()
            if self._classic_receive_hub is not None:
                self._classic_receive_hub.check_error()

    @property
    def transport(self) -> DeviceTransport | None:
        """Active transport, including fallback; None once the link is unusable."""
        return self._transport if self._connected else None

    @property
    def device_information(self) -> BleDeviceInformation | None:
        """Latest metadata from the actual BLE socket; never from Classic/SPP."""
        if self.transport is DeviceTransport.BLE:
            return getattr(self._sock, "device_information", None)
        return None

    async def _stop_classic_runtime_controller(self) -> None:
        previous = self._classic_runtime_controller
        self._classic_runtime_controller = None
        self._classic_runtime_session.detach()
        if previous is not None:
            await previous.stop(self._classic_runtime_session)

    async def disconnect(self) -> None:
        """Make the transport unusable; retain its socket for retry if close fails."""
        self._connect_cancelled.set()
        try:
            await self._stop_classic_runtime_controller()
        finally:
            await run_blocking(self._disconnect_blocking, cleanup=True)

    async def attach_runtime_controller(self, runtime_controller, *, timeout: float = 1.0) -> None:
        if self._transport == DeviceTransport.CLASSIC:
            if runtime_controller is self._classic_runtime_controller:
                return
            await self._stop_classic_runtime_controller()
            if runtime_controller is not None:
                self._classic_runtime_session.bind(
                    asyncio.get_running_loop(), self.send_control_packet, self.can_send_control_packet,
                )
        await run_blocking(
            self._attach_runtime_controller_blocking,
            runtime_controller,
            timeout,
        )

    def can_send_control_packet(self) -> bool:
        return self._can_send_control_packet_blocking()

    def can_send_bulk_payload(self) -> bool:
        return self._can_send_bulk_payload_blocking()

    def can_query_control_packet(self) -> bool:
        return self._can_query_control_packet_blocking()

    def can_wait_for_reply(self) -> bool:
        return self._can_wait_for_reply_blocking()

    def can_wait_for_notification(self) -> bool:
        return self._can_wait_for_notification_blocking()

    def can_send_control_packet_wait_notification(self) -> bool:
        return self._can_send_control_packet_wait_notification_blocking()

    async def send_control_packet(self, packet: bytes, *, timeout: float = 1.0) -> bool:
        return await run_blocking(
            self._send_control_packet_blocking,
            packet,
            timeout,
        )

    async def send_bulk_payload(
        self, data: bytes, *, chunk_cap: int | None = None, timeout: float = 1.0,
    ) -> bool:
        return await run_blocking(
            self._send_bulk_payload_blocking,
            data,
            timeout,
            chunk_cap,
        )

    async def query_control_packet(
        self,
        packet: bytes,
        *,
        timeout: float = 1.0,
        reply_complete: Callable[[bytes], bool] | None = None,
    ) -> bytes | None:
        return await run_blocking(
            self._query_control_packet_blocking,
            packet,
            timeout,
            reply_complete,
        )

    async def wait_for_notification(
        self,
        label: str,
        match: Callable[[bytes], bool],
        *,
        timeout: float,
        required: bool = True,
    ) -> bytes | None:
        return await run_blocking(
            self._wait_for_notification_blocking,
            label,
            match,
            timeout,
            required,
        )

    async def wait_for_reply(
        self,
        label: str,
        match: Callable[[bytes], bool],
        *,
        timeout: float,
        required: bool = True,
    ) -> bytes | None:
        return await run_blocking(
            self._wait_for_reply_blocking,
            label,
            match,
            timeout,
            required,
        )

    async def send_control_packet_wait_notification(
        self,
        packet: bytes,
        *,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool = True,
    ) -> bytes | None:
        return await run_blocking(
            self._send_control_packet_wait_notification_blocking,
            packet,
            label,
            match,
            timeout,
            required,
        )

    async def write(
        self,
        data: bytes,
        chunk_size: int,
        delay_ms: int,
    ) -> None:
        await run_blocking(
            self._write_blocking,
            data,
            chunk_size,
            delay_ms,
        )

    def _connect_attempts_blocking(
        self,
        attempts: List[DeviceInfo],
        pairing_hint: Optional[bool],
    ) -> None:
        if self._connected:
            self._reporter.debug(short="Bluetooth", detail="Bluetooth connect skipped: already connected")
            return
        if self._sock is not None:
            self._disconnect_blocking()
        if not attempts:
            raise RuntimeError("Bluetooth connection failed (no transport attempts provided)")
        unique_attempts = _unique_attempts(attempts)
        self._reporter.debug(
            short="Bluetooth",
            detail=(
                "Bluetooth connect plan: "
                + ", ".join(
                    item.transport.value
                    for item in unique_attempts
                )
            ),
        )
        self._reporter.trace(short="Bluetooth endpoints", detail=", ".join(
            f"{item.transport.value}({item.address})" for item in unique_attempts
        ))
        errors: List[Tuple[DeviceInfo, Exception]] = []

        for index, candidate in enumerate(unique_attempts):
            self._check_connect_cancelled()
            if (
                IS_MACOS
                and index > 0
                and candidate.transport == DeviceTransport.BLE
                and unique_attempts[index - 1].transport == DeviceTransport.CLASSIC
            ):
                refreshed = _refresh_ble_attempt_macos_workaround(candidate, self._reporter)
                if refreshed.address != candidate.address:
                    self._reporter.trace(
                        short="Bluetooth",
                        detail=(
                            "Refreshed BLE endpoint before fallback: "
                            f"{candidate.address} -> {refreshed.address}"
                        ),
                    )
                candidate = refreshed

            self._reporter.debug(
                short="Bluetooth",
                detail=(
                    f"Bluetooth attempt {index + 1}/{len(unique_attempts)}: "
                    f"transport={candidate.transport.value}"
                ),
            )
            try:
                self._connect_with_device(
                    candidate, candidate.paired is False if pairing_hint is None else pairing_hint,
                )
                self._reporter.debug(
                    short="Bluetooth",
                    detail=(
                        f"Bluetooth attempt {index + 1} succeeded: "
                        f"transport={candidate.transport.value}"
                    ),
                )
                return
            except Exception as exc:
                if self._sock is not None or ConnectionCleanupError.is_cause_of(exc):
                    # A failed close must not be hidden by opening another socket.
                    raise
                self._check_connect_cancelled()
                errors.append((candidate, exc))
                self._reporter.debug(
                    short="Bluetooth",
                    detail=(
                        f"Bluetooth attempt {index + 1} failed: "
                        f"transport={candidate.transport.value} error={reporting.exception_summary(exc)}"
                    ),
                )
                self._reporter.trace(short="Bluetooth attempt exception", exc=exc)
                if index < len(unique_attempts) - 1:
                    next_transport = unique_attempts[index + 1].transport
                    if IS_MACOS and candidate.transport == DeviceTransport.CLASSIC and next_transport == DeviceTransport.BLE:
                        self._reporter.debug(
                            short="Bluetooth",
                            detail=(
                                "Applying macOS Classic->BLE cooldown "
                                f"({_MACOS_FALLBACK_COOLDOWN_SEC:.2f}s)"
                            ),
                        )
                        time.sleep(_MACOS_FALLBACK_COOLDOWN_SEC)
                    self._reporter.warning(
                        detail=(
                            f"{_transport_label(candidate.transport)} Bluetooth connection failed, "
                            f"retrying over {_transport_label(next_transport)}."
                        ),
                    )

        if not errors:
            raise RuntimeError("Bluetooth connection failed")
        if len(errors) == 1:
            raise errors[0][1]

        parts = []
        for index, (attempt, error) in enumerate(errors):
            suffix = "fallback error" if index else "error"
            parts.append(f"{attempt.transport.value} {suffix}: {error}")
        detail = "; ".join(parts)
        raise RuntimeError(f"Bluetooth connection failed ({detail})")

    def _connect_with_device(self, device: DeviceInfo, pairing_hint: Optional[bool]) -> None:
        self._check_connect_cancelled()
        self._reporter.debug(
            short="Bluetooth",
            detail=(
                f"Connecting using {device.transport.value}: "
                f"pairing_hint={pairing_hint}"
            ),
        )
        self._reporter.trace(short="Bluetooth endpoint", detail=f"address={device.address}")
        adapter = _select_adapter(device.transport)
        if adapter is None:
            raise RuntimeError(f"{device.transport.value} Bluetooth is not supported on this platform")
        self._check_connect_cancelled()
        pair_error = None
        try:
            if pairing_hint and IS_WINDOWS:
                self._reporter.status(reporting.STATUS_PAIRING_CONFIRM)
            adapter.ensure_paired(device.address, pairing_hint)
            self._reporter.debug(short="Bluetooth", detail="Pairing check done")
        except Exception as exc:
            if ConnectionCleanupError.is_cause_of(exc):
                raise
            pair_error = exc
            self._reporter.debug(short="Bluetooth", detail=f"Pairing check failed: {reporting.exception_summary(exc)}")
            self._reporter.trace(short="Bluetooth pairing exception", exc=exc)
        self._check_connect_cancelled()
        channels = _resolve_rfcomm_channels(adapter, device.address)
        self._reporter.debug(
            short="Bluetooth",
            detail=f"RFCOMM channels for {device.transport.value}: {channels}",
        )
        last_error = None
        for channel in channels:
            self._check_connect_cancelled()
            sock = None
            try:
                self._reporter.debug(
                    short="Bluetooth",
                    detail=f"Trying RFCOMM channel {channel}",
                )
                sock = adapter.create_socket(
                    pairing_hint,
                    ble_profile=device.ble_profile,
                    reporter=self._reporter,
                    ble_mtu_request=device.ble_mtu_request,
                )
                self._sock = sock
                install_cancel_event = getattr(sock, "set_connect_cancel_event", None)
                if callable(install_cancel_event):
                    install_cancel_event(self._connect_cancelled)
                set_timeout = getattr(sock, "settimeout", None)
                if callable(set_timeout):
                    set_timeout(_CONNECT_TIMEOUT_SEC)
                self._check_connect_cancelled()
                sock.connect((device.address, channel))
                self._check_connect_cancelled()
                self._connected = True
                self._channel = channel
                self._transport = device.transport
                self._classic_runtime_session.reopen_flow()
                self._reporter.debug(
                    short="Bluetooth",
                    detail=(
                        f"Connected via {device.transport.value} "
                        f"on RFCOMM channel {channel}"
                    ),
                )
                return
            except Exception as exc:
                last_error = exc
                self._reporter.debug(
                    short="Bluetooth",
                    detail=f"RFCOMM channel {channel} failed: {reporting.exception_summary(exc)}",
                )
                self._reporter.trace(short="RFCOMM exception", exc=exc)
                try:
                    self._disconnect_blocking()
                except Exception as cleanup_error:
                    self._reporter.warning(short="Connection cleanup failed", detail=reporting.exception_summary(cleanup_error))
                    self._reporter.trace(short="Connection cleanup exception", exc=cleanup_error)
                    raise exc from ConnectionCleanupError(cleanup_error)
                if ConnectionCleanupError.is_cause_of(exc):
                    raise
        if last_error and _is_timeout_error(last_error):
            if pair_error:
                raise RuntimeError(
                    "Bluetooth connection timed out. Pairing attempt failed: "
                    f"{pair_error}. Tried RFCOMM channels: {channels}."
                )
            raise RuntimeError(
                "Bluetooth connection timed out. Make sure the printer is on, in range, and paired. "
                f"Tried RFCOMM channels: {channels}."
            )
        detail = f"channels tried: {channels}"
        if pair_error:
            detail += f", pairing failed: {pair_error}"
        if last_error:
            detail += f", last error: {last_error}"
        raise RuntimeError("Bluetooth connection failed (" + detail + ")")

    def _check_connect_cancelled(self) -> None:
        if self._connect_cancelled.is_set():
            raise asyncio.CancelledError

    def _disconnect_blocking(self) -> None:
        closing_classic = self._transport is DeviceTransport.CLASSIC
        self._connected = False
        self._channel = None
        self._classic_runtime_session.close_flow()
        self._stop_classic_receive_hub()
        if not self._sock:
            self._transport = None
            return
        # Wake paused writers first, then finish the current Classic write
        # before disposing its native output stream. BLE owns its own lifecycle
        # and must not wait behind this lock while stopping notifications.
        if closing_classic:
            with self._lock:
                if self._sock is not None:
                    self._sock.close()
                    self._sock = None
        else:
            self._sock.close()
            self._sock = None
        self._transport = None

    def _attach_runtime_controller_blocking(self, runtime_controller, timeout: float) -> None:
        if not self._sock or not self._connected:
            return
        if self._transport == DeviceTransport.CLASSIC:
            if runtime_controller is None:
                self._classic_runtime_controller = None
                return
            previous = self._classic_runtime_controller
            if runtime_controller is not previous:
                self._classic_runtime_controller = runtime_controller
            hub = self._ensure_classic_receive_hub()
            hub.set_listener(self._handle_classic_payload)
            hub.start()
            return
        attach_runtime_controller = getattr(self._sock, "attach_runtime_controller", None)
        if callable(attach_runtime_controller):
            attach_runtime_controller(runtime_controller, timeout=timeout)

    def _can_send_control_packet_blocking(self) -> bool:
        if not self._sock or not self._connected:
            return False
        if self._transport == DeviceTransport.BLE:
            can_send_control_packet = getattr(self._sock, "can_send_control_packet", None)
            if callable(can_send_control_packet):
                return bool(can_send_control_packet())
            return callable(getattr(self._sock, "send_control_packet", None))
        return True

    def _can_send_bulk_payload_blocking(self) -> bool:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            return False
        can_send_bulk_payload = getattr(self._sock, "can_send_bulk_payload", None)
        if callable(can_send_bulk_payload):
            return bool(can_send_bulk_payload())
        return callable(getattr(self._sock, "send_bulk_payload", None))

    def _can_query_control_packet_blocking(self) -> bool:
        if not self._sock or not self._connected:
            return False
        if self._transport == DeviceTransport.BLE:
            can_query_control_packet = getattr(self._sock, "can_query_control_packet", None)
            if callable(can_query_control_packet):
                return bool(can_query_control_packet())
            return False
        return StreamReceiveHub.supports(self._sock)

    def _can_wait_for_notification_blocking(self) -> bool:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            return False
        can_wait_for_notification = getattr(self._sock, "can_wait_for_notification", None)
        if callable(can_wait_for_notification):
            return bool(can_wait_for_notification())
        return False

    def _can_wait_for_reply_blocking(self) -> bool:
        if not self._sock or not self._connected:
            return False
        if self._transport == DeviceTransport.BLE:
            return self._can_wait_for_notification_blocking()
        return StreamReceiveHub.supports(self._sock)

    def _can_send_control_packet_wait_notification_blocking(self) -> bool:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            return False
        can_send_wait = getattr(self._sock, "can_send_control_packet_wait_notification", None)
        if callable(can_send_wait):
            return bool(can_send_wait())
        return False

    def _send_control_packet_blocking(self, packet: bytes, timeout: float) -> bool:
        sock = self._sock
        if not self._sock or not self._connected:
            return False
        if self._transport == DeviceTransport.BLE:
            send_control_packet = getattr(self._sock, "send_control_packet", None)
            if callable(send_control_packet):
                return bool(send_control_packet(packet, timeout=timeout))
            return False
        return self._send_classic_control(sock, packet, timeout)

    def _send_classic_control(self, sock: SocketLike, packet: bytes, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._lock.acquire(timeout=max(0.0, timeout)):
            raise TimeoutError("Timed out waiting to write Classic control packet")
        try:
            if sock is not self._sock or not self._connected:
                raise ConnectionError("Classic Bluetooth connection changed before control write")
            self._classic_runtime_session.check_error()
            return _send_control_packet(sock, packet, timeout=max(0.0, deadline - time.monotonic()))
        finally:
            self._lock.release()

    def _send_bulk_payload_blocking(
        self, data: bytes, timeout: float, chunk_cap: int | None = None,
    ) -> bool:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            return False
        send_bulk_payload = getattr(self._sock, "send_bulk_payload", None)
        if not callable(send_bulk_payload):
            return False
        with self._lock:
            return bool(send_bulk_payload(data, chunk_cap=chunk_cap, timeout=timeout))

    def _query_control_packet_blocking(
        self,
        packet: bytes,
        timeout: float,
        reply_complete: Callable[[bytes], bool] | None = None,
    ) -> bytes | None:
        sock = self._sock
        if not self._sock or not self._connected:
            return None
        if self._transport == DeviceTransport.BLE:
            query_control_packet = getattr(self._sock, "query_control_packet", None)
            if callable(query_control_packet):
                if reply_complete is None:
                    return query_control_packet(packet, timeout=timeout)
                return query_control_packet(
                    packet,
                    timeout=timeout,
                    reply_complete=reply_complete,
                )
            return None
        hub = self._ensure_classic_receive_hub()
        return hub.query(
            packet, lambda data, budget: self._send_classic_control(sock, data, budget),
            timeout=timeout, reply_complete=reply_complete,
        )

    def _wait_for_notification_blocking(
        self,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool,
    ) -> bytes | None:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            if required:
                raise RuntimeError("BLE notification wait unavailable")
            return None
        wait_for_notification = getattr(self._sock, "wait_for_notification", None)
        if not callable(wait_for_notification):
            if required:
                raise RuntimeError("BLE notification wait unavailable")
            return None
        return wait_for_notification(
            label,
            match,
            timeout=timeout,
            required=required,
        )

    def _wait_for_reply_blocking(
        self,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool,
    ) -> bytes | None:
        if not self._sock or not self._connected:
            if required:
                raise RuntimeError("Protocol reply wait unavailable")
            return None
        if self._transport == DeviceTransport.BLE:
            return self._wait_for_notification_blocking(
                label,
                match,
                timeout,
                required,
            )
        if not StreamReceiveHub.supports(self._sock):
            if required:
                raise RuntimeError("Protocol reply wait unavailable")
            return None
        hub = self._ensure_classic_receive_hub()
        return hub.wait_for_reply(label, match, timeout=timeout, required=required)

    def _send_control_packet_wait_notification_blocking(
        self,
        packet: bytes,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool,
    ) -> bytes | None:
        if not self._sock or not self._connected or self._transport != DeviceTransport.BLE:
            if required:
                raise RuntimeError("BLE notification query unavailable")
            return None
        send_wait = getattr(self._sock, "send_control_packet_wait_notification", None)
        if not callable(send_wait):
            if required:
                raise RuntimeError("BLE notification query unavailable")
            return None
        with self._lock:
            return send_wait(
                packet,
                label=label,
                match=match,
                timeout=timeout,
                required=required,
            )

    def _write_blocking(self, data: bytes, chunk_size: int, delay_ms: int) -> None:
        sock = self._sock
        if not self._sock or not self._connected:
            raise RuntimeError("Not connected to a Bluetooth device")
        if self._transport == DeviceTransport.BLE:
            with self._lock:
                if sock is not self._sock or not self._connected:
                    raise ConnectionError("Bluetooth connection changed before payload write")
                _send_all(sock, data)
                return
        delay = max(0.0, delay_ms / 1000.0)
        total_bytes = len(data)
        chunk_count = (total_bytes + chunk_size - 1) // chunk_size if chunk_size else 0
        progress_points = _classic_progress_points(chunk_count)
        started = time.monotonic()
        self._reporter.debug(
            short="Bluetooth",
            detail=(
                f"Classic payload send: bytes={total_bytes} chunk={chunk_size} "
                f"chunks={chunk_count} delay_ms={delay_ms}"
            ),
        )
        self._reporter.trace(
            short="Bluetooth",
            detail=f"Classic payload: bytes={total_bytes} head={data[:16].hex()} tail={data[-16:].hex()}",
        )
        offset = 0
        chunk_index = 0
        while offset < len(data):
            chunk = data[offset : offset + chunk_size]
            self._classic_runtime_session.wait_for_flow()
            with self._lock:
                if sock is not self._sock or not self._connected:
                    raise ConnectionError("Bluetooth connection changed before payload write")
                _send_all(sock, chunk)
            offset += len(chunk)
            chunk_index += 1
            if chunk_index in progress_points:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                self._reporter.debug(
                    short="Bluetooth",
                    detail=(
                        f"Classic payload progress: chunk={chunk_index}/{chunk_count} "
                        f"bytes={offset}/{total_bytes} elapsed_ms={elapsed_ms}"
                    ),
                )
            if delay:
                time.sleep(delay)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._reporter.debug(
            short="Bluetooth",
            detail=(
                f"Classic payload sent: bytes={total_bytes} chunks={chunk_count} "
                f"elapsed_ms={elapsed_ms}"
            ),
        )

    def _ensure_classic_receive_hub(self) -> StreamReceiveHub:
        with self._classic_receive_lock:
            if not self._sock or not self._connected or self._transport != DeviceTransport.CLASSIC:
                raise RuntimeError("Classic Bluetooth receive hub unavailable")
            if self._classic_receive_hub is None:
                self._classic_receive_hub = StreamReceiveHub(
                    self._sock, listener=self._handle_classic_payload,
                    on_error=self._classic_runtime_session.abort,
                )
            return self._classic_receive_hub

    def _stop_classic_receive_hub(self) -> None:
        with self._classic_receive_lock:
            hub = self._classic_receive_hub
            if hub is not None:
                hub.stop()
            self._classic_receive_hub = None
            self._classic_runtime_controller = None

    def _handle_classic_payload(self, payload: bytes) -> None:
        controller = self._classic_runtime_controller
        if controller is None:
            return
        self._classic_runtime_session.dispatch(lambda: self._classic_runtime_controller, payload)


def _scan_blocking(
    timeout: float,
    include_classic: bool,
    include_ble: bool,
) -> Tuple[List[DeviceInfo], List[ScanFailure]]:
    classic_devices: List[DeviceInfo] = []
    ble_devices: List[DeviceInfo] = []
    failures: List[ScanFailure] = []
    classic_failure: Optional[Exception] = None
    ble_failure: Optional[Exception] = None
    attempts = 0
    if include_classic:
        attempts += 1
        adapter = _get_classic_adapter()
        if adapter is None:
            classic_failure = RuntimeError("Classic Bluetooth not supported")
        else:
            try:
                classic_devices = adapter.scan_blocking(timeout)
            except Exception as exc:
                classic_failure = exc
    if include_ble:
        attempts += 1
        adapter = _get_ble_adapter()
        if adapter is None:
            ble_failure = RuntimeError("BLE Bluetooth not supported")
        else:
            try:
                ble_devices = adapter.scan_blocking(timeout)
            except Exception as exc:
                ble_failure = exc

    if classic_failure:
        failures.append(ScanFailure(DeviceTransport.CLASSIC, classic_failure))
    if ble_failure:
        failures.append(ScanFailure(DeviceTransport.BLE, ble_failure))
    all_devices = classic_devices + ble_devices
    if all_devices:
        return DeviceInfo.dedupe(all_devices), failures
    if attempts and failures and len(failures) >= attempts:
        detail = "; ".join(f"{item.transport.value}: {item.error}" for item in failures)
        raise RuntimeError(f"Bluetooth scan failed ({detail})")
    return [], failures


def _select_adapter(transport: DeviceTransport):
    if transport == DeviceTransport.BLE:
        return _get_ble_adapter()
    return _get_classic_adapter()


def _unique_attempts(attempts: List[DeviceInfo]) -> List[DeviceInfo]:
    unique: List[DeviceInfo] = []
    seen = set()
    for device in attempts:
        key = (
            device.transport,
            (device.address or "").strip().lower(),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(device)
    return unique


def _classic_progress_points(chunk_count: int) -> set[int]:
    if chunk_count < 16:
        return set()
    return {
        max(1, (chunk_count * step + 3) // 4)
        for step in (1, 2, 3)
    }


def _send_all(sock: SocketLike, data: bytes) -> None:
    send_payload = getattr(sock, "send_payload", None)
    if callable(send_payload):
        send_payload(data)
        return
    sendall = getattr(sock, "sendall", None)
    if callable(sendall):
        sendall(data)
        return
    send = getattr(sock, "send", None)
    if not callable(send):
        raise RuntimeError("Bluetooth socket does not support send")
    offset = 0
    while offset < len(data):
        sent = send(data[offset:])
        if not sent:
            raise RuntimeError("Bluetooth send failed")
        offset += sent


def _send_control_packet(sock: SocketLike, packet: bytes, *, timeout: float) -> bool:
    if timeout <= 0:
        raise TimeoutError("Control write expired before sending")
    get_timeout = getattr(sock, "gettimeout", None)
    set_timeout = getattr(sock, "settimeout", None)
    if callable(get_timeout) and callable(set_timeout):
        previous = get_timeout()
        try:
            set_timeout(timeout)
            _send_all(sock, packet)
        finally:
            set_timeout(previous)
    else:
        _send_all(sock, packet)
    return True


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, OSError):
        if exc.errno in {60, 110, 10060}:
            return True
        winerror = getattr(exc, "winerror", None)
        if winerror in {60, 110, 10060}:
            return True
    return False


def _resolve_rfcomm_channels(adapter, address: str) -> List[int]:
    try:
        resolved = list(adapter.resolve_rfcomm_channels(address) or [])
    except Exception as error:
        if ConnectionCleanupError.is_cause_of(error):
            raise
        resolved = []
    explicit_channels: List[int] = []
    for item in resolved:
        try:
            channel_id = int(item)
        except Exception:
            continue
        if channel_id > 0 and channel_id not in explicit_channels:
            explicit_channels.append(channel_id)
    if explicit_channels:
        return explicit_channels

    return [RFCOMM_CHANNELS[0]]


def _transport_label(transport: DeviceTransport) -> str:
    if transport == DeviceTransport.BLE:
        return "BLE"
    return "Classic"


def _refresh_ble_attempt_macos_workaround(
    candidate: DeviceInfo,
    reporter: reporting.Reporter,
) -> DeviceInfo:
    adapter = _get_ble_adapter()
    if adapter is None:
        return candidate
    try:
        scanned = adapter.scan_blocking(_MACOS_BLE_REFRESH_TIMEOUT_SEC)
    except Exception as exc:
        reporter.debug(short="Bluetooth", detail=f"BLE refresh scan failed: {exc}")
        return candidate
    ble_devices = [item for item in scanned if item.transport == DeviceTransport.BLE]
    if not ble_devices:
        return candidate

    target_address = (candidate.address or "").strip().lower()
    for item in ble_devices:
        if (item.address or "").strip().lower() == target_address:
            return item

    target_name = (candidate.name or "").strip().lower()
    if not target_name:
        return candidate

    name_matches = [
        item
        for item in ble_devices
        if (item.name or "").strip().lower() == target_name
    ]
    if name_matches:
        name_matches.sort(key=lambda item: (item.name or "", item.address))
        return name_matches[0]
    return candidate
