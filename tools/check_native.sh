#!/usr/bin/env bash
# Run from the repository root in a Linux environment with .[dev,native] installed.
set -euo pipefail

clang-format --dry-run --Werror native/*.cpp native/*.hpp
read -r -a includes <<< "$(python -m pybind11 --includes)"
clang-tidy native/*.cpp -- -std=c++20 "${includes[@]}"

# Load the instrumented extension from a temporary package, leaving local builds alone.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R src/eve_courier_optimizer "$work/"
suffix=$(python -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
g++ -std=c++20 -Wall -Wextra -Wpedantic -Werror -O1 -fvisibility=hidden -fPIC -shared \
    -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    "${includes[@]}" native/*.cpp -o "$work/eve_courier_optimizer/_native$suffix"

# Python owns process-lifetime allocations. Exercise memory access and UB checks in the extension.
PYTHONPATH="$work:$PWD" \
LD_PRELOAD="$(gcc -print-file-name=libasan.so):$(g++ -print-file-name=libstdc++.so)" \
ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    python -m pytest --no-cov tests/python/optimization/test_{native,batches,threat_routing}.py \
    tests/python/routing/test_universe.py
