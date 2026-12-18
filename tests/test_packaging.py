"""Installed-wheel checks; enable with TIMINI_WHEEL_DIR after building a wheel."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import venv
import zipfile

import pytest


@pytest.fixture
def wheel() -> Path:
    directory = os.environ.get("TIMINI_WHEEL_DIR")
    if not directory:
        pytest.skip("set TIMINI_WHEEL_DIR to test a built wheel")
    wheels = list(Path(directory).resolve().glob("timini_print-*.whl"))
    assert len(wheels) == 1, wheels
    return wheels[0]


def test_wheel_resources(wheel: Path) -> None:
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    for name in (
        "printer_models.json", "printer_profiles.json", "origins.json",
        "printer_paper_presets.json",
    ):
        assert f"timiniprint/data/{name}" in names
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
        assert f"timiniprint/data/project/{name}" in names
    for name in ("pyobjc", "pyserial", "winrt", "winsdk"):
        assert f"timiniprint/data/project/licenses/{name}/LICENSE.txt" in names
    assert "timiniprint/data/project/pyproject.toml" not in names
    assert "timiniprint/data/THIRD_PARTY_LICENSES.txt" not in names
    assert not any(name.endswith("requirements.txt") for name in names)


def test_installed_wheel_outside_checkout(wheel: Path, tmp_path: Path) -> None:
    environment = tmp_path / "venv"
    venv.EnvBuilder(with_pip=True, symlinks=sys.platform != "win32").create(environment)
    scripts = environment / ("Scripts" if sys.platform == "win32" else "bin")
    python = scripts / ("python.exe" if sys.platform == "win32" else "python")
    subprocess.run(
        [str(python), "-m", "pip", "install", str(wheel)],
        cwd=tmp_path, check=True,
    )
    subprocess.run([str(python), "-I", "-c", """
from importlib import metadata
import json
from pathlib import Path
import sys
import timiniprint
from timiniprint.app.diagnostics import collect_dependency_warnings
from timiniprint.devices.catalog import PrinterCatalog
from timiniprint.licensing import license_text

root = Path(timiniprint.__file__).resolve().parent
assert Path(sys.prefix).resolve() in root.parents, root
assert metadata.version('timini-print') == timiniprint.__version__
assert metadata.metadata('timini-print')['Requires-Python'] == '>=3.9'
assert metadata.requires('timini-print')
assert collect_dependency_warnings() == []
assert PrinterCatalog.load().models
for name in ('printer_models', 'printer_profiles', 'origins', 'printer_paper_presets'):
    assert json.loads((root / 'data' / (name + '.json')).read_text(encoding='utf-8'))
assert 'Apache License' in license_text()
entrypoints = {ep.name for ep in metadata.distribution('timini-print').entry_points}
assert {'timini-print', 'timini-print-gui'} <= entrypoints
"""], cwd=tmp_path, check=True)
    cli = scripts / ("timini-print.exe" if sys.platform == "win32" else "timini-print")
    subprocess.run([str(cli), "--help"], cwd=tmp_path, check=True)
    licenses = subprocess.run(
        [str(cli), "--licenses"], cwd=tmp_path, check=True,
        capture_output=True, text=True, encoding="utf-8",
    )
    assert "Apache License" in licenses.stdout
