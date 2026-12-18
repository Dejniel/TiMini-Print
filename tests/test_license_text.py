from __future__ import annotations

import unittest
from pathlib import Path

from packaging.requirements import Requirement

from timiniprint.licensing import _is_license_file, _license_source_url, _static_license_directory


class LicenseTextTests(unittest.TestCase):
    def test_distribution_license_directories_are_included(self) -> None:
        self.assertTrue(
            _is_license_file(
                Path("pypdfium2-5.11.0.dist-info/licenses/data/BUILD_LICENSES/pdfium.txt")
            )
        )

    def test_named_license_files_are_included(self) -> None:
        self.assertTrue(_is_license_file(Path("package/LICENSE.txt")))
        self.assertTrue(_is_license_file(Path("package/NOTICE")))

    def test_source_modules_named_licenses_are_not_included(self) -> None:
        self.assertFalse(_is_license_file(Path("packaging/licenses/_spdx.py")))

    def test_unrelated_copying_binaries_are_not_included(self) -> None:
        self.assertFalse(_is_license_file(Path("debug/copying.cpython-311-darwin.so")))

    def test_platform_package_families_share_official_fallbacks(self) -> None:
        root = Path("licenses")
        self.assertEqual(
            _static_license_directory(root, "pyobjc-framework-iobluetooth", "12.2.1"),
            root / "pyobjc",
        )
        self.assertEqual(
            _static_license_directory(root, "winrt-runtime", "3.2.1"),
            root / "winrt",
        )
        self.assertEqual(
            _static_license_directory(root, "winsdk", "1.0.0b10"),
            root / "winsdk",
        )

    def test_static_fallbacks_reject_unverified_versions(self) -> None:
        root = Path("licenses")
        self.assertIsNone(_static_license_directory(root, "pyserial", "3.6"))
        self.assertIsNone(
            _static_license_directory(root, "pyobjc-framework-iobluetooth", "13.0")
        )
        self.assertIsNone(_static_license_directory(root, "winrt-runtime", "3.3.0"))
        self.assertIsNone(_static_license_directory(root, "winsdk", "1.0.0"))

    def test_release_native_constraints_use_verified_fallback_versions(self) -> None:
        repository = Path(__file__).resolve().parents[1]
        constraints = (repository / "requirements-release-constraints.txt").read_text(encoding="utf-8")
        requirements = [Requirement(line) for line in constraints.splitlines()
                        if line.strip() and not line.lstrip().startswith("#")]
        self.assertTrue({"pyobjc-core", "pyobjc-framework-iobluetooth", "winrt-runtime"}
                        <= {requirement.name.lower() for requirement in requirements})
        for requirement in requirements:
            self.assertIsNotNone(requirement.marker)
            specifiers = tuple(requirement.specifier)
            self.assertEqual(len(specifiers), 1)
            self.assertEqual(specifiers[0].operator, "==")
            directory = _static_license_directory(repository / "licenses", requirement.name, specifiers[0].version)
            self.assertIsNotNone(directory, requirement.name)
            self.assertTrue((directory / "LICENSE.txt").is_file())


    def test_remote_fallbacks_follow_official_release_tags(self) -> None:
        cases = (
            ("pyobjc-core", "13.1", "ronaldoussoren/pyobjc/v13.1/pyobjc-core/License.txt"),
            ("pyobjc-framework-IOBluetooth", "13.1", "ronaldoussoren/pyobjc/v13.1/pyobjc-core/License.txt"),
            ("pyserial", "3.5", "pyserial/pyserial/v3.5/LICENSE.txt"),
            ("winsdk", "1.0.0b10", "pywinrt/python-winsdk/v1.0.0b10/LICENSE"),
            ("winrt-runtime", "2.2.0", "pywinrt/pywinrt/wheels/2.2.0/LICENSE"),
            ("winrt-runtime", "3.2.1", "pywinrt/pywinrt/wheels/v3.2.1/LICENSE"),
            ("winrt-runtime", "4.2.1", "pywinrt/pywinrt/wheels/runtime/v4.2.1/LICENSE"),
            ("winrt-Windows.Foundation", "3.2.1", "pywinrt/pywinrt/wheels/v3.2.1/LICENSE"),
            ("winrt-Windows.Foundation", "4!10.0.28000.3231", "pywinrt/pywinrt/wheels/winrt/e4v10.0.28000.3231/LICENSE"),
        )
        for name, version, path in cases:
            with self.subTest(name=name, version=version):
                self.assertEqual(_license_source_url(name, version), f"https://raw.githubusercontent.com/{path}")
        self.assertIsNone(_license_source_url("unknown", "1.0"))
        self.assertIsNone(_license_source_url("pyobjc-core", "main/../x"))
        self.assertIsNone(_license_source_url("winrt-Windows.Foundation", "4.0"))


if __name__ == "__main__":
    unittest.main()
