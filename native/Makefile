# EvoHDL C++ kernel.  `make` builds evohdl_native.so next to the sources; Python (evohdl/eda/native.py) loads it with ctypes.
CXX      ?= g++
CXXFLAGS ?= -std=c++17 -O3 -fPIC -pthread -Wall -Wno-unused -Wno-sign-compare -Wno-maybe-uninitialized
# portable x86-64 baseline by default; use `make NATIVE_ARCH=1` for -march=native on your own machine
ifeq ($(NATIVE_ARCH),1)
CXXFLAGS += -march=native -ffp-contract=off
endif
# v12: `make AVX2=1` enables the #ifdef __AVX2__ kernels (native/simd.hpp).  -ffp-contract=off keeps scalar and SIMD results bit-identical
# (no fused multiply-add); the scalar fallback is the default build.
# AVX2 = 1 | 0 | auto (default: on when /proc/cpuinfo reports avx2 + popcnt, otherwise the scalar build)
AVX2 ?= auto
ifeq ($(AVX2),auto)
AVX2 := $(shell grep -q -E 'flags.* avx2' /proc/cpuinfo 2>/dev/null && grep -q -E 'flags.* popcnt' /proc/cpuinfo 2>/dev/null && echo 1 || echo 0)
endif
ifeq ($(AVX2),1)
CXXFLAGS += -mavx2 -mpopcnt -ffp-contract=off
endif

SRC = api.cpp $(wildcard *.hpp) tile_store.cpp ilm.cpp hlec.cpp tile_flow.cpp clock_gating.cpp mbff.cpp multi_vt.cpp phys_aware.cpp sta.cpp retiming.cpp dft_scan.cpp

evohdl_native.so: $(SRC)
	$(CXX) $(CXXFLAGS) -shared -o $@ api.cpp

clean:
	rm -f evohdl_native.so
.PHONY: clean
