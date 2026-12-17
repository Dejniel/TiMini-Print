"""Native setup budgets exercised without IOBluetooth hardware."""
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from timiniprint.transport.bluetooth.adapters import macos_iobluetooth as native
from timiniprint.transport.bluetooth.adapters.macos_adapter import _MacClassicAdapter


class MacClassicSetupTests(unittest.TestCase):
    def test_adapter_forwards_the_remaining_sdp_budget(self):
        adapter = _MacClassicAdapter()
        adapter._backend = SimpleNamespace(resolve_rfcomm_channels=Mock(return_value=[7]))
        self.assertEqual(adapter.resolve_rfcomm_channels("AA", timeout=0.3), [7])
        adapter._backend.resolve_rfcomm_channels.assert_called_once_with("AA", timeout=0.3)

    def test_explicit_sdp_target_does_not_start_a_global_inquiry(self):
        backend = native._MacClassicBackend()
        device = object()
        backend.get_device = Mock(return_value=device)
        with patch.object(native, "_find_spp_channels", return_value=[7]):
            self.assertEqual(backend.resolve_rfcomm_channels("AA", timeout=0.3), [7])
        backend.get_device.assert_called_once_with("AA", allow_discovery=False, timeout=0.3)

    def test_native_sdp_cannot_restart_an_expired_budget(self):
        backend = native._MacClassicBackend()
        backend.get_device = Mock(return_value=object())
        times = iter((10.0, 10.01, 10.31))
        with patch.object(native, "time", SimpleNamespace(monotonic=lambda: next(times))), \
             patch.object(native, "_find_spp_channels", return_value=[7]):
            with self.assertRaisesRegex(TimeoutError, "SDP lookup exceeded"):
                backend.resolve_rfcomm_channels("AA", timeout=0.3)

    def test_native_channel_handle_is_retained_for_cleanup_after_deadline(self):
        channel = Mock()
        device = SimpleNamespace(openRFCOMMChannelSync_withChannelID_delegate_=Mock(return_value=(0, channel)))
        backend = SimpleNamespace(get_device=Mock(return_value=device))
        sock = native._MacClassicSocket(backend)
        sock.settimeout(0.3)
        times = iter((10.0, 10.01, 10.31))
        with patch.object(native, "time", SimpleNamespace(monotonic=lambda: next(times))), \
             patch.object(native, "_new_rfcomm_delegate", return_value=object()):
            with self.assertRaisesRegex(TimeoutError, "channel open exceeded"):
                sock._connect_native(("AA", 7))
        self.assertIs(sock._session.channel, channel)
        self.assertIsNotNone(sock._session.device)


class MacRfcommLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.channel = Mock()
        self.channel.isOpen.return_value = True
        self.channel.closeChannel.return_value = 0
        self.channel.setDelegate_.return_value = 0
        self.device = SimpleNamespace(
            openRFCOMMChannelSync_withChannelID_delegate_=Mock(side_effect=self.open_channel),
            closeConnection=Mock(return_value=0),
        )
        self.sock = native._MacClassicSocket(SimpleNamespace(get_device=lambda *_, **__: self.device))
        self.delegate = SimpleNamespace()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(native, "_new_rfcomm_delegate", side_effect=self.make_delegate))
        # Exercise native operations on this test's owner thread, without macOS.
        stack.enter_context(patch.object(self.sock, "_run", side_effect=lambda operation, **_: operation()))

    def make_delegate(self, on_data, on_error):
        self.delegate.on_data, self.delegate.on_error = on_data, on_error
        return self.delegate

    def open_channel(self, _channel, _channel_id, delegate):
        self.assertIs(delegate, self.delegate)
        return 0, self.channel

    def connect(self):
        self.sock._connect_native(("AA", 7))

    def test_delegate_is_present_at_open_and_stays_across_logical_receivers(self):
        self.connect()
        received = []
        self.delegate.on_data(b"early")
        self.sock.start_receive(received.append, self.fail)
        self.assertEqual(received, [b"early"])
        self.sock._stop_receive_native()
        self.delegate.on_data(b"between")
        self.sock.start_receive(received.append, self.fail)
        self.delegate.on_data(b"live")
        self.assertEqual(received, [b"early", b"between", b"live"])
        self.channel.setDelegate_.assert_not_called()
        self.assertIs(self.sock._session.delegate, self.delegate)
        self.sock._close_native()
        self.channel.setDelegate_.assert_called_once_with(None)
        self.assertIsNone(self.sock._session)

    def test_fragmented_early_rx_is_delivered_once(self):
        def open_with_data(*_):
            self.delegate.on_data(b"A")
            self.delegate.on_data(b"B")
            return 0, self.channel

        self.device.openRFCOMMChannelSync_withChannelID_delegate_.side_effect = open_with_data
        self.connect()
        received = []
        self.sock.start_receive(received.append, self.fail)
        self.assertEqual(received, [b"AB"])
        with self.assertRaisesRegex(RuntimeError, "already installed"):
            self.sock.start_receive(received.append, self.fail)

    def test_early_remote_close_is_latched_without_a_controller(self):
        self.connect()
        failure = ConnectionError("peer closed")
        self.delegate.on_error(failure)
        with self.assertRaisesRegex(ConnectionError, "peer closed"):
            self.sock._send_native(b"must not write")
        errors = []
        self.sock.start_receive(self.fail, errors.append)
        self.assertEqual(errors, [failure])
        self.channel.writeSync_length_.assert_not_called()

    def test_early_rx_overflow_is_explicit_not_silently_truncated(self):
        self.connect()
        self.delegate.on_data(b"x" * (native._EARLY_RECEIVE_LIMIT + 1))
        with self.assertRaisesRegex(BufferError, "overflow"):
            self.sock._send_native(b"must not write")

    def test_delayed_open_accepts_an_error_status_only_after_actual_readiness(self):
        self.channel.isOpen.side_effect = [False, False, True]
        self.device.openRFCOMMChannelSync_withChannelID_delegate_.side_effect = None
        self.device.openRFCOMMChannelSync_withChannelID_delegate_.return_value = (7, self.channel)
        with patch.object(native, "_poll_rfcomm_run_loop") as poll:
            self.connect()
        self.assertEqual(poll.call_count, 2)

    def test_never_opened_channel_is_retained_and_closed_after_deadline(self):
        self.channel.isOpen.return_value = False
        times = iter((10.0, 10.1, 10.2, 15.1))
        with patch.object(native, "time", SimpleNamespace(monotonic=lambda: next(times))), \
             patch.object(native, "_poll_rfcomm_run_loop"):
            with self.assertRaises(TimeoutError):
                self.connect()
        self.assertIs(self.sock._session.channel, self.channel)
        self.sock._close_native()
        self.channel.closeChannel.assert_called_once_with()
        self.device.closeConnection.assert_called_once_with()

    def test_cancelled_open_cannot_accept_late_readiness(self):
        cancelled = threading.Event()
        self.sock.set_connect_cancel_event(cancelled)
        self.channel.isOpen.return_value = False

        def late_open():
            cancelled.set()
            self.channel.isOpen.return_value = True

        with patch.object(native, "_poll_rfcomm_run_loop", side_effect=late_open):
            with self.assertRaisesRegex(ConnectionAbortedError, "cancelled"):
                self.connect()
        self.sock._close_native()
        self.channel.closeChannel.assert_called_once_with()

    def test_remote_close_during_open_is_not_success(self):
        def open_and_close(*_):
            self.delegate.on_error(ConnectionError("peer closed during open"))
            return 0, self.channel

        self.device.openRFCOMMChannelSync_withChannelID_delegate_.side_effect = open_and_close
        with self.assertRaisesRegex(ConnectionError, "during open"):
            self.connect()
        self.assertIs(self.sock._session.channel, self.channel)
        self.sock._close_native()

    def test_open_without_a_channel_still_releases_device_and_delegate(self):
        self.device.openRFCOMMChannelSync_withChannelID_delegate_.side_effect = None
        self.device.openRFCOMMChannelSync_withChannelID_delegate_.return_value = (7, None)
        with self.assertRaisesRegex(RuntimeError, "no RFCOMM channel.*7"):
            self.connect()
        session = self.sock._session
        self.sock._close_native()
        self.device.closeConnection.assert_called_once_with()
        self.assertIsNone(self.sock._session)
        self.delegate.on_data(b"late failed-open data")
        self.delegate.on_error(ConnectionError("late failed-open close"))
        self.assertEqual(session.early_data, b"")
        self.assertIsNone(session.failure)

    def test_cancellation_before_open_does_not_start_native_open(self):
        cancelled = threading.Event()
        cancelled.set()
        self.sock.set_connect_cancel_event(cancelled)
        with self.assertRaises(ConnectionAbortedError):
            self.connect()
        self.device.openRFCOMMChannelSync_withChannelID_delegate_.assert_not_called()
        self.sock._close_native()
        self.device.closeConnection.assert_called_once_with()

    def test_failed_close_retains_delegate_and_handles_for_retry(self):
        self.connect()
        self.channel.closeChannel.return_value = 7
        with self.assertRaisesRegex(RuntimeError, "close failed"):
            self.sock._close_native()
        self.assertIs(self.sock._session.delegate, self.delegate)
        self.assertIs(self.sock._session.channel, self.channel)
        self.channel.setDelegate_.assert_not_called()
        self.channel.closeChannel.return_value = 0
        self.sock._close_native()
        self.assertIsNone(self.sock._session)

    def test_intentional_close_does_not_report_peer_failure(self):
        self.connect()
        errors = []
        self.sock.start_receive(self.fail, errors.append)

        def close_channel():
            self.delegate.on_error(ConnectionError("closed"))
            return 0

        self.channel.closeChannel.side_effect = close_channel
        self.sock._close_native()
        self.assertEqual(errors, [])

    def test_stale_delegate_cannot_deliver_into_closed_or_reopened_channel(self):
        self.connect()
        old_data, old_error = self.delegate.on_data, self.delegate.on_error
        self.sock._close_native()
        old_data(b"after close")
        old_error(ConnectionError("old channel closed"))
        self.connect()
        old_data(b"after reconnect")
        old_error(ConnectionError("old channel closed again"))
        received, errors = [], []
        self.sock.start_receive(received.append, errors.append)
        self.delegate.on_data(b"new channel")
        self.assertEqual(received, [b"new channel"])
        self.assertEqual(errors, [])

    def test_retry_after_delegate_detach_failure_does_not_close_channel_twice(self):
        self.connect()
        self.channel.setDelegate_.side_effect = [7, 0]
        with self.assertRaisesRegex(RuntimeError, "delegate removal failed"):
            self.sock._close_native()
        self.assertIs(self.sock._session.channel, self.channel)
        with self.assertRaisesRegex(RuntimeError, "Not connected"):
            self.sock._send_native(b"must not write")
        with self.assertRaisesRegex(RuntimeError, "Not connected"):
            self.sock.start_receive(self.fail, self.fail)
        self.sock._close_native()
        self.channel.closeChannel.assert_called_once_with()
        self.assertEqual(self.channel.setDelegate_.call_count, 2)
        self.device.closeConnection.assert_called_once_with()

    def test_device_close_retry_keeps_session_without_repeating_channel_cleanup(self):
        self.connect()
        session = self.sock._session
        self.device.closeConnection.side_effect = [OSError("device close failed"), 0]
        with self.assertRaisesRegex(OSError, "device close failed"):
            self.sock._close_native()
        self.assertIs(self.sock._session, session)
        self.assertIsNone(session.channel)
        self.assertIs(session.delegate, self.delegate)
        self.sock._close_native()
        self.assertIsNone(self.sock._session)
        self.channel.closeChannel.assert_called_once_with()
        self.channel.setDelegate_.assert_called_once_with(None)
        self.assertEqual(self.device.closeConnection.call_count, 2)
