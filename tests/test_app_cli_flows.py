from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import os
import tempfile
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from tests.helpers import build_capture_reporter, install_crc8_stub

install_crc8_stub()

from timiniprint.app import cli
from timiniprint.devices import BluetoothTarget, PrinterCatalog
from timiniprint.transport.bluetooth import BluetoothScanResult
from timiniprint.transport.bluetooth.types import DeviceInfo, DeviceTransport
from timiniprint.update_check import UpdateCheckResult


class AppCliFlowsTests(unittest.TestCase):
    def _args(self, **kwargs):
        base = dict(
            list_models=False,
            licenses=False,
            scan=False,
            feed=False,
            retract=False,
            serial=None,
            path=None,
            text=None,
            verbose=False,
            bluetooth=None,
            printer_config=None,
            printer_model=None,
            export_printer_config=None,
            debug_row_markers=None,
            force_text_mode=False,
            force_image_mode=False,
            image_mode=None,
            darkness=None,
            text_font=None,
            text_columns=None,
            text_hard_wrap=False,
            trim_side_margins=True,
            trim_top_bottom_margins=True,
            pdf_pages=None,
            page_gap=None,
            paper=None,
        )
        base.update(kwargs)
        return argparse.Namespace(**base)

    def test_main_no_args_returns_2(self) -> None:
        with patch("timiniprint.app.cli.emit_startup_warnings"):
            code = cli.main([])
        self.assertEqual(code, 2)

    def test_main_dispatch_list_models_and_scan(self) -> None:
        args_models = self._args(list_models=True)
        with patch("timiniprint.app.cli.parse_args", return_value=args_models), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ), patch("timiniprint.app.cli.emit_update_warning"
        ), patch("timiniprint.app.cli.list_models", return_value=0) as list_models:
            self.assertEqual(cli.main(["--list-models"]), 0)
        list_models.assert_called_once()

        args2 = self._args(scan=True)
        with patch("timiniprint.app.cli.parse_args", return_value=args2), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ), patch("timiniprint.app.cli.emit_update_warning"
        ), patch("timiniprint.app.cli.scan_devices", return_value=0) as scan_devices:
            self.assertEqual(cli.main(["--scan"]), 0)
        scan_devices.assert_called_once()

    def test_main_displays_licenses_without_startup_checks(self) -> None:
        output = io.StringIO()
        with patch("timiniprint.app.cli.license_text", return_value="all licenses\n"), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ) as warnings, contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--licenses"]), 0)
        warnings.assert_not_called()
        self.assertEqual(output.getvalue(), "all licenses\n")

    def test_license_export_uses_utf8_for_windows_pipes_only(self) -> None:
        for platform_name, terminal, encoding in (
            ("win32", False, "utf-8"),
            ("win32", True, "cp1252"),
            ("linux", False, "cp1252"),
        ):
            with self.subTest(platform=platform_name, terminal=terminal):
                notice = "Copyright ©; café\n"
                if encoding == "utf-8":
                    notice += "Unicode notice: \ufffd 日本語\n"
                with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="\n") as output:
                    with patch.object(sys, "platform", platform_name), patch.object(
                        output, "isatty", return_value=terminal
                    ), patch.object(cli, "license_text", return_value=notice), contextlib.redirect_stdout(output):
                        self.assertEqual(cli.main(["--licenses"]), 0)
                    output.flush()
                    self.assertEqual(output.encoding, encoding)
                    self.assertEqual(output.buffer.getvalue(), notice.encode(encoding))

    def test_windows_licenses_support_redirected_string_stream(self) -> None:
        output = io.StringIO()
        notice = "Unicode notice: \ufffd 日本語\n"
        with patch.object(sys, "platform", "win32"), patch.object(
            cli, "license_text", return_value=notice
        ), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--licenses"]), 0)
        self.assertEqual(output.getvalue(), notice)

    def test_list_models_includes_origin_names(self) -> None:
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            code = cli.list_models()

        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("pocket_printer: ", text)
        self.assertIn("[source: Tiny Print]", text)
        self.assertIn("toprint_tspl_p1: P1 [source: ToPrint]", text)

    def test_scan_lists_ambiguous_supported_source_variants(self) -> None:
        reporter, _sink = build_capture_reporter()
        result = BluetoothScanResult(
            devices=[],
            failures=[],
            raw_endpoints=[
                DeviceInfo(
                    name="P1",
                    address="AA:BB:CC:DD:EE:01",
                    transport=DeviceTransport.CLASSIC,
                )
            ],
        )
        output = io.StringIO()

        with patch(
            "timiniprint.transport.bluetooth.discovery.BluetoothDiscovery.scan_report",
            new=AsyncMock(return_value=result),
        ), contextlib.redirect_stdout(output):
            code = cli.scan_devices(reporter)

        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("model: pocket_printer; source: Tiny Print", text)
        self.assertIn("model: toprint_tspl_p1; source: ToPrint", text)

    def test_emit_update_warning_reports_available_release(self) -> None:
        reporter, sink = build_capture_reporter()

        with patch("timiniprint.app.cli.should_check_for_updates", return_value=True), patch(
            "timiniprint.app.cli.check_for_updates",
            return_value=UpdateCheckResult(
                current_version="0.5",
                latest_version="v0.6",
                release_url="https://example.test/releases/v0.6",
            ),
        ):
            cli.emit_update_warning(reporter)

        self.assertEqual(len(sink.messages), 1)
        self.assertEqual(sink.messages[0].short, "Update available: v0.6")
        self.assertIn("https://example.test/releases/v0.6", sink.messages[0].detail)

    def test_main_conflicting_args_returns_2(self) -> None:
        args = self._args(path="a.pdf", text="txt")
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ):
            self.assertEqual(cli.main(["a.pdf", "--text", "x"]), 2)

    def test_main_accepts_debug_row_markers_with_print_input(self) -> None:
        args = self._args(text="hello", debug_row_markers=10)
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ), patch("timiniprint.app.cli.print_bluetooth", return_value=0) as print_bluetooth:
            self.assertEqual(cli.main(["--debug-row-markers", "10", "--text", "hello"]), 0)
        print_bluetooth.assert_called_once()

    def test_print_cli_input_delegates_text_to_connected_printer(self) -> None:
        connected = types.SimpleNamespace(print_file=AsyncMock(), print_text=AsyncMock())
        args = self._args(text="hello")

        asyncio.run(cli.print_cli_input(connected, args))

        connected.print_text.assert_awaited_once()
        self.assertEqual(connected.print_text.await_args.args[0], "hello")
        connected.print_file.assert_not_awaited()

    def test_create_print_settings_passes_debug_row_markers_to_settings(self) -> None:
        with patch.object(
            cli,
            "PrintSettings",
        ) as settings_cls:
            settings = types.SimpleNamespace(blackening=3)
            settings_cls.return_value = settings
            cli.create_print_settings(
                debug_row_markers_interval=10,
            )

        settings_cls.assert_called_once()
        self.assertEqual(settings_cls.call_args.kwargs["debug_row_markers_interval"], 10)

    def test_print_and_motion_flows_use_connectors(self) -> None:
        args = self._args(path="x.txt", bluetooth="X6H")
        device = MagicMock()
        device.profile.use_spp = True
        device.profile.dev_dpi = 203
        device.profile_key = "x6h"
        device.address = "AA"
        device.transport_badge = "[classic]"
        device.protocol_family = "tiny"
        connected = types.SimpleNamespace(
            print_file=AsyncMock(),
            print_text=AsyncMock(),
            feed=AsyncMock(),
            retract=AsyncMock(),
            disconnect=AsyncMock(),
        )

        with patch("timiniprint.app.cli.PrinterCatalog.load"), patch(
            "timiniprint.app.cli._resolve_bluetooth_device",
            new=AsyncMock(return_value=device),
        ), patch(
            "timiniprint.app.cli.BleakBluetoothConnector"
        ) as connector_cls, patch("timiniprint.app.cli.connect_printer", new=AsyncMock(return_value=connected)) as connect_printer:

            code = cli.print_bluetooth(args, cli._build_cli_reporter(verbose=False))
            self.assertEqual(code, 0)
            connect_printer.assert_awaited_once()
            self.assertIs(connect_printer.await_args.args[0], device)
            self.assertIs(connect_printer.await_args.args[1], connector_cls.return_value)
            connected.print_file.assert_awaited_once()
            self.assertEqual(connected.print_file.await_args.args[0], "x.txt")
            connected.disconnect.assert_awaited_once()

            motion = self._args(feed=True, bluetooth="X6H")
            code = cli.paper_motion_bluetooth(motion, "feed", cli._build_cli_reporter(verbose=False))
            self.assertEqual(code, 0)
            self.assertEqual(connect_printer.await_count, 2)
            connected.feed.assert_awaited_once_with()
            connected.retract.assert_not_awaited()
            self.assertEqual(connected.disconnect.await_count, 2)

    def test_export_printer_config_writes_full_editable_profile_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = f"{tmpdir}/printer.json"
            args = self._args(export_printer_config=("luck_a2", out_path))

            code = cli.export_printer_config(args, cli._build_cli_reporter(verbose=False))

            self.assertEqual(code, 0)
            exported = cli._load_printer_config(out_path)
            self.assertEqual(exported["schema"], "timiniprint/printer-config/v3")
            self.assertEqual(exported["model_key"], "luck_a2")
            self.assertEqual(exported["profile_key"], "luck_a2")
            overrides = exported["profile_overrides"]
            self.assertEqual(overrides["protocol_default"]["type"], "luck_normal")
            self.assertIn("stream", overrides)
            self.assertIn("print_defaults", overrides)
            self.assertIn("energy", overrides["print_defaults"])
            self.assertIn("runtime_overrides", exported)

    def test_export_printer_config_writes_editable_runtime_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = f"{tmpdir}/printer.json"
            args = self._args(export_printer_config=("mx10", out_path))

            code = cli.export_printer_config(args, cli._build_cli_reporter(verbose=False))

            self.assertEqual(code, 0)
            exported = cli._load_printer_config(out_path)
            self.assertEqual(exported["model_key"], "mx10")
            runtime_overrides = exported["runtime_overrides"]
            self.assertEqual(runtime_overrides["control_algorithm"], "mx10")
            self.assertEqual(runtime_overrides["preset_key"], "mx10_mx06")
            self.assertEqual(runtime_overrides["density"]["image"]["middle"], 180)
            self.assertTrue(runtime_overrides["capabilities"]["d2_status"])
            self.assertNotIn("runtime_presets", exported["profile_overrides"])
            self.assertIsNone(exported["profile_overrides"]["print_defaults"]["density"])

    def test_printer_config_json_path_not_found_is_reported_as_missing_file(self) -> None:
        catalog = PrinterCatalog.load()
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = f"{tmpdir}/missing.json"

            with self.assertRaisesRegex(RuntimeError, "Printer config file not found"):
                cli._device_from_printer_config_arg(catalog, missing_path)

    def test_printer_model_key_wins_over_same_named_local_file(self) -> None:
        catalog = PrinterCatalog.load()
        with tempfile.TemporaryDirectory() as tmpdir:
            current_dir = os.getcwd()
            try:
                os.chdir(tmpdir)
                cli._write_printer_config("gt01", catalog.serialize_printer_config(catalog.device_from_profile("x6h")))

                device = cli._device_from_printer_model_arg(catalog, "gt01")
            finally:
                os.chdir(current_dir)

        self.assertEqual(device.profile_key, "gt01")

    def test_printer_config_explicit_relative_path_can_load_same_named_file(self) -> None:
        catalog = PrinterCatalog.load()
        with tempfile.TemporaryDirectory() as tmpdir:
            current_dir = os.getcwd()
            try:
                os.chdir(tmpdir)
                cli._write_printer_config("gt01", catalog.serialize_printer_config(catalog.device_from_profile("x6h")))

                device = cli._device_from_printer_config_arg(catalog, "./gt01")
            finally:
                os.chdir(current_dir)

        self.assertEqual(device.profile_key, "x6h")

    def test_main_rejects_export_printer_config_combined_with_printing(self) -> None:
        args = self._args(export_printer_config=("luck_a2", "printer.json"), path="x.txt")
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ):
            self.assertEqual(
                cli.main(["--export-printer-config", "luck_a2", "printer.json", "x.txt"]),
                2,
            )

    def test_main_rejects_export_printer_config_combined_with_bluetooth(self) -> None:
        args = self._args(export_printer_config=("luck_a2", "printer.json"), bluetooth="X6H")
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ):
            self.assertEqual(
                cli.main(["--export-printer-config", "luck_a2", "printer.json", "--bluetooth", "X6H"]),
                2,
            )

    def test_main_rejects_debug_row_markers_with_motion(self) -> None:
        args = self._args(feed=True, debug_row_markers=10)
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ):
            self.assertEqual(cli.main(["--feed", "--debug-row-markers", "10"]), 2)

    def test_printer_config_with_bluetooth_uses_raw_target_resolution(self) -> None:
        catalog = PrinterCatalog.load()
        printer_config = catalog.serialize_printer_config(catalog.device_from_profile("x6h"))
        endpoint = DeviceInfo(
            name="PPA2L_3F19",
            address="AA:BB:CC:DD:EE:01",
            transport=DeviceTransport.CLASSIC,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            printer_config_path = f"{tmpdir}/device.json"
            cli._write_printer_config(printer_config_path, printer_config)
            args = self._args(printer_config=printer_config_path, bluetooth="PPA2L_3F19")

            with patch(
                "timiniprint.transport.bluetooth.discovery.SppBackend.scan_with_failures",
                AsyncMock(side_effect=[([endpoint], []), ([], [])]),
            ):
                device = asyncio.run(cli._resolve_bluetooth_device(args, catalog))

        self.assertEqual(device.profile_key, "x6h")
        self.assertEqual(device.display_name, "PPA2L_3F19")
        self.assertIsInstance(device.transport_target, BluetoothTarget)
        self.assertEqual(device.address, "AA:BB:CC:DD:EE:01")

    def test_printer_config_without_bluetooth_uses_first_raw_target(self) -> None:
        catalog = PrinterCatalog.load()
        printer_config = catalog.serialize_printer_config(catalog.device_from_profile("x6h"))
        endpoint = DeviceInfo(
            name="Unknown_Printer",
            address="AA:BB:CC:DD:EE:02",
            transport=DeviceTransport.CLASSIC,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            printer_config_path = f"{tmpdir}/device.json"
            cli._write_printer_config(printer_config_path, printer_config)
            args = self._args(printer_config=printer_config_path)

            with patch(
                "timiniprint.transport.bluetooth.discovery.SppBackend.scan_with_failures",
                AsyncMock(side_effect=[([endpoint], []), ([], [])]),
            ):
                device = asyncio.run(cli._resolve_bluetooth_device(args, catalog))

        self.assertEqual(device.profile_key, "x6h")
        self.assertEqual(device.display_name, "Unknown_Printer")
        self.assertIsInstance(device.transport_target, BluetoothTarget)
        self.assertEqual(device.address, "AA:BB:CC:DD:EE:02")

    def test_printer_model_with_bluetooth_uses_raw_target_resolution(self) -> None:
        catalog = PrinterCatalog.load()
        endpoint = DeviceInfo(
            name="PPA2L_3F19",
            address="AA:BB:CC:DD:EE:01",
            transport=DeviceTransport.CLASSIC,
        )
        args = self._args(printer_model="luck_ppa2l", bluetooth="PPA2L_3F19")

        with patch(
            "timiniprint.transport.bluetooth.discovery.SppBackend.scan_with_failures",
            AsyncMock(side_effect=[([endpoint], []), ([], [])]),
        ):
            device = asyncio.run(cli._resolve_bluetooth_device(args, catalog))

        self.assertEqual(device.profile_key, "luck_ppa2l")
        self.assertEqual(device.display_name, "PPA2L_3F19")
        self.assertIsInstance(device.transport_target, BluetoothTarget)
        self.assertEqual(device.address, "AA:BB:CC:DD:EE:01")

    def test_main_rejects_printer_model_with_printer_config(self) -> None:
        args = self._args(path="x.txt", printer_model="gt01", printer_config="printer.json")
        with patch("timiniprint.app.cli.parse_args", return_value=args), patch(
            "timiniprint.app.cli.emit_startup_warnings"
        ):
            self.assertEqual(
                cli.main(["--printer-model", "gt01", "--printer-config", "printer.json", "x.txt"]),
                2,
            )

    def test_debug_resolved_device_includes_runtime_details(self) -> None:
        reporter, sink = build_capture_reporter()
        device = MagicMock()
        device.display_name = "MX10"
        device.address = "AA:BB:CC:DD:EE:59"
        device.transport_badge = "[ble]"
        device.profile_key = "v5g_small_203"
        device.protocol_family.value = "v5g"
        device.protocol_variant = None
        device.runtime_settings = types.SimpleNamespace(
            control_algorithm="mx10",
            preset=types.SimpleNamespace(key="mx10_mx06"),
        )
        device.model_key = "mx10"
        device.origin_ids = ("com.fun.mxw",)
        device.profile.use_spp = False

        cli._debug_resolved_device(reporter, device, action="print")

        detail = sink.messages[-1].detail
        self.assertIn("name=MX10", detail)
        self.assertIn("profile=v5g_small_203", detail)
        self.assertIn("protocol=v5g", detail)
        self.assertIn("runtime=mx10", detail)
        self.assertIn("runtime_preset=mx10_mx06", detail)
        self.assertIn("model=mx10", detail)
        self.assertIn("origin_ids=com.fun.mxw", detail)


if __name__ == "__main__":
    unittest.main()
