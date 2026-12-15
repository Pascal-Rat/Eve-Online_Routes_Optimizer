#!/usr/bin/env bash
# Run from the repository root in a Linux environment with .[dev,native] installed.
set -euo pipefail

clang-format --dry-run --Werror native/{,bounds/}*.{cpp,hpp}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
build="$work/build"
flags="-Wall -Wextra -Wpedantic -Werror -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer"
cmake -S . -B "$build" -G Ninja -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
    -DCMAKE_CXX_FLAGS="$flags" -DCMAKE_CXX_COMPILER=clang++ \
    -DPython_EXECUTABLE="$(command -v python)" -Dpybind11_DIR="$(python -m pybind11 --cmakedir)"
cmake --build "$build" -j2
clang-tidy -p "$build" --extra-arg=-idirafter --extra-arg="$(clang++ -print-resource-dir)/include" \
    native/{bounds/,}*.cpp

# Exercise both instrumented modules in an isolated copy, using their build-time SDK.
cp -R src/eve_courier_optimizer "$work/"
cp "$build"/_*.so "$work/eve_courier_optimizer/"
# Python owns process-lifetime allocations. Check native memory accesses and UB.
PYTHONPATH="$work:$PWD" \
LD_PRELOAD="$(clang++ -print-file-name=libclang_rt.asan-$(uname -m).so):$(g++ -print-file-name=libstdc++.so)" \
ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    python -m pytest -s --no-cov tests/python/optimization/test_{native_route_solver,system_itineraries,single_lane_packing,threat_routing,trip_flow_bound}.py \
    tests/python/routing/test_universe.py
