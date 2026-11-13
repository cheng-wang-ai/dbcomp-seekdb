// Validate hoisted thresholds against the original conservative expression,
// particularly the first binary32 value ABOVE each rounded threshold.
#include <cfenv>
#include <cmath>
#include <cfloat>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <random>
#if defined(__x86_64__)
#include <xmmintrin.h>
#endif

extern "C" int mvdb_stage2_test_exact_state();
extern "C" int mvdb_test_exact_float_threshold(double, size_t, float *);

int main() {
    if (!mvdb_stage2_test_exact_state()) return 77;
    std::mt19937_64 rng(0xB0322026U);
    size_t enabled = 0, disabled = 0, checks = 0;
    for (size_t dim = 0; dim <= 4097; ++dim) {
        for (unsigned trial = 0; trial < 96; ++trial) {
            double cutoff;
            if (trial == 0) cutoff = 0.0;
            else if (trial == 1) cutoff = std::numeric_limits<double>::denorm_min();
            else if (trial == 2) cutoff = FLT_MAX;
            else if (trial == 3) cutoff = std::numeric_limits<double>::max();
            else if (trial == 4) cutoff = INFINITY;
            else if (trial == 5) cutoff = -1.0;
            else if (trial == 6) cutoff = NAN;
            else {
                uint64_t bits = rng() & 0x7fffffffffffffffULL;
                std::memcpy(&cutoff, &bits, sizeof(bits));
            }
            float threshold = 0;
            if (!mvdb_test_exact_float_threshold(cutoff, dim, &threshold)) {
                ++disabled;
                continue;
            }
            ++enabled;
            if (dim < 32 || dim > 4096 || !std::isfinite(cutoff) || cutoff < 0 ||
                !std::isfinite(threshold) || threshold < 0) return 1;
            uint32_t bits = static_cast<uint32_t>(rng()) & 0x7fffffffU;
            float random_sum;
            std::memcpy(&random_sum, &bits, sizeof(bits));
            const float sums[] = {threshold, std::nextafter(threshold, INFINITY),
                std::nextafter(std::nextafter(threshold, INFINITY), INFINITY),
                std::nextafter(threshold, 0.0f), FLT_MAX, random_sum};
            for (float sum : sums) {
                if (!std::isfinite(sum) || !(sum > threshold)) continue;
                const double allowance = 8.0 * dim * FLT_MIN;
                const double margin = (8.0 * dim + 64.0) * 0x1p-24;
                const double adjusted = static_cast<double>(sum) * (1.0 - margin) - allowance;
                const double lower = std::nextafter(adjusted, -INFINITY);
                if (!(sum > allowance) || !(lower > cutoff)) {
                    std::printf("FAIL dim=%zu cutoff=%.17g sum=%.9g threshold=%.9g lower=%.17g\n",
                                dim, cutoff, sum, threshold, lower);
                    return 1;
                }
                ++checks;
            }
        }
    }
    float threshold;
    for (int mode : {FE_DOWNWARD, FE_UPWARD, FE_TOWARDZERO}) {
        if (std::fesetround(mode) || mvdb_test_exact_float_threshold(100, 128, &threshold)) return 1;
    }
    std::fesetround(FE_TONEAREST);
#if defined(__x86_64__)
    const unsigned original = _mm_getcsr();
    for (unsigned flag : {0x40U, 0x8000U}) {
        _mm_setcsr(original | flag);
        const int active = mvdb_test_exact_float_threshold(100, 128, &threshold);
        _mm_setcsr(original);
        if (active) return 1;
    }
#endif
    if (enabled < 100000 || disabled < 100000 || checks < 300000) return 1;
    std::printf("PASS threshold: enabled=%zu disabled=%zu strict_bound_checks=%zu FP_guards=5\n",
                enabled, disabled, checks);
}
