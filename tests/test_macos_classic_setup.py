"""Native setup budgets exercised without IOBluetooth hardware."""
from __future__ import annotations

import unittest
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
        backend = SimpleNamespace(get_device=Mock(return_value=object()))
        sock = native._MacClassicSocket(backend)
        sock.settimeout(0.3)
        channel = object()
        times = iter((10.0, 10.01, 10.31))
        with patch.object(native, "time", SimpleNamespace(monotonic=lambda: next(times))), \
             patch.object(native, "_open_rfcomm_channel", return_value=channel):
            with self.assertRaisesRegex(TimeoutError, "channel open exceeded"):
                sock._connect_native(("AA", 7))
        self.assertIs(sock._channel, channel)
        self.assertIsNotNone(sock._device)


class _FakeChannel:
    def __init__(self, open_after_polls: int | None = 0) -> None:
        self.delegates: list[object] = []
        self._remaining = open_after_polls

    def isOpen(self) -> bool:
        return self._remaining == 0

    def poll(self) -> None:
        if self._remaining:
            self._remaining -= 1

    def setDelegate_(self, delegate: object) -> int:
        self.delegates.append(delegate)
        return 0

    def writeSync_length_(self, data: bytearray, length: int) -> int:
        return 0


class MacRfcommOpenTests(unittest.TestCase):
    K_IO_RETURN_ERROR = -536870212

    def _open(self, status: int, channel: _FakeChannel, budget: float = 1.0) -> tuple[object, list[tuple]]:
        calls: list[tuple] = []

        def open_sync(*args: object) -> tuple[int, _FakeChannel]:
            calls.append(args)
            return status, channel

        device = SimpleNamespace(openRFCOMMChannelSync_withChannelID_delegate_=open_sync)
        with patch.object(native, "_new_rfcomm_delegate", return_value="delegate"), \
             patch.object(native, "_poll_rfcomm_run_loop", side_effect=channel.poll):
            opened = native._open_rfcomm_channel(device, 1, native.time.monotonic() + budget)
        return opened, calls

    def test_channel_is_opened_with_a_delegate_then_left_without_one(self):
        channel = _FakeChannel()
        opened, calls = self._open(0, channel)
        self.assertIs(opened, channel)
        self.assertEqual(calls, [(None, 1, "delegate")])
        self.assertEqual(channel.delegates, [None])

    def test_error_status_waits_for_channel_to_finish_opening(self):
        channel = _FakeChannel(open_after_polls=3)
        opened, _ = self._open(self.K_IO_RETURN_ERROR, channel)
        self.assertIs(opened, channel)

    def test_error_status_with_channel_that_never_opens_raises(self):
        with self.assertRaisesRegex(RuntimeError, "Failed to open RFCOMM channel 1"):
            self._open(self.K_IO_RETURN_ERROR, _FakeChannel(open_after_polls=None), budget=0.05)
