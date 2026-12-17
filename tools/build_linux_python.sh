#!/usr/bin/env bash
# Build the release interpreter on the same glibc baseline as the executables.
set -euo pipefail

if [[ $# != 1 || $1 != /* ]]; then
  echo "Usage: $0 /absolute/install/prefix" >&2
  exit 2
fi

install_prefix=$1
if [[ -e "$install_prefix" || -L "$install_prefix" ]]; then
  echo "Installation prefix already exists: $install_prefix" >&2
  exit 2
fi
python_version=3.12.16
# https://www.python.org/downloads/release/python-31216/
source_sha256=b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c
build_dir=$(mktemp -d "${RUNNER_TEMP:-/tmp}/timini-cpython.XXXXXX")
echo "Building Python $python_version in $build_dir"

curl --fail --location --retry 3 --connect-timeout 20 --max-time 300 \
  --proto '=https' --tlsv1.2 \
  "https://www.python.org/ftp/python/$python_version/Python-$python_version.tar.xz" \
  --output "$build_dir/Python.tar.xz"
printf '%s  %s\n' "$source_sha256" "$build_dir/Python.tar.xz" | sha256sum --check -
tar --extract --xz --file "$build_dir/Python.tar.xz" --directory "$build_dir"
cd "$build_dir/Python-$python_version"

# Shared libpython is needed by PyInstaller. The rpath also lets the installed
# interpreter run without setting LD_LIBRARY_PATH for every build command.
./configure --prefix="$install_prefix" --enable-shared --with-ensurepip=install \
  LDFLAGS="-Wl,-rpath,$install_prefix/lib"
make --jobs="${BUILD_JOBS:-$(nproc)}"
make install
# Do not ship compiler debug sections inside the frozen release executables.
strip --strip-debug "$install_prefix/bin/python3.12" \
  "$install_prefix/lib/libpython3.12.so.1.0" \
  "$install_prefix/lib/python3.12/lib-dynload/"*.so
"$install_prefix/bin/python3.12" --version
