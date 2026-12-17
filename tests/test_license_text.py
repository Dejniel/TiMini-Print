from __future__ import annotations

import unittest
from pathlib import Path

from packaging.requirements import Requirement

from timiniprint.licensing import _is_license_file, _static_license_directory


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


if __name__ == "__main__":
    unittest.main()
