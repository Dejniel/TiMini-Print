from __future__ import annotations

import tempfile
import hashlib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from timiniprint import licensing


class LicensingTests(unittest.TestCase):
    def _missing_license(self, name="pyobjc-core", version="13.1"):
        return SimpleNamespace(metadata={"Name": name}, version=version, files=())

    def test_bundled_license_text_is_preferred(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundled = Path(tmp) / "THIRD_PARTY_LICENSES.txt"
            bundled.write_text("bundled licenses\n", encoding="utf-8")
            with patch.object(licensing, "_BUNDLED_LICENSES", bundled):
                self.assertEqual(licensing.license_text(), "bundled licenses\n")

    def test_source_run_builds_license_text_on_demand(self) -> None:
        with patch.object(licensing, "_BUNDLED_LICENSES", Path("/missing")), patch.object(
            licensing,
            "build_license_text",
            return_value="generated licenses\n",
        ) as build:
            text = licensing.license_text()

        self.assertEqual(text, "generated licenses\n")
        build.assert_called_once_with(strict=False)

    def test_generated_manifest_precedes_project_license(self) -> None:
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=[]):
            text = licensing.build_license_text()

        self.assertLess(text.index("Installed component manifest"), text.index("Apache License"))

    def test_release_includes_verified_pyobjc_licenses_missing_from_wheels(self) -> None:
        names = (
            "pyobjc-core", "pyobjc-framework-Cocoa", "pyobjc-framework-IOBluetooth",
            "pyobjc-framework-CoreBluetooth", "pyobjc-framework-libdispatch",
        )
        distributions = [
            SimpleNamespace(metadata={"Name": name}, version="12.2.2", files=())
            for name in names
        ]
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=distributions):
            text = licensing.build_license_text()

        for name in names:
            self.assertIn(f"{name}==12.2.2", text)
            self.assertIn(f"{name} 12.2.2 — LICENSE.txt", text)
        official_license = (
            Path(__file__).resolve().parents[1] / "licenses" / "pyobjc" / "LICENSE.txt"
        ).read_text(encoding="utf-8").strip()
        self.assertEqual(text.count(official_license), len(names))

    def test_source_run_skips_missing_optional_distribution(self) -> None:
        with patch.object(
            licensing.metadata, "distribution",
            side_effect=licensing.metadata.PackageNotFoundError("missing-pdf-renderer"),
        ):
            distributions = licensing._resolve_runtime_distributions(
                ["missing-pdf-renderer>=1"], strict=False,
            )

        self.assertEqual(distributions, [])

    def test_release_build_rejects_missing_distribution(self) -> None:
        with patch.object(
            licensing.metadata, "distribution",
            side_effect=licensing.metadata.PackageNotFoundError("missing-runtime"),
        ):
            with self.assertRaises(licensing.metadata.PackageNotFoundError):
                licensing._resolve_runtime_distributions(["missing-runtime>=1"], strict=True)

    def test_missing_own_metadata_is_explicit_and_never_fetches(self) -> None:
        with patch.object(licensing.metadata, "requires", side_effect=licensing.metadata.PackageNotFoundError), patch.object(
            licensing, "_download_license_text"
        ) as fetch:
            text = licensing.build_license_text(strict=False)
            with self.assertRaises(licensing.metadata.PackageNotFoundError):
                licensing.build_license_text()
        self.assertIn("dependency manifest is unavailable", text)
        self.assertIn("Apache License", text)
        fetch.assert_not_called()


    def test_build_downloads_release_license_once_for_shared_source(self) -> None:
        distributions = [self._missing_license(name) for name in (
            "pyobjc-core", "pyobjc-framework-IOBluetooth", "pyobjc-framework-Cocoa",
        )]
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=distributions), patch.object(
            licensing, "_download_license_text", return_value=("official license", "source-digest")
        ) as fetch:
            text = licensing.build_license_text(download_missing=True)
        fetch.assert_called_once_with(
            "https://raw.githubusercontent.com/ronaldoussoren/pyobjc/v13.1/pyobjc-core/License.txt"
        )
        self.assertEqual(text.count("official license"), 3)
        self.assertIn("Source SHA-256: source-digest", text)

    def test_default_runtime_remains_offline_and_reports_official_source(self) -> None:
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=[self._missing_license()]), patch.object(
            licensing, "_download_license_text"
        ) as fetch:
            text = licensing.build_license_text(strict=False)
            with self.assertRaisesRegex(RuntimeError, "no license files found"):
                licensing.build_license_text()
        fetch.assert_not_called()
        self.assertIn("official license source: https://raw.githubusercontent.com/", text)

    def test_installed_text_precedes_remote_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "LICENSE.txt"
            path.write_text("installed license", encoding="utf-8")
            distribution = self._missing_license()
            distribution.files = [Path("package.dist-info/licenses/LICENSE.txt")]
            distribution.locate_file = lambda entry: path
            with patch.object(licensing, "_resolve_runtime_distributions", return_value=[distribution]), patch.object(
                licensing, "_download_license_text"
            ) as fetch:
                text = licensing.build_license_text(download_missing=True)
        fetch.assert_not_called()
        self.assertIn("installed license", text)

    def test_verified_static_text_precedes_remote_fallback(self) -> None:
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=[self._missing_license(version="12.2.2")]), patch.object(
            licensing, "_download_license_text"
        ) as fetch:
            text = licensing.build_license_text(download_missing=True)
        fetch.assert_not_called()
        self.assertIn("Permission is hereby granted", text)

    def test_unknown_package_without_license_still_stops_build(self) -> None:
        with patch.object(licensing, "_resolve_runtime_distributions", return_value=[self._missing_license("unknown")]), patch.object(
            licensing, "_download_license_text"
        ) as fetch:
            with self.assertRaisesRegex(RuntimeError, "no license files found for unknown"):
                licensing.build_license_text(download_missing=True)
        fetch.assert_not_called()

    def test_download_preserves_source_digest(self) -> None:
        content = b"\xef\xbb\xbfOfficial license\n"
        response = SimpleNamespace(
            headers=SimpleNamespace(get_content_type=lambda: "text/plain"),
            read=lambda count: content,
        )
        context = MagicMock()
        context.__enter__.return_value = response
        with patch("urllib.request.urlopen", return_value=context) as fetch:
            text, digest = licensing._download_license_text("https://example.test/LICENSE")
        self.assertEqual(text, "Official license\n")
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        self.assertEqual(fetch.call_args.kwargs["timeout"], 15)

    def test_invalid_remote_text_stops_build(self) -> None:
        for content, content_type in (
            (b"", "text/plain"), (b"<html>not a license</html>", "text/html"),
            (b"\xff", "text/plain"), (b"x" * (2 * 1024 * 1024 + 1), "text/plain"),
        ):
            with self.subTest(content_type=content_type, size=len(content)):
                context = MagicMock()
                response = context.__enter__.return_value
                response.headers.get_content_type.return_value = content_type
                response.read.return_value = content
                with patch("urllib.request.urlopen", return_value=context):
                    with self.assertRaisesRegex(RuntimeError, "cannot retrieve license text"):
                        licensing._download_license_text("https://example.test/LICENSE")

    def test_remote_failure_is_not_ignored(self) -> None:
        with patch("urllib.request.urlopen", side_effect=OSError("connection failed")):
            with self.assertRaisesRegex(RuntimeError, "connection failed"):
                licensing._download_license_text("https://example.test/LICENSE")


if __name__ == "__main__":
    unittest.main()
