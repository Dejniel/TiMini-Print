"""Project metadata read from the source checkout's ``pyproject.toml``."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

PYPROJECT_PATH = Path(__file__).resolve().parents[1] / "pyproject.toml"


def project_dependencies(path: Path = PYPROJECT_PATH) -> List[str]:
    """Return ``[project].dependencies``; raises ``OSError`` outside a source checkout."""
    with path.open("rb") as handle:
        return list(tomllib.load(handle)["project"]["dependencies"])
