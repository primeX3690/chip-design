// simd.hpp -- optional AVX2 kernels with bit-identical scalar fallbacks (v12).
//
//   Compile with -mavx2 (Makefile: `make AVX2=1`, or -march=native) to enable the `#ifdef __AVX2__` paths; without it every function below is
//   the scalar reference.  All kernels are BIT-IDENTICAL to the scalar code (integer ops only for truth tables; NLDM interpolation uses
//   separate multiply/add in exactly the scalar order -- no FMA -- so AVX2 builds must also be compiled with -ffp-contract=off, which the
//   Makefile does).  Determinism between builds is therefore preserved and is tested (selftest.cpp, tests/unit/test_v12_scale100m.py).
//
//   tt_and_pol   : 4 cut truth tables per instruction:  out = ((ta ^ (ca?full:0)) & (tb ^ (cb?full:0))) ^ (sp?full:0)   (mapper cut tt)
//   npn_sig      : NPN-invariant signature of a <=6-input truth table: (m, min(pop, 2^m-pop), sorted |2*pop(f&x_i) - pop|).  4 tables per
//                  instruction (nibble-LUT popcount + compare/blend sorting network).  The mapper uses it as an exact pre-filter in front of
//                  the library hash lookup: every key of the library table has its signature recorded, so a signature miss proves "no match".
//   nldm_batch   : bilinear NLDM interpolation, 4 arcs per iteration (segment search scalar, 4x gather + mul/add in vectors).
#pragma once
#include <cstddef>
#include <cstdint>
#include <cmath>
#include <algorithm>
#if defined(__AVX2__)
#  include <immintrin.h>
#  define EVO_AVX2 1
#else
#  define EVO_AVX2 0
#endif

namespace evo { namespace simd {

constexpr bool enabled = EVO_AVX2 != 0;
inline const char* name() { return EVO_AVX2 ? "avx2" : "scalar"; }

static const uint64_t VPX[6] = {0xAAAAAAAAAAAAAAAAull, 0xCCCCCCCCCCCCCCCCull, 0xF0F0F0F0F0F0F0F0ull, 0xFF00FF00FF00FF00ull, 0xFFFF0000FFFF0000ull, 0xFFFFFFFF00000000ull};
inline uint64_t fullm(int m) { return m >= 6 ? ~0ull : ((1ull << (1 << m)) - 1ull); }
inline int popc(uint64_t x) { return __builtin_popcountll(x); }

// ---------------------------------------------------------------------------------------------- truth-table AND with polarities
inline void tt_and_pol_ref(size_t n, const uint64_t* ta, const uint64_t* tb, const uint64_t* full, const uint8_t* fl, uint64_t* out) {
    for (size_t i = 0; i < n; i++) {
        uint64_t f = full[i], xa = ta[i] ^ ((fl[i] & 1) ? f : 0), xb = tb[i] ^ ((fl[i] & 2) ? f : 0);
        out[i] = (xa & xb) ^ ((fl[i] & 4) ? f : 0);
    }
}
inline void tt_and_pol(size_t n, const uint64_t* ta, const uint64_t* tb, const uint64_t* full, const uint8_t* fl, uint64_t* out) {
#if EVO_AVX2
    size_t i = 0;
    for (; i + 4 <= n; i += 4) {
        __m256i A = _mm256_loadu_si256((const __m256i*)(ta + i)), B = _mm256_loadu_si256((const __m256i*)(tb + i)), F = _mm256_loadu_si256((const __m256i*)(full + i));
        __m256i f = _mm256_cvtepu8_epi64(_mm_cvtsi32_si128(*(const int*)(fl + i)));              // 4 flag bytes -> 4 x 64-bit lanes
        __m256i one = _mm256_set1_epi64x(1), two = _mm256_set1_epi64x(2), four = _mm256_set1_epi64x(4), z = _mm256_setzero_si256();
        __m256i ma = _mm256_andnot_si256(_mm256_cmpeq_epi64(_mm256_and_si256(f, one), z), F);
        __m256i mb = _mm256_andnot_si256(_mm256_cmpeq_epi64(_mm256_and_si256(f, two), z), F);
        __m256i ms = _mm256_andnot_si256(_mm256_cmpeq_epi64(_mm256_and_si256(f, four), z), F);
        __m256i r = _mm256_xor_si256(_mm256_and_si256(_mm256_xor_si256(A, ma), _mm256_xor_si256(B, mb)), ms);
        _mm256_storeu_si256((__m256i*)(out + i), r);
    }
    if (i < n) tt_and_pol_ref(n - i, ta + i, tb + i, full + i, fl + i, out + i);
#else
    tt_and_pol_ref(n, ta, tb, full, fl, out);
#endif
}

// ---------------------------------------------------------------------------------------------- NPN-invariant signature
inline uint32_t sig_hash(int m, int pmin, const int* d) {            // d: m sorted values
    uint64_t h = 0x9E3779B97F4A7C15ull ^ (uint64_t)m;
    h = (h ^ (uint64_t)pmin) * 0x100000001B3ull; h ^= h >> 29;
    for (int i = 0; i < m; i++) { h = (h ^ (uint64_t)d[i]) * 0x100000001B3ull; h ^= h >> 29; }
    h *= 0xBF58476D1CE4E5B9ull; h ^= h >> 32;
    return (uint32_t)h;
}
inline uint32_t npn_sig_ref(uint64_t tt, int m) {
    uint64_t f = fullm(m); tt &= f;
    int tot = popc(tt), half = 1 << m, pmin = std::min(tot, half - tot), d[6] = {0, 0, 0, 0, 0, 0};
    if (m > 6) m = 6;
    for (int i = 0; i < m; i++) { int c1 = popc(tt & VPX[i]); d[i] = std::abs(2 * c1 - tot); }
    for (int i = 1; i < m; i++) { int x = d[i], j = i - 1; while (j >= 0 && d[j] > x) { d[j + 1] = d[j]; j--; } d[j + 1] = x; }      // insertion sort (m <= 6)
    return sig_hash(m, pmin, d);
}
#if EVO_AVX2
inline __m256i popcnt256_epi64(__m256i x) {
    const __m256i lut = _mm256_setr_epi8(0, 1, 1, 2, 1, 2, 2, 3, 1, 2, 2, 3, 2, 3, 3, 4, 0, 1, 1, 2, 1, 2, 2, 3, 1, 2, 2, 3, 2, 3, 3, 4), low = _mm256_set1_epi8(0x0f);
    __m256i lo = _mm256_and_si256(x, low), hi = _mm256_and_si256(_mm256_srli_epi16(x, 4), low);
    return _mm256_sad_epu8(_mm256_add_epi8(_mm256_shuffle_epi8(lut, lo), _mm256_shuffle_epi8(lut, hi)), _mm256_setzero_si256());
}
inline void cmpx(__m256i& a, __m256i& b) {                    // compare-exchange (signed 64-bit; values are small and non-negative)
    __m256i gt = _mm256_cmpgt_epi64(a, b);
    __m256i lo = _mm256_blendv_epi8(a, b, gt), hi = _mm256_blendv_epi8(b, a, gt);
    a = lo; b = hi;
}
#endif
inline void npn_sig_batch(size_t n, const uint64_t* tt, const uint8_t* m, uint32_t* sig) {
    size_t i = 0;
#if EVO_AVX2
    for (; i + 4 <= n; i += 4) {
        __m256i F = _mm256_setr_epi64x((long long)fullm(m[i]), (long long)fullm(m[i + 1]), (long long)fullm(m[i + 2]), (long long)fullm(m[i + 3]));
        __m256i T = _mm256_and_si256(_mm256_loadu_si256((const __m256i*)(tt + i)), F);
        __m256i tot = popcnt256_epi64(T), big = _mm256_set1_epi64x(0xFFFF);
        __m256i D[6];
        for (int v = 0; v < 6; v++) {
            __m256i c1 = popcnt256_epi64(_mm256_and_si256(T, _mm256_set1_epi64x((long long)VPX[v])));
            __m256i diff = _mm256_sub_epi64(_mm256_add_epi64(c1, c1), tot), neg = _mm256_cmpgt_epi64(_mm256_setzero_si256(), diff);
            __m256i ab = _mm256_sub_epi64(_mm256_xor_si256(diff, neg), neg);
            __m256i inr = _mm256_cmpgt_epi64(_mm256_setr_epi64x(m[i], m[i + 1], m[i + 2], m[i + 3]), _mm256_set1_epi64x(v));      // lane uses variable v iff m > v
            D[v] = _mm256_blendv_epi8(big, ab, inr);
        }
        static const int NET[12][2] = {{0, 1}, {2, 3}, {4, 5}, {0, 2}, {1, 3}, {1, 2}, {0, 4}, {1, 5}, {1, 4}, {2, 4}, {3, 5}, {3, 4}};
        for (int pass = 0; pass < 3; pass++) for (int k = 0; k < 12; k++) cmpx(D[NET[k][0]], D[NET[k][1]]);        // 3 passes of an odd-even style network: sorts 6 keys
        alignas(32) long long dd[6][4], tt4[4];
        for (int v = 0; v < 6; v++) _mm256_store_si256((__m256i*)dd[v], D[v]);
        _mm256_store_si256((__m256i*)tt4, tot);
        for (int l = 0; l < 4; l++) {
            int mm = m[i + l], half = 1 << mm, tc = (int)tt4[l], d[6];
            for (int v = 0; v < mm; v++) d[v] = (int)dd[v][l];
            sig[i + l] = sig_hash(mm, std::min(tc, half - tc), d);
        }
    }
#endif
    for (; i < n; i++) sig[i] = npn_sig_ref(tt[i], m[i]);
}

// ---------------------------------------------------------------------------------------------- NLDM bilinear interpolation (batched)
struct NldmReq { const double* x1; int n1; const double* x2; int n2; const double* v; double x, y; };
inline void seg(const double* ax, int n, double val, int& i0, int& i1, double& t) {      // identical to sta.hpp::tseg
    if (n == 1) { i0 = i1 = 0; t = 0.0; return; }
    if (val <= ax[0]) { i0 = 0; i1 = 1; t = 0.0; return; }
    if (val >= ax[n - 1]) { i0 = n - 2; i1 = n - 1; t = (val - ax[n - 2]) / (ax[n - 1] - ax[n - 2]); return; }
    for (int k = 0; k < n - 1; k++) if (ax[k] <= val && val <= ax[k + 1]) { i0 = k; i1 = k + 1; t = (val - ax[k]) / (ax[k + 1] - ax[k]); return; }
    i0 = 0; i1 = 1; t = 0.0;
}
inline double nldm_ref(const NldmReq& q) {
    int i0, i1, j0, j1; double tx, ty; seg(q.x1, q.n1, q.x, i0, i1, tx); seg(q.x2, q.n2, q.y, j0, j1, ty);
    auto V = [&](int i, int j) { return q.v[(size_t)i * q.n2 + j]; };
    double a = V(i0, j0) * (1 - ty) + V(i0, j1) * ty, b = V(i1, j0) * (1 - ty) + V(i1, j1) * ty;
    return a * (1 - tx) + b * tx;
}
inline void nldm_batch(size_t n, const NldmReq* r, double* out) {
    size_t i = 0;
#if EVO_AVX2
    for (; i + 4 <= n; i += 4) {
        long long a00[4], a01[4], a10[4], a11[4]; double tx[4], ty[4];
        for (int l = 0; l < 4; l++) {
            const NldmReq& q = r[i + l]; int i0, i1, j0, j1; seg(q.x1, q.n1, q.x, i0, i1, tx[l]); seg(q.x2, q.n2, q.y, j0, j1, ty[l]);
            a00[l] = (long long)(q.v + (size_t)i0 * q.n2 + j0); a01[l] = (long long)(q.v + (size_t)i0 * q.n2 + j1);
            a10[l] = (long long)(q.v + (size_t)i1 * q.n2 + j0); a11[l] = (long long)(q.v + (size_t)i1 * q.n2 + j1);
        }
        const double* z = nullptr;
        __m256d v00 = _mm256_i64gather_pd(z, _mm256_loadu_si256((const __m256i*)a00), 1), v01 = _mm256_i64gather_pd(z, _mm256_loadu_si256((const __m256i*)a01), 1);
        __m256d v10 = _mm256_i64gather_pd(z, _mm256_loadu_si256((const __m256i*)a10), 1), v11 = _mm256_i64gather_pd(z, _mm256_loadu_si256((const __m256i*)a11), 1);
        __m256d TX = _mm256_loadu_pd(tx), TY = _mm256_loadu_pd(ty), one = _mm256_set1_pd(1.0);
        __m256d omy = _mm256_sub_pd(one, TY), omx = _mm256_sub_pd(one, TX);
        __m256d A = _mm256_add_pd(_mm256_mul_pd(v00, omy), _mm256_mul_pd(v01, TY)), B = _mm256_add_pd(_mm256_mul_pd(v10, omy), _mm256_mul_pd(v11, TY));
        _mm256_storeu_pd(out + i, _mm256_add_pd(_mm256_mul_pd(A, omx), _mm256_mul_pd(B, TX)));
    }
#endif
    for (; i < n; i++) out[i] = nldm_ref(r[i]);
}

}}  // namespace evo::simd
