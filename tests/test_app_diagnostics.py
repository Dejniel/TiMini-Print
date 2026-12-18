from __future__ import annotations

import unittest
from importlib import metadata
from unittest.mock import patch

from tests.helpers import build_capture_reporter
from timiniprint.app import diagnostics


class AppDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        diagnostics._WARNED = False

    def test_collect_dependency_warnings_mapping(self) -> None:
        with patch.object(diagnostics.metadata, "requires", return_value=[
            "Pillow>=9.0", "bleak>=0.22", "pyserial>=3.5", "crc8>=0.2.0",
        ]) as requires, patch.object(diagnostics, "_has_module", return_value=False):
            warnings = diagnostics.collect_dependency_warnings()
        requires.assert_called_once_with("timini-print")
        text = "\n".join(warnings)
        self.assertIn("Missing Pillow", text)
        self.assertIn("Missing bleak", text)
        self.assertIn("Missing pyserial", text)
        self.assertIn("Missing crc8", text)

    def test_platform_specific_warnings(self) -> None:
        with patch.object(diagnostics.metadata, "requires", return_value=[
            "winsdk", "pyobjc-framework-IOBluetooth",
        ]), patch.object(diagnostics, "_has_module", return_value=False), patch.object(
            diagnostics, "IS_WINDOWS", True
        ), patch.object(diagnostics, "IS_MACOS", True):
            warnings = diagnostics.collect_dependency_warnings()
        joined = "\n".join(warnings)
        self.assertIn("winsdk", joined)
        self.assertIn("pyobjc-framework-IOBluetooth", joined)

    def test_requirement_markers_and_extras(self) -> None:
        with patch.object(diagnostics.metadata, "requires", return_value=[
            "Pillow[extra]>=9; python_version >= '3.9' and sys_platform != 'never'",
            "missing-package; python_version < '3.0' or sys_platform == 'never'",
            "optional-package; extra == 'optional'",
        ]), patch.object(diagnostics, "_has_module", return_value=False) as has_module:
            warnings = diagnostics.collect_dependency_warnings()
        has_module.assert_called_once_with("PIL")
        self.assertEqual(len(warnings), 1)

    def test_empty_metadata_dependencies(self) -> None:
        with patch.object(diagnostics.metadata, "requires", return_value=None):
            self.assertEqual(diagnostics.collect_dependency_warnings(), [])

    def test_missing_installation_is_not_silently_ignored(self) -> None:
        with patch.object(diagnostics.metadata, "requires", side_effect=metadata.PackageNotFoundError):
            warnings = diagnostics.collect_dependency_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertIn("metadata is missing", warnings[0])
        self.assertIn("python -m pip install -e .", warnings[0])

    def test_emit_startup_warnings_only_once(self) -> None:
        reporter, sink = build_capture_reporter()
        with patch.object(diagnostics, "collect_dependency_warnings", return_value=["A", "B"]):
            diagnostics.emit_startup_warnings(reporter)
            diagnostics.emit_startup_warnings(reporter)
        self.assertEqual(len(sink.messages), 2)


if __name__ == "__main__":
    unittest.main()
