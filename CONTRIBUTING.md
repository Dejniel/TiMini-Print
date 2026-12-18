# Contributing

Thanks for helping TiMini-Print support more printers and work better across platforms. Keep each pull request focused on one change, explain what it fixes, and include the smallest useful tests.

## Before sending a change

- Run the smallest relevant test set and include the exact command in the pull request.
- Add a regression test when fixing a bug.
- Say clearly whether you tested only the code or also used a physical printer.
- For printer tests, include the model, detected Bluetooth name, transport, relevant profile/runtime settings, and the exact before/after result.
- Do not assume that one tested model proves the same behavior for a whole printer family.

Install the checkout and test dependencies with `python -m pip install -e . pytest`.
Run the full suite with `python -m pytest -q tests`, or pass a specific test file
for a focused check. Pytest runs both the unittest-based and function-based tests.

Release builds use Python 3.12 on every platform. On Linux, CPython 3.12.16 is
built from checksum-verified official sources on Ubuntu 22.04, with Bluetooth
headers and Tk installed. This preserves the glibc 2.35 baseline without losing
native RFCOMM support. The compiled interpreter is cached separately for each
architecture; release tests and CLI/GUI builds use the same setup action.
Its source version and checksum are pinned in `tools/build_linux_python.sh`.
Runtime dependencies are declared in `pyproject.toml`; the package version comes
from `timiniprint/__init__.py`. Release builds install the package and copy its
distribution metadata into the frozen executable for runtime dependency checks.

CI also builds a wheel, installs it in a clean virtual environment, and checks
catalog data, license resources, and the CLI outside the checkout. To build the
wheel locally, install `build` and run `python -m build --wheel`.

## Rights and source material

By submitting a contribution, you confirm that you have the right to submit it and agree that it is licensed under Apache-2.0.

Do not submit code, assets, data, credentials, personal data, unique device identifiers, or other material copied from manufacturer applications, firmware, SDKs, or other proprietary sources. Do not attach proprietary binaries, decompiled sources, private source dumps, or packet captures containing identifiers.

Protocol changes must be your own implementation based on lawful observations, public documentation, or test data you own. Briefly describe how you learned the protocol behavior and how you tested it. Remove Bluetooth addresses, serial numbers, credentials, and other device-specific identifiers from logs and fixtures.

If you created the contribution for an employer or another organization, make sure you have permission to submit it.

## Contributor license agreement

Most contributions are accepted under Apache-2.0 without any additional agreement. For a substantial contribution, the maintainer may apply the `cla required` label and ask the contributor to sign the [TiMini-Print Contributor License Agreement](CLA.md) before merge.

When requested, complete and sign the [version 1.0 copy](https://gist.github.com/Dejniel/e13064e7a6c68ae83c8e6560cfcf4039/8232fef33dced59e041e55814b1bac7de9d1062e), then email the signed PDF or scan to `cla@wtrymiga.pl`. Signing data is handled as described in the [CLA privacy notice](CLA_PRIVACY.md).

For the project's architecture and review rules, see `AGENTS.md`.
