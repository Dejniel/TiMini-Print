"""Idle transport health is independent of printer replies and never writes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from timiniprint import reporting
from timiniprint.devices import BluetoothEndpoint, BluetoothTarget, PrinterCatalog, SerialTarget
from timiniprint.devices.device import BluetoothEndpointTransport
from timiniprint.devices.bluetooth_profiles import BleGattLayout, BleTransportProfile
from timiniprint.devices.profiles import StreamProfile
from timiniprint.printing.runtime.session import RuntimeConnectionSession
from timiniprint.transport.bluetooth.adapters.bleak_adapter_transport import _BleakTransportSession
from timiniprint.transport.bluetooth.adapters.adapter_fallback import _FallbackSocket
from timiniprint.transport.bluetooth.adapters.bleak_adapter import _BleakSocket
from timiniprint.transport.bluetooth.adapters.bleak_adapter_endpoint_resolver import _BleWriteEndpointResolver
from timiniprint.transport.bluetooth.adapters.linux_att import _LinuxAttSocket
from timiniprint.transport.bluetooth.backend import SppBackend
from timiniprint.transport.bluetooth.connector import BleakBluetoothConnection
from timiniprint.transport.bluetooth.types import DeviceTransport
from timiniprint.transport.serial import SerialConnection


@pytest.mark.parametrize("socket_type", [_BleakSocket, _LinuxAttSocket])
def test_ble_health_through_connection_backend_and_native_owner_loop(socket_type):
    loop = asyncio.new_event_loop()
    profile = BleTransportProfile(gatt_layouts=(BleGattLayout("service", "writer", ""),))
    sock = socket_type(ble_profile=profile)
    sock._loop = loop
    writer = SimpleNamespace(uuid="writer", properties=["write-without-response"])
    sock._transport.configure_endpoints([SimpleNamespace(uuid="service", characteristics=[writer])])
    client = sock._client = SimpleNamespace(write_gatt_char=AsyncMock())
    sock._connected = True
    backend = SppBackend()
    backend._sock, backend._connected, backend._transport = sock, True, DeviceTransport.BLE
    endpoint = BluetoothEndpoint("CTP500", "test", transport=BluetoothEndpointTransport.BLE)
    device = PrinterCatalog.load().device_from_model("instaprint_ctp500_coreprint").with_transport_target(
        BluetoothTarget(None, endpoint, "test", "[ble]"),
    )
    connection = BleakBluetoothConnection(backend, device, reporting.DUMMY_REPORTER)
    try:
        loop.run_until_complete(sock._transport.initialize_connection(client, mtu_size=180, timeout=1))
        asyncio.run(connection.check_connection())
        assert not sock.can_wait_for_notification()
        if socket_type is _BleakSocket:
            loop.call_soon(sock._handle_disconnected, client)
        else:
            loop.call_soon(sock._transport.connection_lost)
        with pytest.raises(ConnectionError, match="BLE connection was lost") as caught:
            asyncio.run(connection.check_connection())
        with pytest.raises(ConnectionError) as original:
            loop.run_until_complete(sock._transport.check_connection())
        assert caught.value is original.value
        client.write_gatt_char.assert_not_awaited()
    finally:
        loop.close()


def test_uninitialized_ble_session_is_not_healthy():
    with pytest.raises(ConnectionError, match="not initialized"):
        asyncio.run(_BleakTransportSession(
            BleTransportProfile(), _BleWriteEndpointResolver(), reporting.DUMMY_REPORTER,
        ).check_connection())


@pytest.mark.parametrize("socket_type", [_BleakSocket, _LinuxAttSocket])
def test_unopened_ble_socket_rejects_check_without_creating_a_coroutine(socket_type):
    with pytest.raises(ConnectionError, match="closed"):
        socket_type().check_connection()


def test_classic_health_keeps_original_stream_failure_and_checks_closed_state():
    async def run():
        backend = SppBackend()
        with pytest.raises(ConnectionError, match="closed"):
            await backend.check_connection()
        check = Mock()
        backend._sock = SimpleNamespace(check_connection=check)
        backend._connected, backend._transport = True, DeviceTransport.CLASSIC
        await backend.check_connection()
        check.assert_called_once_with()
        failure = OSError("native reader failed")
        backend._classic_runtime_session.abort(failure)
        with pytest.raises(OSError) as caught:
            await backend.check_connection()
        assert caught.value is failure

    asyncio.run(run())


def test_serial_health_keeps_original_reader_failure_without_touching_port():
    async def run():
        connection = SerialConnection(SerialTarget("test"), stream=StreamProfile(180, 0))
        with pytest.raises(RuntimeError, match="closed"):
            await connection.check_connection()
        connection._port = port = Mock(spec=[])
        await connection.check_connection()
        failure = OSError("serial reader failed")
        connection._runtime_session.abort(failure)
        with pytest.raises(OSError) as caught:
            await connection.check_connection()
        assert caught.value is failure
        assert port.mock_calls == []

    asyncio.run(run())


@pytest.mark.parametrize("selected", ["primary", "fallback"])
def test_fallback_health_is_checked_on_the_selected_backend(selected):
    primary = SimpleNamespace(check_connection=Mock())
    fallback = SimpleNamespace(check_connection=Mock())
    socket = _FallbackSocket(primary=primary, fallback=fallback, primary_name="primary",
        fallback_name="fallback", reporter=reporting.DUMMY_REPORTER)
    socket._active = primary if selected == "primary" else fallback
    socket.check_connection()
    assert primary.check_connection.call_count == (selected == "primary")
    assert fallback.check_connection.call_count == (selected == "fallback")


def test_minimal_external_connection_does_not_need_a_health_extension():
    connection = SimpleNamespace(send=AsyncMock(), disconnect=AsyncMock())
    session = RuntimeConnectionSession(connection, reporter=reporting.DUMMY_REPORTER)
    asyncio.run(session.check_connection())
    connection.send.assert_not_awaited()
    connection.disconnect.assert_not_awaited()
