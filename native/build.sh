#!/usr/bin/env sh
# Build the kernel without make:  sh native/build.sh   (needs g++ or clang++ with C++17)
set -e
cd "$(dirname "$0")"
# AVX2=auto (default) | 1 | 0   -> AVX2 kernels when the CPU has them (bit-identical to the scalar ones); the scalar build is the fallback
AVX2=${AVX2:-auto}; if [ "$AVX2" = "auto" ]; then if grep -q -E "flags.* avx2" /proc/cpuinfo 2>/dev/null && grep -q -E "flags.* popcnt" /proc/cpuinfo 2>/dev/null; then AVX2=1; else AVX2=0; fi; fi
EXTRA=""; [ "$AVX2" = "1" ] && EXTRA="-mavx2 -mpopcnt -ffp-contract=off"
${CXX:-g++} -std=c++17 -O3 -fPIC -pthread $EXTRA -shared -o evohdl_native.so api.cpp
echo "built $(pwd)/evohdl_native.so"
