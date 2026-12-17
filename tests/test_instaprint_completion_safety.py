"""Failure/cancellation contracts for CTP500's estimated completion policy."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from timiniprint import reporting
from timiniprint.devices import PrinterCatalog
from timiniprint.devices.bluetooth_profiles import BleGattLayout, BleTransportProfile
from timiniprint.printing.connected import ConnectedPrinter
from timiniprint.printing.raster_job import combine_raster_page_jobs
from timiniprint.printing.runtime.base import PreparedPrinter
from timiniprint.printing.runtime.instaprint_core import InstaPrintCoreRuntimeController, drain_seconds
from timiniprint.protocol import ProtocolJob, ProtocolStep
from timiniprint.transport.bluetooth.adapters.bleak_adapter_endpoint_resolver import _BleWriteEndpointResolver
from timiniprint.transport.bluetooth.adapters.bleak_adapter_transport import _BleakTransportSession


class Peer:
    def __init__(self):
        self.events = []
        self.closed = False

    async def send(self, job):
        await self.write(job.payload)

    async def send_standard_payload(self, data):
        await self.write(data)

    async def write(self, data):
        if self.closed:
            raise ConnectionError("transport closed")
        self.events.append(("write", data))

    async def sleep(self, seconds):
        self.events.append(("drain", seconds))

    async def disconnect(self):
        self.closed = True
        self.events.append(("disconnect", None))


@pytest.fixture(scope="module")
def device():
    return PrinterCatalog.load().device_from_model("instaprint_ctp500_coreprint")


def connected(device, peer):
    return ConnectedPrinter(peer, PreparedPrinter(device, InstaPrintCoreRuntimeController(sleep=peer.sleep)))


@pytest.mark.parametrize("steps", [False, True])
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
def test_failed_send_never_starts_a_disconnect_drain(device, steps, failure):
    class FailedPeer(Peer):
        async def write(self, data):
            await super().write(data)
            raise failure()

    async def run():
        peer = FailedPeer()
        printer = connected(device, peer)
        job = ProtocolJob(payload=b"AB", wait_for_completion=True,
            steps=(ProtocolStep.send("A", b"A"), ProtocolStep.send("B", b"B")) if steps else ())
        with pytest.raises(failure):
            await printer.send_job(job)
        await printer.disconnect()
        assert peer.events == [("write", b"A" if steps else b"AB"), ("disconnect", None)]

    asyncio.run(run())


@pytest.mark.parametrize("steps", [False, True])
def test_disconnect_during_write_does_not_consume_tentative_drain(device, steps):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        class BlockedPeer(Peer):
            async def write(self, data):
                await super().write(data)
                entered.set()
                await release.wait()

            async def disconnect(self):
                await super().disconnect()
                release.set()

        peer = BlockedPeer()
        printer = connected(device, peer)
        job = ProtocolJob(payload=b"AB", wait_for_completion=True,
            steps=(ProtocolStep.send("A", b"A"), ProtocolStep.send("B", b"B")) if steps else ())
        sending = asyncio.create_task(printer.send_job(job))
        await entered.wait()
        await asyncio.wait_for(printer.disconnect(), 1)
        with pytest.raises(ConnectionError, match="closing|closed"):
            await sending
        assert peer.events == [("write", b"A" if steps else b"AB"), ("disconnect", None)]
        with pytest.raises(ConnectionError, match="closing"):
            await printer.send_job(job)

    asyncio.run(run())


@pytest.mark.parametrize("end", ["cancel", "disconnect"])
def test_interrupted_final_drain_is_not_restarted_or_reported_successful(device, end):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        class DrainingPeer(Peer):
            async def sleep(self, seconds):
                await super().sleep(seconds)
                entered.set()
                await release.wait()

            async def disconnect(self):
                await super().disconnect()
                release.set()

        peer = DrainingPeer()
        printer = connected(device, peer)
        sending = asyncio.create_task(printer.send_job(ProtocolJob(payload=b"AB", wait_for_completion=True)))
        await entered.wait()
        if end == "cancel":
            sending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sending
            await printer.disconnect()
        else:
            await asyncio.wait_for(printer.disconnect(), 1)
            with pytest.raises(ConnectionError, match="closing"):
                await sending
        assert peer.events == [("write", b"AB"), ("drain", drain_seconds(2)), ("disconnect", None)]

    asyncio.run(run())


def test_overlapping_job_is_rejected_without_corrupting_the_active_scope(device):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        class BlockedPeer(Peer):
            async def write(self, data):
                await super().write(data)
                entered.set()
                await release.wait()

        peer = BlockedPeer()
        printer = connected(device, peer)
        sending = asyncio.create_task(printer.send_job(ProtocolJob(payload=b"first", wait_for_completion=True)))
        await entered.wait()
        try:
            with pytest.raises(RuntimeError, match="already active"):
                await printer.send_job(ProtocolJob(payload=b"must not write", wait_for_completion=True))
        finally:
            release.set()
        await sending
        await printer.disconnect()
        assert peer.events == [("write", b"first"), ("drain", drain_seconds(5)), ("disconnect", None)]

    asyncio.run(run())


@pytest.mark.parametrize("pages", [1, 2, 3])
def test_combined_pages_preserve_payload_and_drain_once(device, pages):
    async def run():
        peer = Peer()
        printer = connected(device, peer)
        parts = [ProtocolJob(payload=bytes([65 + index]), wait_for_completion=True) for index in range(pages)]
        await printer.send_job(combine_raster_page_jobs(parts))
        await printer.disconnect()
        assert peer.events == [("write", b"".join(part.payload for part in parts)),
                               ("drain", drain_seconds(pages)), ("disconnect", None)]

    asyncio.run(run())


@pytest.mark.parametrize("notifications,loss_phase", [
    (False, "during_sleep"), (False, "before_wait"), (True, "before_wait"),
    (True, "during_wait"), (False, None), (True, None),
])
def test_real_ble_health_does_not_depend_on_notifications(device, notifications, loss_phase):
    async def run():
        profile = BleTransportProfile(gatt_layouts=(
            BleGattLayout("service", "writer", "reader" if notifications else ""),
        ), standard_write_delay_ms=0)
        writer = SimpleNamespace(uuid="writer", properties=["write-without-response"])
        reader = SimpleNamespace(uuid="reader", properties=["notify"])
        service = SimpleNamespace(uuid="service", characteristics=[writer, reader] if notifications else [writer])
        transport = _BleakTransportSession(profile, _BleWriteEndpointResolver(), reporting.DUMMY_REPORTER)
        transport.configure_endpoints([service])
        client = SimpleNamespace(write_gatt_char=AsyncMock(), start_notify=AsyncMock())
        await transport.start_notify_if_available(client, lambda *_: None)
        await transport.initialize_connection(client, mtu_size=180, timeout=1)

        class BlePeer(Peer):
            async def write(self, data):
                await transport.send(client, data, mtu_size=180, timeout=1)
                await super().write(data)
                if loss_phase == "before_wait":
                    transport.connection_lost()

            def can_wait_for_reply(self):
                return transport.can_wait_for_notification()

            async def check_connection(self):
                await transport.check_connection()

            async def wait_for_reply(self, label, match, *, timeout, required):
                assert not required and not match(b"arbitrary printer reply")
                if loss_phase == "during_wait":
                    asyncio.get_running_loop().call_soon(transport.connection_lost)
                return await transport.wait_for_notification(label, match, timeout=timeout, required=required)

            async def sleep(self, seconds):
                await super().sleep(seconds)
                if loss_phase == "during_sleep":
                    transport.connection_lost()

        peer = BlePeer()
        printer = connected(device, peer)
        job = ProtocolJob(payload=b"AB", wait_for_completion=True)
        if loss_phase is None:
            await printer.send_job(job)
        else:
            with pytest.raises(ConnectionError, match="BLE connection was lost") as caught:
                await printer.send_job(job)
            with pytest.raises(ConnectionError) as original:
                await transport.check_connection()
            assert caught.value is original.value
        await printer.disconnect()
        assert client.write_gatt_char.await_count == 1
        assert client.write_gatt_char.await_args.args[1] == b"AB"

    asyncio.run(run())
