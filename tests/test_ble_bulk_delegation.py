from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio

import pytest

from timiniprint import reporting
from timiniprint.devices import BluetoothTarget, PrinterCatalog
from timiniprint.devices.bluetooth_profiles import get_ble_transport_profile
from timiniprint.devices.device import BluetoothEndpoint, BluetoothEndpointTransport
from timiniprint.printing.runtime.session import RuntimeConnectionSession
from timiniprint.protocol.family import ProtocolFamily
from timiniprint.transport.bluetooth.adapters.bleak_adapter import _BleakSocket
from timiniprint.transport.bluetooth.adapters.linux_att import _LinuxAttSocket
from timiniprint.transport.bluetooth.backend import SppBackend
from timiniprint.transport.bluetooth.connector import BleakBluetoothConnection
from timiniprint.transport.bluetooth.types import DeviceTransport


@pytest.mark.parametrize("socket_type", [_BleakSocket, _LinuxAttSocket])
@pytest.mark.parametrize("chunk_cap", [None, 384, 480])
@pytest.mark.parametrize("native_limit,expected_limit", [(500, 480), (244, 244), (None, 239)])
def test_bulk_cap_through_runtime_connection_backend_and_ble_adapter(socket_type, chunk_cap, native_limit, expected_limit):
    profile = get_ble_transport_profile(ProtocolFamily.V5X)
    profile = replace(profile, bulk_write=replace(profile.bulk_write, write_delay_ms=0))
    socket = socket_type(ble_profile=profile)
    socket._loop = asyncio.new_event_loop()
    socket._mtu_size = 244
    writer = SimpleNamespace(
        uuid=profile.bulk_write.char_uuid, properties=["write-without-response"],
        max_write_without_response_size=native_limit,
    )
    socket._transport.configure_endpoints([
        SimpleNamespace(uuid=profile.preferred_service_uuid, characteristics=[writer]),
    ])
    client = socket._client = SimpleNamespace(write_gatt_char=AsyncMock(), is_connected=True)
    socket._connected = True
    backend = SppBackend()
    backend._sock, backend._connected, backend._transport = socket, True, DeviceTransport.BLE
    endpoint = BluetoothEndpoint("MXW01", "test", transport=BluetoothEndpointTransport.BLE)
    device = PrinterCatalog.load().detect_device("MXW01").with_transport_target(
        BluetoothTarget(None, endpoint, "test", "[ble]"),
    )
    connection = BleakBluetoothConnection(backend, device, reporting.DUMMY_REPORTER)
    session = RuntimeConnectionSession(connection, reporter=reporting.DUMMY_REPORTER)
    payload = bytes(range(256)) * 4
    try:
        assert asyncio.run(session.send_bulk_payload(payload, chunk_cap=chunk_cap, timeout=.2))
        chunks = [call.args[1] for call in client.write_gatt_char.await_args_list]
        limit = min(expected_limit, chunk_cap or 480)
        assert [len(chunk) for chunk in chunks] == [min(limit, len(payload) - offset) for offset in range(0, len(payload), limit)]
        assert b"".join(chunks) == payload
    finally:
        socket._loop.close()
