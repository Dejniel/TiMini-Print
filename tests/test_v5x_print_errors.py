import asyncio
import unittest
from unittest.mock import patch

from tests.test_runtime_v5x import _Session, _page_payload
from tests import test_bleak_transport_session as ble_tests
from timiniprint.printing import PrinterNotReadyError
from timiniprint.printing.runtime.base import PreparedPrinter
from timiniprint.printing.runtime.v5x import V5XRuntimeController
from timiniprint.printing.send import send_prepared_job
from timiniprint.protocol import PrinterStatusCode, ProtocolJob
from timiniprint.protocol.family import ProtocolFamily
from timiniprint.protocol.packet import make_packet
from timiniprint.protocol.steps import ProtocolStep


def _status(*, group=1, code=9, task=0):
    return make_packet(0xA1, bytes([task, 0, 0, 60, 40, 0, group, code]), ProtocolFamily.V5X)


class _Connection(_Session):
    def __init__(self, controller, *, stage=None, code=9, recover=False):
        super().__init__(controller)
        self.stage, self.code, self.recover = stage, code, recover

    def emit_error(self):
        self.controller.handle_notification(self, _status(code=self.code))
        if self.recover:
            self.controller.handle_notification(self, _status(group=0, code=0))

    def report_warning(self, **kwargs):
        pass

    def set_flow_paused(self, paused, **kwargs):
        pass

    def can_wait_for_notification(self):
        return True

    async def send(self, job):
        self.events.append(("payload", job.payload))
        if self.stage == "payload":
            self.emit_error()

    async def send_control_packet(self, packet, *, timeout=1.0):
        sent = await super().send_control_packet(packet, timeout=timeout)
        if packet[2] == {"start": 0xA9, "finish": 0xAD}.get(self.stage):
            self.emit_error()
        return sent

    async def send_bulk_payload(self, data, *, chunk_cap=None, timeout=1.0):
        for offset in range(0, len(data), 2):
            await self.controller.before_write(self, size=2, timeout=timeout)
            self.events.append(("bulk", data[offset:offset + 2]))
            if self.stage == "bulk":
                self.emit_error()
        return True

    async def wait_for_notification(self, label, match, *, timeout, required):
        if self.stage == "quiet":
            self.emit_error()
            return None
        frame = _status(code=self.code) if self.stage == "completion" else _status(group=0, code=0)
        return frame if match(frame) else None


def _controller():
    controller = V5XRuntimeController()
    controller._COMPLETION_GRACE_S = 0
    return controller


async def _print(controller, connection, *, steps=True, completion=True):
    payload = _page_payload() if steps else b"payload"
    job = ProtocolJob(
        payload=payload, steps=(ProtocolStep.send("page", payload),) if steps else (),
        wait_for_completion=completion,
    )
    with patch("timiniprint.printing.runtime.v5x.start_delay_ms", return_value=0):
        await send_prepared_job(PreparedPrinter(object(), runtime_controller=controller), connection, job)


class V5XPrintErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_reported_idle_error_never_becomes_print_success(self):
        for code, reason in ((1, PrinterStatusCode.PAPER_OUT), (9, PrinterStatusCode.PAPER_OUT),
                             (4, PrinterStatusCode.OVERHEATED), (8, PrinterStatusCode.LOW_BATTERY),
                             (255, PrinterStatusCode.PRINTER_ERROR)):
            for steps in (True, False):
                with self.subTest(code=code, steps=steps):
                    controller = _controller()
                    connection = _Connection(controller, stage="completion", code=code)
                    with self.assertRaises(PrinterNotReadyError) as caught:
                        await _print(controller, connection, steps=steps)
                    self.assertEqual(caught.exception.reasons, (reason,))

    async def test_error_stops_before_more_raster_or_finish_without_replay(self):
        for stage in ("start", "bulk", "finish"):
            for recover in (False, True):
                with self.subTest(stage=stage, recover=recover):
                    controller = _controller()
                    connection = _Connection(controller, stage=stage, recover=recover)
                    with self.assertRaises(PrinterNotReadyError):
                        await _print(controller, connection, completion=False)
                    bulk = [data for kind, data in connection.events if kind == "bulk"]
                    self.assertEqual(len(bulk), {"start": 0, "bulk": 1, "finish": 2}[stage])
                    finishes = [data for kind, data in connection.events if kind == "control" and data[2] == 0xAD]
                    self.assertEqual(len(finishes), int(stage == "finish"))

    async def test_payload_without_completion_still_checks_reported_error(self):
        controller = _controller()
        connection = _Connection(controller, stage="payload", recover=True)
        with self.assertRaises(PrinterNotReadyError):
            await _print(controller, connection, steps=False, completion=False)

    async def test_quiet_and_grace_do_not_hide_reported_error(self):
        controller = _controller()
        with self.assertRaises(PrinterNotReadyError):
            await _print(controller, _Connection(controller, stage="quiet", recover=True))

        controller = _controller()
        controller._COMPLETION_GRACE_S = 0.1
        connection = _Connection(controller, recover=True)

        async def grace(_):
            connection.emit_error()

        with patch("timiniprint.printing.runtime.v5x.asyncio.sleep", side_effect=grace):
            with self.assertRaises(PrinterNotReadyError):
                await _print(controller, connection)

    async def test_metadata_fault_does_not_permanently_block_an_explicit_new_job(self):
        controller = _controller()
        connection = _Connection(controller)
        connection.emit_error()
        await _print(controller, connection)
        self.assertTrue(any(kind == "bulk" for kind, _ in connection.events))
        # A freshly reported identical fault belongs to this new job, even
        # when the diagnostic warning for that signature was already emitted.
        connection.events.clear()
        connection.stage = "start"
        with self.assertRaises(PrinterNotReadyError):
            await _print(controller, connection)
        self.assertFalse(any(kind == "bulk" for kind, _ in connection.events))

    async def test_error_is_scoped_to_job_but_current_device_condition_remains(self):
        controller = _controller()
        connection = _Connection(controller, stage="bulk", recover=True)
        with self.assertRaises(PrinterNotReadyError):
            await _print(controller, connection)
        connection.stage = None
        await _print(controller, connection)

    async def test_unknown_status_group_is_not_invented_as_error(self):
        controller = _controller()
        connection = _Connection(controller)
        controller.handle_notification(connection, _status(group=2))
        await _print(controller, connection)

    async def test_cancellation_releases_job_state_without_finishing(self):
        controller = _controller()
        connection = _Connection(controller)
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            connection.emit_error()
            await asyncio.Future()

        connection.send_bulk_payload = blocked
        task = asyncio.create_task(_print(controller, connection))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(any(kind == "control" and data[2] == 0xAD for kind, data in connection.events))
        self.assertFalse(controller._state.printing)

    async def test_error_wakes_physical_ble_pause_without_writing_any_raster(self):
        session, client = ble_tests.BleakTransportSessionTests()._make_session(ProtocolFamily.V5X)
        writer = ble_tests._Char("0000ae03-0000-1000-8000-00805f9b34fb", ["write-without-response"])
        session.bindings.bulk_write_char = writer
        session.bindings.bulk_write_char_uuid = writer.uuid
        controller = session._runtime_controller
        with self.assertRaises(PrinterNotReadyError) as caught:
            async with controller.job_scope(session, ProtocolJob(payload=b"raster"), timeout=1):
                session.set_flow_paused(True)
                task = asyncio.create_task(session.send_bulk_payload(client, b"raster", mtu_size=500))
                await asyncio.sleep(0.01)
                session.handle_notification(_status())
                await asyncio.wait_for(task, timeout=0.2)
        self.assertEqual(caught.exception.reasons, (PrinterStatusCode.PAPER_OUT,))
        self.assertEqual(client.calls, [])

    async def test_a9_wait_timeout_preserves_the_reported_printer_condition(self):
        class NoAckConnection(_Connection):
            async def send_control_packet_wait_notification(self, *args, **kwargs):
                self.emit_error()
                raise TimeoutError("no A9")

        controller = _controller()
        connection = NoAckConnection(controller)
        with self.assertRaises(PrinterNotReadyError) as caught:
            await _print(controller, connection)
        self.assertEqual(caught.exception.reasons, (PrinterStatusCode.PAPER_OUT,))

    async def test_fault_blocks_all_physical_ble_writers_before_any_bytes_are_sent(self):
        for path in ("bulk", "standard", "control"):
            with self.subTest(path=path):
                session, client = ble_tests.BleakTransportSessionTests()._make_session(ProtocolFamily.V5X)
                writer = ble_tests._Char("writer", ["write-without-response"])
                session.bindings.bulk_write_char = writer
                session.bindings.write_char = writer
                session.bindings.write_selection_strategy = "preferred_uuid"
                session.bindings.write_response_preference = False
                session._client = client
                controller = session._runtime_controller
                with self.assertRaises(PrinterNotReadyError):
                    async with controller.job_scope(session, ProtocolJob(payload=b"raster"), timeout=1):
                        session.handle_notification(_status())
                        if path == "bulk":
                            await session.send_bulk_payload(client, b"raster", mtu_size=500)
                        elif path == "standard":
                            await session.send(client, b"raster", mtu_size=500, timeout=1)
                        else:
                            await session.send_control_packet(b"command")
                self.assertEqual(client.calls, [])

    async def test_background_control_failure_does_not_escape_its_task(self):
        class FaultedConnection(_Connection):
            async def send_control_packet(self, *args, **kwargs):
                raise PrinterNotReadyError("paper out", PrinterStatusCode.PAPER_OUT)

        controller = _controller()
        connection = FaultedConnection(controller)
        with self.assertRaises(PrinterNotReadyError):
            async with controller.job_scope(connection, ProtocolJob(payload=b"raster"), timeout=1):
                connection.emit_error()
                self.assertFalse(await asyncio.create_task(controller._send_command(connection, b"control")))
        self.assertTrue(any("stopped by printer fault" in line for line in connection.debug))
        with self.assertRaises(PrinterNotReadyError):
            await controller._send_command(connection, b"control")
