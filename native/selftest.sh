#!/usr/bin/env sh
# Build and run the standalone C++ self-tests:  sh native/selftest.sh [nodes_for_big_memory_test]
set -e
cd "$(dirname "$0")"
AVX2=${AVX2:-auto}; if [ "$AVX2" = "auto" ]; then if grep -q -E "flags.* avx2" /proc/cpuinfo 2>/dev/null && grep -q -E "flags.* popcnt" /proc/cpuinfo 2>/dev/null; then AVX2=1; else AVX2=0; fi; fi
EXTRA=""; [ "$AVX2" = "1" ] && EXTRA="-mavx2 -mpopcnt -ffp-contract=off"
${CXX:-g++} -std=c++17 -O2 -pthread $EXTRA -o /tmp/evo_selftest selftest.cpp
/tmp/evo_selftest "$@"
