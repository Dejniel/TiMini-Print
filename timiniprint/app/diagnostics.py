from __future__ import annotations

import importlib.util
from typing import Iterable, List, Optional

from packaging.markers import default_environment
from packaging.requirements import Requirement

from ..transport.bluetooth.constants import IS_MACOS, IS_WINDOWS
from .. import reporting
from .._project import PYPROJECT_PATH, project_dependencies

_WARNED = False
_PYPROJECT_PATH = PYPROJECT_PATH


def emit_startup_warnings(reporter: Optional[reporting.Reporter] = None) -> None:
    global _WARNED
    if _WARNED:
        return
    _WARNED = True
    if reporter is None:
        reporter = reporting.Reporter([reporting.StderrSink()])
    for message in collect_dependency_warnings():
        reporter.warning(
            reporting.WARNING_DEPENDENCY,
            short=reporting.summarize_detail(message),
            detail=message,
        )


def collect_dependency_warnings() -> List[str]:
    try:
        requirements = _active_requirement_names(project_dependencies(_PYPROJECT_PATH))
    except OSError:
        requirements = []
    warnings: List[str] = []
    for requirement in requirements:
        if requirement == "pillow":
            if not _has_module("PIL"):
                warnings.append("Missing Pillow (PIL). Image/text rendering will not work, and PDF raster output will fail.")
        elif requirement == "pypdfium2":
            if not _has_module("pypdfium2"):
                warnings.append("Missing pypdfium2. PDF rendering will not work.")
        elif requirement == "crc8":
            if not _has_module("crc8"):
                warnings.append("Missing crc8. Printer protocol encoding will not work.")
        elif requirement == "bleak":
            if not _has_module("bleak"):
                warnings.append("Missing bleak. BLE scanning/printing will not work.")
        elif requirement == "pyserial":
            if not _has_module("serial"):
                warnings.append("Missing pyserial. Serial printing via --serial will not work.")
        elif requirement == "winsdk":
            if IS_WINDOWS and not _has_module("winsdk"):
                warnings.append("Missing winsdk. Windows Bluetooth SPP scanning/connection will not work.")
        elif requirement == "pyobjc-framework-iobluetooth":
            if IS_MACOS and (not _has_module("objc") or not _has_module("IOBluetooth")):
                warnings.append(
                    "Missing pyobjc-framework-IOBluetooth. "
                    "macOS Classic Bluetooth SPP scanning/connection will not work."
                )
        elif not _has_module(requirement):
            warnings.append(f"Missing dependency: {requirement}.")
    return warnings


def _active_requirement_names(lines: Iterable[str]) -> List[str]:
    """Lower-cased names of the requirements whose markers apply to this interpreter."""
    environment = default_environment()
    parsed = [Requirement(line) for line in lines]
    return [
        requirement.name.lower()
        for requirement in parsed
        if requirement.marker is None or requirement.marker.evaluate(environment)
    ]


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None
