import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from timiniprint import reporting
from timiniprint.devices import BluetoothTarget, PrinterCatalog
from timiniprint.devices.bluetooth_policy import bluetooth_connection_plan
from timiniprint.devices.device import BluetoothEndpoint, BluetoothEndpointTransport
from timiniprint.transport.bluetooth.backend import SppBackend
from timiniprint.transport.bluetooth.connector import BleakBluetoothConnector
from timiniprint.transport.bluetooth.types import DeviceInfo, DeviceTransport


@pytest.fixture(scope="module")
def catalog():
    return PrinterCatalog.load()


def _device(catalog, classic_paired, ble_paired, prefer_spp, *, candidate=False):
    address = "AA:BB:CC:DD:EE:01"
    classic = BluetoothEndpoint("", address, classic_paired, BluetoothEndpointTransport.CLASSIC)
    ble = BluetoothEndpoint("MXW01", address, ble_paired, BluetoothEndpointTransport.BLE)
    target = BluetoothTarget(classic, None if candidate else ble, address, "[classic+ble]",
                             ble_candidate=ble if candidate else None)
    device = catalog.device_from_profile("v5x", transport_target=target)
    return replace(device, profile=replace(device.profile, use_spp=prefer_spp))


class _RecordingAdapter:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.pair_requests = []
        self.socket_requests = []

    def ensure_paired(self, address, pairing_hint=None):
        self.pair_requests.append(pairing_hint)

    def resolve_rfcomm_channels(self, address):
        return [1]

    def create_socket(self, pairing_hint=None, **kwargs):
        self.socket_requests.append(pairing_hint)
        return SimpleNamespace(
            settimeout=Mock(), close=Mock(),
            connect=Mock(side_effect=ConnectionError("connection failed") if self.fail else None),
        )


@pytest.mark.parametrize("classic_paired", [None, False, True])
@pytest.mark.parametrize("ble_paired", [None, False, True])
@pytest.mark.parametrize("prefer_spp", [False, True])
def test_plan_pairing_hints_belong_to_individual_endpoints(catalog, classic_paired, ble_paired, prefer_spp):
    plan = bluetooth_connection_plan(_device(catalog, classic_paired, ble_paired, prefer_spp))
    expected = [classic_paired is False, ble_paired is False]
    if not prefer_spp:
        expected.reverse()
    assert [attempt.pairing_hint for attempt in plan.attempts] == expected
    assert plan.pairing_hint == any(expected)


@pytest.mark.parametrize("prefer_spp", [False, True])
@pytest.mark.parametrize("classic_paired", [None, False, True])
def test_anonymous_ble_candidate_does_not_inherit_classic_pairing(catalog, prefer_spp, classic_paired):
    plan = bluetooth_connection_plan(_device(catalog, classic_paired, None, prefer_spp, candidate=True))
    assert len(plan.attempts) == 2
    ble = next(attempt for attempt in plan.attempts if attempt.endpoint.transport is BluetoothEndpointTransport.BLE)
    assert ble.pairing_hint is False


@pytest.mark.parametrize("classic_paired", [None, False, True])
@pytest.mark.parametrize("ble_paired", [None, False, True])
@pytest.mark.parametrize("prefer_spp", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_connector_preserves_endpoint_pairing_on_initial_and_fallback_attempts(
    catalog, classic_paired, ble_paired, prefer_spp, fallback,
):
    device = _device(catalog, classic_paired, ble_paired, prefer_spp)
    first = DeviceTransport.CLASSIC if prefer_spp else DeviceTransport.BLE
    adapters = {transport: _RecordingAdapter(fail=fallback and transport is first) for transport in DeviceTransport}
    backend = SppBackend(reporter=reporting.DUMMY_REPORTER)
    with patch("timiniprint.transport.bluetooth.connector.SppBackend", return_value=backend), patch(
        "timiniprint.transport.bluetooth.backend._select_adapter", side_effect=adapters.get,
    ), patch("timiniprint.transport.bluetooth.backend.IS_MACOS", False):
        connection = asyncio.run(BleakBluetoothConnector().connect(device))
        asyncio.run(connection.disconnect())
    for transport, paired in ((DeviceTransport.CLASSIC, classic_paired), (DeviceTransport.BLE, ble_paired)):
        expected = [paired is False] if fallback or transport is first else []
        assert adapters[transport].pair_requests == expected
        assert adapters[transport].socket_requests == expected


@pytest.mark.parametrize("paired", [None, False, True])
@pytest.mark.parametrize("override", [None, False, True])
@pytest.mark.parametrize("transport", list(DeviceTransport))
def test_direct_backend_pairing_uses_explicit_override_before_discovery_state(paired, override, transport):
    backend = SppBackend(reporter=reporting.DUMMY_REPORTER)
    adapter = _RecordingAdapter()
    with patch("timiniprint.transport.bluetooth.backend._select_adapter", return_value=adapter):
        asyncio.run(backend.connect(DeviceInfo("printer", "AA", paired, transport), pairing_hint=override))
        asyncio.run(backend.disconnect())
    expected = paired is False if override is None else override
    assert adapter.pair_requests == [expected]
    assert adapter.socket_requests == [expected]


@pytest.mark.parametrize("override", [False, True])
def test_explicit_override_is_not_reinterpreted_by_sibling_pairing_state(override):
    backend = SppBackend(reporter=reporting.DUMMY_REPORTER)
    classic, ble = _RecordingAdapter(fail=True), _RecordingAdapter()
    with patch("timiniprint.transport.bluetooth.backend._select_adapter",
               side_effect=lambda transport: classic if transport is DeviceTransport.CLASSIC else ble), patch(
        "timiniprint.transport.bluetooth.backend.IS_MACOS", False,
    ):
        asyncio.run(backend.connect_attempts([
            DeviceInfo("printer", "AA", not override, DeviceTransport.CLASSIC),
            DeviceInfo("printer", "AA", None, DeviceTransport.BLE),
        ], pairing_hint=override))
        asyncio.run(backend.disconnect())
    assert classic.pair_requests == ble.pair_requests == [override]
    assert classic.socket_requests == ble.socket_requests == [override]


@pytest.mark.parametrize("new_paired", [None, False, True])
def test_macos_fallback_uses_the_refreshed_endpoint_pairing_state(new_paired):
    backend = SppBackend(reporter=reporting.DUMMY_REPORTER)
    classic, ble = _RecordingAdapter(fail=True), _RecordingAdapter()
    refreshed = DeviceInfo("printer", "NEW", new_paired, DeviceTransport.BLE)
    with patch("timiniprint.transport.bluetooth.backend._select_adapter",
               side_effect=lambda transport: classic if transport is DeviceTransport.CLASSIC else ble), patch(
        "timiniprint.transport.bluetooth.backend.IS_MACOS", True,
    ), patch("timiniprint.transport.bluetooth.backend._refresh_ble_attempt_macos_workaround", return_value=refreshed), patch(
        "timiniprint.transport.bluetooth.backend.time.sleep",
    ):
        asyncio.run(backend.connect_attempts([
            DeviceInfo("printer", "AA", False, DeviceTransport.CLASSIC),
            DeviceInfo("printer", "OLD", True, DeviceTransport.BLE),
        ]))
        asyncio.run(backend.disconnect())
    assert ble.pair_requests == ble.socket_requests == [new_paired is False]
