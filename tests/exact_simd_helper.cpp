// Focused test-only harness for the certified exact lower-bound screen.  Every
// enabled candidate/query pair is evaluated by both the original f32/f32
// kernel and the prepared-query stack/heap path; status, cutoff, SIMD sum and
// lower bound must match bit for bit.  Link the production sources with
// MVDB_STAGE2_TEST_COUNTERS; a second build with MVDB_STAGE2_TEST_NO_SIMD
// verifies the safe disabled path.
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
extern "C" int mvdb_stage2_test_exact_next_down(double adjusted,
                                                double *lower_bound);
extern "C" int mvdb_stage2_test_exact_screen(
    const float *candidate, const float *query, std::size_t dim,
    double worst_distance, double *simd_sum, double *lower_bound,
    double *cutoff_sq);
extern "C" int mvdb_stage2_test_exact_cutoff(double worst_distance,
                                             double *cutoff_sq);
extern "C" int mvdb_stage2_test_exact_screen_prepared(
    const float *candidate, const float *query, std::size_t dim,
    double worst_distance, double *simd_sum, double *lower_bound,
    double *cutoff_sq, int *prepared_kind);
extern "C" int mvdb_stage2_test_exact_ordered_sq(
    const float *candidate, const float *query, std::size_t dim,
    int use_prepared, double *ordered_sq);

namespace {

std::uint64_t double_bits(double value) {
    std::uint64_t bits = 0;
    std::memcpy(&bits, &value, sizeof(bits));
    return bits;
}

bool same_double(double a, double b) {
    return double_bits(a) == double_bits(b);
}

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
    const std::size_t dim = a.size();
    double ordered_raw_sq = 0.0;
    double ordered_prep_sq = 0.0;
    mvdb_stage2_test_exact_ordered_sq(a.data(), b.data(), dim, 0,
                                      &ordered_raw_sq);
    mvdb_stage2_test_exact_ordered_sq(a.data(), b.data(), dim, 1,
                                      &ordered_prep_sq);
    if (!same_double(ordered_raw_sq, exact_sq) ||
        !same_double(ordered_prep_sq, exact_sq)) {
        std::printf("FAIL %s ordered_sq bit mismatch\n", name.c_str());
        return false;
    }
    const int expected_kind =
        dim >= 8 && dim <= 65536 ? (dim <= 128 ? 1 : 2) : 0;

    // Run the unchanged f32/f32 directoracle and the prepared-query path on
    // the same candidate/query/worst triple.  Successful screens must agree
    // in status, cutoff and the uint64 bit patterns of both the SIMD sum and
    // the downward-rounded lower bound.
    auto compare_paths = [&](double worst, double &old_sum, double &old_lower,
                             double &old_cutoff, int &old_status,
                             double &prepared_sum, double &prepared_lower,
                             double &prepared_cutoff,
                             int &prepared_status, int &kind) {
        old_status = mvdb_stage2_test_exact_screen(
            a.data(), b.data(), dim, worst, &old_sum, &old_lower, &old_cutoff);
        prepared_status = mvdb_stage2_test_exact_screen_prepared(
            a.data(), b.data(), dim, worst, &prepared_sum, &prepared_lower,
            &prepared_cutoff, &kind);
        if (old_status != prepared_status) {
            std::printf("FAIL %s prepared status %d != old %d (worst %.17g)\n",
                        name.c_str(), prepared_status, old_status, worst);
            return false;
        }
        if (kind != expected_kind) {
            std::printf("FAIL %s prepared kind %d expected %d\n",
                        name.c_str(), kind, expected_kind);
            return false;
        }
        if (old_status > 0 &&
            (!same_double(old_sum, prepared_sum) ||
             !same_double(old_lower, prepared_lower) ||
             !same_double(old_cutoff, prepared_cutoff))) {
            std::printf("FAIL %s prepared bits differ from old (worst %.17g)\n",
                        name.c_str(), worst);
            return false;
        }
        return true;
    };

    double old_sum = 0.0;
    double old_lower = 0.0;
    double old_cutoff = 0.0;
    double prepared_sum = 0.0;
    double prepared_lower = 0.0;
    double prepared_cutoff = 0.0;
    int old_status = 0;
    int prepared_status = 0;
    int kind = 0;

    if (!compare_paths(exact, old_sum, old_lower, old_cutoff, old_status,
                       prepared_sum, prepared_lower, prepared_cutoff,
                       prepared_status, kind)) {
        return false;
    }
    if (old_status != 1) {
        std::printf("FAIL %s equality/tie was skipped status=%d\n",
                    name.c_str(), old_status);
        return false;
    }
    ++checks;
    if (!std::isfinite(old_sum) || !std::isfinite(old_lower) ||
        !std::isfinite(old_cutoff) || old_lower < 0.0) {
        std::printf("FAIL %s nonfinite SIMD/lower/cutoff\n", name.c_str());
        return false;
    }
    // Sequential scalar reference proof: the SIMD bound must stay at or below
    // the scalar squared sum, while the tie cutoff must stay strictly above
    // it so an equal-distance candidate can never be certified away.
    if (!(old_lower <= exact_sq) || !(old_cutoff > exact_sq) ||
        !(old_lower <= old_cutoff)) {
        std::printf("FAIL %s unsafe tie bound lower=%.17g exact=%.17g "
                    "cutoff=%.17g\n", name.c_str(), old_lower, exact_sq,
                    old_cutoff);
        return false;
    }

    if (exact > 0.0) {
        if (!compare_paths(exact * 0.5, old_sum, old_lower, old_cutoff,
                           old_status, prepared_sum, prepared_lower,
                           prepared_cutoff, prepared_status, kind)) {
            return false;
        }
        if (old_status != 2) {
            std::printf("FAIL %s worse-by-2x was not certified status=%d\n",
                        name.c_str(), old_status);
            return false;
        }
        if (!(old_lower > old_cutoff)) {
            std::printf("FAIL %s certified skip without lower>cutoff\n",
                        name.c_str());
            return false;
        }
        ++checks;
    }

    if (!compare_paths(exact * 2.0, old_sum, old_lower, old_cutoff,
                       old_status, prepared_sum, prepared_lower,
                       prepared_cutoff, prepared_status, kind)) {
        return false;
    }
    if (old_status != 1) {
        std::printf("FAIL %s better candidate was skipped status=%d\n",
                    name.c_str(), old_status);
        return false;
    }
    ++checks;

    // Near-cutoff probes exercise the strict rejection boundary without
    // weakening the exact-distance tie check above.  A candidate whose true
    // distance is above the cutoff source may be skipped; a candidate whose
    // true distance is at or below it must be rechecked.
    const double near_below =
        exact > 0.0 ? std::nextafter(exact, 0.0) : 0.0;
    if (!compare_paths(near_below, old_sum, old_lower, old_cutoff, old_status,
                       prepared_sum, prepared_lower, prepared_cutoff,
                       prepared_status, kind)) {
        return false;
    }
    if (old_status < 1 ||
        (old_status == 2 &&
         (!(old_lower > old_cutoff) || !(near_below < exact)))) {
        std::printf("FAIL %s near-cutoff-below status=%d unsafe\n",
                    name.c_str(), old_status);
        return false;
    }
    ++checks;

    const double near_above =
        std::nextafter(exact, std::numeric_limits<double>::infinity());
    if (!compare_paths(near_above, old_sum, old_lower, old_cutoff, old_status,
                       prepared_sum, prepared_lower, prepared_cutoff,
                       prepared_status, kind)) {
        return false;
    }
    if (old_status != 1) {
        std::printf("FAIL %s near-cutoff-above candidate was skipped status=%d\n",
                    name.c_str(), old_status);
        return false;
    }
    ++checks;
    return true;
}

bool prepared_path_disabled() {
    float a[8] = {};
    float b[8] = {};
    double sum = 0.0;
    double lower = 0.0;
    double cutoff = 0.0;
    int kind = -1;
    const int status = mvdb_stage2_test_exact_screen_prepared(
        a, b, 8, 1.0, &sum, &lower, &cutoff, &kind);
    return status == 0 && kind == -1;
}

bool run_environment_guards() {
    const int original_round = std::fegetround();
    if (std::fesetround(FE_UPWARD) != 0 ||
        mvdb_stage2_test_exact_state() != 0 ||
        !prepared_path_disabled()) {
        std::printf("FAIL non-RNE state was trusted\n");
        std::fesetround(original_round);
        return false;
    }
    std::fesetround(original_round);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const unsigned original_csr = _mm_getcsr();
    _mm_setcsr(original_csr | 0x0040U);
    if (mvdb_stage2_test_exact_state() != 0 || !prepared_path_disabled()) {
        std::printf("FAIL DAZ=1 state was trusted\n");
        _mm_setcsr(original_csr);
        return false;
    }
    _mm_setcsr(original_csr | 0x8000U);
    if (mvdb_stage2_test_exact_state() != 0 || !prepared_path_disabled()) {
        std::printf("FAIL FTZ=1 state was trusted\n");
        _mm_setcsr(original_csr);
        return false;
    }
    _mm_setcsr(original_csr & ~0x1F80U);
    if (mvdb_stage2_test_exact_state() != 0 || !prepared_path_disabled()) {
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

// Independent reference for the old screen sequence: nextafter toward -inf,
// then the negative-value clamp to +0.0.
double old_next_down_nonnegative(double value) {
    const double lowered =
        std::nextafter(value, -std::numeric_limits<double>::infinity());
    return lowered < 0.0 ? 0.0 : lowered;
}

bool check_next_down(double value, std::size_t &checks) {
    double actual = -1.0;
    const int status = mvdb_stage2_test_exact_next_down(value, &actual);
    const std::uint64_t value_bits = double_bits(value);
    if (status != 1) {
        std::printf("FAIL next_down status=%d for %.17g bits=%016llx\n",
                    status, value,
                    static_cast<unsigned long long>(value_bits));
        return false;
    }
    const double expected = old_next_down_nonnegative(value);
    if (!same_double(actual, expected)) {
        std::printf("FAIL next_down bits value=%016llx expected=%016llx "
                    "actual=%016llx\n",
                    static_cast<unsigned long long>(value_bits),
                    static_cast<unsigned long long>(double_bits(expected)),
                    static_cast<unsigned long long>(double_bits(actual)));
        return false;
    }
    if (actual < 0.0) {
        std::printf("FAIL next_down negative output for %016llx\n",
                    static_cast<unsigned long long>(value_bits));
        return false;
    }
    ++checks;
    return true;
}

bool check_next_down_rejected(double value, std::size_t &checks) {
    // Ordinary finite sentinel: rejection must not modify its exact bits.
    double actual = 42.5;
    const std::uint64_t sentinel_bits = double_bits(actual);
    const int status = mvdb_stage2_test_exact_next_down(value, &actual);
    if (status != -1) {
        std::printf("FAIL next_down invalid status=%d bits=%016llx\n",
                    status,
                    static_cast<unsigned long long>(double_bits(value)));
        return false;
    }
    if (double_bits(actual) != sentinel_bits) {
        std::printf("FAIL next_down invalid output touched input=%016llx "
                    "actual=%016llx\n",
                    static_cast<unsigned long long>(double_bits(value)),
                    static_cast<unsigned long long>(double_bits(actual)));
        return false;
    }
    ++checks;
    return true;
}

bool run_next_down(std::size_t &checks) {
    const double infinity = std::numeric_limits<double>::infinity();
    const double values[] = {
        0.0,
        -0.0,
        std::numeric_limits<double>::denorm_min(),
        std::nextafter(std::numeric_limits<double>::denorm_min(), 1.0),
        std::nextafter(std::numeric_limits<double>::min(), 0.0),
        std::numeric_limits<double>::min(),
        std::nextafter(std::numeric_limits<double>::min(), infinity),
        std::nextafter(0x1p-1, 0.0),
        0x1p-1,
        std::nextafter(0x1p-1, infinity),
        std::nextafter(1.0, 0.0),
        1.0,
        std::nextafter(1.0, infinity),
        std::nextafter(2.0, 0.0),
        2.0,
        std::nextafter(2.0, infinity),
        std::nextafter(0x1p1023, 0.0),
        0x1p1023,
        std::nextafter(0x1p1023, infinity),
        std::numeric_limits<double>::max(),
    };
    for (double value : values) {
        if (!check_next_down(value, checks)) return false;
    }
    // Deterministic finite, nonnegative binary64 bit patterns, including
    // zeros, subnormals, normals and the largest finite value.
    std::mt19937_64 rng(0x4E455854444F574EULL);
    std::uniform_int_distribution<std::uint64_t> finite_bits(
        0, 0x7FEFFFFFFFFFFFFFULL);
    for (int i = 0; i < 64; ++i) {
        const std::uint64_t bits = finite_bits(rng);
        double value = 0.0;
        std::memcpy(&value, &bits, sizeof(value));
        if (!check_next_down(value, checks)) return false;
    }
    // Nonfinite and negative inputs are outside the screen's contract: status
    // -1 and an untouched output pointer.
    if (!check_next_down_rejected(-1.0, checks)) return false;
    if (!check_next_down_rejected(
            -std::numeric_limits<double>::denorm_min(), checks)) {
        return false;
    }
    if (!check_next_down_rejected(-infinity, checks)) return false;
    if (!check_next_down_rejected(infinity, checks)) return false;
    if (!check_next_down_rejected(
            std::numeric_limits<double>::quiet_NaN(), checks)) {
        return false;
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
    // Query-side subnormal conversion exercises prepared materialization.
    std::vector<float> sub_candidate(dim, 0.0f);
    std::vector<float> sub_query(
        dim, -std::numeric_limits<float>::denorm_min());
    if (!run_case("query_min_subnormal_" + std::to_string(dim),
                  sub_candidate, sub_query, checks)) {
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
    // Tail dominance: the last (up to) four coordinates use 1.0f versus
    // 0.001f, whose float32 subtraction rounds away from the exact binary64
    // difference.  A tail that subtracts in float32 before casting can make
    // the certified lower bound exceed the true distance, so run_case's
    // equality check fails.  The same pair also lands in the four-wide
    // remainder on some dimensions.
    std::vector<float> tail_a(dim, 0.0f);
    std::vector<float> tail_b(dim, 0.0f);
    for (std::size_t i = 0; i < dim; ++i) {
        if (i + 4 >= dim) {
            tail_a[i] = 1.0f;
            tail_b[i] = 0.001f;
        }
    }
    if (!run_case("float_subtraction_tail_" + std::to_string(dim), tail_a,
                  tail_b, checks)) {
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
        if (!prepared_path_disabled()) {
            std::printf("FAIL prepared path eligible while SIMD disabled/unsafe\n");
            return 1;
        }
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
    std::size_t next_down_checks = 0;
    if (!run_cutoffs(checks)) return 1;
    if (!run_next_down(next_down_checks)) return 1;
    const std::size_t dimensions[] = {
        1, 3, 4, 7, 8, 9, 15, 16, 17, 31, 32, 33, 127, 128, 129, 65535,
        65536,
    };
    for (std::size_t dim : dimensions) {
        if (!run_dimension(dim, rng, checks)) return 1;
    }
    std::printf("PASS exact_simd checks=%zu\n", checks);
    std::printf("PASS exact_simd next_down_checks=%zu\n", next_down_checks);
    return 0;
}
