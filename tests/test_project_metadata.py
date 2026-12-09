from __future__ import annotations

from pathlib import Path

import pytest
from packaging.requirements import Requirement

import timiniprint
from timiniprint._project import PYPROJECT_PATH, project_dependencies, tomllib


def test_pyproject_version_matches_package_version() -> None:
    with PYPROJECT_PATH.open("rb") as handle:
        assert tomllib.load(handle)["project"]["version"] == timiniprint.__version__


def test_project_dependencies_are_valid_requirements() -> None:
    names = {Requirement(value).name.lower() for value in project_dependencies()}
    assert {"pillow", "bleak", "pyobjc-framework-iobluetooth", "winsdk"} <= names


def test_missing_pyproject_raises_oserror(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        project_dependencies(tmp_path / "pyproject.toml")
