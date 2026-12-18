"""Bluetooth Low Energy adapter using bleak for BLE communication.

The adapter keeps connection lifecycle in `_BleakSocket` and delegates endpoint
binding plus write routing to `_BleakTransportSession`.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, Dict, List, Optional, Tuple

from .base import _BleBluetoothAdapter
from .bleak_adapter_endpoint_resolver import _BleWriteEndpointResolver, _WriteSelection
from .bleak_adapter_transport import _BleakTransportSession
from ..constants import IS_MACOS
from ..types import DeviceInfo, DeviceTransport, SocketLike
from ..device_information import BleDeviceInformation, read_device_information
from ...gatt import gatt_inventory
from ..bleak_lifecycle import _BleakLifecycle
from .... import reporting
from ...base import ConnectionCleanupError
from ....devices.bluetooth_profiles import (
    DEFAULT_BLE_TRANSPORT_PROFILE,
    BleTransportProfile,
)

_BLE_DEFAULT_MTU_PAYLOAD = 20


def _missing_bleak_error() -> RuntimeError:
    return RuntimeError(
        "bleak is required for BLE Bluetooth support. Install it with: pip install bleak"
    )


class _BleakSocket:
    """Socket-like wrapper around a bleak BLE client.

    It owns connection setup/teardown and uses `_BleakTransportSession` for the
    protocol-specific parts of write routing and notify handling.
    """

    def __init__(
        self,
        pairing_hint: Optional[bool] = None,
        ble_profile: BleTransportProfile | None = None,
        reporter: reporting.Reporter = reporting.DUMMY_REPORTER,
        device_cache: Optional[Dict[str, Any]] = None,
        ble_mtu_request: Optional[int] = None,
    ) -> None:
        self._client: Any = None
        self._address: Optional[str] = None
        self._connected = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._mtu_size = _BLE_DEFAULT_MTU_PAYLOAD
        self._timeout = 30.0
        self._pairing_hint = pairing_hint is True and not IS_MACOS
        self._ble_profile = ble_profile or DEFAULT_BLE_TRANSPORT_PROFILE
        self._ble_mtu_request = ble_mtu_request
        self._reporter = reporter
        self._device_cache = device_cache if device_cache is not None else {}
        self._lifecycle = _BleakLifecycle(reporter)
        self.device_information: BleDeviceInformation | None = None
        self._write_resolver = _BleWriteEndpointResolver(reporter=self._reporter)
        self._transport = _BleakTransportSession(
            transport_profile=self._ble_profile,
            write_resolver=self._write_resolver,
            reporter=self._reporter,
        )

    def settimeout(self, timeout: float) -> None:
        """Store the timeout used by async BLE operations."""
        self._timeout = timeout

    @property
    def _flow_can_write(self) -> bool:
        return self._transport.flow_can_write

    @_flow_can_write.setter
    def _flow_can_write(self, value: bool) -> None:
        self._transport.flow_can_write = value

    @property
    def _notify_started(self) -> bool:
        return self._transport.notify_started

    def connect(self, address_channel: Tuple[str, int]) -> None:
        """Connect to the BLE device and prepare family-specific endpoints."""
        address, _ = address_channel
        if self._loop is not None or self._client is not None:
            self.close()
        self._address = address
        previous_loop = None

        try:
            try:
                previous_loop = asyncio.get_event_loop()
            except RuntimeError:
                previous_loop = None
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._connect_async(address))
        except BaseException as error:
            try:
                self.close()
            except Exception as cleanup_error:
                self._reporter.warning(short="BLE cleanup failed", detail=str(cleanup_error))
                raise error from ConnectionCleanupError(cleanup_error)
            raise
        finally:
            try:
                asyncio.set_event_loop(previous_loop)
            except Exception:
                pass

    async def _connect_async(self, address: str) -> None:
        """Bound the complete setup, including discovery and notification startup."""
        self.device_information = None
        await self._lifecycle.run(
            self._open_async(address), timeout=self._timeout, label="connection setup",
        )

    async def _open_async(self, address: str) -> None:
        """Create the client, connect it and bind writable characteristics."""
        try:
            from bleak import BleakClient
        except ImportError as exc:
            raise _missing_bleak_error() from exc

        self._reporter.debug(short="BLE connect", detail="Resolving BLE endpoint")
        self._reporter.trace(short="BLE connect endpoint", detail=f"address={address}")
        self._client = BleakClient(
            await self._resolve_client_target(address),
            timeout=self._timeout,
            disconnected_callback=self._handle_disconnected,
        )

        try:
            self._reporter.debug(short="BLE connect", detail="Connecting and discovering services")
            await self._client.connect()
            self._connected = True
        except Exception as exc:
            detail = str(exc).strip() or repr(exc) or exc.__class__.__name__
            raise RuntimeError(f"Failed to connect to BLE device {address}: {detail}") from exc

        self._reporter.debug(short="BLE GATT inventory", detail=json.dumps(gatt_inventory(getattr(self._client, "services", None))))

        if (
            self._ble_mtu_request is not None
            and hasattr(self._client, "mtu_size")
            and self._client.mtu_size
        ):
            negotiated_mtu = min(self._client.mtu_size, self._ble_mtu_request)
            self._mtu_size = max(1, min(negotiated_mtu - 3, 512))

        if self._pairing_hint:
            await self._pair_if_supported()

        self._reporter.debug(short="BLE connect", detail="Reading optional device information")
        self.device_information = await read_device_information(self._client, address)
        self.device_information.log(self._reporter)
        selection = await self._find_write_characteristic()
        if not selection:
            raise RuntimeError(
                f"Could not find a writable GATT characteristic on device {address}. "
                "The device may not support BLE printing, or uses unknown UUIDs."
            )

        self._transport.apply_write_selection(selection)
        self._transport.configure_endpoints(getattr(self._client, "services", None) or [])
        self._reporter.debug(short="BLE connect", detail="Starting notifications")
        await self._transport.start_notify_if_available(self._client, self._handle_notification)
        await self._transport.initialize_connection(
            self._client,
            mtu_size=self._mtu_size,
            timeout=self._timeout,
        )

    async def _resolve_client_target(self, address: str) -> Any:
        """Return the address or discovered device object passed to BleakClient."""
        # On macOS, reuse of a cached BLEDevice from a previous scan loop can
        # fail with "Future attached to a different loop". Pass the CoreBluetooth
        # address string directly instead.
        if IS_MACOS:
            return address
        cached = self._device_cache.get(address.upper())
        if cached is not None:
            return cached

        try:
            from bleak import BleakScanner
        except ImportError as exc:
            raise _missing_bleak_error() from exc

        devices = await BleakScanner.discover(timeout=5.0)
        for dev in devices:
            if dev.address.upper() == address.upper():
                return dev
            if dev.name and address.upper() in dev.name.upper():
                return dev
        return address

    async def _find_write_characteristic(self) -> Optional[_WriteSelection]:
        """Resolve the primary writable characteristic for this connection."""
        if not self._client or not self._connected:
            return None
        transport = self._ble_profile
        return self._write_resolver.resolve(
            self._client.services,
            preferred_service_uuid=transport.preferred_service_uuid,
            preferred_write_char_uuid=transport.preferred_write_char_uuid,
            required_write_char_uuid=transport.required_write_char_uuid,
            gatt_layouts=transport.gatt_layouts,
        )

    def send(self, data: bytes) -> int:
        return self.send_payload(data)

    def send_payload(self, data: bytes) -> int:
        """Send one payload using the active BLE transport session."""
        if not self._connected or not self._client:
            raise RuntimeError("Not connected to BLE device")
        if not self._loop:
            raise RuntimeError("Event loop not initialized")

        try:
            self._loop.run_until_complete(self._send_async(data))
            return len(data)
        except Exception as exc:
            bindings = self._transport.bindings
            detail = (
                f"service={bindings.write_service_uuid} "
                f"char={bindings.write_char_uuid}"
            )
            raise RuntimeError(f"BLE write failed ({detail}): {exc}") from exc

    def check_connection(self) -> None:
        if not self._loop or self._loop.is_closed():
            raise ConnectionError("BLE connection is closed")
        self._loop.run_until_complete(self._transport.check_connection())
        if not self._connected or self._client is None:
            raise ConnectionError("BLE connection is closed")

    def attach_runtime_controller(self, runtime_controller, *, timeout: float = 1.0):
        if not self._connected or not self._client:
            raise RuntimeError("Not connected to BLE device")
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        self._loop.run_until_complete(
            self._transport.attach_runtime_controller(
                runtime_controller,
                mtu_size=self._mtu_size,
                timeout=timeout,
            )
        )

    def send_control_packet(self, packet: bytes, *, timeout: float = 1.0) -> bool:
        if not self._connected or not self._client:
            return False
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        return self._loop.run_until_complete(
            self._transport.send_control_packet(packet, timeout=timeout)
        )

    def can_send_control_packet(self) -> bool:
        if not self._connected or not self._client:
            return False
        return self._transport.can_send_control_packet()

    def can_send_bulk_payload(self) -> bool:
        if not self._connected or not self._client:
            return False
        return self._transport.can_send_bulk_payload()

    def send_bulk_payload(
        self, data: bytes, *, chunk_cap: int | None = None, timeout: float = 1.0,
    ) -> bool:
        if not self._connected or not self._client:
            return False
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        return self._loop.run_until_complete(
            self._transport.send_bulk_payload(
                self._client,
                data,
                mtu_size=self._mtu_size,
                chunk_cap=chunk_cap,
                timeout=timeout,
            )
        )

    def can_query_control_packet(self) -> bool:
        if not self._connected or not self._client:
            return False
        return self._transport.can_query_control_packet()

    def can_wait_for_notification(self) -> bool:
        if not self._connected or not self._client:
            return False
        return self._transport.can_wait_for_notification()

    def can_send_control_packet_wait_notification(self) -> bool:
        if not self._connected or not self._client:
            return False
        return self._transport.can_send_control_packet_wait_notification()

    def query_control_packet(
        self,
        packet: bytes,
        *,
        timeout: float = 1.0,
        reply_complete: Callable[[bytes], bool] | None = None,
    ) -> bytes | None:
        if not self._connected or not self._client:
            return None
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        return self._loop.run_until_complete(
            self._transport.query_control_packet(
                packet,
                timeout=timeout,
                reply_complete=reply_complete,
            )
        )

    def wait_for_notification(
        self,
        label: str,
        match: Callable[[bytes], bool],
        *,
        timeout: float,
        required: bool = True,
    ) -> bytes | None:
        if not self._connected or not self._client:
            if required:
                raise RuntimeError("Not connected to BLE device")
            return None
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        return self._loop.run_until_complete(
            self._transport.wait_for_notification(
                label,
                match,
                timeout=timeout,
                required=required,
            )
        )

    def send_control_packet_wait_notification(
        self,
        packet: bytes,
        *,
        label: str,
        match: Callable[[bytes], bool],
        timeout: float,
        required: bool = True,
    ) -> bytes | None:
        if not self._connected or not self._client:
            if required:
                raise RuntimeError("Not connected to BLE device")
            return None
        if not self._loop:
            raise RuntimeError("Event loop not initialized")
        return self._loop.run_until_complete(
            self._transport.send_control_packet_wait_notification(
                packet,
                label=label,
                match=match,
                timeout=timeout,
                required=required,
            )
        )

    async def _send_async(self, data: bytes) -> None:
        """Delegate payload routing and chunking to the transport session."""
        await self._transport.send(
            self._client,
            data,
            mtu_size=self._mtu_size,
            timeout=self._timeout,
        )

    async def _pair_if_supported(self) -> None:
        """Run platform pairing when the bleak client exposes it."""
        pair = getattr(self._client, "pair", None)
        if not callable(pair):
            return
        try:
            result = await pair()
        except Exception as exc:
            raise RuntimeError(f"BLE pairing failed: {exc}") from exc
        if result is False:
            raise RuntimeError("BLE pairing failed")

    def close(self) -> None:
        """Close BLE; keep client/loop for retry if bounded cleanup fails."""
        self._connected = False
        try:
            if self._loop:
                self._loop.run_until_complete(self._safe_disconnect_async())
            elif self._client:
                raise RuntimeError("Cannot disconnect BLE client without its event loop")
        finally:
            # Late completion of cancelled setup must not restore readiness.
            self._connected = False
        self._cleanup_loop()
        self._client = None
        self._transport = _BleakTransportSession(
            transport_profile=self._ble_profile,
            write_resolver=self._write_resolver,
            reporter=self._reporter,
        )

    async def _safe_disconnect_async(self) -> None:
        """Stop notifications before disconnecting the bleak client."""
        self._transport.report_disconnect_diagnostics()
        await self._lifecycle.disconnect(
            self._client,
            before_disconnect=(self._transport.stop_notify_if_started(self._client)
                               if self._client is not None else None),
        )
        self._transport.ensure_runtime_stopped()

    def _cleanup_loop(self) -> None:
        """Dispose the temporary event loop used by the socket wrapper."""
        if self._loop:
            if asyncio.all_tasks(self._loop):
                raise RuntimeError("Cannot close BLE event loop with pending tasks")
            self._loop.close()
            self._loop = None

    def _handle_disconnected(self, client: Any) -> None:
        if client is not self._client:
            return
        self._connected = False
        self._transport.connection_lost()

    def _handle_notification(self, _sender: Any, data: Any) -> None:
        self._transport.handle_notification(bytes(data), source=_sender)


class _BleakBleAdapter(_BleBluetoothAdapter):
    """Bluetooth Low Energy adapter using bleak for GATT writes."""

    def __init__(self) -> None:
        self._device_cache: Dict[str, Any] = {}

    def scan_blocking(self, timeout: float) -> List[DeviceInfo]:
        try:
            from bleak import BleakScanner
        except ImportError as exc:
            raise _missing_bleak_error() from exc

        async def scan() -> List[DeviceInfo]:
            devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
            results = []
            for device, advertisement in devices.values():
                name = advertisement.local_name or device.name or ""
                if not IS_MACOS:
                    self._device_cache[device.address.upper()] = device
                results.append(
                    DeviceInfo(
                        name=name,
                        address=device.address,
                        paired=None,
                        transport=DeviceTransport.BLE,
                        manufacturer_data=tuple(
                            company.to_bytes(2, "little") + bytes(value)
                            for company, value in advertisement.manufacturer_data.items()
                        ),
                    )
                )
            return results

        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                devices = loop.run_until_complete(scan())
            finally:
                loop.close()
        except Exception as exc:
            raise RuntimeError(f"BLE scan failed: {exc}") from exc

        return devices

    def create_socket(
        self,
        pairing_hint: Optional[bool] = None,
        ble_profile: BleTransportProfile | None = None,
        reporter: reporting.Reporter = reporting.DUMMY_REPORTER,
        ble_mtu_request: Optional[int] = None,
    ) -> SocketLike:
        return _BleakSocket(
            pairing_hint=pairing_hint,
            ble_profile=ble_profile,
            reporter=reporter,
            device_cache=self._device_cache,
            ble_mtu_request=ble_mtu_request,
        )

    def ensure_paired(self, address: str, pairing_hint: Optional[bool] = None) -> None:
        return None
