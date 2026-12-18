from __future__ import annotations

import hashlib
import re
from collections import deque
from importlib import metadata
from pathlib import Path
from typing import Iterable, List, Tuple


_PACKAGE = Path(__file__).resolve().parent
_PROJECT_FILES_ROOT = _PACKAGE / "data" / "project"
if not _PROJECT_FILES_ROOT.is_dir():
    _PROJECT_FILES_ROOT = _PACKAGE.parent
_BUNDLED_LICENSES = _PACKAGE / "data" / "THIRD_PARTY_LICENSES.txt"
_PROJECT_FILES = ("NOTICE", "LICENSE", "THIRD_PARTY_NOTICES.md")
_LICENSE_PREFIXES = ("license", "copying", "notice", "copyright")
_LICENSE_SUFFIXES = (".txt", ".md", ".rst", ".html", ".lesser", ".lib")
_CANONICAL_SEPARATOR = re.compile(r"[-_.]+")
_STATIC_LICENSE_FALLBACKS = {
    "pyserial": ("pyserial", frozenset({"3.5"})),
    "winsdk": ("winsdk", frozenset({"1.0.0b10"})),
}
_STATIC_LICENSE_FALLBACK_FAMILIES = (
    ("pyobjc-", "pyobjc", frozenset({"12.2.1", "12.2.2"})),
    ("winrt-", "winrt", frozenset({"3.2.1"})),
)


def license_text() -> str:
    if _BUNDLED_LICENSES.is_file():
        return _BUNDLED_LICENSES.read_text(encoding="utf-8")
    return build_license_text(strict=False)


def write_license_text(
    output: Path,
    *,
    additional_distribution_names: Tuple[str, ...] = (),
    strict: bool = True,
    download_missing: bool = False,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        build_license_text(
            additional_distribution_names=additional_distribution_names,
            strict=strict,
            download_missing=download_missing,
        ),
        encoding="utf-8",
    )


def build_license_text(
    *,
    additional_distribution_names: Tuple[str, ...] = (),
    strict: bool = True,
    download_missing: bool = False,
) -> str:
    """Collect installed license texts; allow remote fallbacks only for builds.

    Normal application calls remain offline. The explicit build tool enables
    ``download_missing`` to retrieve missing texts from official release tags.
    """
    metadata_warning = ""
    try:
        requirements = metadata.requires("timini-print") or ()
    except metadata.PackageNotFoundError:
        if strict:
            raise
        requirements = ()
        metadata_warning = "Distribution metadata is missing; the dependency manifest is unavailable."
    distributions = _resolve_runtime_distributions(requirements, strict=strict)
    distributions.extend(
        metadata.distribution(name) for name in additional_distribution_names
    )

    manifest: List[str] = []
    license_sections: List[str] = []
    downloaded = {}
    for distribution in sorted(
        distributions,
        key=lambda item: _canonicalize_name(item.metadata["Name"]),
    ):
        name = distribution.metadata["Name"]
        license_name = (
            distribution.metadata.get("License-Expression")
            or distribution.metadata.get("License")
            or "see license text below"
        )
        manifest.append(f"{name}=={distribution.version} | {license_name}")
        files = _distribution_license_files(distribution, _PROJECT_FILES_ROOT / "licenses")
        if not files:
            url = _license_source_url(name, distribution.version)
            if download_missing and url is not None:
                if url not in downloaded:
                    downloaded[url] = _download_license_text(url)
                text, digest = downloaded[url]
                license_sections.append(_section(
                    f"{name} {distribution.version} — {url}",
                    f"Source SHA-256: {digest}\n\n{text}",
                ))
                continue
            message = f"no license files found for {name} {distribution.version}"
            if url is not None:
                message += f"; official license source: {url}"
            if strict:
                raise RuntimeError(message)
            license_sections.append(
                _section(
                    f"{name} {distribution.version} — license text unavailable",
                    message,
                )
            )
            continue
        for label, path in files:
            license_sections.append(
                _section(
                    f"{name} {distribution.version} — {label}",
                    path.read_text(encoding="utf-8", errors="replace"),
                )
            )

    sections = [
        "TiMini-Print license information",
        "Generated for the dependency set installed on this platform.",
        _section("Installed component manifest", "\n".join(manifest)),
    ]
    if metadata_warning:
        sections.insert(2, metadata_warning)
    for filename in _PROJECT_FILES:
        sections.append(
            _section(filename, (_PROJECT_FILES_ROOT / filename).read_text(encoding="utf-8"))
        )
    sections.extend(license_sections)
    return "\n\n".join(sections).rstrip() + "\n"


def _resolve_runtime_distributions(
    requirements: Iterable[str],
    *,
    strict: bool,
) -> List[metadata.Distribution]:
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    environment = default_environment()
    queue = deque()
    for value in requirements:
        requirement = Requirement(value)
        if requirement.marker is None or requirement.marker.evaluate(environment):
            queue.append(requirement.name)

    resolved = {}
    while queue:
        requested_name = queue.popleft()
        canonical_name = _canonicalize_name(requested_name)
        if canonical_name in resolved:
            continue
        try:
            distribution = metadata.distribution(requested_name)
        except metadata.PackageNotFoundError:
            if strict:
                raise
            continue
        resolved[canonical_name] = distribution
        for value in distribution.requires or ():
            requirement = Requirement(value)
            marker_environment = dict(environment, extra="")
            if requirement.marker is None or requirement.marker.evaluate(marker_environment):
                queue.append(requirement.name)
    return list(resolved.values())


def _distribution_license_files(
    distribution: metadata.Distribution,
    static_licenses: Path,
) -> List[Tuple[str, Path]]:
    files = []
    for entry in distribution.files or ():
        relative = Path(str(entry))
        if not _is_license_file(relative):
            continue
        source = Path(distribution.locate_file(entry))
        if source.is_file():
            files.append((relative.as_posix(), source))
    if files:
        return files

    canonical_name = _canonicalize_name(distribution.metadata["Name"])
    fallback = _static_license_directory(
        static_licenses,
        canonical_name,
        distribution.version,
    )
    if fallback is not None and fallback.is_dir():
        return [
            (path.relative_to(fallback).as_posix(), path)
            for path in sorted(fallback.rglob("*"))
            if path.is_file()
        ]
    return []


def _is_license_file(path: Path) -> bool:
    lowered_parts = tuple(part.lower() for part in path.parts)
    for index, part in enumerate(lowered_parts):
        if part == "licenses" and any(
            parent.endswith(".dist-info") for parent in lowered_parts[:index]
        ):
            return True
    name = path.name.lower()
    for prefix in _LICENSE_PREFIXES:
        if name == prefix:
            return True
        remainder = name[len(prefix) :] if name.startswith(prefix) else ""
        if remainder.startswith(("-", "_")) or remainder in _LICENSE_SUFFIXES:
            return True
    return False


def _canonicalize_name(name: str) -> str:
    return _CANONICAL_SEPARATOR.sub("-", name).lower()


def _static_license_directory(
    root: Path,
    canonical_name: str,
    version: str,
) -> Path | None:
    fallback = _STATIC_LICENSE_FALLBACKS.get(canonical_name)
    if fallback is not None:
        directory, versions = fallback
        return root / directory if version in versions else None
    for prefix, directory, versions in _STATIC_LICENSE_FALLBACK_FAMILIES:
        if canonical_name.startswith(prefix):
            return root / directory if version in versions else None
    return None


def _section(title: str, text: str) -> str:
    separator = "=" * 78
    return f"{separator}\n{title}\n{separator}\n{text.rstrip()}"


def _license_source_url(name: str, version: str) -> str | None:
    from packaging.version import InvalidVersion, Version
    from urllib.parse import quote

    try:
        parsed = Version(version)
    except InvalidVersion:
        return None
    name = _canonicalize_name(name)
    tag = quote(version, safe="")
    raw = "https://raw.githubusercontent.com"
    if name == "pyobjc-core" or name.startswith("pyobjc-framework-"):
        return f"{raw}/ronaldoussoren/pyobjc/v{tag}/pyobjc-core/License.txt"
    if name == "pyserial":
        return f"{raw}/pyserial/pyserial/v{tag}/LICENSE.txt"
    if name == "winsdk":
        return f"{raw}/pywinrt/python-winsdk/v{tag}/LICENSE"
    if name == "winrt-runtime":
        release = f"runtime/v{tag}" if parsed.major >= 4 else f"v{tag}"
        if parsed.major == 2 and parsed.minor < 3:
            release = tag
        return f"{raw}/pywinrt/pywinrt/wheels/{release}/LICENSE"
    if name.startswith("winrt-windows-"):
        if parsed.epoch:
            release = f"winrt/e{parsed.epoch}v{quote(version.split('!', 1)[1], safe='')}"
        elif parsed.major < 4:
            release = tag if parsed.major == 2 and parsed.minor < 3 else f"v{tag}"
        else:
            return None
        return f"{raw}/pywinrt/pywinrt/wheels/{release}/LICENSE"
    return None


def _download_license_text(url: str) -> Tuple[str, str]:
    from http.client import HTTPException
    from urllib.request import Request, urlopen

    limit = 2 * 1024 * 1024
    try:
        request = Request(url, headers={"User-Agent": "TiMini-Print-license-build"})
        with urlopen(request, timeout=15) as response:
            if response.headers.get_content_type() == "text/html":
                raise ValueError("received an HTML page instead of license text")
            content = response.read(limit + 1)
        if not content.strip() or len(content) > limit:
            raise ValueError("empty or oversized license text")
        return content.decode("utf-8-sig"), hashlib.sha256(content).hexdigest()
    except (OSError, HTTPException, ValueError) as exc:
        raise RuntimeError(f"cannot retrieve license text from {url}: {exc}") from exc
