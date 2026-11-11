// Focused test-only harness for the certified exact lower-bound screen.
// Link the production sources with MVDB_STAGE2_TEST_COUNTERS; a second build
// with MVDB_STAGE2_TEST_NO_SIMD verifies the safe disabled path.
// Example (root-owned execution; no Makefile change):
//   g++ -std=c++17 -O2 -ffp-contract=off -fno-fast-math
//       -fexcess-precision=standard -DMVDB_STAGE1_TEST_COUNTERS
//       -DMVDB_STAGE2_TEST_COUNTERS -Isrc src/db.cpp src/json.cpp src/sql.cpp
//       src/util.cpp tests/exact_simd_helper.cpp -o exact_simd_helper
#include <cfenv>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <random>
#include <string>
#include <vector>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <xmmintrin.h>
#endif

extern "C" int mvdb_stage2_test_exact_state();
extern "C" int mvdb_stage2_test_exact_screen(
    const float *candidate, const float *query, std::size_t dim,
    double worst_distance, double *simd_sum, double *lower_bound,
    double *cutoff_sq);
extern "C" int mvdb_stage2_test_exact_cutoff(double worst_distance,
                                             double *cutoff_sq);

namespace {

double scalar_squared_sum(const std::vector<float> &a,
                          const std::vector<float> &b) {
    double sum = 0.0;
    for (std::size_t i = 0; i < a.size(); ++i) {
        const double difference =
            static_cast<double>(a[i]) - static_cast<double>(b[i]);
        sum += difference * difference;
    }
    return sum;
}

bool run_case(const std::string &name, const std::vector<float> &a,
              const std::vector<float> &b, std::size_t &checks) {
    const double exact_sq = scalar_squared_sum(a, b);
    if (!std::isfinite(exact_sq) || exact_sq < 0.0) {
        std::printf("FAIL %s nonfinite scalar reference\n", name.c_str());
        return false;
    }
    const double exact = std::sqrt(exact_sq);
    double simd = 0.0;
    double lower = 0.0;
    double cutoff = 0.0;

    int status = mvdb_stage2_test_exact_screen(
        a.data(), b.data(), a.size(), exact, &simd, &lower, &cutoff);
    if (status != 1) {
        std::printf("FAIL %s equality/tie was skipped status=%d\n",
                    name.c_str(), status);
        return false;
    }
    ++checks;
    if (!std::isfinite(simd) || !std::isfinite(lower) ||
        !std::isfinite(cutoff) || lower < 0.0) {
        std::printf("FAIL %s nonfinite SIMD/lower/cutoff\n", name.c_str());
        return false;
    }

    if (exact > 0.0) {
        status = mvdb_stage2_test_exact_screen(
            a.data(), b.data(), a.size(), exact * 0.5, &simd, &lower, &cutoff);
        if (status != 2) {
            std::printf("FAIL %s worse-by-2x was not certified status=%d\n",
                        name.c_str(), status);
            return false;
        }
        if (!(lower > cutoff)) {
            std::printf("FAIL %s certified skip without lower>cutoff\n",
                        name.c_str());
            return false;
        }
        ++checks;
    }

    status = mvdb_stage2_test_exact_screen(
        a.data(), b.data(), a.size(), exact * 2.0, &simd, &lower, &cutoff);
    if (status != 1) {
        std::printf("FAIL %s better candidate was skipped status=%d\n",
                    name.c_str(), status);
        return false;
    }
    ++checks;
    return true;
}

bool run_environment_guards() {
    const int original_round = std::fegetround();
    if (std::fesetround(FE_UPWARD) != 0 ||
        mvdb_stage2_test_exact_state() != 0) {
        std::printf("FAIL non-RNE state was trusted\n");
        std::fesetround(original_round);
        return false;
    }
    std::fesetround(original_round);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const unsigned original_csr = _mm_getcsr();
    _mm_setcsr(original_csr | 0x0040U);
    if (mvdb_stage2_test_exact_state() != 0) {
        std::printf("FAIL DAZ=1 state was trusted\n");
        _mm_setcsr(original_csr);
        return false;
    }
    _mm_setcsr(original_csr | 0x8000U);
    if (mvdb_stage2_test_exact_state() != 0) {
        std::printf("FAIL FTZ=1 state was trusted\n");
        _mm_setcsr(original_csr);
        return false;
    }
    _mm_setcsr(original_csr & ~0x1F80U);
    if (mvdb_stage2_test_exact_state() != 0) {
        std::printf("FAIL unmasked MXCSR state was trusted\n");
        _mm_setcsr(original_csr);
        return false;
    }
    _mm_setcsr(original_csr);
#endif
    return true;
}

bool run_cutoffs(std::size_t &checks) {
    const double values[] = {
        0.0,
        3.0,
        std::nextafter(3.0, 0.0),
        1.0e100,
        std::numeric_limits<double>::max() / 4.0,
    };
    for (double value : values) {
        double cutoff = 0.0;
        const int status = mvdb_stage2_test_exact_cutoff(value, &cutoff);
        if (value == 0.0) {
            if (status != 1 || !(cutoff > 0.0)) {
                std::printf("FAIL zero cutoff status=%d\n", status);
                return false;
            }
        } else if (value ==
                   std::numeric_limits<double>::max() / 4.0) {
            if (status != -1) {
                std::printf("FAIL overflow cutoff was trusted status=%d\n",
                            status);
                return false;
            }
        } else {
            const double upper = std::nextafter(
                value, std::numeric_limits<double>::infinity());
            const double expected = std::nextafter(
                upper * upper, std::numeric_limits<double>::infinity());
            if (status != 1 || cutoff != expected) {
                std::printf("FAIL cutoff rounding at %.17g\n", value);
                return false;
            }
        }
        ++checks;
    }
    return true;
}

bool run_dimension(std::size_t dim, std::mt19937_64 &rng, std::size_t &checks) {
    std::uniform_real_distribution<double> distribution(-1.0, 1.0);
    std::vector<float> a(dim);
    std::vector<float> b(dim);
    for (std::size_t i = 0; i < dim; ++i) {
        a[i] = static_cast<float>(distribution(rng));
        b[i] = static_cast<float>(distribution(rng));
    }
    if (!run_case("random_" + std::to_string(dim), a, b, checks)) {
        return false;
    }
    // Signed zero / subnormal / maximum-exponent adversarial pairs.
    std::vector<float> zero_a(dim, -0.0f);
    std::vector<float> zero_b(dim, 0.0f);
    if (!run_case("signed_zero_" + std::to_string(dim), zero_a, zero_b,
                  checks)) {
        return false;
    }
    std::vector<float> sub_a(
        dim, std::numeric_limits<float>::denorm_min());
    std::vector<float> sub_b(dim, 0.0f);
    if (!run_case("min_subnormal_" + std::to_string(dim), sub_a, sub_b,
                  checks)) {
        return false;
    }
    std::vector<float> max_a(
        dim, std::numeric_limits<float>::max());
    std::vector<float> max_b(
        dim, -std::numeric_limits<float>::max());
    if (!run_case("max_exponent_" + std::to_string(dim), max_a, max_b,
                  checks)) {
        return false;
    }
    std::vector<float> spread_a(dim);
    std::vector<float> spread_b(dim);
    for (std::size_t i = 0; i < dim; ++i) {
        const int exponent = static_cast<int>(i % 250) - 125;
        spread_a[i] = std::ldexp(1.0f, exponent);
        spread_b[i] = (i % 3 == 0) ? 0.0f : -spread_a[i];
    }
    if (!run_case("exponent_spread_" + std::to_string(dim), spread_a,
                  spread_b, checks)) {
        return false;
    }
    return true;
}

}  // namespace

int main(int argc, char **argv) {
    const bool expect_disabled =
        argc > 1 && std::strcmp(argv[1], "--expect-disabled") == 0;
    const int enabled = mvdb_stage2_test_exact_state();
    if (enabled == 0) {
        if (!expect_disabled) {
            std::printf("DISABLED exact SIMD unavailable/unsafe; scalar path\n");
        } else {
            std::printf("PASS exact SIMD disabled fallback\n");
        }
        return 0;
    }
    if (expect_disabled) {
        std::printf("FAIL exact SIMD unexpectedly enabled\n");
        return 1;
    }
    if (!run_environment_guards()) return 1;
    std::mt19937_64 rng(0x5A17C0DEULL);
    std::size_t checks = 0;
    if (!run_cutoffs(checks)) return 1;
    const std::size_t dimensions[] = {7, 8, 9, 16, 17, 64, 257, 1024, 65536};
    for (std::size_t dim : dimensions) {
        if (!run_dimension(dim, rng, checks)) return 1;
    }
    std::printf("PASS exact_simd checks=%zu\n", checks);
    return 0;
}
