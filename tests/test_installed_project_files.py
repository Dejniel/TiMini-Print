from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import patch

from timiniprint import _project, licensing
from timiniprint._project import PYPROJECT_PATH, project_root, tomllib

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGED_PREFIX = "timiniprint/data/project/"


def wheel_force_include() -> dict:
    with PYPROJECT_PATH.open("rb") as handle:
        return tomllib.load(handle)["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]


def install_packaged_project_files(package: Path) -> Path:
    """Copy project files into ``package`` the way the wheel build does."""
    for source, destination in wheel_force_include().items():
        target = package.parent / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        if (REPOSITORY / source).is_dir():
            shutil.copytree(REPOSITORY / source, target)
        else:
            shutil.copyfile(REPOSITORY / source, target)
    return package / "data" / "project"


def test_source_checkout_uses_the_repository_root() -> None:
    assert project_root() == REPOSITORY
    assert PYPROJECT_PATH == REPOSITORY / "pyproject.toml"


def test_installed_package_uses_its_packaged_project_files(tmp_path: Path) -> None:
    package = tmp_path / "site-packages" / "timiniprint"
    packaged = install_packaged_project_files(package)
    assert project_root(package) == packaged


def test_wheel_packages_every_file_the_license_text_reads() -> None:
    packaged = wheel_force_include()
    for name in ("pyproject.toml", "licenses") + licensing._PROJECT_FILES:
        assert packaged[name] == PACKAGED_PREFIX + name


def test_license_text_and_dependencies_work_from_packaged_files(tmp_path: Path) -> None:
    package = tmp_path / "site-packages" / "timiniprint"
    packaged = install_packaged_project_files(package)

    assert _project.project_dependencies(packaged / "pyproject.toml") == _project.project_dependencies()
    with patch.object(licensing, "_REPOSITORY", packaged):
        text = licensing.build_license_text(strict=False)

    assert "Apache License" in text
    assert "Installed component manifest" in text
