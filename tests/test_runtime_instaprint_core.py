from __future__ import annotations

import asyncio

import pytest

from timiniprint import reporting
from timiniprint.devices import PrinterCatalog, PrinterDevice
from timiniprint.printing.runtime.factory import runtime_controller_for_device
from timiniprint.printing.runtime.instaprint_core import InstaPrintCoreRuntimeController, drain_seconds
from timiniprint.printing.runtime.prepare import prepare_connection_runtime
from timiniprint.printing.runtime.session import RuntimeConnectionSession
from timiniprint.printing.send import send_prepared_job
from timiniprint.protocol import ProtocolJob, ProtocolStep


@pytest.fixture(scope="module")
def device() -> PrinterDevice:
    return PrinterCatalog.load().device_from_model("instaprint_ctp500_coreprint")


class Connection:
    def __init__(self, events: list[tuple[str, object]], *, steps_available: bool = True) -> None:
        self.events = events
        if not steps_available:
            self.send_standard_payload = None

    async def attach_runtime_controller(self, controller: object, *, timeout: float) -> None:
        pass

    async def send(self, job: ProtocolJob) -> None:
        self.events.append(("write", job.payload))

    async def send_standard_payload(self, payload: bytes) -> None:
        self.events.append(("write", payload))


def _send_all(device: PrinterDevice, jobs: list[ProtocolJob], *, steps_available: bool = True) -> list[tuple[str, object]]:
    events: list[tuple[str, object]] = []

    async def sleep(seconds: float) -> None:
        events.append(("sleep", seconds))

    async def run() -> None:
        connection = Connection(events, steps_available=steps_available)
        controller = InstaPrintCoreRuntimeController(sleep=sleep)
        prepared = await prepare_connection_runtime(device, connection, controller=controller)
        for job in jobs:
            await send_prepared_job(prepared, connection, job)

    asyncio.run(run())
    return events


def test_factory_selects_instaprint_core_controller(device: PrinterDevice) -> None:
    assert isinstance(runtime_controller_for_device(device), InstaPrintCoreRuntimeController)


@pytest.mark.parametrize("pending,expected", [
    (0, 0.0),
    (4818, 4818 / 2048 + 1.0),
    (12 * 1024, 7.0),
    (38418, 7.0),
])
def test_drain_covers_pending_bytes_up_to_the_printer_buffer(pending: int, expected: float) -> None:
    assert drain_seconds(pending) == pytest.approx(expected)


@pytest.mark.parametrize("steps", [False, True])
@pytest.mark.parametrize("steps_available", [False, True])
def test_final_job_holds_the_link_after_every_send_path(device: PrinterDevice, steps: bool, steps_available: bool) -> None:
    job = ProtocolJob(
        payload=b"AB",
        wait_for_completion=True,
        steps=(ProtocolStep.send("A", b"A"), ProtocolStep.send("B", b"B")) if steps else (),
    )
    events = _send_all(device, [job], steps_available=steps_available)
    writes = [("write", b"A"), ("write", b"B")] if steps and steps_available else [("write", b"AB")]
    assert events == [*writes, ("sleep", drain_seconds(2))]


def test_intermediate_pages_do_not_wait_but_count_toward_the_final_drain(device: PrinterDevice) -> None:
    events = _send_all(device, [
        ProtocolJob(payload=b"x" * 3000),
        ProtocolJob(payload=b"y" * 2000, wait_for_completion=True),
    ])
    assert [kind for kind, _ in events] == ["write", "write", "sleep"]
    assert events[-1] == ("sleep", drain_seconds(5000))


def test_drained_bytes_are_not_waited_for_again(device: PrinterDevice) -> None:
    events = _send_all(device, [
        ProtocolJob(payload=b"x" * 3000, wait_for_completion=True),
        ProtocolJob(payload=b"y" * 100, wait_for_completion=True),
    ])
    sleeps = [seconds for kind, seconds in events if kind == "sleep"]
    assert sleeps == [drain_seconds(3000), drain_seconds(100)]


def _send_then_disconnect(device: PrinterDevice, jobs: list[ProtocolJob]) -> list[tuple[str, object]]:
    events: list[tuple[str, object]] = []

    async def sleep(seconds: float) -> None:
        events.append(("sleep", seconds))

    async def run() -> None:
        connection = Connection(events)
        controller = InstaPrintCoreRuntimeController(sleep=sleep)
        prepared = await prepare_connection_runtime(device, connection, controller=controller)
        for job in jobs:
            await send_prepared_job(prepared, connection, job)
        await controller.before_disconnect(RuntimeConnectionSession(connection, reporter=reporting.DUMMY_REPORTER))
        events.append(("disconnect", None))

    asyncio.run(run())
    return events


def test_disconnect_waits_for_bytes_sent_without_a_completion_wait(device: PrinterDevice) -> None:
    feed = ProtocolJob(payload=b"\n" * 4)
    assert _send_then_disconnect(device, [feed]) == [("write", b"\n" * 4), ("sleep", drain_seconds(4)), ("disconnect", None)]


def test_disconnect_after_a_completed_job_does_not_wait_again(device: PrinterDevice) -> None:
    job = ProtocolJob(payload=b"AB", wait_for_completion=True)
    assert _send_then_disconnect(device, [job]) == [("write", b"AB"), ("sleep", drain_seconds(2)), ("disconnect", None)]
