from __future__ import annotations

import importlib.util
from importlib import metadata
from typing import List, Optional

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from ..transport.bluetooth.constants import IS_MACOS, IS_WINDOWS
from .. import reporting

_WARNED = False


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
        requirements = metadata.requires("timini-print") or ()
    except metadata.PackageNotFoundError:
        return [
            "TiMini Print distribution metadata is missing. "
            "Install the checkout with: python -m pip install -e ."
        ]
    warnings: List[str] = []
    for line in requirements:
        parsed = Requirement(line)
        if parsed.marker is not None and not parsed.marker.evaluate():
            continue
        requirement = canonicalize_name(parsed.name)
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


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None
