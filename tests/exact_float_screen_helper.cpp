// Independent numerical checks for the production float lower-bound screen.
// Link with the product sources and MVDB_STAGE2_TEST_COUNTERS, strict FP flags.
#include <cfenv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <random>
#include <vector>

#if defined(__x86_64__)
#include <xmmintrin.h>
#endif

extern "C" int mvdb_stage2_test_exact_state();
extern "C" int mvdb_test_exact_float_screen(
    const float *, const float *, size_t, double *, double *);
extern "C" int mvdb_stage2_test_exact_screen(
    const float *, const float *, size_t, double, double *, double *, double *);
extern "C" int mvdb_test_exact_selector_sequence(
    const float *, const float *, size_t, double, size_t, double *, unsigned *);

int main() {
    if (!mvdb_stage2_test_exact_state()) {
        std::puts("SKIP float screen: SIMD unavailable or unsafe FP state");
        return 77;
    }
    std::mt19937 rng(0xB0132026U);
    const size_t dimensions[] = {31, 32, 33, 63, 64, 65, 127, 128, 129,
                                255, 256, 257, 511, 512, 1024, 4095, 4096, 4097};
    size_t checked = 0, accelerated = 0, fallback = 0;
    for (size_t dim : dimensions) {
        for (unsigned trial = 0; trial < 640; ++trial) {
            std::vector<float> a(dim), b(dim);
            for (size_t i = 0; i < dim; ++i) {
                const int exponent = static_cast<int>(trial % 280) - 150;
                const float unit = static_cast<float>(static_cast<int>(rng() % 20001) - 10000) / 10000.0f;
                switch (trial % 8) {
                case 0: case 1:
                    a[i] = unit;
                    b[i] = static_cast<float>(rng() % 10000) / 10000.0f;
                    break;
                case 2: case 3:
                    a[i] = std::ldexp(unit, exponent);
                    b[i] = -a[i];
                    break;
                case 4:
                    a[i] = std::ldexp(unit, exponent);
                    b[i] = std::nextafter(a[i], 0.0f);
                    break;
                case 5: {
                    // Finite random bit patterns exercise wide exponent gaps.
                    uint32_t bits = rng();
                    if ((bits & 0x7f800000U) == 0x7f800000U) bits ^= 0x00800000U;
                    std::memcpy(&a[i], &bits, sizeof(bits));
                    b[i] = unit;
                    break;
                }
                case 6:
                    a[i] = unit * std::numeric_limits<float>::min();
                    b[i] = -a[i];
                    break;
                default:
                    a[i] = i + 1 == dim ? std::ldexp(unit, exponent) : 0.0f;
                    b[i] = 0.0f;
                }
                if (!std::isfinite(a[i])) a[i] = std::numeric_limits<float>::max();
                if (!std::isfinite(b[i])) b[i] = -std::numeric_limits<float>::max();
            }
            double exact = 0.0;
            long double real = 0.0L;
            for (size_t i = 0; i < dim; ++i) {
                const double d = static_cast<double>(a[i]) - static_cast<double>(b[i]);
                exact += d * d;
                const long double ld = static_cast<long double>(a[i]) - static_cast<long double>(b[i]);
                real += ld * ld;
            }
            double sum = 0.0, lower = 0.0;
            const bool enabled = mvdb_test_exact_float_screen(a.data(), b.data(), dim, &sum, &lower);
            if (enabled) {
                ++accelerated;
                if (dim < 32 || dim > 4096 || !std::isfinite(lower) || lower < 0.0 ||
                    lower > exact || static_cast<long double>(lower) > real) {
                    std::printf("FAIL bound dim=%zu trial=%u lower=%.17g exact=%.17g\n", dim, trial, lower, exact);
                    return 1;
                }
            } else {
                ++fallback;
            }
            // Exercise the actual dispatcher and cutoff: equal and nearer
            // candidates must always survive; no tolerance hides a wrong skip.
            const double distance = std::sqrt(exact);
            const double cutoffs[] = {distance, std::nextafter(distance, INFINITY),
                                      std::nextafter(distance, 0.0), distance * 0.5};
            for (double worst : cutoffs) {
                double selected_sum = 0.0, selected_lower = 0.0, cutoff = 0.0;
                const int status = mvdb_stage2_test_exact_screen(
                    a.data(), b.data(), dim, worst, &selected_sum, &selected_lower, &cutoff);
                if (status < 1 || selected_lower > exact ||
                    (status == 2 && !(distance > worst))) {
                    std::printf("FAIL dispatch dim=%zu trial=%u status=%d\n", dim, trial, status);
                    return 1;
                }
                // Exercise the production coarse-to-fine selector as well as
                // the independent legacy binary64 screen. Repeated difficult
                // inputs must remain safe after the coarse pass is disabled.
                unsigned misses = 0;
                double adaptive_lower = 0.0;
                const size_t repetitions = trial % 64 == 0 ? 32 : 1;
                if (mvdb_test_exact_selector_sequence(a.data(), b.data(), dim,
                        cutoff, repetitions, &adaptive_lower, &misses) != 1 ||
                    adaptive_lower > exact ||
                    (adaptive_lower > cutoff && !(distance > worst)) ||
                    (enabled && lower > cutoff && adaptive_lower != lower)) {
                    std::printf("FAIL adaptive bound dim=%zu trial=%u\n", dim, trial);
                    return 1;
                }
                ++checked;
            }
        }
    }
    std::vector<float> a(128, 2.0f), b(128, 1.0f);
    double sum = 0.0, lower = 0.0;
    unsigned misses = 0;
    if (mvdb_test_exact_selector_sequence(a.data(), b.data(), a.size(),
            64.0, 64, &lower, &misses) != 1 || misses != 0 || lower <= 64.0) {
        std::puts("FAIL coarse selector activation");
        return 1;
    }
    if (mvdb_test_exact_selector_sequence(a.data(), b.data(), a.size(),
            127.999999, 64, &lower, &misses) != 1 || misses != 16 ||
            lower <= 127.999999 || lower > 128.0) {
        std::puts("FAIL coarse selector backoff/refinement");
        return 1;
    }
    for (int mode : {FE_DOWNWARD, FE_UPWARD, FE_TOWARDZERO}) {
        if (std::fesetround(mode) != 0 ||
            mvdb_test_exact_float_screen(a.data(), b.data(), a.size(), &sum, &lower)) {
            std::puts("FAIL unsupported rounding mode enabled");
            return 1;
        }
    }
    std::fesetround(FE_TONEAREST);
#if defined(__x86_64__)
    const unsigned original = _mm_getcsr();
    for (unsigned flag : {0x40U, 0x8000U}) {
        _mm_setcsr(original | flag);
        const int active = mvdb_test_exact_float_screen(a.data(), b.data(), a.size(), &sum, &lower);
        _mm_setcsr(original);
        if (active) { std::puts("FAIL DAZ/FTZ enabled"); return 1; }
    }
#endif
    if (accelerated < 1000 || fallback < 1000) {
        std::puts("FAIL insufficient fast-path/fallback coverage");
        return 1;
    }
    std::printf("PASS float screen: checks=%zu accelerated=%zu fallback=%zu FP_guards=5\n",
                checked, accelerated, fallback);
    return 0;
}
