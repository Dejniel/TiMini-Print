"""Project metadata read from ``pyproject.toml`` in a checkout or an installed wheel."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

_PACKAGE = Path(__file__).resolve().parent


def project_root(package: Path = _PACKAGE) -> Path:
    """Directory holding ``pyproject.toml`` and the project licence files.

    A wheel carries copies under the package's ``data/project``; a source
    checkout has no such directory and uses the repository root.
    """
    packaged = package / "data" / "project"
    return packaged if packaged.is_dir() else package.parent


PYPROJECT_PATH = project_root() / "pyproject.toml"


def project_dependencies(path: Path = PYPROJECT_PATH) -> List[str]:
    """Return ``[project].dependencies``; raises ``OSError`` when the file is missing."""
    with path.open("rb") as handle:
        return list(tomllib.load(handle)["project"]["dependencies"])
