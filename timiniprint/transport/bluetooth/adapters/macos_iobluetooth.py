from __future__ import annotations

import importlib
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from ..constants import SPP_UUID
from ..types import DeviceInfo, DeviceTransport

_SPP_UUID_16 = 0x1101
_RUN_LOOP_POLL_SEC = 0.01
_CLOSE_TIMEOUT_SEC = 2.0
_EARLY_RECEIVE_LIMIT = 65536


def _missing_iobluetooth_message() -> str:
    return (
        "Classic Bluetooth on macOS requires PyObjC IOBluetooth bindings. "
        "Install the checkout with: python -m pip install ."
    )


def _iobluetooth_imports():
    try:
        objc = importlib.import_module("objc")
        iobluetooth = importlib.import_module("IOBluetooth")
    except Exception as exc:
        raise RuntimeError(_missing_iobluetooth_message()) from exc
    return objc, iobluetooth


def _normalize_address(value: str) -> str:
    text = value.strip().replace("-", ":").upper()
    parts = text.split(":")
    if len(parts) != 6:
        return text
    normalized_parts = []
    for part in parts:
        if not part:
            return text
        normalized_parts.append(part.zfill(2)[-2:])
    return ":".join(normalized_parts)


def _status_ok(status) -> bool:
    if status is None:
        return True
    if isinstance(status, bool):
        return status
    if isinstance(status, int):
        return status == 0
    return False


def _extract_status(result):
    if isinstance(result, tuple) and result:
        head = result[0]
        if head is None or isinstance(head, (int, bool)):
            return head
        return None
    if result is None or isinstance(result, (int, bool)):
        return result
    return None


def _extract_channel(result):
    if hasattr(result, "writeSync_length_"):
        return result
    if not isinstance(result, tuple):
        return None
    tail = result[1:] if result and isinstance(result[0], (type(None), int, bool)) else result
    for item in tail:
        if hasattr(item, "writeSync_length_"):
            return item
    return None


def _device_name(device) -> str:
    try:
        name = device.nameOrAddress()
    except Exception:
        name = ""
    if name is None:
        return ""
    return str(name)


def _device_address(device) -> str:
    try:
        address = device.addressString()
    except Exception:
        address = ""
    if address is None:
        return ""
    return _normalize_address(str(address))


def _device_is_paired(device) -> bool:
    try:
        return bool(device.isPaired())
    except Exception:
        return False


def _device_to_info(device) -> Optional[DeviceInfo]:
    address = _device_address(device)
    if not address:
        return None
    return DeviceInfo(
        name=_device_name(device),
        address=address,
        paired=_device_is_paired(device),
        transport=DeviceTransport.CLASSIC,
    )


def _wait_until_not_running(inquiry, timeout: float) -> None:
    deadline = time.monotonic() + max(1.0, timeout + 0.5)
    while time.monotonic() < deadline:
        try:
            if not bool(inquiry.isInquiryRunning()):
                return
        except Exception:
            return
        time.sleep(0.05)


def _scan_inquiry_raw(timeout: float) -> List[object]:
    _, iobluetooth = _iobluetooth_imports()
    inquiry = iobluetooth.IOBluetoothDeviceInquiry.inquiryWithDelegate_(None)
    if inquiry is None:
        raise RuntimeError("Unable to create IOBluetooth inquiry object")

    inquiry.setInquiryLength_(max(1, int(round(timeout))))
    inquiry.setUpdateNewDeviceNames_(True)

    status = inquiry.start()
    if not _status_ok(status):
        raise RuntimeError(f"IOBluetooth inquiry start failed (status: {status})")

    _wait_until_not_running(inquiry, timeout)

    try:
        inquiry.stop()
    except Exception:
        pass

    devices = inquiry.foundDevices()
    if devices is None:
        return []
    return list(devices)


def _scan_paired_raw() -> List[object]:
    _, iobluetooth = _iobluetooth_imports()
    devices = iobluetooth.IOBluetoothDevice.pairedDevices()
    if devices is None:
        return []
    return list(devices)


def _device_by_address(address: str):
    normalized = _normalize_address(address)
    _, iobluetooth = _iobluetooth_imports()
    device = iobluetooth.IOBluetoothDevice.deviceWithAddressString_(normalized)
    if device:
        return device
    return iobluetooth.IOBluetoothDevice.deviceWithAddressString_(normalized.replace(":", "-"))


def _find_device_in_list(devices: Iterable[object], address: str):
    target = _normalize_address(address)
    for device in devices:
        if _device_address(device) == target:
            return device
    return None


def _build_spp_uuid():
    _, iobluetooth = _iobluetooth_imports()
    uuid = iobluetooth.IOBluetoothSDPUUID.uuid16_(_SPP_UUID_16)
    if uuid is None:
        raise RuntimeError(f"Failed to build SPP UUID object for {SPP_UUID}")
    return uuid


def _extract_channel_id(result) -> Optional[int]:
    if isinstance(result, int):
        return result if result > 0 else None
    if not isinstance(result, tuple):
        return None

    status = _extract_status(result)
    if not _status_ok(status):
        return None

    for item in result[1:]:
        if isinstance(item, int) and item > 0:
            return item
    return None


def _service_channel_id(service) -> Optional[int]:
    try:
        result = service.getRFCOMMChannelID_(None)
    except Exception:
        return None
    return _extract_channel_id(result)


def _resolve_rfcomm_channels_via_services(device) -> List[int]:
    try:
        services = device.services()
    except Exception:
        services = None
    if services is None:
        return []

    channels: List[int] = []
    for service in list(services):
        channel_id = _service_channel_id(service)
        if channel_id is not None and channel_id not in channels:
            channels.append(channel_id)
    return channels


def _find_spp_channels(device) -> List[int]:
    uuid = _build_spp_uuid()
    channels: List[int] = []

    service = device.getServiceRecordForUUID_(uuid)
    if service:
        channel_id = _service_channel_id(service)
        if channel_id is not None and channel_id not in channels:
            channels.append(channel_id)

    # If SPP record is not cached yet, refresh SDP once and retry.
    status = device.performSDPQuery_(None)
    if _status_ok(status):
        service = device.getServiceRecordForUUID_(uuid)
        if service:
            channel_id = _service_channel_id(service)
            if channel_id is not None and channel_id not in channels:
                channels.append(channel_id)

    for channel_id in _resolve_rfcomm_channels_via_services(device):
        if channel_id not in channels:
            channels.append(channel_id)
    return channels


def _attempt_pair_with_device_pair(device) -> bool:
    if _device_is_paired(device):
        return True

    _, iobluetooth = _iobluetooth_imports()
    pair = iobluetooth.IOBluetoothDevicePair.pairWithDevice_(device)
    if pair is None:
        raise RuntimeError("IOBluetoothDevicePair returned no pairing object")

    status = pair.start()
    if not _status_ok(status):
        raise RuntimeError(f"IOBluetooth pairing failed to start (status: {status})")

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if _device_is_paired(device):
            return True
        time.sleep(0.1)
    return _device_is_paired(device)


def _rfcomm_write(channel, data: bytes) -> None:
    payload = bytearray(data)
    result = channel.writeSync_length_(payload, len(payload))
    status = _extract_status(result)
    if not _status_ok(status):
        raise RuntimeError(f"RFCOMM write failed (status: {status})")


def _rfcomm_close(channel) -> None:
    status = channel.closeChannel()
    if not _status_ok(status):
        raise RuntimeError(f"RFCOMM close failed (status: {status})")


def _close_device_connection(device) -> None:
    status = device.closeConnection()
    if not _status_ok(status):
        raise RuntimeError(f"Bluetooth device close failed (status: {status})")


_rfcomm_delegate_class = None
_delegate_class_lock = threading.Lock()


def _new_rfcomm_delegate(on_data, on_error):
    # Importing IOBluetooth installs the pointer/length metadata for this
    # informal protocol. Copy its borrowed byte buffer inside the callback.
    global _rfcomm_delegate_class
    with _delegate_class_lock:
        if _rfcomm_delegate_class is None:
            _, iobluetooth = _iobluetooth_imports()

            class TiMiniRFCOMMDelegate(iobluetooth.NSObject):
                def rfcommChannelData_data_length_(self, channel, data, length):
                    try:
                        self.on_data(bytes(data[:length]))
                    except Exception as exc:
                        self.on_error(exc)

                def rfcommChannelClosed_(self, channel):
                    self.on_error(ConnectionError("Bluetooth RFCOMM peer closed the channel"))

            _rfcomm_delegate_class = TiMiniRFCOMMDelegate
    delegate = _rfcomm_delegate_class.alloc().init()
    delegate.on_data = on_data
    delegate.on_error = on_error
    return delegate


def _poll_rfcomm_run_loop() -> None:
    from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode

    CFRunLoopRunInMode(kCFRunLoopDefaultMode, _RUN_LOOP_POLL_SEC, True)


@dataclass(eq=False, repr=False)
class _MacRfcommSession:
    """One native channel lifetime, confined to its socket's owner thread.

    A delegate belongs to this object, never to a replacement session. Retain
    partial close progress until every native resource has been released.
    """

    device: Any
    channel: Any = None
    delegate: Any = None
    channel_closed: bool = False
    closing: bool = False
    failure: Exception | None = None
    early_data: bytearray = field(default_factory=bytearray)
    on_data: Callable[[bytes], None] | None = None
    on_error: Callable[[Exception], None] | None = None

    def _accepts_callbacks(self) -> bool:
        return (self.device is not None and not self.channel_closed
                and not self.closing and self.failure is None)

    def receive(self, data: bytes) -> None:
        if not self._accepts_callbacks():
            return
        if self.on_data is not None:
            self.on_data(data)
        elif len(self.early_data) + len(data) <= _EARLY_RECEIVE_LIMIT:
            self.early_data.extend(data)
        else:
            self.fail(BufferError("RFCOMM receive buffer overflow before receiver attachment"))

    def fail(self, error: Exception) -> None:
        if not self._accepts_callbacks():
            return
        self.failure = error
        if self.on_error is not None:
            self.on_error(error)

    def require_channel(self) -> None:
        if self.channel is None or self.channel_closed:
            raise RuntimeError("Not connected to a Bluetooth RFCOMM channel")

    def check_connection(self) -> None:
        if self.failure is not None:
            raise self.failure
        self.require_channel()

    def start_receive(self, on_data, on_error) -> None:
        self.require_channel()
        if self.on_data is not None:
            raise RuntimeError("RFCOMM receiver already installed")
        self.on_data, self.on_error = on_data, on_error
        if self.early_data:
            pending = bytes(self.early_data)
            self.early_data.clear()
            on_data(pending)
        if self.failure is not None:
            on_error(self.failure)

    def stop_receive(self) -> None:
        # Detach the logical observer, not physical channel monitoring.
        self.on_data = self.on_error = None

    def close(self) -> None:
        self.closing = True
        try:
            if self.channel is not None:
                if not self.channel_closed:
                    _rfcomm_close(self.channel)
                    self.channel_closed = True
                status = self.channel.setDelegate_(None)
                if not _status_ok(status):
                    raise RuntimeError(f"RFCOMM delegate removal failed (status: {status})")
                self.channel = None
            if self.device is not None:
                _close_device_connection(self.device)
                self.device = None
            self.delegate = None
            self.stop_receive()
            self.early_data.clear()
        finally:
            self.closing = False


class _MacClassicSocket:
    def __init__(self, backend: "_MacClassicBackend") -> None:
        self._backend = backend
        self._timeout: Optional[float] = None
        self._session: _MacRfcommSession | None = None
        self._thread = None
        self._commands = queue.Queue()
        self._stopping = threading.Event()
        self._worker_error = None
        self._connect_cancel_event: threading.Event | None = None

    def _start_thread(self) -> None:
        self._commands = queue.Queue()
        self._stopping.clear()
        self._worker_error = None
        self._thread = threading.Thread(target=self._worker, name="timiniprint-macos-spp", daemon=True)
        self._thread.start()

    def _worker(self) -> None:
        try:
            objc, _ = _iobluetooth_imports()
            while not self._stopping.is_set():
                with objc.autorelease_pool():
                    try:
                        operation, future, cleanup = self._commands.get(timeout=_RUN_LOOP_POLL_SEC)
                    except queue.Empty:
                        pass
                    else:
                        try:
                            if self._worker_error is not None and not cleanup:
                                raise RuntimeError("macOS Bluetooth run loop failed") from self._worker_error
                            future.set_result(operation())
                        except BaseException as exc:
                            future.set_exception(exc)
                    if self._worker_error is None:
                        try:
                            # RFCOMM delegates need a live run loop between writes.
                            _poll_rfcomm_run_loop()
                        except Exception as exc:
                            # Keep the native owner alive for cleanup/retry, but
                            # do not accept more device I/O after a loop fault.
                            self._record_worker_error(exc)
        except BaseException as exc:
            self._record_worker_error(exc)

    def _record_worker_error(self, error) -> None:
        self._worker_error = error
        if self._session is not None:
            self._session.fail(error)

    def _run(self, operation, *, cleanup: bool = False):
        if self._thread is None or not self._thread.is_alive():
            raise RuntimeError("macOS Bluetooth run loop is not running")
        if self._worker_error is not None and not cleanup:
            raise RuntimeError("macOS Bluetooth run loop failed") from self._worker_error
        future = Future()
        self._commands.put((operation, future, cleanup))
        while not future.done():
            try:
                return future.result(timeout=0.1)
            except FutureTimeoutError:
                if future.done():
                    raise
                if not self._thread.is_alive():
                    raise RuntimeError("macOS Bluetooth run loop stopped unexpectedly") from self._worker_error
        return future.result()

    def settimeout(self, timeout: float) -> None:
        self._timeout = timeout

    def set_connect_cancel_event(self, event: threading.Event) -> None:
        self._connect_cancel_event = event

    def gettimeout(self) -> Optional[float]:
        return self._timeout

    def connect(self, target) -> None:
        self.close()
        self._start_thread()
        self._run(lambda: self._connect_native(target))

    def _connect_native(self, target) -> None:
        address, channel_id = target
        timeout = self._timeout if self._timeout is not None else 5.0
        deadline = time.monotonic() + timeout
        # Ensure stale channel/device handles never leak across reconnects.
        device = self._backend.get_device(address, allow_discovery=True, timeout=timeout)
        if device is None:
            raise RuntimeError(f"Bluetooth device not found: {address}")
        session = self._session = _MacRfcommSession(device)
        self._check_open_budget(deadline)
        # A channel needs its delegate already at open, not only when a
        # protocol controller later subscribes to the receive stream.
        session.delegate = _new_rfcomm_delegate(session.receive, session.fail)
        result = device.openRFCOMMChannelSync_withChannelID_delegate_(None, int(channel_id), session.delegate)
        # Retain even a failed/late open for owner-thread cleanup.
        session.channel = _extract_channel(result)
        status = _extract_status(result)
        if session.channel is None:
            raise RuntimeError(f"IOBluetooth returned no RFCOMM channel (status: {status})")
        # The synchronous call can return an error while the channel is still
        # opening. Actual readiness, not that status alone, decides success.
        while True:
            self._check_open_budget(deadline, status=status)
            session.check_connection()
            if session.channel.isOpen():
                break
            _poll_rfcomm_run_loop()

    def _check_open_budget(self, deadline: float, *, status=None) -> None:
        if self._connect_cancel_event is not None and self._connect_cancel_event.is_set():
            raise ConnectionAbortedError("macOS RFCOMM connection cancelled")
        if time.monotonic() >= deadline:
            detail = f" (native status: {status})" if status is not None else ""
            raise TimeoutError("macOS RFCOMM channel open exceeded its setup budget" + detail)

    def _require_session(self) -> _MacRfcommSession:
        if self._session is None:
            raise RuntimeError("Not connected to a Bluetooth RFCOMM channel")
        return self._session

    def sendall(self, data: bytes) -> None:
        self._run(lambda: self._send_native(bytes(data)))

    def check_connection(self) -> None:
        self._run(lambda: self._require_session().check_connection())

    def _send_native(self, data: bytes) -> None:
        session = self._require_session()
        session.check_connection()
        _rfcomm_write(session.channel, data)

    def start_receive(self, on_data, on_error) -> None:
        self._run(lambda: self._require_session().start_receive(on_data, on_error))

    def stop_receive(self) -> None:
        if self._thread is not None:
            self._run(self._stop_receive_native, cleanup=True)

    def _stop_receive_native(self) -> None:
        if self._session is not None:
            self._session.stop_receive()

    def close(self) -> None:
        if self._thread is None:
            return
        if not self._thread.is_alive():
            if self._session is not None:
                raise RuntimeError("macOS run loop stopped with live Bluetooth resources") from self._worker_error
            self._thread = None
            return
        self._run(self._close_native, cleanup=True)
        self._stopping.set()
        self._thread.join(timeout=_CLOSE_TIMEOUT_SEC)
        if self._thread.is_alive():
            raise RuntimeError("macOS Bluetooth run loop did not stop")
        self._thread = None

    def _close_native(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None


class _MacClassicBackend:
    def __init__(self) -> None:
        self._devices_by_address: Dict[str, object] = {}

    def _remember_devices(self, devices: Iterable[object]) -> List[DeviceInfo]:
        infos: List[DeviceInfo] = []
        for device in devices:
            info = _device_to_info(device)
            if info is None:
                continue
            infos.append(info)
            self._devices_by_address[info.address] = device
        return infos

    def scan_inquiry(self, timeout: float) -> List[DeviceInfo]:
        inquiry_error = None
        try:
            inquiry_infos = self._remember_devices(_scan_inquiry_raw(timeout))
        except Exception as exc:
            inquiry_infos = []
            inquiry_error = exc

        if inquiry_infos:
            return DeviceInfo.dedupe(inquiry_infos)

        try:
            paired_infos = self._remember_devices(_scan_paired_raw())
        except Exception as exc:
            if inquiry_error is not None:
                raise RuntimeError(f"macOS Classic Bluetooth scan failed: {inquiry_error}") from inquiry_error
            raise RuntimeError(f"macOS Classic Bluetooth scan failed: {exc}") from exc

        if paired_infos:
            return DeviceInfo.dedupe(paired_infos)

        if inquiry_error is not None:
            raise RuntimeError(f"macOS Classic Bluetooth scan failed: {inquiry_error}") from inquiry_error
        return []

    def resolve_rfcomm_channels(self, address: str, *, timeout: Optional[float] = None) -> List[int]:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        if timeout is not None and timeout <= 0:
            raise TimeoutError("macOS SDP setup budget expired")
        # An explicit endpoint must not trigger a new global device inquiry.
        device = self.get_device(address, allow_discovery=timeout is None,
                                 timeout=5.0 if timeout is None else timeout)
        if device is None:
            return []
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("macOS SDP setup budget expired before lookup")
        try:
            channels = _find_spp_channels(device)
        except Exception:
            channels = []
        # Native SDP/channel calls may not support cancellation. Keep ownership
        # until they return; never restart the caller's budget afterwards.
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("macOS SDP lookup exceeded its setup budget")
        return channels

    def pair_device(self, address: str) -> bool:
        device = self.get_device(address, allow_discovery=True, timeout=8.0)
        if device is None:
            raise RuntimeError(f"Bluetooth device not found: {address}")

        if _device_is_paired(device):
            return True

        if _attempt_pair_with_device_pair(device):
            return True

        if _device_is_paired(device):
            return True

        raise RuntimeError(f"Automatic pairing failed for {address}")

    def create_socket(self) -> _MacClassicSocket:
        return _MacClassicSocket(self)

    def get_device(self, address: str, *, allow_discovery: bool, timeout: float):
        normalized = _normalize_address(address)

        cached = self._devices_by_address.get(normalized)
        if cached is not None:
            return cached

        direct = _device_by_address(normalized)
        if direct is not None:
            self._devices_by_address[normalized] = direct
            return direct

        paired = _scan_paired_raw()
        paired_match = _find_device_in_list(paired, normalized)
        if paired_match is not None:
            self._remember_devices(paired)
            return paired_match

        if allow_discovery:
            discovered = _scan_inquiry_raw(timeout)
            discovered_match = _find_device_in_list(discovered, normalized)
            if discovered_match is not None:
                self._remember_devices(discovered)
                return discovered_match

        return None
