#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "db.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sched.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cfloat>
#include <cfenv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <limits>
#include <memory>
#include <new>
#include <numeric>
#include <queue>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <type_traits>
#include <unordered_set>
#include <utility>
#include <vector>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#define MVDB_ANN_X86_INTRINSICS 1
#endif

#include "util.h"

#ifdef MVDB_STAGE1_TEST_COUNTERS
extern "C" {
uint64_t mvdb_stage1_candidate_rows = 0;
uint64_t mvdb_byte_screen_rejections = 0;
uint64_t mvdb_byte_screen_queries = 0;
int mvdb_test_byte_alloc_fail = 0;
int mvdb_test_byte_dot_alloc_fail = 0;
int mvdb_test_parallel_mode = 0;
int mvdb_test_parallel_start_fail = 0;
int mvdb_test_parallel_task_throw = 0;
uint64_t mvdb_test_parallel_queries = 0;
uint64_t mvdb_test_parallel_main_rows = 0;
uint64_t mvdb_test_parallel_worker_rows = 0;
uint64_t mvdb_test_parallel_resource_reads = 0;
uint64_t mvdb_byte_dot_queries = 0;
uint64_t mvdb_fused_float_rejections = 0;
uint64_t mvdb_fused_float_checked = 0;
uint64_t mvdb_stage1_full_scan_rows = 0;
uint64_t mvdb_stage1_eq_lookups = 0;
uint64_t mvdb_stage1_eq_absent = 0;
uint64_t mvdb_stage1_wal_capacity_last = 0;
uint64_t mvdb_stage1_wal_capacity_max = 0;
uint64_t mvdb_stage1_equality_preflight_rejects = 0;
uint64_t mvdb_stage1_equality_reject_need = 0;
uint64_t mvdb_stage1_equality_reject_budget = 0;
uint64_t mvdb_stage1_equality_order_requested = 0;
uint64_t mvdb_stage1_extension_peak_rejects = 0;
uint64_t mvdb_stage1_extension_peak_need = 0;
uint64_t mvdb_stage1_extension_peak_budget = 0;
uint64_t mvdb_stage1_compact_winner_replacements = 0;
uint64_t mvdb_stage1_extension_attempts = 0;
uint64_t mvdb_stage1_extension_pre_mutation_rejects = 0;
uint64_t mvdb_stage1_extension_post_install_failures = 0;
// Narrow test-only failure hook for the post-install publication path.  The
// production build never defines MVDB_STAGE1_TEST_COUNTERS and therefore never
// sees this symbol or branch.  The helper arms it immediately before one
// extension query; it throws once after the first destination scalar has been
// moved, exercising the existing catch/invalidate handling.
int mvdb_stage1_test_extension_install_throw = 0;
// Stage8-only focused counters.  They are compiled only into the test helper
// and never affect production output or behavior.
uint64_t mvdb_stage1_test_compact_budget = 0;
uint64_t mvdb_stage8_compact_build_attempts = 0;
uint64_t mvdb_stage8_compact_build_successes = 0;
uint64_t mvdb_stage8_compact_build_rejects = 0;
uint64_t mvdb_stage8_compact_topk_successes = 0;
uint64_t mvdb_stage8_topk_delayed = 0;
uint64_t mvdb_stage8_ann_delayed = 0;
uint64_t mvdb_stage8_negative_hits = 0;
uint64_t mvdb_stage8_negative_evictions = 0;
uint64_t mvdb_stage8_known_col_marks = 0;
uint64_t mvdb_stage8_known_col_hits = 0;
uint64_t mvdb_stage8_ivf_peak_rejects = 0;
// Stage8 row-I/O/recovery instrumentation.  Compiled only into the test
// helper; production has no counter state and no output change.
uint64_t mvdb_stage8_pread_attempts = 0;
uint64_t mvdb_stage8_row_decodes = 0;
uint64_t mvdb_stage8_recovery_window_fills = 0;
}
#endif

#ifdef MVDB_STAGE2_TEST_COUNTERS
extern "C" {
uint64_t mvdb_stage2_ann_build_attempts = 0;
uint64_t mvdb_stage2_ann_builds = 0;
uint64_t mvdb_stage2_ann_build_rejects = 0;
uint64_t mvdb_stage2_ann_queries = 0;
uint64_t mvdb_stage2_ann_exact_fallbacks = 0;
uint64_t mvdb_stage2_ann_simd_queries = 0;
uint64_t mvdb_stage2_ann_probes = 0;
uint64_t mvdb_stage2_ann_clusters = 0;
uint64_t mvdb_stage2_ann_candidates = 0;
uint64_t mvdb_stage2_ann_shortlist = 0;
uint64_t mvdb_stage2_ann_exact_reranks = 0;
uint64_t mvdb_stage2_ann_nprobe_last = 0;
uint64_t mvdb_stage2_ann_contiguous_queries = 0;
uint64_t mvdb_stage2_ann_contiguous_rows = 0;
uint64_t mvdb_stage2_ann_eq_bucket_queries = 0;
uint64_t mvdb_stage2_ann_eq_bucket_rows = 0;
uint64_t mvdb_stage2_ann_quality_ppm = 0;
uint64_t mvdb_stage2_ann_skipped_clusters = 0;
uint64_t mvdb_stage2_ann_proactive_truncations = 0;
uint64_t mvdb_stage2_ann_preflight_fallbacks = 0;
uint64_t mvdb_stage2_ann_mandatory_probes_last = 0;
uint64_t mvdb_stage2_ann_complete_underfulls = 0;
uint64_t mvdb_stage2_ann_incomplete_underfulls = 0;
uint64_t mvdb_stage2_ann_flat_builds = 0;
uint64_t mvdb_stage2_ann_cluster_builds = 0;
uint64_t mvdb_stage2_ann_budget_need = 0;
uint64_t mvdb_stage2_ann_budget_limit = 0;
uint64_t mvdb_stage2_ann_heap_stack_queries = 0;
uint64_t mvdb_stage2_ann_heap_vector_queries = 0;
uint64_t mvdb_stage2_ann_heap_replacements = 0;
uint64_t mvdb_stage2_exact_simd_rows = 0;
uint64_t mvdb_stage2_exact_certified_skips = 0;
uint64_t mvdb_stage2_exact_scalar_rechecks = 0;
uint64_t mvdb_stage2_exact_screen_backoff_rows = 0;
uint64_t mvdb_stage2_exact_screen_recoveries = 0;
uint64_t mvdb_stage2_exact_query_prep_stack_queries = 0;
uint64_t mvdb_stage2_exact_query_prep_heap_queries = 0;
uint64_t mvdb_stage2_exact_query_prep_failures = 0;
uint64_t mvdb_stage2_exact_prepared_stack_rows = 0;
uint64_t mvdb_stage2_exact_prepared_heap_rows = 0;
uint64_t mvdb_stage2_exact_float_query_rows = 0;
// Narrow test-only one-shot fault hook: the next heap query preparation
// throws bad_alloc inside the existing allocation catch, proving that the
// unchanged float-query kernel and SQL error semantics remain the fallback.
int mvdb_stage2_test_exact_prep_throw = 0;
}
#endif

namespace mvdb {
namespace {

// Stage every reference allocation before the WAL can become durable.  Exact
// size()+puts reserves turn repeated small commits into quadratic copying;
// grow geometrically instead, retaining at most roughly 50% spare capacity.
void reserve_row_refs(std::vector<std::pair<int64_t, uint64_t>> &refs,
                      size_t additional) {
    const size_t maximum = refs.max_size();
    if (additional > maximum - refs.size()) {
        throw std::length_error("row reference capacity exhausted");
    }
    const size_t required = refs.size() + additional;
    const size_t capacity = refs.capacity();
    if (required <= capacity) return;
    const size_t increment = capacity / 2 + 1;
    const size_t grown = increment > maximum - capacity
                             ? maximum
                             : capacity + increment;
    refs.reserve(std::max(required, grown));
}


constexpr uint32_t kLogMagic = 0x314C564DU;  // "MVL1" on disk
constexpr size_t kHeaderSize = 24;
constexpr uint32_t kMaxPayload = 128U * 1024U * 1024U;
constexpr size_t kMaxTableColumns = 4096;

struct RawRecord {
    uint32_t type = 0;
    uint64_t txid = 0;
    std::string payload;
    uint64_t offset = 0;
    uint64_t next_offset = 0;
};

enum RecordType : uint32_t {
    kTableRecord = 1,
    kIndexRecord = 2,
    kRowPutRecord = 3,
    kRowDeleteRecord = 4,
    kCommitRecord = 5,
};

struct Header {
    uint32_t magic = 0;
    uint32_t type = 0;
    uint64_t txid = 0;
    uint32_t payload_length = 0;
    uint32_t crc = 0;
};

uint64_t mix_u64(uint64_t value) {
    value += 0x9E3779B97F4A7C15ULL;
    value = (value ^ (value >> 30)) * 0xBF58476D1CE4E5B9ULL;
    value = (value ^ (value >> 27)) * 0x94D049BB133111EBULL;
    return value ^ (value >> 31);
}

uint64_t hash_bytes(std::string_view text) {
    uint64_t hash = 1469598103934665603ULL;
    for (unsigned char c : text) {
        hash ^= static_cast<uint64_t>(c);
        hash *= 1099511628211ULL;
    }
    return mix_u64(hash);
}

// Allocation-free counterpart of lower_ascii(a) == lower_ascii(b).  Only
// ASCII A-Z are folded; every other byte is compared as an unsigned byte.
bool ascii_iequals(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        unsigned char left = static_cast<unsigned char>(a[i]);
        unsigned char right = static_cast<unsigned char>(b[i]);
        if (left >= 'A' && left <= 'Z') {
            left = static_cast<unsigned char>(left + ('a' - 'A'));
        }
        if (right >= 'A' && right <= 'Z') {
            right = static_cast<unsigned char>(right + ('a' - 'A'));
        }
        if (left != right) return false;
    }
    return true;
}

bool ann_simd_available() {
#ifdef MVDB_STAGE2_TEST_NO_SIMD
    return false;
#elif defined(MVDB_ANN_X86_INTRINSICS)
    static const bool available = []() {
        __builtin_cpu_init();
        return __builtin_cpu_supports("avx2") &&
               __builtin_cpu_supports("fma");
    }();
    return available;
#else
    return false;
#endif
}

bool ann_avx512_available() {
#if defined(MVDB_STAGE2_TEST_NO_SIMD) || defined(MVDB_STAGE2_TEST_FORCE_AVX2_ONLY)
    return false;
#elif defined(MVDB_ANN_X86_INTRINSICS)
    static const bool available = []() {
        __builtin_cpu_init();
        return __builtin_cpu_supports("avx512f") &&
               __builtin_cpu_supports("avx2") &&
               __builtin_cpu_supports("fma");
    }();
    return available;
#else
    return false;
#endif
}

#ifdef MVDB_ANN_X86_INTRINSICS
// Approximate squared sum, never an exact ranking key. The exact path may
// use it only through the conservative lower-bound wrapper below. Four 8-lane FMA
// accumulators consume 32 coordinates per iteration; remaining 8-wide blocks
// continue on the same sum0 chain and a scalar tail covers the rest.  The
// accumulator join and horizontal reduction orders are fixed so repeated calls
// are deterministic.  The function-local target attribute avoids imposing
// AVX2/FMA on the rest of the translation unit.
// Fixed dimensions remove loop/control work in the same one-row kernel.
// Each accumulator receives the identical coordinates in identical order;
// the join and horizontal reduction are unchanged. No exact key uses this sum.
template <size_t Dim>
__attribute__((target("avx2,fma"), always_inline)) inline
float ann_l2_sq_fixed_avx2(const float *a, const float *b) {
    static_assert(Dim == 128 || Dim == 256, "fixed coarse dimensions");
    __m256 sum0 = _mm256_setzero_ps();
    __m256 sum1 = _mm256_setzero_ps();
    __m256 sum2 = _mm256_setzero_ps();
    __m256 sum3 = _mm256_setzero_ps();
#pragma GCC unroll 8
    for (size_t i = 0; i < Dim; i += 32) {
        const __m256 d0 = _mm256_sub_ps(_mm256_loadu_ps(a + i),
                                       _mm256_loadu_ps(b + i));
        const __m256 d1 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 8),
                                       _mm256_loadu_ps(b + i + 8));
        const __m256 d2 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 16),
                                       _mm256_loadu_ps(b + i + 16));
        const __m256 d3 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 24),
                                       _mm256_loadu_ps(b + i + 24));
        sum0 = _mm256_fmadd_ps(d0, d0, sum0);
        sum1 = _mm256_fmadd_ps(d1, d1, sum1);
        sum2 = _mm256_fmadd_ps(d2, d2, sum2);
        sum3 = _mm256_fmadd_ps(d3, d3, sum3);
    }
    const __m256 joined = _mm256_add_ps(
        _mm256_add_ps(sum0, sum1), _mm256_add_ps(sum2, sum3));
    alignas(32) float lanes[8];
    _mm256_store_ps(lanes, joined);
    return ((lanes[0] + lanes[1]) + (lanes[2] + lanes[3])) +
           ((lanes[4] + lanes[5]) + (lanes[6] + lanes[7]));
}

__attribute__((target("avx2,fma")))
float ann_l2_sq_float32_avx2(const float *a, const float *b, size_t count) {
    if (count == 128) return ann_l2_sq_fixed_avx2<128>(a, b);
    if (count == 256) return ann_l2_sq_fixed_avx2<256>(a, b);
    size_t i = 0;
    __m256 sum0 = _mm256_setzero_ps();
    __m256 sum1 = _mm256_setzero_ps();
    __m256 sum2 = _mm256_setzero_ps();
    __m256 sum3 = _mm256_setzero_ps();
    for (; i + 32 <= count; i += 32) {
        const __m256 d0 = _mm256_sub_ps(_mm256_loadu_ps(a + i),
                                        _mm256_loadu_ps(b + i));
        const __m256 d1 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 8),
                                        _mm256_loadu_ps(b + i + 8));
        const __m256 d2 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 16),
                                        _mm256_loadu_ps(b + i + 16));
        const __m256 d3 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 24),
                                        _mm256_loadu_ps(b + i + 24));
        sum0 = _mm256_fmadd_ps(d0, d0, sum0);
        sum1 = _mm256_fmadd_ps(d1, d1, sum1);
        sum2 = _mm256_fmadd_ps(d2, d2, sum2);
        sum3 = _mm256_fmadd_ps(d3, d3, sum3);
    }
    for (; i + 8 <= count; i += 8) {
        const __m256 d = _mm256_sub_ps(_mm256_loadu_ps(a + i),
                                       _mm256_loadu_ps(b + i));
        sum0 = _mm256_fmadd_ps(d, d, sum0);
    }
    const __m256 joined = _mm256_add_ps(
        _mm256_add_ps(sum0, sum1), _mm256_add_ps(sum2, sum3));
    alignas(32) float lanes[8];
    _mm256_store_ps(lanes, joined);
    float total = ((lanes[0] + lanes[1]) + (lanes[2] + lanes[3])) +
                  ((lanes[4] + lanes[5]) + (lanes[6] + lanes[7]));
    for (; i < count; ++i) {
        const float difference = a[i] - b[i];
        total += difference * difference;
    }
    return total;
}

__attribute__((target("avx2,fma")))
bool ann_update_min_sq_avx2(const float *vectors, size_t count,
                            size_t sample_count, const float *centroid,
                            uint32_t dim, double *min_sq) {
    for (size_t j = 0; j < sample_count; ++j) {
        const size_t row = static_cast<size_t>(
            (static_cast<unsigned long long>(j) * count) / sample_count);
        const float *a = vectors + row * static_cast<size_t>(dim);
        size_t i = 0;
        __m256 sum0 = _mm256_setzero_ps();
        __m256 sum1 = _mm256_setzero_ps();
        __m256 sum2 = _mm256_setzero_ps();
        __m256 sum3 = _mm256_setzero_ps();
        for (; i + 32 <= dim; i += 32) {
            const __m256 d0 = _mm256_sub_ps(_mm256_loadu_ps(a + i),
                                            _mm256_loadu_ps(centroid + i));
            const __m256 d1 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 8),
                                            _mm256_loadu_ps(centroid + i + 8));
            const __m256 d2 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 16),
                                            _mm256_loadu_ps(centroid + i + 16));
            const __m256 d3 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 24),
                                            _mm256_loadu_ps(centroid + i + 24));
            sum0 = _mm256_fmadd_ps(d0, d0, sum0);
            sum1 = _mm256_fmadd_ps(d1, d1, sum1);
            sum2 = _mm256_fmadd_ps(d2, d2, sum2);
            sum3 = _mm256_fmadd_ps(d3, d3, sum3);
        }
        for (; i + 8 <= dim; i += 8) {
            const __m256 d = _mm256_sub_ps(_mm256_loadu_ps(a + i),
                                           _mm256_loadu_ps(centroid + i));
            sum0 = _mm256_fmadd_ps(d, d, sum0);
        }
        const __m256 joined = _mm256_add_ps(
            _mm256_add_ps(sum0, sum1), _mm256_add_ps(sum2, sum3));
        alignas(32) float lanes[8];
        _mm256_store_ps(lanes, joined);
        float total = ((lanes[0] + lanes[1]) + (lanes[2] + lanes[3])) +
                      ((lanes[4] + lanes[5]) + (lanes[6] + lanes[7]));
        for (; i < dim; ++i) {
            const float difference = a[i] - centroid[i];
            total += difference * difference;
        }
        if (!std::isfinite(total) || total < 0.0f) return false;
        const double dval = static_cast<double>(total);
        if (dval < min_sq[j]) min_sq[j] = dval;
    }
    return true;
}

__attribute__((target("avx2,fma")))
bool ann_nearest_centroid_avx2(const float *a, const float *centroids,
                               uint32_t clusters, uint32_t dim,
                               uint32_t &best_cluster, double &best_dist) {
    uint32_t best_c = 0;
    double best = std::numeric_limits<double>::infinity();
    uint32_t cluster = 0;
    for (; cluster + 1 < clusters; cluster += 2) {
        const float *b0 = centroids + static_cast<size_t>(cluster) * dim;
        const float *b1 = b0 + dim;
        size_t i = 0;
        __m256 sum0_a = _mm256_setzero_ps();
        __m256 sum1_a = _mm256_setzero_ps();
        __m256 sum2_a = _mm256_setzero_ps();
        __m256 sum3_a = _mm256_setzero_ps();
        __m256 sum0_b = _mm256_setzero_ps();
        __m256 sum1_b = _mm256_setzero_ps();
        __m256 sum2_b = _mm256_setzero_ps();
        __m256 sum3_b = _mm256_setzero_ps();
        for (; i + 32 <= dim; i += 32) {
            const __m256 p0 = _mm256_loadu_ps(a + i);
            const __m256 d0_a = _mm256_sub_ps(p0, _mm256_loadu_ps(b0 + i));
            const __m256 d0_b = _mm256_sub_ps(p0, _mm256_loadu_ps(b1 + i));
            sum0_a = _mm256_fmadd_ps(d0_a, d0_a, sum0_a);
            sum0_b = _mm256_fmadd_ps(d0_b, d0_b, sum0_b);
            const __m256 p1 = _mm256_loadu_ps(a + i + 8);
            const __m256 d1_a = _mm256_sub_ps(p1, _mm256_loadu_ps(b0 + i + 8));
            const __m256 d1_b = _mm256_sub_ps(p1, _mm256_loadu_ps(b1 + i + 8));
            sum1_a = _mm256_fmadd_ps(d1_a, d1_a, sum1_a);
            sum1_b = _mm256_fmadd_ps(d1_b, d1_b, sum1_b);
            const __m256 p2 = _mm256_loadu_ps(a + i + 16);
            const __m256 d2_a = _mm256_sub_ps(p2, _mm256_loadu_ps(b0 + i + 16));
            const __m256 d2_b = _mm256_sub_ps(p2, _mm256_loadu_ps(b1 + i + 16));
            sum2_a = _mm256_fmadd_ps(d2_a, d2_a, sum2_a);
            sum2_b = _mm256_fmadd_ps(d2_b, d2_b, sum2_b);
            const __m256 p3 = _mm256_loadu_ps(a + i + 24);
            const __m256 d3_a = _mm256_sub_ps(p3, _mm256_loadu_ps(b0 + i + 24));
            const __m256 d3_b = _mm256_sub_ps(p3, _mm256_loadu_ps(b1 + i + 24));
            sum3_a = _mm256_fmadd_ps(d3_a, d3_a, sum3_a);
            sum3_b = _mm256_fmadd_ps(d3_b, d3_b, sum3_b);
        }
        for (; i + 8 <= dim; i += 8) {
            const __m256 p = _mm256_loadu_ps(a + i);
            const __m256 da = _mm256_sub_ps(p, _mm256_loadu_ps(b0 + i));
            const __m256 db = _mm256_sub_ps(p, _mm256_loadu_ps(b1 + i));
            sum0_a = _mm256_fmadd_ps(da, da, sum0_a);
            sum0_b = _mm256_fmadd_ps(db, db, sum0_b);
        }
        const __m256 joined_a = _mm256_add_ps(
            _mm256_add_ps(sum0_a, sum1_a), _mm256_add_ps(sum2_a, sum3_a));
        const __m256 joined_b = _mm256_add_ps(
            _mm256_add_ps(sum0_b, sum1_b), _mm256_add_ps(sum2_b, sum3_b));
        alignas(32) float lanes_a[8];
        alignas(32) float lanes_b[8];
        _mm256_store_ps(lanes_a, joined_a);
        _mm256_store_ps(lanes_b, joined_b);
        float total_a = ((lanes_a[0] + lanes_a[1]) + (lanes_a[2] + lanes_a[3])) +
                        ((lanes_a[4] + lanes_a[5]) + (lanes_a[6] + lanes_a[7]));
        float total_b = ((lanes_b[0] + lanes_b[1]) + (lanes_b[2] + lanes_b[3])) +
                        ((lanes_b[4] + lanes_b[5]) + (lanes_b[6] + lanes_b[7]));
        for (; i < dim; ++i) {
            const float diff_a = a[i] - b0[i];
            const float diff_b = a[i] - b1[i];
            total_a += diff_a * diff_a;
            total_b += diff_b * diff_b;
        }
        if (!std::isfinite(total_a) || total_a < 0.0f ||
            !std::isfinite(total_b) || total_b < 0.0f) {
            return false;
        }
        const double da = static_cast<double>(total_a);
        const double db = static_cast<double>(total_b);
        if (da < best) {
            best = da;
            best_c = cluster;
        }
        if (db < best) {
            best = db;
            best_c = cluster + 1;
        }
    }
    for (; cluster < clusters; ++cluster) {
        const float d = ann_l2_sq_float32_avx2(
            a, centroids + static_cast<size_t>(cluster) * dim, dim);
        if (!std::isfinite(d) || d < 0.0f) return false;
        const double dd = static_cast<double>(d);
        if (dd < best) {
            best = dd;
            best_c = cluster;
        }
    }
    best_cluster = best_c;
    best_dist = best;
    return true;
}

__attribute__((target("avx2,fma")))
bool ann_max_abs_avx2(const float *point, size_t count, double &maximum) {
    const __m256 sign_mask = _mm256_set1_ps(-0.0f);
    const __m256i exp_mask = _mm256_set1_epi32(0x7F800000);
    __m256 vmax0 = _mm256_setzero_ps();
    __m256 vmax1 = _mm256_setzero_ps();
    size_t i = 0;
    for (; i + 16 <= count; i += 16) {
        const __m256 v0 = _mm256_loadu_ps(point + i);
        const __m256 v1 = _mm256_loadu_ps(point + i + 8);
        const __m256i nf0 = _mm256_cmpeq_epi32(
            _mm256_and_si256(_mm256_castps_si256(v0), exp_mask), exp_mask);
        const __m256i nf1 = _mm256_cmpeq_epi32(
            _mm256_and_si256(_mm256_castps_si256(v1), exp_mask), exp_mask);
        if (!_mm256_testz_si256(nf0, nf0) || !_mm256_testz_si256(nf1, nf1)) {
            return false;
        }
        vmax0 = _mm256_max_ps(vmax0, _mm256_andnot_ps(sign_mask, v0));
        vmax1 = _mm256_max_ps(vmax1, _mm256_andnot_ps(sign_mask, v1));
    }
    for (; i + 8 <= count; i += 8) {
        const __m256 v = _mm256_loadu_ps(point + i);
        const __m256i nf = _mm256_cmpeq_epi32(
            _mm256_and_si256(_mm256_castps_si256(v), exp_mask), exp_mask);
        if (!_mm256_testz_si256(nf, nf)) return false;
        vmax0 = _mm256_max_ps(vmax0, _mm256_andnot_ps(sign_mask, v));
    }
    const __m256 vmax = _mm256_max_ps(vmax0, vmax1);
    alignas(32) float lanes[8];
    _mm256_store_ps(lanes, vmax);
    float local = lanes[0];
    for (int k = 1; k < 8; ++k) {
        if (lanes[k] > local) local = lanes[k];
    }
    for (; i < count; ++i) {
        const float value = point[i];
        if (!std::isfinite(value)) return false;
        const float absolute = std::fabs(value);
        if (absolute > local) local = absolute;
    }
    maximum = static_cast<double>(local);
    return true;
}

__attribute__((target("avx2,fma")))
void ann_accum_f32_to_f64_avx2(const float *point, double *sum,
                               uint32_t dim) {
    uint32_t i = 0;
    for (; i + 8 <= dim; i += 8) {
        const __m256d p0 = _mm256_cvtps_pd(_mm_loadu_ps(point + i));
        const __m256d p1 = _mm256_cvtps_pd(_mm_loadu_ps(point + i + 4));
        _mm256_storeu_pd(sum + i,
                         _mm256_add_pd(_mm256_loadu_pd(sum + i), p0));
        _mm256_storeu_pd(sum + i + 4,
                         _mm256_add_pd(_mm256_loadu_pd(sum + i + 4), p1));
    }
    for (; i + 4 <= dim; i += 4) {
        const __m256d p = _mm256_cvtps_pd(_mm_loadu_ps(point + i));
        _mm256_storeu_pd(sum + i, _mm256_add_pd(_mm256_loadu_pd(sum + i), p));
    }
    for (; i < dim; ++i) {
        sum[i] += static_cast<double>(point[i]);
    }
}
#endif

// Both the scalar exact path and this SIMD screen first form the same RNE
// binary64 differences d_i = double(a_i) - double(b_i).  Products and the
// ordered scalar sum are rounded; the FMA/vector reduction is also rounded,
// so the SIMD result is never used as an exact key.  For n <= 65536 the
// four-chain structure still has at most 2*n+32 rounding nodes: each SIMD
// coordinate contributes one subtraction node and one fused multiply-add node
// (two per coordinate), the four chain joins add 12 lane additions and the
// horizontal tree adds three more, all inside the +32 allowance.  With
// u=2^-53:
//   p = (2*65536+32)*u, gamma = p/(1-p),
//   (1-gamma)/(1+gamma) > 1 - 2^-32.
// Thus S*(1-2^-32), rounded outward, is a conservative lower bound for the
// exact real sum Q of the common d_i^2.  Rejection requires that bound to be
// strictly above the outward squared cutoff derived from the exact heap sqrt.
// The sequential scalar-double sum remains the only authoritative heap key,
// output distance and tie source.
constexpr double kExactScreenMargin = 0x1p-32;

bool exact_simd_state_ok() {
#if defined(MVDB_ANN_X86_INTRINSICS)
    if (!ann_simd_available()) return false;
    if (!std::numeric_limits<float>::is_iec559 ||
        std::numeric_limits<float>::digits != 24 ||
        !std::numeric_limits<double>::is_iec559 ||
        std::numeric_limits<double>::digits != 53) {
        return false;
    }
    if (std::fegetround() != FE_TONEAREST) return false;
    const unsigned csr = _mm_getcsr();
    // RC=nearest, DAZ=0, FTZ=0, all MXCSR exception masks set.
    if ((csr & 0x6000U) != 0U) return false;
    if ((csr & 0x0040U) != 0U) return false;
    if ((csr & 0x8000U) != 0U) return false;
    if ((csr & 0x1F80U) != 0x1F80U) return false;
    return true;
#else
    return false;
#endif
}

// 128D exact-screen codes, not storage or output distances. For binary32
// inputs, power-of-two scaling to [-127,127] is exact in binary64. Nearest
// integer residual subtraction is exact (Sterbenz, or a zero code). With
// n=128, gamma_140 < 1.56e-14 bounds ordered-double distance error and the
// residual norm calculation. 2^-32 plus outward rounding safely dominates
// these errors. The triangle bound rejects only distances above the exact
// heap radius; equal distances and PK ties always survive. Full derivation:
// agent/EXACT_BYTE_SCREEN_PROOF.md. Caller owns the immutable cache view.
constexpr size_t kExactByteDimension = 128;
constexpr uint32_t kExactByteMaximum = 128U * 254U * 254U;

bool exact_byte_state_ok() noexcept {
#if defined(MVDB_ANN_X86_INTRINSICS) && defined(__SSE2_MATH__) && \
    !defined(__FAST_MATH__) && \
    (!defined(__FINITE_MATH_ONLY__) || __FINITE_MATH_ONLY__ == 0)
    // Libm calls and outward nextafter may set FP flags. Do not introduce
    // them when x87 exceptions are unmasked, even with SSE masks enabled.
    unsigned short control = 0;
    __asm__ volatile("fnstcw %0" : "=m"(control));
    return (control & 0x003fU) == 0x003fU && exact_simd_state_ok();
#else
    return false;
#endif
}

// Keep optional dot-product instructions out of unsupported/forced-off paths.
bool exact_byte_dot_available() noexcept {
#if defined(MVDB_ANN_X86_INTRINSICS) && !defined(MVDB_STAGE2_TEST_FORCE_AVX2_ONLY)
    static const bool available = [] {
        __builtin_cpu_init();
        return __builtin_cpu_supports("avx512f") &&
               __builtin_cpu_supports("avx512bw") &&
               __builtin_cpu_supports("avx512vl") &&
               __builtin_cpu_supports("avx512vnni");
    }();
    return available;
#else
    return false;
#endif
}

int32_t exact_byte_row_correction_128(const int8_t *codes) noexcept {
    int32_t correction = 0;
    for (size_t d = 0; d < kExactByteDimension; ++d) {
        const int32_t value = codes[d];
        correction += value * value + 256 * value;
    }
    return correction;
}

int32_t exact_byte_prepare_dot_query_128(const int16_t *codes,
                                        uint8_t *unsigned_codes) noexcept {
    int32_t norm = 0;
    for (size_t d = 0; d < kExactByteDimension; ++d) {
        const int32_t value = codes[d];
        unsigned_codes[d] = static_cast<uint8_t>(value + 128);
        norm += value * value;
    }
    return norm;
}

bool exact_byte_encode_128(const float *values, int exponent, int16_t *codes,
                           double &radius) noexcept {
    if (!exact_byte_state_ok() || exponent < -155 || exponent > 122) return false;
    double sum = 0.0;
    for (size_t d = 0; d < kExactByteDimension; ++d) {
        const double scaled = std::ldexp(static_cast<double>(values[d]), -exponent);
        if (!std::isfinite(scaled) || std::abs(scaled) > 127.0) return false;
        const double rounded = std::nearbyint(scaled);
        codes[d] = static_cast<int16_t>(rounded);
        const double residual = scaled - rounded;
        sum += residual * residual;
    }
    radius = sum == 0.0 ? 0.0 : std::nextafter(
        std::sqrt(sum * (1.0 + kExactScreenMargin)),
        std::numeric_limits<double>::infinity());
    return std::isfinite(radius);
}

uint32_t exact_byte_cutoff_128(double worst, int exponent, double row_error,
                              double query_error) noexcept {
    if (!std::isfinite(worst) || worst < 0.0 || exponent < -155 || exponent > 122 ||
        !std::isfinite(row_error) || row_error < 0.0 ||
        !std::isfinite(query_error) || query_error < 0.0) return kExactByteMaximum;
    const double infinity = std::numeric_limits<double>::infinity();
    const double inflated = worst == 0.0 ? 0.0 :
        std::nextafter(worst * (1.0 + kExactScreenMargin), infinity);
    const double scaled = std::ldexp(inflated, -exponent);
    if (!std::isfinite(scaled) || (inflated != 0.0 && scaled < DBL_MIN)) {
        return kExactByteMaximum;
    }
    const double bound = std::nextafter(
        std::nextafter(scaled + row_error, infinity) + query_error, infinity);
    const double squared = std::nextafter(bound * bound, infinity);
    if (!std::isfinite(squared) || squared >= kExactByteMaximum) return kExactByteMaximum;
    return static_cast<uint32_t>(std::ceil(squared));
}



#ifdef MVDB_ANN_X86_INTRINSICS
__attribute__((target("avx2,fma")))
double exact_l2_sq_f32_to_f64_avx2(const float *a, const float *b,
                                 size_t count);
#endif

// Bounds for the real Euclidean norm of two stored binary32 vectors.
// Caller gates IEEE binary64/RNE, FTZ/DAZ off, and dim <= 65536.  Including
// rounded subtraction, its square, ordered addition and sqrt, 4*n+32 nodes
// give gamma < 3e-11.  The 2^-32 envelope is deliberately wider in both
// directions.  Nonzero binary32 differences are >= 2^-149, so neither their
// binary64 squares nor the sum underflow; finite binary32 inputs also cannot
// overflow this binary64 sum.  nextafter makes the final scaling outward.
// The same envelope bounds the authoritative scalar-double distance relative
// to the real norm, not merely relative to a common rounded difference.
bool ann_norm_bounds(const float *a, const float *b, size_t dim,
                     double &lower, double &upper) {
    if (dim == 0 || dim > 65536) return false;
#ifdef MVDB_ANN_X86_INTRINSICS
    // This is a norm enclosure, never an authoritative ranking key. The
    // existing 4*n+32 allowance also bounds the four-chain binary64 kernel:
    // rounded subtraction enters the square twice, FMA accumulation and the
    // fixed nonnegative joins add fewer nodes than the scalar allowance.
    // Caller has already established exact_simd_state_ok().
    const double sum = exact_l2_sq_f32_to_f64_avx2(a, b, dim);
#else
    double sum = 0.0;
    for (size_t i = 0; i < dim; ++i) {
        const double difference = static_cast<double>(a[i]) -
                                  static_cast<double>(b[i]);
        sum += difference * difference;
    }
#endif
    if (!std::isfinite(sum) || sum < 0.0) return false;
    const double norm = std::sqrt(sum);
    if (norm == 0.0) { lower = upper = 0.0; return true; }
    lower = std::nextafter(norm * (1.0 - kExactScreenMargin), 0.0);
    upper = std::nextafter(norm * (1.0 + kExactScreenMargin),
                           std::numeric_limits<double>::infinity());
    return std::isfinite(upper);
}

// Convert a real triangle lower bound into a bound for the scalar-double
// distance used by the exact heap/output.  Strict comparison preserves ties.
double ann_scalar_triangle_lower(double center_lower, double radius_upper) {
    if (center_lower <= radius_upper) return 0.0;
    const double real_lower = std::nextafter(center_lower - radius_upper, 0.0);
    return std::nextafter(real_lower * (1.0 - kExactScreenMargin), 0.0);
}

#ifdef MVDB_ANN_X86_INTRINSICS
// Full-vector f32 -> binary64 squared-sum used only as a certified
// lower-bound screen.  Four independent 4-lane FMA chains consume sixteen f32
// coordinates per iteration; remaining 4-wide blocks continue on the same sum0
// chain and a scalar double tail covers the rest.  The chain join is the fixed
// tree ((sum0+sum1)+(sum2+sum3)) and the horizontal reduction is also fixed.
// The extra chain joins are covered by the same conservative 2*n+32
// rounding-node bound documented above.  Subtractions cast BOTH f32 operands
// to binary64 before subtracting, so each d_i is the same RNE binary64
// operation as the scalar path; the FMA reduction changes association and is
// intentionally never an exact heap key, output distance or tie source.
__attribute__((target("avx2,fma")))
double exact_l2_sq_f32_to_f64_avx2(const float *a, const float *b,
                                   size_t count) {
    size_t i = 0;
    __m256d sum0 = _mm256_setzero_pd();
    __m256d sum1 = _mm256_setzero_pd();
    __m256d sum2 = _mm256_setzero_pd();
    __m256d sum3 = _mm256_setzero_pd();
    for (; i + 16 <= count; i += 16) {
        const __m128 af0 = _mm_loadu_ps(a + i);
        const __m128 af1 = _mm_loadu_ps(a + i + 4);
        const __m128 af2 = _mm_loadu_ps(a + i + 8);
        const __m128 af3 = _mm_loadu_ps(a + i + 12);
        const __m128 bf0 = _mm_loadu_ps(b + i);
        const __m128 bf1 = _mm_loadu_ps(b + i + 4);
        const __m128 bf2 = _mm_loadu_ps(b + i + 8);
        const __m128 bf3 = _mm_loadu_ps(b + i + 12);
        const __m256d difference0 = _mm256_sub_pd(
            _mm256_cvtps_pd(af0), _mm256_cvtps_pd(bf0));
        const __m256d difference1 = _mm256_sub_pd(
            _mm256_cvtps_pd(af1), _mm256_cvtps_pd(bf1));
        const __m256d difference2 = _mm256_sub_pd(
            _mm256_cvtps_pd(af2), _mm256_cvtps_pd(bf2));
        const __m256d difference3 = _mm256_sub_pd(
            _mm256_cvtps_pd(af3), _mm256_cvtps_pd(bf3));
        sum0 = _mm256_fmadd_pd(difference0, difference0, sum0);
        sum1 = _mm256_fmadd_pd(difference1, difference1, sum1);
        sum2 = _mm256_fmadd_pd(difference2, difference2, sum2);
        sum3 = _mm256_fmadd_pd(difference3, difference3, sum3);
    }
    for (; i + 4 <= count; i += 4) {
        const __m256d difference = _mm256_sub_pd(
            _mm256_cvtps_pd(_mm_loadu_ps(a + i)),
            _mm256_cvtps_pd(_mm_loadu_ps(b + i)));
        sum0 = _mm256_fmadd_pd(difference, difference, sum0);
    }
    const __m256d joined = _mm256_add_pd(
        _mm256_add_pd(sum0, sum1), _mm256_add_pd(sum2, sum3));
    alignas(32) double lanes[4];
    _mm256_store_pd(lanes, joined);
    double total = (lanes[0] + lanes[1]) + (lanes[2] + lanes[3]);
    for (; i < count; ++i) {
        // Cast both operands before subtraction: this must be the same RNE
        // binary64 difference used by the scalar exact path.
        const double difference =
            static_cast<double>(a[i]) - static_cast<double>(b[i]);
        total += difference * difference;
    }
    return total;
}

// Isomorphic four-chain kernel for the prepared-query path.  Candidate
// float32 lanes are loaded and converted exactly as in the original kernel,
// while the immutable query lanes are loaded directly from the prepared
// buffer (which contains exactly double(float32) for every coordinate).  The
// subtraction, four FMA chains, main-16/remainder-4/scalar-tail partition,
// fixed chain join and horizontal reduction are identical, so the resulting
// sum is bitwise-equal to the f32/f32 kernel above.  Only the per-row query
// conversion is removed.
__attribute__((target("avx2,fma")))
double exact_l2_sq_f32_prepared_to_f64_avx2(const float *a,
                                            const double *prepared_b,
                                            size_t count) {
    size_t i = 0;
    __m256d sum0 = _mm256_setzero_pd();
    __m256d sum1 = _mm256_setzero_pd();
    __m256d sum2 = _mm256_setzero_pd();
    __m256d sum3 = _mm256_setzero_pd();
    for (; i + 16 <= count; i += 16) {
        const __m128 af0 = _mm_loadu_ps(a + i);
        const __m128 af1 = _mm_loadu_ps(a + i + 4);
        const __m128 af2 = _mm_loadu_ps(a + i + 8);
        const __m128 af3 = _mm_loadu_ps(a + i + 12);
        const __m256d difference0 = _mm256_sub_pd(
            _mm256_cvtps_pd(af0), _mm256_loadu_pd(prepared_b + i));
        const __m256d difference1 = _mm256_sub_pd(
            _mm256_cvtps_pd(af1), _mm256_loadu_pd(prepared_b + i + 4));
        const __m256d difference2 = _mm256_sub_pd(
            _mm256_cvtps_pd(af2), _mm256_loadu_pd(prepared_b + i + 8));
        const __m256d difference3 = _mm256_sub_pd(
            _mm256_cvtps_pd(af3), _mm256_loadu_pd(prepared_b + i + 12));
        sum0 = _mm256_fmadd_pd(difference0, difference0, sum0);
        sum1 = _mm256_fmadd_pd(difference1, difference1, sum1);
        sum2 = _mm256_fmadd_pd(difference2, difference2, sum2);
        sum3 = _mm256_fmadd_pd(difference3, difference3, sum3);
    }
    for (; i + 4 <= count; i += 4) {
        const __m256d difference = _mm256_sub_pd(
            _mm256_cvtps_pd(_mm_loadu_ps(a + i)),
            _mm256_loadu_pd(prepared_b + i));
        sum0 = _mm256_fmadd_pd(difference, difference, sum0);
    }
    const __m256d joined = _mm256_add_pd(
        _mm256_add_pd(sum0, sum1), _mm256_add_pd(sum2, sum3));
    alignas(32) double lanes[4];
    _mm256_store_pd(lanes, joined);
    double total = (lanes[0] + lanes[1]) + (lanes[2] + lanes[3]);
    for (; i < count; ++i) {
        // The candidate still converts before subtraction, exactly like the
        // f32/f32 kernel's tail; prepared_b[i] is its double(float32) value.
        const double difference =
            static_cast<double>(a[i]) - prepared_b[i];
        total += difference * difference;
    }
    return total;
}

// Materialize all enabled coordinates once using the same conversion the
// f32/f32 kernel applies per row: four-float cvtps_pd blocks plus scalar
// casts for the tail.  The caller guarantees count <= 65536.
__attribute__((target("avx2,fma")))
void exact_materialize_query_f64_avx2(const float *query, double *prepared,
                                      size_t count) {
    size_t i = 0;
    for (; i + 4 <= count; i += 4) {
        const __m128 values = _mm_loadu_ps(query + i);
        _mm256_storeu_pd(prepared + i, _mm256_cvtps_pd(values));
    }
    for (; i < count; ++i) {
        prepared[i] = static_cast<double>(query[i]);
    }
}

// Coordinate-ordered exact binary64 squared L2 sum (NO FMA).  Each 4-lane
// AVX2 block converts four candidate floats to binary64, subtracts
// prepared_b[i..i+3] (or converted query floats), squares with _mm256_mul_pd
// and accumulates lanes[0..3] in sequential coordinate order so the sum is
// bitwise-identical to the scalar binary64 loop.
__attribute__((target("avx2")))
double exact_ordered_products_sq_avx2(const float *a, const float *query,
                                      const double *prepared_b, size_t count) {
    double sum = 0.0;
    size_t i = 0;
    for (; i + 4 <= count; i += 4) {
        const __m256d va = _mm256_cvtps_pd(_mm_loadu_ps(a + i));
        const __m256d vb = prepared_b != nullptr
                               ? _mm256_loadu_pd(prepared_b + i)
                               : _mm256_cvtps_pd(_mm_loadu_ps(query + i));
        const __m256d diff = _mm256_sub_pd(va, vb);
        const __m256d prod = _mm256_mul_pd(diff, diff);
        const __m128d lo = _mm256_castpd256_pd128(prod);
        const __m128d hi = _mm256_extractf128_pd(prod, 1);
        sum += _mm_cvtsd_f64(lo);
        sum += _mm_cvtsd_f64(_mm_unpackhi_pd(lo, lo));
        sum += _mm_cvtsd_f64(hi);
        sum += _mm_cvtsd_f64(_mm_unpackhi_pd(hi, hi));
    }
    for (; i < count; ++i) {
        const double vb = prepared_b != nullptr
                              ? prepared_b[i]
                              : static_cast<double>(query[i]);
        const double difference = static_cast<double>(a[i]) - vb;
        sum += difference * difference;
    }
    return sum;
}
#endif

double exact_l2_sq_authoritative(const float *candidate, const float *query,
                                 const double *prepared_query, size_t dim,
                                 bool simd_ok) {
#ifdef MVDB_ANN_X86_INTRINSICS
    if (simd_ok && dim >= 4 && dim <= 65536) {
        return exact_ordered_products_sq_avx2(candidate, query, prepared_query,
                                              dim);
    }
#else
    (void)prepared_query;
    (void)simd_ok;
#endif
    double sum = 0.0;
    for (size_t i = 0; i < dim; ++i) {
        const double difference =
            static_cast<double>(candidate[i]) - static_cast<double>(query[i]);
        sum += difference * difference;
    }
    return sum;
}

// Query-local preparation storage.  The stack buffer covers dimensions 8..128;
// larger enabled dimensions own a single bounded double[] of at most 512 KiB.
// The array contents are deliberately uninitialized until exact preparation
// fills every coordinate.  The object is never copied or moved (the unique_ptr
// prevents accidental copies), and the scan keeps it alive for its lifetime.
struct ExactPreparedQuery {
    alignas(32) double stack[128];
    std::unique_ptr<double[]> heap;
    const double *data = nullptr;
    ExactPreparedKind kind = ExactPreparedKind::None;
};

inline void mvdb_counter_add(uint64_t &counter, uint64_t amount = 1) noexcept {
    __atomic_fetch_add(&counter, amount, __ATOMIC_RELAXED);
}

#ifdef MVDB_STAGE2_TEST_COUNTERS
void record_exact_prepared_row(ExactPreparedKind kind) {
    if (kind == ExactPreparedKind::Stack) {
        mvdb_counter_add(mvdb_stage2_exact_prepared_stack_rows);
    } else if (kind == ExactPreparedKind::Heap) {
        mvdb_counter_add(mvdb_stage2_exact_prepared_heap_rows);
    } else {
        mvdb_counter_add(mvdb_stage2_exact_float_query_rows);
    }
}
#endif

// Prepare the immutable query exactly once per enabled exact query.  A failed
// heap allocation is reported as false and leaves data null; callers then use
// the original f32/f32 kernel for every row, preserving the existing screen
// boundary and leaving SQL error/fallback handling untouched.  No prepared
// storage survives this query or is cached across queries.
bool exact_prepare_query(const float *query, size_t dim,
                         ExactPreparedQuery &storage) {
    storage.data = nullptr;
    storage.kind = ExactPreparedKind::None;
    if (query == nullptr || dim < 8 || dim > 65536) return false;
#ifdef MVDB_ANN_X86_INTRINSICS
    if (dim <= 128) {
        exact_materialize_query_f64_avx2(query, storage.stack, dim);
        storage.data = storage.stack;
        storage.kind = ExactPreparedKind::Stack;
#ifdef MVDB_STAGE2_TEST_COUNTERS
        mvdb_counter_add(mvdb_stage2_exact_query_prep_stack_queries);
#endif
        return true;
    }
    try {
#ifdef MVDB_STAGE2_TEST_COUNTERS
        if (mvdb_stage2_test_exact_prep_throw != 0) {
            mvdb_stage2_test_exact_prep_throw = 0;
            throw std::bad_alloc();
        }
#endif
        storage.heap.reset(new double[dim]);
    } catch (const std::bad_alloc &) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
        mvdb_counter_add(mvdb_stage2_exact_query_prep_failures);
#endif
        storage.data = nullptr;
        storage.kind = ExactPreparedKind::None;
        return false;
    }
    exact_materialize_query_f64_avx2(query, storage.heap.get(), dim);
    storage.data = storage.heap.get();
    storage.kind = ExactPreparedKind::Heap;
#ifdef MVDB_STAGE2_TEST_COUNTERS
    mvdb_counter_add(mvdb_stage2_exact_query_prep_heap_queries);
#endif
    return true;
#else
    (void)query;
    (void)dim;
    (void)storage;
    return false;
#endif
}

// Exact nextafter(adjusted, -inf) followed by the nonnegative clamp, expressed
// as a binary64 bit-pattern decrement for positive values.  Callers have
// already verified exact_simd_state_ok() once for the query (IEEE binary64,
// RNE, safe MXCSR).  On that path only comparisons, memcpy and integer
// decrement are used; no libm conversion runs and the global environment is
// untouched.  Both zeros return the literal +0.0, matching the old
// nextafter-then-clamp sequence; the smallest positive subnormal maps to +0.0
// by the decrement itself.  Unsupported floating-point formats keep the old
// nextafter/clamp scalar reference path.
bool exact_screen_next_down_nonnegative(double adjusted,
                                        double &lower_bound) {
    if (!std::isfinite(adjusted) || adjusted < 0.0) return false;
#if defined(FLT_RADIX) && (FLT_RADIX == 2) && \
    defined(DBL_MANT_DIG) && (DBL_MANT_DIG == 53) && \
    defined(DBL_MAX_EXP) && (DBL_MAX_EXP == 1024) && \
    defined(DBL_MIN_EXP) && (DBL_MIN_EXP == -1021)
    constexpr bool kIeeeBinary64 =
        sizeof(double) == sizeof(std::uint64_t) &&
        std::numeric_limits<double>::is_iec559;
#else
    constexpr bool kIeeeBinary64 = false;
#endif
    if constexpr (kIeeeBinary64) {
        if (adjusted == 0.0) {
            lower_bound = 0.0;
            return true;
        }
        std::uint64_t bits = 0;
        std::memcpy(&bits, &adjusted, sizeof(bits));
        --bits;
        std::memcpy(&lower_bound, &bits, sizeof(bits));
        return std::isfinite(lower_bound) && lower_bound >= 0.0;
    } else {
        lower_bound = std::nextafter(
            adjusted, -std::numeric_limits<double>::infinity());
        if (!std::isfinite(lower_bound)) return false;
        if (lower_bound < 0.0) lower_bound = 0.0;
        return true;
    }
}

// A cheaper screen for ordinary dimensions. This is NOT a replacement for
// the coordinate-ordered binary64 distance used by the heap and output.
// Let Q be the sum of the exact real squared differences of the f32 inputs.
// With u=2^-24, m=4*n+32 bounds all subtraction (counted twice for squaring),
// multiplication, accumulation and reduction rounding nodes of the f32
// kernel. For n<=4096, m*u<0.001. Its finite result S obeys
//   S <= Q/(1-m*u) + A,  A = 8*n*FLT_MIN.
// A deliberately overbounds gradual-underflow error in all <=4*n+32 ops;
// subtraction of two f32 inputs cannot round a nonzero difference to zero.
// The ordered binary64 reference obeys D >= (1-gamma64)*Q, with gamma64
// bounded by (4*n+32)*2^-53/(1-(4*n+32)*2^-53). Thus
//   max(0, S*(1-2*m*u)-A) <= D.
// The extra m*u also dominates binary64 rounding in this expression. Round
// down once more before comparing against the existing outward cutoff.
// Overflow/very small sums and other dimensions retain the binary64 screen.
// As with that screen, the caller must establish exact_simd_state_ok():
// AVX2/FMA, round-to-nearest, masked exceptions, and no DAZ/FTZ.
bool exact_screen_float_lower_bound(const float *candidate, const float *query,
                                    size_t dim, double &simd_sum,
                                    double &lower_bound) {
#ifdef MVDB_ANN_X86_INTRINSICS
    if (dim < 32 || dim > 4096) return false;
    const float sum = ann_l2_sq_float32_avx2(candidate, query, dim);
    const double allowance = 8.0 * static_cast<double>(dim) * FLT_MIN;
    if (!std::isfinite(sum) || static_cast<double>(sum) <= allowance) {
        return false;
    }
    const double margin = (8.0 * static_cast<double>(dim) + 64.0) * 0x1p-24;
    const double adjusted = static_cast<double>(sum) * (1.0 - margin) - allowance;
    if (!exact_screen_next_down_nonnegative(std::max(0.0, adjusted), lower_bound)) {
        return false;
    }
    simd_sum = static_cast<double>(sum);
    return true;
#else
    (void)candidate;
    (void)query;
    (void)dim;
    (void)simd_sum;
    (void)lower_bound;
    return false;
#endif
}

// Caller must have verified exact_simd_state_ok() once for the query; this
// helper intentionally avoids per-row fenv/MXCSR checks.
bool exact_screen_lower_bound(const float *candidate, const float *query,
                              size_t dim, double &simd_sum,
                              double &lower_bound) {
    if (dim == 0 || dim > 65536) return false;
#ifdef MVDB_ANN_X86_INTRINSICS
    simd_sum = exact_l2_sq_f32_to_f64_avx2(candidate, query, dim);
    if (!std::isfinite(simd_sum) || simd_sum < 0.0) return false;
    const double adjusted = simd_sum * (1.0 - kExactScreenMargin);
    if (!exact_screen_next_down_nonnegative(adjusted, lower_bound)) {
        return false;
    }
    return true;
#else
    (void)candidate;
    (void)query;
    (void)simd_sum;
    (void)lower_bound;
    return false;
#endif
}

// A null prepared buffer selects the original f32-input/binary64 kernel;
// a non-null buffer selects its isomorphic prepared-query counterpart.
bool exact_screen_lower_bound_prepared(
    const float *candidate, const float *query, const double *prepared_query,
    size_t dim, double &simd_sum, double &lower_bound) {
    if (dim == 0 || dim > 65536) return false;
    if (prepared_query == nullptr) {
        return exact_screen_lower_bound(candidate, query, dim, simd_sum,
                                        lower_bound);
    }
#ifdef MVDB_ANN_X86_INTRINSICS
    simd_sum =
        exact_l2_sq_f32_prepared_to_f64_avx2(candidate, prepared_query, dim);
    if (!std::isfinite(simd_sum) || simd_sum < 0.0) return false;
    const double adjusted = simd_sum * (1.0 - kExactScreenMargin);
    if (!exact_screen_next_down_nonnegative(adjusted, lower_bound)) {
        return false;
    }
    return true;
#else
    (void)candidate;
    (void)prepared_query;
    (void)simd_sum;
    (void)lower_bound;
    return false;
#endif
}

// Query-local coarse-to-fine selection. A coarse bound that cannot reject is
// refined with the original binary64 SIMD screen before doing an ordered
// scalar rerank. Near-tie/overflow/underflow runs disable the optional coarse
// pass after 16 consecutive misses, so they do not pay for both kernels on
// every row. This state selects computation only, never candidates; it is
// reset for every query and owns no memory or cross-query history.
struct ExactScreenSelector {
    unsigned misses = 0;

    bool lower_bound(const float *candidate, const float *query,
                     const double *prepared_query, size_t dim,
                     double cutoff, double &sum, double &lower) {
        if (misses < 16) {
            if (exact_screen_float_lower_bound(candidate, query, dim, sum, lower) &&
                lower > cutoff) {
                misses = 0;
                return true;
            }
            ++misses;
        }
        return exact_screen_lower_bound_prepared(candidate, query, prepared_query,
                                                 dim, sum, lower);
    }
};

// Invert the existing float lower bound once per changed heap root. The
// two upward cutoff steps cover subtraction rounding and the final downward
// step of that bound; addition and division are each rounded outward too.
// Converting the result upward to binary32 lets the hot loop use a single
// float comparison. For finite S > threshold, the ORIGINAL float lower-bound
// expression is strictly greater than cutoff. No new distance approximation
// or ranking arithmetic is introduced here.
// S and scale have <=24 significant bits each, so their binary64 product in
// the original expression is exact. Overflowing thresholds disable this path.
bool exact_float_screen_cutoff(double cutoff, size_t dim, float &threshold) {
    if (dim < 32 || dim > 4096 || !std::isfinite(cutoff) || cutoff < 0.0)
        return false;
    const double infinity = std::numeric_limits<double>::infinity();
    const double padded = std::nextafter(std::nextafter(cutoff, infinity), infinity);
    const double allowance = 8.0 * static_cast<double>(dim) * FLT_MIN;
    const double scale = 1.0 - (8.0 * static_cast<double>(dim) + 64.0) * 0x1p-24;
    const double numerator = std::nextafter(padded + allowance, infinity);
    const double upper = std::nextafter(numerator / scale, infinity);
    if (!std::isfinite(upper) || upper > FLT_MAX) return false;
    threshold = static_cast<float>(upper);
    if (static_cast<double>(threshold) < upper)
        threshold = std::nextafter(threshold, std::numeric_limits<float>::infinity());
    return std::isfinite(threshold);
}

bool exact_screen_cutoff(double worst_distance, double &cutoff_sq) {
    if (!std::isfinite(worst_distance) || worst_distance < 0.0) {
        return false;
    }
    const double upper = std::nextafter(
        worst_distance, std::numeric_limits<double>::infinity());
    const double square = upper * upper;
    if (!std::isfinite(square)) return false;
    cutoff_sq = std::nextafter(square,
                               std::numeric_limits<double>::infinity());
    return std::isfinite(cutoff_sq);
}

#if defined(MVDB_ANN_X86_INTRINSICS)
// Bounds-checked prefetch: the division form proves row*dim < vector_count
// without forming an out-of-range pointer or overflowing size_t.
void prefetch_vector_row(const float *base, size_t vector_count,
                         uint32_t dim, uint32_t row) {
    if (vector_count == 0 || dim == 0) return;
    const size_t index = static_cast<size_t>(row);
    if (index > (vector_count - 1) / static_cast<size_t>(dim)) return;
    __builtin_prefetch(base + index * static_cast<size_t>(dim), 0, 1);
}

inline __attribute__((always_inline)) bool compact_coarse_resolve_row_128(
    const float *vectors, size_t total_rows, const uint32_t *postings,
    size_t candidate, size_t candidate_rows, size_t &row) noexcept {
    if (postings == nullptr) {
        row = candidate;
        return true;
    }
    if (candidate + 3 < candidate_rows) {
        const uint32_t frow = postings[candidate + 3];
        if (frow < total_rows) {
            const float *pf = vectors + static_cast<size_t>(frow) * 128U;
            __builtin_prefetch(pf + 0, 0, 1);
            __builtin_prefetch(pf + 32, 0, 1);
            __builtin_prefetch(pf + 64, 0, 1);
            __builtin_prefetch(pf + 96, 0, 1);
        }
    }
    row = postings[candidate];
    return __builtin_expect(row < total_rows, 1);
}

inline __attribute__((always_inline)) void compact_coarse_record_reject(
    bool full_scan, ExactPreparedKind prepared_kind, unsigned &selector_misses,
    unsigned &exact_screen_misses) noexcept {
#ifndef MVDB_STAGE1_TEST_COUNTERS
    (void)full_scan;
#else
    mvdb_counter_add(mvdb_stage1_candidate_rows);
    if (full_scan) mvdb_counter_add(mvdb_stage1_full_scan_rows);
#endif
#ifndef MVDB_STAGE2_TEST_COUNTERS
    (void)prepared_kind;
#else
    mvdb_counter_add(mvdb_stage2_exact_simd_rows);
    record_exact_prepared_row(prepared_kind);
    mvdb_counter_add(mvdb_stage2_exact_certified_skips);
    if (exact_screen_misses == 16) {
        mvdb_counter_add(mvdb_stage2_exact_screen_recoveries);
    }
#endif
    selector_misses = 0;
    exact_screen_misses = 0;
}

// Call-free register-resident 128D coarse-reject scan loops.  Query chunks
// stay pinned in SIMD registers across consecutive rejected rows while
// keeping rounding depth (<=21 roundings) well within exact_float_screen_cutoff
// (m = 4*128 + 32 = 544).  Four candidate rows are folded in parallel and
// reduced via a single 4x4 transpose-add + ordered-quiet SIMD mask test.
__attribute__((target("avx2,fma"), always_inline))
inline int compact_batch4_reduce_mask_avx2(
    const __m128 &x0, const __m128 &x1, const __m128 &x2, const __m128 &x3,
    const __m128 &vcut, const __m128 &vmax) noexcept {
    const __m128 s01 = _mm_add_ps(_mm_unpacklo_ps(x0, x1),
                                  _mm_unpackhi_ps(x0, x1));
    const __m128 s23 = _mm_add_ps(_mm_unpacklo_ps(x2, x3),
                                  _mm_unpackhi_ps(x2, x3));
    const __m128 sums = _mm_add_ps(_mm_movelh_ps(s01, s23),
                                   _mm_movehl_ps(s23, s01));
    const __m128 gt_cut = _mm_cmp_ps(sums, vcut, _CMP_GT_OQ);
    const __m128 le_max = _mm_cmp_ps(sums, vmax, _CMP_LE_OQ);
    return _mm_movemask_ps(_mm_and_ps(gt_cut, le_max));
}

__attribute__((target("avx512f,avx2,fma"), always_inline))
inline __m128 compact_row_fold128_avx512(
    const float *base, const __m512 &q0, const __m512 &q1, const __m512 &q2,
    const __m512 &q3, const __m512 &q4, const __m512 &q5, const __m512 &q6,
    const __m512 &q7) noexcept {
    const __m512 d0 = _mm512_sub_ps(_mm512_loadu_ps(base + 0), q0);
    const __m512 d1 = _mm512_sub_ps(_mm512_loadu_ps(base + 16), q1);
    const __m512 d2 = _mm512_sub_ps(_mm512_loadu_ps(base + 32), q2);
    const __m512 d3 = _mm512_sub_ps(_mm512_loadu_ps(base + 48), q3);
    __m512 sum0 = _mm512_mul_ps(d0, d0);
    __m512 sum1 = _mm512_mul_ps(d1, d1);
    __m512 sum2 = _mm512_mul_ps(d2, d2);
    __m512 sum3 = _mm512_mul_ps(d3, d3);
    const __m512 d4 = _mm512_sub_ps(_mm512_loadu_ps(base + 64), q4);
    const __m512 d5 = _mm512_sub_ps(_mm512_loadu_ps(base + 80), q5);
    const __m512 d6 = _mm512_sub_ps(_mm512_loadu_ps(base + 96), q6);
    const __m512 d7 = _mm512_sub_ps(_mm512_loadu_ps(base + 112), q7);
    sum0 = _mm512_fmadd_ps(d4, d4, sum0);
    sum1 = _mm512_fmadd_ps(d5, d5, sum1);
    sum2 = _mm512_fmadd_ps(d6, d6, sum2);
    sum3 = _mm512_fmadd_ps(d7, d7, sum3);
    const __m512 joined512 = _mm512_add_ps(_mm512_add_ps(sum0, sum1),
                                           _mm512_add_ps(sum2, sum3));
    const __m256 fold256 = _mm256_add_ps(
        _mm512_castps512_ps256(joined512),
        _mm256_castpd_ps(
            _mm512_extractf64x4_pd(_mm512_castps_pd(joined512), 1)));
    return _mm_add_ps(_mm256_castps256_ps128(fold256),
                      _mm256_extractf128_ps(fold256, 1));
}

__attribute__((target("avx512f,avx2,fma"), noinline))
size_t compact_advance_coarse_128_avx512(
    const float *vectors, size_t total_rows, const float *exact_query,
    const uint32_t *postings, size_t candidate, size_t candidate_rows,
    float exact_float_cutoff, ExactPreparedKind prepared_kind,
    unsigned &selector_misses, unsigned &exact_screen_misses) noexcept {
    const __m512 q0 = _mm512_loadu_ps(exact_query + 0);
    const __m512 q1 = _mm512_loadu_ps(exact_query + 16);
    const __m512 q2 = _mm512_loadu_ps(exact_query + 32);
    const __m512 q3 = _mm512_loadu_ps(exact_query + 48);
    const __m512 q4 = _mm512_loadu_ps(exact_query + 64);
    const __m512 q5 = _mm512_loadu_ps(exact_query + 80);
    const __m512 q6 = _mm512_loadu_ps(exact_query + 96);
    const __m512 q7 = _mm512_loadu_ps(exact_query + 112);
    const __m128 vcut = _mm_set1_ps(exact_float_cutoff);
    const __m128 vmax = _mm_set1_ps(FLT_MAX);

    if (postings == nullptr) {
        const size_t safe_end = std::min(candidate_rows, total_rows);
        while (candidate + 4 <= safe_end) {
            const float *b0 = vectors + candidate * 128U;
            const __m128 x0 = compact_row_fold128_avx512(
                b0 + 0, q0, q1, q2, q3, q4, q5, q6, q7);
            const __m128 x1 = compact_row_fold128_avx512(
                b0 + 128, q0, q1, q2, q3, q4, q5, q6, q7);
            const __m128 x2 = compact_row_fold128_avx512(
                b0 + 256, q0, q1, q2, q3, q4, q5, q6, q7);
            const __m128 x3 = compact_row_fold128_avx512(
                b0 + 384, q0, q1, q2, q3, q4, q5, q6, q7);
            const int mask =
                compact_batch4_reduce_mask_avx2(x0, x1, x2, x3, vcut, vmax);
            if (__builtin_expect(mask != 0xF, 0)) {
                const unsigned pass =
                    static_cast<unsigned>(__builtin_ctz(~mask & 0xF));
                for (unsigned k = 0; k < pass; ++k) {
                    compact_coarse_record_reject(
                        true, prepared_kind, selector_misses,
                        exact_screen_misses);
                }
                return candidate + pass;
            }
            for (unsigned k = 0; k < 4; ++k) {
                compact_coarse_record_reject(
                    true, prepared_kind, selector_misses, exact_screen_misses);
            }
            candidate += 4;
        }
    } else {
        while (candidate + 4 <= candidate_rows) {
            const uint32_t r0 = postings[candidate + 0];
            const uint32_t r1 = postings[candidate + 1];
            const uint32_t r2 = postings[candidate + 2];
            const uint32_t r3 = postings[candidate + 3];
            if (__builtin_expect(r0 >= total_rows || r1 >= total_rows ||
                                     r2 >= total_rows || r3 >= total_rows,
                                 0)) {
                break;
            }
            if (candidate + 8 <= candidate_rows) {
                const uint32_t pr0 = postings[candidate + 4];
                const uint32_t pr1 = postings[candidate + 5];
                if (pr0 < total_rows) {
                    const float *pf0 =
                        vectors + static_cast<size_t>(pr0) * 128U;
                    __builtin_prefetch(pf0 + 0, 0, 3);
                    __builtin_prefetch(pf0 + 32, 0, 3);
                    __builtin_prefetch(pf0 + 64, 0, 3);
                    __builtin_prefetch(pf0 + 96, 0, 3);
                }
                if (pr1 < total_rows) {
                    const float *pf1 =
                        vectors + static_cast<size_t>(pr1) * 128U;
                    __builtin_prefetch(pf1 + 0, 0, 3);
                    __builtin_prefetch(pf1 + 32, 0, 3);
                    __builtin_prefetch(pf1 + 64, 0, 3);
                    __builtin_prefetch(pf1 + 96, 0, 3);
                }
            }
            const __m128 x0 = compact_row_fold128_avx512(
                vectors + static_cast<size_t>(r0) * 128U, q0, q1, q2, q3, q4,
                q5, q6, q7);
            const __m128 x1 = compact_row_fold128_avx512(
                vectors + static_cast<size_t>(r1) * 128U, q0, q1, q2, q3, q4,
                q5, q6, q7);
            const __m128 x2 = compact_row_fold128_avx512(
                vectors + static_cast<size_t>(r2) * 128U, q0, q1, q2, q3, q4,
                q5, q6, q7);
            const __m128 x3 = compact_row_fold128_avx512(
                vectors + static_cast<size_t>(r3) * 128U, q0, q1, q2, q3, q4,
                q5, q6, q7);
            const int mask =
                compact_batch4_reduce_mask_avx2(x0, x1, x2, x3, vcut, vmax);
            if (__builtin_expect(mask != 0xF, 0)) {
                const unsigned pass =
                    static_cast<unsigned>(__builtin_ctz(~mask & 0xF));
                for (unsigned k = 0; k < pass; ++k) {
                    compact_coarse_record_reject(
                        false, prepared_kind, selector_misses,
                        exact_screen_misses);
                }
                return candidate + pass;
            }
            for (unsigned k = 0; k < 4; ++k) {
                compact_coarse_record_reject(
                    false, prepared_kind, selector_misses, exact_screen_misses);
            }
            candidate += 4;
        }
    }

    for (; candidate < candidate_rows; ++candidate) {
        size_t row = candidate;
        if (!compact_coarse_resolve_row_128(vectors, total_rows, postings,
                                            candidate, candidate_rows, row)) {
            return candidate;
        }
        const __m128 fold128 = compact_row_fold128_avx512(
            vectors + row * 128U, q0, q1, q2, q3, q4, q5, q6, q7);
        const __m128 fold64 =
            _mm_add_ps(fold128, _mm_movehl_ps(fold128, fold128));
        const float sum =
            _mm_cvtss_f32(_mm_add_ss(fold64, _mm_movehdup_ps(fold64)));
        if (__builtin_expect(!(sum > exact_float_cutoff && sum <= FLT_MAX), 0)) {
            return candidate;
        }
        compact_coarse_record_reject(postings == nullptr, prepared_kind,
                                     selector_misses, exact_screen_misses);
    }
    return candidate;
}

__attribute__((target("avx2,fma"), always_inline))
inline void compact_batch4_fold128_avx2(
    const float *b0, const float *b1, const float *b2, const float *b3,
    const float *exact_query, __m128 &x0, __m128 &x1, __m128 &x2,
    __m128 &x3) noexcept {
    const __m256 q0 = _mm256_loadu_ps(exact_query + 0);
    const __m256 q1 = _mm256_loadu_ps(exact_query + 8);
    __m256 d0a = _mm256_sub_ps(_mm256_loadu_ps(b0 + 0), q0);
    __m256 d0b = _mm256_sub_ps(_mm256_loadu_ps(b0 + 8), q1);
    __m256 acc0a = _mm256_mul_ps(d0a, d0a);
    __m256 acc0b = _mm256_mul_ps(d0b, d0b);
    __m256 d1a = _mm256_sub_ps(_mm256_loadu_ps(b1 + 0), q0);
    __m256 d1b = _mm256_sub_ps(_mm256_loadu_ps(b1 + 8), q1);
    __m256 acc1a = _mm256_mul_ps(d1a, d1a);
    __m256 acc1b = _mm256_mul_ps(d1b, d1b);
    __m256 d2a = _mm256_sub_ps(_mm256_loadu_ps(b2 + 0), q0);
    __m256 d2b = _mm256_sub_ps(_mm256_loadu_ps(b2 + 8), q1);
    __m256 acc2a = _mm256_mul_ps(d2a, d2a);
    __m256 acc2b = _mm256_mul_ps(d2b, d2b);
    __m256 d3a = _mm256_sub_ps(_mm256_loadu_ps(b3 + 0), q0);
    __m256 d3b = _mm256_sub_ps(_mm256_loadu_ps(b3 + 8), q1);
    __m256 acc3a = _mm256_mul_ps(d3a, d3a);
    __m256 acc3b = _mm256_mul_ps(d3b, d3b);
#pragma GCC unroll 7
    for (size_t k = 16; k < 128; k += 16) {
        const __m256 qa = _mm256_loadu_ps(exact_query + k);
        const __m256 qb = _mm256_loadu_ps(exact_query + k + 8);
        d0a = _mm256_sub_ps(_mm256_loadu_ps(b0 + k), qa);
        d0b = _mm256_sub_ps(_mm256_loadu_ps(b0 + k + 8), qb);
        acc0a = _mm256_fmadd_ps(d0a, d0a, acc0a);
        acc0b = _mm256_fmadd_ps(d0b, d0b, acc0b);
        d1a = _mm256_sub_ps(_mm256_loadu_ps(b1 + k), qa);
        d1b = _mm256_sub_ps(_mm256_loadu_ps(b1 + k + 8), qb);
        acc1a = _mm256_fmadd_ps(d1a, d1a, acc1a);
        acc1b = _mm256_fmadd_ps(d1b, d1b, acc1b);
        d2a = _mm256_sub_ps(_mm256_loadu_ps(b2 + k), qa);
        d2b = _mm256_sub_ps(_mm256_loadu_ps(b2 + k + 8), qb);
        acc2a = _mm256_fmadd_ps(d2a, d2a, acc2a);
        acc2b = _mm256_fmadd_ps(d2b, d2b, acc2b);
        d3a = _mm256_sub_ps(_mm256_loadu_ps(b3 + k), qa);
        d3b = _mm256_sub_ps(_mm256_loadu_ps(b3 + k + 8), qb);
        acc3a = _mm256_fmadd_ps(d3a, d3a, acc3a);
        acc3b = _mm256_fmadd_ps(d3b, d3b, acc3b);
    }
    const __m256 j0 = _mm256_add_ps(acc0a, acc0b);
    const __m256 j1 = _mm256_add_ps(acc1a, acc1b);
    const __m256 j2 = _mm256_add_ps(acc2a, acc2b);
    const __m256 j3 = _mm256_add_ps(acc3a, acc3b);
    x0 = _mm_add_ps(_mm256_castps256_ps128(j0), _mm256_extractf128_ps(j0, 1));
    x1 = _mm_add_ps(_mm256_castps256_ps128(j1), _mm256_extractf128_ps(j1, 1));
    x2 = _mm_add_ps(_mm256_castps256_ps128(j2), _mm256_extractf128_ps(j2, 1));
    x3 = _mm_add_ps(_mm256_castps256_ps128(j3), _mm256_extractf128_ps(j3, 1));
}

__attribute__((target("avx2,fma"), always_inline))
inline __m128 compact_row_fold128_avx2(const float *base,
                                       const float *exact_query) noexcept {
    const __m256 q0 = _mm256_loadu_ps(exact_query + 0);
    const __m256 q1 = _mm256_loadu_ps(exact_query + 8);
    __m256 da = _mm256_sub_ps(_mm256_loadu_ps(base + 0), q0);
    __m256 db = _mm256_sub_ps(_mm256_loadu_ps(base + 8), q1);
    __m256 acc_a = _mm256_mul_ps(da, da);
    __m256 acc_b = _mm256_mul_ps(db, db);
#pragma GCC unroll 7
    for (size_t k = 16; k < 128; k += 16) {
        const __m256 qa = _mm256_loadu_ps(exact_query + k);
        const __m256 qb = _mm256_loadu_ps(exact_query + k + 8);
        da = _mm256_sub_ps(_mm256_loadu_ps(base + k), qa);
        db = _mm256_sub_ps(_mm256_loadu_ps(base + k + 8), qb);
        acc_a = _mm256_fmadd_ps(da, da, acc_a);
        acc_b = _mm256_fmadd_ps(db, db, acc_b);
    }
    const __m256 joined = _mm256_add_ps(acc_a, acc_b);
    return _mm_add_ps(_mm256_castps256_ps128(joined),
                      _mm256_extractf128_ps(joined, 1));
}

__attribute__((target("avx2,fma"), noinline))
size_t compact_advance_coarse_128_avx2(
    const float *vectors, size_t total_rows, const float *exact_query,
    const uint32_t *postings, size_t candidate, size_t candidate_rows,
    float exact_float_cutoff, ExactPreparedKind prepared_kind,
    unsigned &selector_misses, unsigned &exact_screen_misses) noexcept {
    const __m128 vcut = _mm_set1_ps(exact_float_cutoff);
    const __m128 vmax = _mm_set1_ps(FLT_MAX);

    if (postings == nullptr) {
        const size_t safe_end = std::min(candidate_rows, total_rows);
        while (candidate + 4 <= safe_end) {
            const float *b0 = vectors + candidate * 128U;
            __m128 x0, x1, x2, x3;
            compact_batch4_fold128_avx2(b0 + 0, b0 + 128, b0 + 256, b0 + 384,
                                        exact_query, x0, x1, x2, x3);
            const int mask =
                compact_batch4_reduce_mask_avx2(x0, x1, x2, x3, vcut, vmax);
            if (__builtin_expect(mask != 0xF, 0)) {
                const unsigned pass =
                    static_cast<unsigned>(__builtin_ctz(~mask & 0xF));
                for (unsigned k = 0; k < pass; ++k) {
                    compact_coarse_record_reject(
                        true, prepared_kind, selector_misses,
                        exact_screen_misses);
                }
                return candidate + pass;
            }
            for (unsigned k = 0; k < 4; ++k) {
                compact_coarse_record_reject(
                    true, prepared_kind, selector_misses, exact_screen_misses);
            }
            candidate += 4;
        }
    } else {
        while (candidate + 4 <= candidate_rows) {
            const uint32_t r0 = postings[candidate + 0];
            const uint32_t r1 = postings[candidate + 1];
            const uint32_t r2 = postings[candidate + 2];
            const uint32_t r3 = postings[candidate + 3];
            if (__builtin_expect(r0 >= total_rows || r1 >= total_rows ||
                                     r2 >= total_rows || r3 >= total_rows,
                                 0)) {
                break;
            }
            if (candidate + 8 <= candidate_rows) {
                const uint32_t pr0 = postings[candidate + 4];
                const uint32_t pr1 = postings[candidate + 5];
                if (pr0 < total_rows) {
                    const float *pf0 =
                        vectors + static_cast<size_t>(pr0) * 128U;
                    __builtin_prefetch(pf0 + 0, 0, 3);
                    __builtin_prefetch(pf0 + 32, 0, 3);
                    __builtin_prefetch(pf0 + 64, 0, 3);
                    __builtin_prefetch(pf0 + 96, 0, 3);
                }
                if (pr1 < total_rows) {
                    const float *pf1 =
                        vectors + static_cast<size_t>(pr1) * 128U;
                    __builtin_prefetch(pf1 + 0, 0, 3);
                    __builtin_prefetch(pf1 + 32, 0, 3);
                    __builtin_prefetch(pf1 + 64, 0, 3);
                    __builtin_prefetch(pf1 + 96, 0, 3);
                }
            }
            __m128 x0, x1, x2, x3;
            compact_batch4_fold128_avx2(
                vectors + static_cast<size_t>(r0) * 128U,
                vectors + static_cast<size_t>(r1) * 128U,
                vectors + static_cast<size_t>(r2) * 128U,
                vectors + static_cast<size_t>(r3) * 128U, exact_query, x0, x1,
                x2, x3);
            const int mask =
                compact_batch4_reduce_mask_avx2(x0, x1, x2, x3, vcut, vmax);
            if (__builtin_expect(mask != 0xF, 0)) {
                const unsigned pass =
                    static_cast<unsigned>(__builtin_ctz(~mask & 0xF));
                for (unsigned k = 0; k < pass; ++k) {
                    compact_coarse_record_reject(
                        false, prepared_kind, selector_misses,
                        exact_screen_misses);
                }
                return candidate + pass;
            }
            for (unsigned k = 0; k < 4; ++k) {
                compact_coarse_record_reject(
                    false, prepared_kind, selector_misses, exact_screen_misses);
            }
            candidate += 4;
        }
    }

    for (; candidate < candidate_rows; ++candidate) {
        size_t row = candidate;
        if (!compact_coarse_resolve_row_128(vectors, total_rows, postings,
                                            candidate, candidate_rows, row)) {
            return candidate;
        }
        const __m128 fold128 =
            compact_row_fold128_avx2(vectors + row * 128U, exact_query);
        const __m128 fold64 =
            _mm_add_ps(fold128, _mm_movehl_ps(fold128, fold128));
        const float sum =
            _mm_cvtss_f32(_mm_add_ss(fold64, _mm_movehdup_ps(fold64)));
        if (__builtin_expect(!(sum > exact_float_cutoff && sum <= FLT_MAX), 0)) {
            return candidate;
        }
        compact_coarse_record_reject(postings == nullptr, prepared_kind,
                                     selector_misses, exact_screen_misses);
    }
    return candidate;
}

size_t compact_advance_coarse_128(
    const float *vectors, size_t total_rows, const float *exact_query,
    const uint32_t *postings, size_t candidate, size_t candidate_rows,
    float exact_float_cutoff, ExactPreparedKind prepared_kind,
    unsigned &selector_misses, unsigned &exact_screen_misses) noexcept {
    if (ann_avx512_available()) {
        return compact_advance_coarse_128_avx512(
            vectors, total_rows, exact_query, postings, candidate,
            candidate_rows, exact_float_cutoff, prepared_kind, selector_misses,
            exact_screen_misses);
    }
    return compact_advance_coarse_128_avx2(
        vectors, total_rows, exact_query, postings, candidate, candidate_rows,
        exact_float_cutoff, prepared_kind, selector_misses,
        exact_screen_misses);
}
__attribute__((target("avx2"), always_inline))
inline uint32_t exact_byte_l2_128(const int8_t *values, const int16_t *query) noexcept {
    __m256i a = _mm256_setzero_si256(), b = a;
    for (size_t d = 0; d < kExactByteDimension; d += 32) {
        const __m256i x0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(
            reinterpret_cast<const __m128i *>(values + d)));
        const __m256i x1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(
            reinterpret_cast<const __m128i *>(values + d + 16)));
        const __m256i d0 = _mm256_sub_epi16(x0, _mm256_loadu_si256(
            reinterpret_cast<const __m256i *>(query + d)));
        const __m256i d1 = _mm256_sub_epi16(x1, _mm256_loadu_si256(
            reinterpret_cast<const __m256i *>(query + d + 16)));
        a = _mm256_add_epi32(a, _mm256_madd_epi16(d0, d0));
        b = _mm256_add_epi32(b, _mm256_madd_epi16(d1, d1));
    }
    // Every partial sum is nonnegative and <=128*254^2, so int32 is exact.
    const __m256i sum = _mm256_add_epi32(a, b);
    __m128i total = _mm_add_epi32(_mm256_castsi256_si128(sum),
                                 _mm256_extracti128_si256(sum, 1));
    total = _mm_add_epi32(total, _mm_srli_si128(total, 8));
    total = _mm_add_epi32(total, _mm_srli_si128(total, 4));
    return static_cast<uint32_t>(_mm_cvtsi128_si32(total));
}

__attribute__((target("avx2"))) size_t compact_advance_byte_128(
    const int8_t *codes, size_t total_rows, const int16_t *query,
    const uint32_t *postings, size_t candidate, size_t candidate_rows,
    uint32_t cutoff, ExactPreparedKind prepared_kind, unsigned &selector_misses,
    unsigned &screen_misses) noexcept {
    for (; candidate < candidate_rows; ++candidate) {
        const size_t row = postings == nullptr ? candidate : postings[candidate];
        // Do not form a pointer from an invalid derived posting. The caller
        // retains its existing cache-clear/exact-fallback check for this row.
        if (row >= total_rows) return candidate;
        if (exact_byte_l2_128(codes + row * kExactByteDimension, query) <= cutoff) {
            return candidate;
        }
        compact_coarse_record_reject(postings == nullptr, prepared_kind,
                                     selector_misses, screen_misses);
#ifdef MVDB_STAGE1_TEST_COUNTERS
        mvdb_counter_add(mvdb_byte_screen_rejections);
#endif
    }
    return candidate;
}

// For signed codes x,q in [-127,127], U=q+128 and C=sum(x*x+256*x).
// C+sum(q*q)-2*dot(U,x) equals sum((x-q)^2). All intermediates fit int32;
// the final sum is <=8258048. See agent/EXACT_BYTE_DOT_PROOF.md.
__attribute__((target("avx512f,avx512bw,avx512vl,avx512vnni"), always_inline))
inline int32_t exact_byte_dot_128_vnni(
    const int8_t *values, const __m256i &q0, const __m256i &q1,
    const __m256i &q2, const __m256i &q3) noexcept {
    const __m256i zero = _mm256_setzero_si256();
    __m256i a = _mm256_dpbusd_epi32(
        zero, q0, _mm256_loadu_si256(reinterpret_cast<const __m256i *>(values)));
    __m256i b = _mm256_dpbusd_epi32(
        zero, q1, _mm256_loadu_si256(reinterpret_cast<const __m256i *>(values + 32)));
    a = _mm256_dpbusd_epi32(
        a, q2, _mm256_loadu_si256(reinterpret_cast<const __m256i *>(values + 64)));
    b = _mm256_dpbusd_epi32(
        b, q3, _mm256_loadu_si256(reinterpret_cast<const __m256i *>(values + 96)));
    const __m256i sum = _mm256_add_epi32(a, b);
    __m128i folded = _mm_add_epi32(
        _mm256_castsi256_si128(sum), _mm256_extracti128_si256(sum, 1));
    folded = _mm_add_epi32(folded, _mm_srli_si128(folded, 8));
    folded = _mm_add_epi32(folded, _mm_srli_si128(folded, 4));
    return _mm_cvtsi128_si32(folded);
}

__attribute__((target("avx512f,avx512bw,avx512vl,avx512vnni")))
size_t compact_advance_byte_dot_128(
    const int8_t *codes, size_t total_rows, const uint8_t *query,
    const int32_t *correction, int32_t query_norm, const uint32_t *postings,
    size_t candidate, size_t candidate_rows, uint32_t cutoff,
    ExactPreparedKind prepared_kind, unsigned &selector_misses,
    unsigned &screen_misses) noexcept {
    if (candidate >= candidate_rows) return candidate;
    const size_t first = postings == nullptr ? candidate : postings[candidate];
    if (first >= total_rows) return candidate;
    const __m256i q0 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query));
    const __m256i q1 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 32));
    const __m256i q2 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 64));
    const __m256i q3 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 96));
    for (; candidate < candidate_rows; ++candidate) {
        const size_t row = postings == nullptr ? candidate : postings[candidate];
        if (row >= total_rows) return candidate;
        const int32_t dot = exact_byte_dot_128_vnni(codes + row * 128, q0, q1, q2, q3);
        const uint32_t distance = static_cast<uint32_t>(correction[row] + query_norm - 2 * dot);
        if (distance <= cutoff) return candidate;
        compact_coarse_record_reject(postings == nullptr, prepared_kind,
                                     selector_misses, screen_misses);
#ifdef MVDB_STAGE1_TEST_COUNTERS
        mvdb_counter_add(mvdb_byte_screen_rejections);
#endif
    }
    return candidate;
}


// See agent/EXACT_FUSED_BYTE_FLOAT_PROOF.md for cutoff/state composition.
struct ExactByteFloatAdvanceResult {
    size_t candidate;
    bool float_checked;
};
__attribute__((target("avx512f,avx512bw,avx512vl,avx512vnni,avx2,fma"), noinline))
ExactByteFloatAdvanceResult compact_advance_byte_float_128(
    const int8_t *codes, size_t rows, const uint8_t *query,
    const int32_t *correction, int32_t query_norm, const uint32_t *postings,
    size_t candidate, size_t count, uint32_t cutoff, ExactPreparedKind kind,
    unsigned &misses, unsigned &screen_misses, const float *vectors,
    const float *float_query, bool float_valid, float float_cutoff) noexcept {
    if (candidate >= count) return {candidate, false};
    const size_t first = postings == nullptr ? candidate : postings[candidate];
    if (first >= rows) return {candidate, false};
    const __m256i q0 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query));
    const __m256i q1 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 32));
    const __m256i q2 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 64));
    const __m256i q3 = _mm256_loadu_si256(reinterpret_cast<const __m256i *>(query + 96));
    for (; candidate < count; ++candidate) {
        const size_t row = postings == nullptr ? candidate : postings[candidate];
        if (row >= rows) return {candidate, false};
        const int32_t dot = exact_byte_dot_128_vnni(codes + row * 128, q0, q1, q2, q3);
        const uint32_t distance = static_cast<uint32_t>(correction[row] + query_norm - 2 * dot);
        if (distance > cutoff) {
            compact_coarse_record_reject(postings == nullptr, kind, misses, screen_misses);
#ifdef MVDB_STAGE1_TEST_COUNTERS
            mvdb_counter_add(mvdb_byte_screen_rejections);
#endif
            continue;
        }
        if (float_valid && misses < 16) {
            const float sum = ann_l2_sq_fixed_avx2<128>(vectors + row * 128, float_query);
            if (std::isfinite(sum) && sum > float_cutoff) {
                compact_coarse_record_reject(postings == nullptr, kind, misses, screen_misses);
#ifdef MVDB_STAGE1_TEST_COUNTERS
                mvdb_counter_add(mvdb_fused_float_rejections);
#endif
                continue;
            }
            return {candidate, true};
        }
        return {candidate, false};
    }
    return {candidate, false};
}

#else
void prefetch_vector_row(const float *, size_t, uint32_t, uint32_t) {}
#endif

bool next_power_of_two(size_t value, size_t &result) {
    if (value == 0) {
        result = 1;
        return true;
    }
    size_t power = 1;
    while (power < value) {
        if (power > std::numeric_limits<size_t>::max() / 2) return false;
        power *= 2;
    }
    result = power;
    return true;
}

void require(bool condition, const char *message) {
    if (!condition) fail("storage_error", message);
}

void ensure_directory(const std::string &path) {
    if (path.empty()) fail("storage_error", "empty data directory");
    std::string current;
    size_t i = 0;
    if (path[0] == '/') {
        current = "/";
        i = 1;
    }
    while (i <= path.size()) {
        size_t slash = path.find('/', i);
        std::string part = path.substr(i, slash == std::string::npos
                                              ? std::string::npos
                                              : slash - i);
        if (!part.empty()) {
            if (!current.empty() && current.back() != '/') current.push_back('/');
            current += part;
            struct stat st {};
            if (::stat(current.c_str(), &st) == 0) {
                if (!S_ISDIR(st.st_mode)) {
                    fail("storage_error",
                         "data path component is not a directory: " + current);
                }
            } else if (errno == ENOENT) {
                if (::mkdir(current.c_str(), 0755) != 0 && errno != EEXIST) {
                    fail("storage_error", errno_message("mkdir data directory"));
                }
            } else {
                fail("storage_error", errno_message("stat data directory"));
            }
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
}

void fsync_directory(const std::string &path) {
    int dir_fd = ::open(path.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir_fd < 0) {
        fail("storage_error", errno_message("open data directory"));
    }
    if (::fsync(dir_fd) != 0) {
        int saved = errno;
        ::close(dir_fd);
        errno = saved;
        fail("storage_error", errno_message("fsync data directory"));
    }
    ::close(dir_fd);
}

ssize_t pread_retry(int fd, void *buffer, size_t length, uint64_t offset) {
    ssize_t result;
    do {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_pread_attempts;
#endif
        result = ::pread(fd, buffer, length, static_cast<off_t>(offset));
    } while (result < 0 && errno == EINTR);
    return result;
}

void pread_exact(int fd, void *buffer, size_t length, uint64_t offset,
                 const char *what) {
    size_t done = 0;
    while (done < length) {
        ssize_t got = pread_retry(fd, static_cast<char *>(buffer) + done,
                                  length - done, offset + done);
        if (got < 0) fail("storage_error", errno_message(what));
        if (got == 0) fail("storage_error", std::string("unexpected EOF: ") + what);
        done += static_cast<size_t>(got);
    }
}

void pwrite_all(int fd, const void *buffer, size_t length, uint64_t offset,
                const char *what) {
    size_t done = 0;
    while (done < length) {
        ssize_t wrote = ::pwrite(
            fd, static_cast<const char *>(buffer) + done, length - done,
            static_cast<off_t>(offset + done));
        if (wrote < 0) {
            if (errno == EINTR) continue;
            fail("storage_error", errno_message(what));
        }
        if (wrote == 0) fail("storage_error", std::string("short write: ") + what);
        done += static_cast<size_t>(wrote);
    }
}

void encode_header_into(const Header &header, char *out) {
    auto put32 = [&](size_t offset, uint32_t value) {
        for (int i = 0; i < 4; ++i) {
            out[offset + static_cast<size_t>(i)] =
                static_cast<char>((value >> (8 * i)) & 0xFFU);
        }
    };
    auto put64 = [&](size_t offset, uint64_t value) {
        for (int i = 0; i < 8; ++i) {
            out[offset + static_cast<size_t>(i)] =
                static_cast<char>((value >> (8 * i)) & 0xFFU);
        }
    };
    put32(0, header.magic);
    put32(4, header.type);
    put64(8, header.txid);
    put32(16, header.payload_length);
    put32(20, header.crc);
}

uint32_t load_le_u32(const char *bytes) {
    uint32_t value = 0;
    for (int i = 0; i < 4; ++i) {
        value |= static_cast<uint32_t>(
                     static_cast<unsigned char>(bytes[i]))
                 << (8 * i);
    }
    return value;
}

uint64_t load_le_u64(const char *bytes) {
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i) {
        value |= static_cast<uint64_t>(
                     static_cast<unsigned char>(bytes[i]))
                 << (8 * i);
    }
    return value;
}

void decode_header_bytes(const char *bytes, Header &header) {
    header.magic = load_le_u32(bytes);
    header.type = load_le_u32(bytes + 4);
    header.txid = load_le_u64(bytes + 8);
    header.payload_length = load_le_u32(bytes + 16);
    header.crc = load_le_u32(bytes + 20);
}

uint32_t span_read_u32(const char *data, size_t size, size_t &pos) {
    if (pos > size || size - pos < 4) {
        fail("storage_error", "truncated internal record");
    }
    uint32_t value = load_le_u32(data + pos);
    pos += 4;
    return value;
}

int64_t span_read_i64(const char *data, size_t size, size_t &pos) {
    if (pos > size || size - pos < 8) {
        fail("storage_error", "truncated internal record");
    }
    int64_t value = static_cast<int64_t>(load_le_u64(data + pos));
    pos += 8;
    return value;
}

void validate_row_record_header(const Header &header, uint64_t offset) {
    require(header.magic == kLogMagic, "invalid row header magic");
    require(header.type == kRowPutRecord,
            "row offset points to wrong record type");
    require(header.payload_length <= kMaxPayload, "row record too large");
    if (offset > std::numeric_limits<uint64_t>::max() - kHeaderSize) {
        fail("storage_error", "row record offset overflow");
    }
    const uint64_t payload_offset = offset + kHeaderSize;
    if (header.payload_length >
        std::numeric_limits<uint64_t>::max() - payload_offset) {
        fail("storage_error", "row record too large");
    }
}

bool valid_record_type(uint32_t type) {
    return type >= kTableRecord && type <= kCommitRecord;
}

enum class ReadStatus { Ok, Eof, Invalid };

// Bounded sequential reader for recovery.  It owns a single 256 KiB window and
// hands out one raw record at a time; record payloads larger than the window
// are copied out through the same window.  The reader never grows its window,
// never maps the file and never materializes the whole log.  The absolute
// record offsets reported here are the durable offsets stored in the live map.
class SequentialLogReader {
public:
    static constexpr size_t kWindowSize = 256U * 1024U;
    static_assert(kWindowSize <= 1024U * 1024U,
                  "recovery window must stay within the bounded limit");

    SequentialLogReader(int fd, uint64_t file_size)
        : fd_(fd), file_size_(file_size), window_(kWindowSize) {}

    SequentialLogReader(const SequentialLogReader &) = delete;
    SequentialLogReader &operator=(const SequentialLogReader &) = delete;

    ReadStatus next(RawRecord &record) {
        if (cursor_ == file_size_) return ReadStatus::Eof;
        if (cursor_ > file_size_ || file_size_ - cursor_ < kHeaderSize) {
            return ReadStatus::Invalid;
        }
        if (!ensure_range(cursor_, kHeaderSize)) return ReadStatus::Invalid;
        Header header;
        decode_header_bytes(
            window_.data() + static_cast<size_t>(cursor_ - window_offset_),
            header);
        if (header.magic != kLogMagic || !valid_record_type(header.type)) {
            return ReadStatus::Invalid;
        }
        if (header.payload_length > kMaxPayload) return ReadStatus::Invalid;
        const uint64_t payload_offset = cursor_ + kHeaderSize;
        if (payload_offset < cursor_ ||
            header.payload_length > file_size_ - payload_offset) {
            return ReadStatus::Invalid;
        }
        record.type = header.type;
        record.txid = header.txid;
        record.offset = cursor_;
        record.next_offset = payload_offset + header.payload_length;
        if (header.payload_length == 0) {
            record.payload.clear();
        } else if (static_cast<size_t>(header.payload_length) <=
                   kWindowSize - kHeaderSize) {
            // Header and payload fit in one window; ensure_range may refill
            // once when the record straddles the previous window boundary.
            if (!ensure_range(cursor_, kHeaderSize + header.payload_length)) {
                return ReadStatus::Invalid;
            }
            record.payload.assign(
                window_.data() +
                    static_cast<size_t>(payload_offset - window_offset_),
                header.payload_length);
        } else {
            // Reuse the caller's payload capacity; the 256 KiB window bounds
            // all physical reads while the one-record payload is assembled.
            record.payload.resize(header.payload_length);
            if (!copy_out(payload_offset, &record.payload[0],
                          header.payload_length)) {
                return ReadStatus::Invalid;
            }
        }
        if (crc32(record.payload.data(), record.payload.size()) != header.crc) {
            return ReadStatus::Invalid;
        }
        cursor_ = record.next_offset;
        return ReadStatus::Ok;
    }

private:
    bool ensure_range(uint64_t offset, size_t length) {
        if (length > kWindowSize || offset < window_offset_) return false;
        const uint64_t end = offset + length;
        if (end < offset) return false;
        if (end <= window_offset_ + window_size_) return true;
        if (offset >= file_size_) return false;
        fill_window(offset);
        return end <= window_offset_ + window_size_;
    }

    void fill_window(uint64_t offset) {
        window_offset_ = offset;
        window_size_ = 0;
        const uint64_t remaining = file_size_ - offset;
        const size_t want = remaining < kWindowSize
                                ? static_cast<size_t>(remaining)
                                : kWindowSize;
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_recovery_window_fills;
#endif
        while (window_size_ < want) {
            ssize_t got = pread_retry(fd_, window_.data() + window_size_,
                                      want - window_size_,
                                      offset + window_size_);
            if (got < 0) {
                fail("storage_error",
                     errno_message("read log window during recovery"));
            }
            if (got == 0) break;
            window_size_ += static_cast<size_t>(got);
        }
    }

    bool copy_out(uint64_t offset, char *destination, size_t length) {
        size_t done = 0;
        while (done < length) {
            const uint64_t position = offset + done;
            if (!ensure_range(position, 1)) return false;
            const size_t available = static_cast<size_t>(
                window_offset_ + window_size_ - position);
            const size_t take = std::min(available, length - done);
            std::memcpy(
                destination + done,
                window_.data() + static_cast<size_t>(position - window_offset_),
                take);
            done += take;
        }
        return true;
    }

    int fd_ = -1;
    uint64_t file_size_ = 0;
    uint64_t cursor_ = 0;
    uint64_t window_offset_ = 0;
    size_t window_size_ = 0;
    std::vector<char> window_;
};

#if !defined(__BYTE_ORDER__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
float read_float_bits(const std::string &in, size_t &pos) {
    uint32_t bits = read_u32(in, pos);
    float value = 0.0f;
    std::memcpy(&value, &bits, sizeof(value));
    return value;
}
#endif

void append_string16(std::string &out, const std::string &text) {
    if (text.size() > std::numeric_limits<uint16_t>::max()) {
        fail("storage_error", "name too long for storage");
    }
    append_u16(out, static_cast<uint16_t>(text.size()));
    out += text;
}

std::string read_string16(const std::string &in, size_t &pos) {
    uint16_t length = read_u16(in, pos);
    return read_bytes(in, pos, length);
}

std::string join_vector_text(const std::string &column,
                             std::string_view literal) {
    std::string result = "L2_DISTANCE(";
    result += column;
    result += ", '";
    if (!literal.empty()) result.append(literal.data(), literal.size());
    result += "')";
    return result;
}

}  // namespace

#ifdef MVDB_STAGE2_TEST_COUNTERS
extern "C" int mvdb_stage2_test_ann_bounds(
    const float *a, const float *b, size_t dim, double radius_upper,
    double *lower, double *upper, double *scalar_lower) {
    if (!exact_simd_state_ok()) return 0;
    double lo = 0.0, hi = 0.0;
    if (!ann_norm_bounds(a, b, dim, lo, hi)) return -1;
    if (lower) *lower = lo;
    if (upper) *upper = hi;
    if (scalar_lower) *scalar_lower = ann_scalar_triangle_lower(lo, radius_upper);
    return 1;
}

extern "C" int mvdb_stage2_test_exact_state() {
    return exact_simd_state_ok() ? 1 : 0;
}

extern "C" int mvdb_test_exact_float_screen(
    const float *candidate, const float *query, size_t dim,
    double *simd_sum, double *lower_bound) {
    if (!exact_simd_state_ok()) return 0;
    return exact_screen_float_lower_bound(candidate, query, dim, *simd_sum,
                                          *lower_bound) ? 1 : 0;
}

extern "C" int mvdb_test_exact_float_threshold(
    double cutoff, size_t dim, float *threshold) {
    if (!exact_simd_state_ok()) return 0;
    return exact_float_screen_cutoff(cutoff, dim, *threshold) ? 1 : 0;
}

extern "C" int mvdb_test_exact_selector_sequence(
    const float *candidate, const float *query, size_t dim,
    double cutoff, size_t repetitions, double *lower_bound, unsigned *misses) {
    if (!exact_simd_state_ok()) return 0;
    ExactScreenSelector selector;
    ExactPreparedQuery prepared;
    exact_prepare_query(query, dim, prepared);
    double sum = 0.0;
    for (size_t i = 0; i < repetitions; ++i) {
        if (!selector.lower_bound(candidate, query, prepared.data, dim,
                                   cutoff, sum, *lower_bound)) return -1;
    }
    *misses = selector.misses;
    return 1;
}

// Narrow probe for the exact binary64 next-down screen helper.  Returns 0
// when the FP state is unsupported, -1 for an invalid input and 1 on success.
extern "C" int mvdb_stage2_test_exact_next_down(double adjusted,
                                                double *lower_bound) {
    if (!exact_simd_state_ok()) return 0;
    double lower = 0.0;
    if (!exact_screen_next_down_nonnegative(adjusted, lower)) return -1;
    if (lower_bound != nullptr) *lower_bound = lower;
    return 1;
}

extern "C" int mvdb_stage2_test_exact_screen(
    const float *candidate, const float *query, size_t dim,
    double worst_distance, double *simd_sum, double *lower_bound,
    double *cutoff_sq) {
    if (!exact_simd_state_ok()) return 0;
    double sum = 0.0;
    double lower = 0.0;
    double cutoff = 0.0;
    if (!exact_screen_lower_bound(candidate, query, dim, sum, lower)) {
        return -1;
    }
    if (!exact_screen_cutoff(worst_distance, cutoff)) return -1;
    if (simd_sum != nullptr) *simd_sum = sum;
    if (lower_bound != nullptr) *lower_bound = lower;
    if (cutoff_sq != nullptr) *cutoff_sq = cutoff;
    return lower > cutoff ? 2 : 1;
}

extern "C" int mvdb_stage2_test_exact_cutoff(double worst_distance,
                                             double *cutoff_sq) {
    if (!exact_simd_state_ok()) return 0;
    double cutoff = 0.0;
    if (!exact_screen_cutoff(worst_distance, cutoff)) return -1;
    if (cutoff_sq != nullptr) *cutoff_sq = cutoff;
    return 1;
}

// Same observable contract as mvdb_stage2_test_exact_screen, but materializes
// the query through the production preparation routine and dispatches through
// the prepared-query path.  prepared_kind reports 1 for the stack buffer, 2
// for the bounded heap buffer and 0 when preparation was ineligible/failed.
extern "C" int mvdb_stage2_test_exact_screen_prepared(
    const float *candidate, const float *query, size_t dim,
    double worst_distance, double *simd_sum, double *lower_bound,
    double *cutoff_sq, int *prepared_kind) {
    if (!exact_simd_state_ok()) return 0;
    ExactPreparedQuery storage;
    const bool prepared = exact_prepare_query(query, dim, storage);
    double sum = 0.0;
    double lower = 0.0;
    double cutoff = 0.0;
    if (!exact_screen_lower_bound_prepared(
            candidate, query, prepared ? storage.data : nullptr, dim, sum,
            lower)) {
        return -1;
    }
    if (!exact_screen_cutoff(worst_distance, cutoff)) return -1;
    if (simd_sum != nullptr) *simd_sum = sum;
    if (lower_bound != nullptr) *lower_bound = lower;
    if (cutoff_sq != nullptr) *cutoff_sq = cutoff;
    if (prepared_kind != nullptr) {
        if (!prepared) {
            *prepared_kind = 0;
        } else if (storage.kind == ExactPreparedKind::Heap) {
            *prepared_kind = 2;
        } else {
            *prepared_kind = 1;
        }
    }
    return lower > cutoff ? 2 : 1;
}

extern "C" int mvdb_stage2_test_exact_ordered_sq(
    const float *candidate, const float *query, size_t dim, int use_prepared,
    double *ordered_sq) {
    const bool simd_ok = exact_simd_state_ok();
    ExactPreparedQuery storage;
    const double *prepared = nullptr;
    if (use_prepared != 0 && simd_ok &&
        exact_prepare_query(query, dim, storage)) {
        prepared = storage.data;
    }
    if (ordered_sq != nullptr) {
        *ordered_sq =
            exact_l2_sq_authoritative(candidate, query, prepared, dim, simd_ok);
    }
    return simd_ok ? 1 : 0;
}
#endif

Database::Database(std::string data_dir) : data_dir_(std::move(data_dir)) {}

Database::~Database() {
    try {
        close();
    } catch (...) {
    }
}

void Database::open() {
    if (fd_ >= 0) return;
    ensure_directory(data_dir_);
    log_path_ = data_dir_;
    if (!log_path_.empty() && log_path_.back() != '/') log_path_.push_back('/');
    log_path_ += "minivectordb.log";
    fd_ = ::open(log_path_.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd_ < 0) fail("storage_error", errno_message("open database log"));
    if (::flock(fd_, LOCK_EX | LOCK_NB) != 0) {
        int saved = errno;
        ::close(fd_);
        fd_ = -1;
        errno = saved;
        fail("storage_error", errno_message("lock database log"));
    }
    struct stat st {};
    if (::fstat(fd_, &st) != 0) {
        fail("storage_error", errno_message("stat database log"));
    }
    end_offset_ = static_cast<uint64_t>(st.st_size);
    fsync_directory(data_dir_);
    recover();
    reset_scan_resources();
}

void Database::close() {
    stop_scan_worker();
    reset_scan_resources();
    compact_invalidate();
    row_cache_clear();
    if (tx_active_) {
        tx_changes_.clear();
        tx_active_ = false;
    }
    if (fd_ >= 0 && poisoned_) {
        ::close(fd_);
        fd_ = -1;
        return;
    }
    if (fd_ >= 0) {
        if (::fsync(fd_) != 0) {
            int saved = errno;
            ::close(fd_);
            fd_ = -1;
            errno = saved;
            fail("storage_error", errno_message("fsync database log on close"));
        }
        if (::close(fd_) != 0) {
            fd_ = -1;
            fail("storage_error", errno_message("close database log"));
        }
        fd_ = -1;
    }
}

void Database::recover() {
    compact_invalidate();
    row_cache_clear();
    struct stat st {};
    if (::fstat(fd_, &st) != 0) {
        fail("storage_error", errno_message("stat database log during recovery"));
    }
    uint64_t file_size = static_cast<uint64_t>(st.st_size);
    uint64_t last_commit_end = 0;
    uint64_t offset = 0;
    std::unordered_set<uint64_t> committed;
    {
        // Pass 1: bounded sequential verification.  The reader is destroyed
        // before any truncation, so no prefetched tail bytes can leak into the
        // replay pass.
        SequentialLogReader reader(fd_, file_size);
        RawRecord record;
        while (offset < file_size) {
            ReadStatus status = reader.next(record);
            if (status != ReadStatus::Ok) break;
            if (record.type == kCommitRecord) {
                committed.insert(record.txid);
                last_commit_end = record.next_offset;
            }
            offset = record.next_offset;
        }
    }
    if (file_size > last_commit_end) {
        // A torn write or a transaction without a durable commit marker is
        // never made visible.  Truncating is idempotent, so a second crash
        // during recovery leaves the already-committed prefix untouched.
        if (::ftruncate(fd_, static_cast<off_t>(last_commit_end)) != 0) {
            fail("storage_error", errno_message("truncate torn log tail"));
        }
        if (::fsync(fd_) != 0) {
            fail("storage_error", errno_message("fsync truncated log tail"));
        }
        fsync_directory(data_dir_);
        file_size = last_commit_end;
    }
    end_offset_ = file_size;
    next_txid_ = 1;
    next_table_id_ = 1;
    tables_.clear();
    table_by_name_.clear();
    load_metadata_and_rows(last_commit_end, committed);
    rebuild_refs();
    for (const Table &table : tables_) ensure_index_ready(table);
}

void Database::load_metadata_and_rows(
    uint64_t valid_end, const std::unordered_set<uint64_t> &committed) {
    // Pass 2: replay only the already-verified committed prefix.  A fresh
    // reader is constructed against the post-truncation size.  Any invalid
    // record or short read inside that known prefix is fatal; unlike pass 1 it
    // is never interpreted as a recoverable tail.
    SequentialLogReader reader(fd_, valid_end);
    RawRecord record;
    uint64_t offset = 0;
    while (offset < valid_end) {
        ReadStatus status = reader.next(record);
        if (status != ReadStatus::Ok) {
            fail("storage_error", "invalid record inside committed log prefix");
        }
        offset = record.next_offset;
        if (committed.find(record.txid) == committed.end()) continue;
        if (record.txid >= next_txid_) {
            next_txid_ = record.txid == std::numeric_limits<uint64_t>::max()
                             ? record.txid
                             : record.txid + 1;
        }
        if (record.type == kTableRecord) {
            Table table = decode_table(record.payload);
            add_table(std::move(table));
        } else if (record.type == kIndexRecord) {
            uint32_t table_id = 0;
            IndexDef index = decode_index(record.payload, &table_id);
            Table &table = table_by_id(table_id);
            bool duplicate = false;
            for (const IndexDef &existing : table.indexes) {
                if (lower_ascii(existing.name) == lower_ascii(index.name)) {
                    duplicate = true;
                    break;
                }
            }
            if (!duplicate) table.indexes.push_back(std::move(index));
        } else if (record.type == kRowPutRecord) {
            size_t pos = 0;
            require(record.payload.size() >= 12, "short row record");
            uint32_t table_id = read_u32(record.payload, pos);
            int64_t key = read_i64(record.payload, pos);
            Table &table = table_by_id(table_id);
            (void)key;
            table.live[key] = record.offset;
        } else if (record.type == kRowDeleteRecord) {
            size_t pos = 0;
            require(record.payload.size() >= 12, "short delete record");
            uint32_t table_id = read_u32(record.payload, pos);
            int64_t key = read_i64(record.payload, pos);
            Table &table = table_by_id(table_id);
            table.live.erase(key);
        }
    }
    for (const Table &table : tables_) {
        for (const IndexDef &index : table.indexes) {
            if (index.column >= table.columns.size() ||
                table.columns[index.column].type != ColumnType::Vector) {
                fail("storage_error", "persisted vector index is invalid");
            }
        }
    }
}

void Database::rebuild_refs() {
    for (Table &table : tables_) {
        table.refs.clear();
        table.refs.reserve(table.live.size());
        for (const auto &entry : table.live) {
            table.refs.emplace_back(entry.first, entry.second);
        }
        std::sort(table.refs.begin(), table.refs.end(),
                  [](const auto &a, const auto &b) {
                      if (a.second != b.second) return a.second < b.second;
                      return a.first < b.first;
                  });
    }
}

Database::Table *Database::find_table(const std::string &name) {
    auto it = table_by_name_.find(lower_ascii(name));
    if (it == table_by_name_.end()) return nullptr;
    return &tables_[it->second];
}

const Database::Table *Database::find_table(const std::string &name) const {
    auto it = table_by_name_.find(lower_ascii(name));
    if (it == table_by_name_.end()) return nullptr;
    return &tables_[it->second];
}

Database::Table &Database::table_by_id(uint32_t id) {
    for (Table &table : tables_) {
        if (table.id == id) return table;
    }
    fail("storage_error", "record references an unknown table id");
}

#ifdef MVDB_STAGE1_TEST_COUNTERS
size_t Database::test_compact_negative_slots() const {
    size_t slots = 0;
    for (const CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid) ++slots;
    }
    return slots;
}

size_t Database::test_compact_backoff_slots() const {
    size_t slots = 0;
    for (const CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid && entry.post_scan_backoff) ++slots;
    }
    return slots;
}

size_t Database::test_compact_known_columns() const {
    size_t slots = 0;
    for (const CompactKnownColumn &entry : compact_known_columns_) {
        if (entry.valid) ++slots;
    }
    return slots;
}

void Database::test_set_compact_budget(size_t budget) {
    mvdb_stage1_test_compact_budget =
        budget > std::numeric_limits<uint64_t>::max()
            ? std::numeric_limits<uint64_t>::max()
            : static_cast<uint64_t>(budget);
    // Changing the total budget changes every shape's feasibility.
    compact_clear_all();
}

bool Database::test_read_row_uncached_by_key(const std::string &name,
                                             int64_t key, Row &row) const {
    const Table *table = find_table(name);
    if (table == nullptr) return false;
    auto live = table->live.find(key);
    if (live == table->live.end()) return false;
    row = read_row_uncached(*table, live->second);
    return true;
}
#endif

uint32_t Database::resolve_column(const Table &table,
                                  const std::string &name) const {
    auto it = table.column_by_name.find(lower_ascii(name));
    if (it == table.column_by_name.end()) {
        fail("column_not_found", "unknown column: " + name);
    }
    return it->second;
}

std::string Database::encode_table(const Table &table) const {
    std::string payload;
    append_u32(payload, table.id);
    append_string16(payload, table.name);
    if (table.columns.size() > kMaxTableColumns) {
        fail("storage_error", "too many columns");
    }
    append_u16(payload, static_cast<uint16_t>(table.columns.size()));
    for (const ColumnDef &column : table.columns) {
        append_u8(payload, static_cast<uint8_t>(column.type));
        append_string16(payload, column.name);
        append_u32(payload, column.parameter);
        append_u8(payload, column.primary ? 1 : 0);
    }
    if (payload.size() > kMaxPayload) {
        fail("storage_error", "table definition too large");
    }
    return payload;
}

Database::Table Database::decode_table(const std::string &payload) const {
    size_t pos = 0;
    Table table;
    table.id = read_u32(payload, pos);
    require(table.id != 0, "table id zero in log");
    table.name = read_string16(payload, pos);
    require(!table.name.empty(), "empty table name in log");
    uint16_t count = read_u16(payload, pos);
    require(count > 0 && static_cast<size_t>(count) <= kMaxTableColumns,
            "invalid column count in log");
    table.columns.reserve(count);
    int pk_count = 0;
    int vector_count = 0;
    for (uint16_t i = 0; i < count; ++i) {
        ColumnDef column;
        column.type = static_cast<ColumnType>(read_u8(payload, pos));
        require(column.type == ColumnType::BigInt ||
                    column.type == ColumnType::Varchar ||
                    column.type == ColumnType::Vector,
                "invalid column type in log");
        column.name = read_string16(payload, pos);
        require(!column.name.empty(), "empty column name in log");
        column.parameter = read_u32(payload, pos);
        column.primary = read_u8(payload, pos) != 0;
        if (column.type == ColumnType::Varchar) {
            require(column.parameter > 0, "invalid VARCHAR length in log");
        } else if (column.type == ColumnType::Vector) {
            require(column.parameter > 0 && column.parameter <= 65536,
                    "invalid VECTOR dimension in log");
            ++vector_count;
        }
        if (column.primary) {
            ++pk_count;
            table.pk_index = i;
            require(column.type == ColumnType::BigInt,
                    "primary key is not BIGINT in log");
        }
        if (column.type == ColumnType::Vector && vector_count == 1) {
            table.vector_index = static_cast<int>(i);
        }
        std::string normalized = lower_ascii(column.name);
        require(table.column_by_name.find(normalized) == table.column_by_name.end(),
                "duplicate column name in log");
        table.column_by_name[normalized] = i;
        table.columns.push_back(std::move(column));
    }
    require(pos == payload.size(), "trailing bytes in table definition");
    require(pk_count == 1, "table in log has no single primary key");
    require(vector_count <= 1, "table in log has multiple vector columns");
    return table;
}

std::string Database::encode_index(uint32_t table_id,
                                   const IndexDef &index) const {
    std::string payload;
    append_u32(payload, table_id);
    append_string16(payload, index.name);
    append_u32(payload, index.column);
    return payload;
}

Database::IndexDef Database::decode_index(const std::string &payload,
                                          uint32_t *table_id) const {
    size_t pos = 0;
    *table_id = read_u32(payload, pos);
    IndexDef index;
    index.name = read_string16(payload, pos);
    index.column = read_u32(payload, pos);
    require(!index.name.empty(), "empty index name in log");
    require(pos == payload.size(), "trailing bytes in index definition");
    return index;
}

void Database::encode_put_into(const Table &table, const Row &row, char *dst,
                               size_t payload_size) const {
    require(row.values.size() == table.columns.size(),
            "row/table shape mismatch");
    auto write_u32_le = [](char *out, uint32_t value) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
        std::memcpy(out, &value, sizeof(value));
#else
        for (int i = 0; i < 4; ++i) {
            out[i] = static_cast<char>((value >> (8 * i)) & 0xFFU);
        }
#endif
    };
    auto write_i64_le = [](char *out, int64_t value) {
        const uint64_t uval = static_cast<uint64_t>(value);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
        std::memcpy(out, &uval, sizeof(uval));
#else
        for (int i = 0; i < 8; ++i) {
            out[i] = static_cast<char>((uval >> (8 * i)) & 0xFFU);
        }
#endif
    };
    size_t pos = 0;
    require(12 <= payload_size, "encoded put buffer too small for header");
    write_u32_le(dst + pos, table.id);
    pos += 4;
    write_i64_le(dst + pos, row.pk);
    pos += 8;
    for (size_t i = 0; i < table.columns.size(); ++i) {
        if (static_cast<uint32_t>(i) == table.pk_index) continue;
        const ColumnDef &column = table.columns[i];
        const Value &value = row.values[i];
        if (column.type == ColumnType::BigInt) {
            require(8 <= payload_size - pos, "encoded put overflow on BIGINT");
            write_i64_le(dst + pos, value.integer);
            pos += 8;
        } else if (column.type == ColumnType::Varchar) {
            require(4 <= payload_size - pos &&
                        value.text.size() <= payload_size - pos - 4,
                    "encoded put overflow on VARCHAR");
            write_u32_le(dst + pos, static_cast<uint32_t>(value.text.size()));
            pos += 4;
            if (!value.text.empty()) {
                std::memcpy(dst + pos, value.text.data(), value.text.size());
                pos += value.text.size();
            }
        } else if (column.type == ColumnType::Vector) {
            require(value.vector.size() == column.parameter,
                    "vector dimension mismatch while encoding");
            const size_t bytes =
                static_cast<size_t>(column.parameter) * sizeof(float);
            require(bytes <= payload_size - pos,
                    "encoded put overflow on VECTOR");
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
            static_assert(std::numeric_limits<float>::is_iec559 &&
                              sizeof(float) == 4,
                          "little-endian vector memcpy requires IEEE-754 float32");
            if (bytes > 0) {
                std::memcpy(dst + pos, value.vector.data(), bytes);
            }
            pos += bytes;
#else
            for (float number : value.vector) {
                uint32_t bits = 0;
                std::memcpy(&bits, &number, sizeof(bits));
                write_u32_le(dst + pos, bits);
                pos += 4;
            }
#endif
        } else {
            fail("storage_error", "invalid column type while encoding");
        }
    }
    require(pos == payload_size, "encoded put payload size mismatch");
}

std::string Database::encode_put(const Table &table, const Row &row) const {
    const size_t payload_size = encoded_put_payload_size(table, row);
    std::string payload(payload_size, '\0');
    encode_put_into(table, row, &payload[0], payload_size);
    return payload;
}

size_t Database::encoded_put_payload_size(const Table &table,
                                              const Row &row) const {
    require(row.values.size() == table.columns.size(),
            "row/table shape mismatch");
    // 4-byte table id plus 8-byte signed primary key.
    size_t total = 12;
    auto add = [&](size_t amount) {
        if (amount > kMaxPayload - total) {
            fail("storage_error", "row record too large");
        }
        total += amount;
    };
    for (size_t i = 0; i < table.columns.size(); ++i) {
        if (static_cast<uint32_t>(i) == table.pk_index) continue;
        const ColumnDef &column = table.columns[i];
        const Value &value = row.values[i];
        if (column.type == ColumnType::BigInt) {
            add(8);
        } else if (column.type == ColumnType::Varchar) {
            if (value.text.size() > std::numeric_limits<uint32_t>::max()) {
                fail("storage_error", "varchar value too large for storage");
            }
            add(4);
            add(value.text.size());
        } else if (column.type == ColumnType::Vector) {
            require(value.vector.size() == column.parameter,
                    "vector dimension mismatch while sizing");
            const size_t bytes = static_cast<size_t>(column.parameter) *
                                 sizeof(float);
            add(bytes);
        } else {
            fail("storage_error", "invalid column type while sizing");
        }
    }
    return total;
}

std::string Database::encode_delete(uint32_t table_id, int64_t key) const {
    std::string payload;
    append_u32(payload, table_id);
    append_i64(payload, key);
    return payload;
}

void Database::read_row_uncached_into(const Table &table, uint64_t offset,
                                     Row &row, std::string &payload) const {
    // Common rows fit in one bounded prefix read.  The stack buffer only
    // holds transient bytes; every decoded string/vector owns its storage.
    char prefix[kRowReadPrefixBytes];
    ssize_t got = pread_retry(fd_, prefix, sizeof(prefix), offset);
    if (got < 0) fail("storage_error", errno_message("read row header"));
    if (got == 0) {
        fail("storage_error", "unexpected EOF: read row header");
    }
    size_t available = static_cast<size_t>(got);
    // A partial header is completed with bounded positive-progress reads.
    // A zero-byte pread is EOF and never retried in a loop.
    while (available < kHeaderSize) {
        ssize_t more =
            pread_retry(fd_, prefix + available, kHeaderSize - available,
                        offset + available);
        if (more < 0) {
            fail("storage_error", errno_message("read row header"));
        }
        if (more == 0) {
            fail("storage_error", "unexpected EOF: read row header");
        }
        available += static_cast<size_t>(more);
    }
    Header header;
    decode_header_bytes(prefix, header);
    validate_row_record_header(header, offset);
    const uint64_t payload_offset = offset + kHeaderSize;
    const size_t prefix_payload = available - kHeaderSize;
    if (header.payload_length <= prefix_payload) {
        // The whole target payload was already read by the single prefix
        // pread.  Read-ahead past next_offset is deliberately ignored: only
        // the target record bytes participate in the checksum.
        decode_row_payload_into(table, header.crc, prefix + kHeaderSize,
                                header.payload_length, row);
        return;
    }
    // Reuse the already-read payload bytes and issue one bounded completion
    // read for exactly the remaining target bytes.
    payload.resize(header.payload_length);
    if (prefix_payload > 0) {
        std::memcpy(&payload[0], prefix + kHeaderSize, prefix_payload);
    }
    pread_exact(fd_, &payload[prefix_payload],
                static_cast<size_t>(header.payload_length) - prefix_payload,
                payload_offset + prefix_payload, "read row payload");
    decode_row_payload_into(table, header.crc, payload.data(), payload.size(),
                            row);
}

void Database::decode_row_payload_into(const Table &table, uint32_t expected_crc,
                                       const char *payload_data,
                                       size_t payload_size, Row &row) const {
    if (crc32(payload_data, payload_size) != expected_crc) {
        fail("storage_error", "row checksum mismatch");
    }
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++mvdb_stage8_row_decodes;
#endif
    size_t pos = 0;
    uint32_t table_id = span_read_u32(payload_data, payload_size, pos);
    require(table_id == table.id, "row belongs to another table");
    int64_t key = span_read_i64(payload_data, payload_size, pos);
    row.values.resize(table.columns.size());
    row.pk = key;
    for (size_t i = 0; i < table.columns.size(); ++i) {
        const ColumnDef &column = table.columns[i];
        Value &value = row.values[i];
        if (value.type != column.type) {
            value.text.clear();
            value.vector.clear();
            value.type = column.type;
        }
        if (static_cast<uint32_t>(i) == table.pk_index) {
            value.integer = key;
        } else if (column.type == ColumnType::BigInt) {
            value.integer = span_read_i64(payload_data, payload_size, pos);
        } else if (column.type == ColumnType::Varchar) {
            uint32_t length = span_read_u32(payload_data, payload_size, pos);
            if (length > payload_size - pos) {
                fail("storage_error", "truncated binary record");
            }
            value.text.assign(payload_data + pos, length);
            pos += length;
        } else if (column.type == ColumnType::Vector) {
            const size_t dim = column.parameter;
            if (dim > (payload_size - pos) / sizeof(float)) {
                fail("storage_error", "truncated binary record");
            }
            const size_t byte_len = dim * sizeof(float);
            value.vector.resize(dim);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
            if (byte_len > 0) {
                std::memcpy(value.vector.data(), payload_data + pos, byte_len);
            }
            pos += byte_len;
#else
            for (size_t d = 0; d < dim; ++d) {
                uint32_t bits = span_read_u32(payload_data, payload_size, pos);
                float fval = 0.0f;
                std::memcpy(&fval, &bits, sizeof(fval));
                value.vector[d] = fval;
            }
#endif
        }
    }
    require(pos == payload_size, "trailing bytes in row record");
}

void Database::SequentialWalReader::evict_up_to(int fd,
                                                uint64_t limit) noexcept {
    if (!evict_pages || fd < 0) return;
#ifdef POSIX_FADV_DONTNEED
    const uint64_t safe_end = limit & ~(kPageBytes - 1U);
    constexpr uint64_t kEvictStepBytes = 32768U;
    const uint64_t max_off =
        static_cast<uint64_t>(std::numeric_limits<off_t>::max());
    if (safe_end >= advised_until + kEvictStepBytes && safe_end <= max_off) {
        // Always advise from offset 0 so multi-page folios (orders 1..4 on
        // Linux 6.x) straddling an earlier window boundary are covered in full
        // and invalidated rather than skipped by mapping_try_invalidate.
        (void)::posix_fadvise(fd, 0, static_cast<off_t>(safe_end),
                              POSIX_FADV_DONTNEED);
        advised_until = safe_end;
    }
#else
    (void)fd;
    (void)limit;
#endif
}

void Database::SequentialWalReader::finish(int fd) noexcept {
    if (!evict_pages || fd < 0) return;
#ifdef POSIX_FADV_DONTNEED
    if (end_offset > 0) {
        // Offset 0, len 0 evicts the entire WAL through EOF, including any
        // partial tail page or multi-page folio that straddled earlier windows.
        (void)::posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
        advised_until = end_offset;
    }
#else
    (void)fd;
#endif
}

void Database::read_row_uncached_seq(const Table &table, uint64_t offset,
                                     Row &row, std::string &scratch_payload,
                                     SequentialWalReader &reader) const {
    if (offset < reader.buffer_offset) {
        read_row_uncached_into(table, offset, row, scratch_payload);
        return;
    }
    auto ensure_bytes = [&](size_t need, const char *stage) {
        const uint64_t buf_end = reader.buffer_offset + reader.buffer_size;
        if (offset < buf_end) {
            const size_t in_buf = static_cast<size_t>(buf_end - offset);
            if (in_buf >= need) return;
            if (offset != reader.buffer_offset) {
                std::memmove(
                    reader.buffer.data(),
                    reader.buffer.data() +
                        static_cast<size_t>(offset - reader.buffer_offset),
                    in_buf);
                reader.buffer_offset = offset;
                reader.buffer_size = in_buf;
                reader.evict_up_to(fd_, reader.buffer_offset);
            }
        } else {
            reader.buffer_offset = offset;
            reader.buffer_size = 0;
            reader.evict_up_to(fd_, reader.buffer_offset);
        }
        while (reader.buffer_size < need) {
            const size_t space =
                SequentialWalReader::kWindowBytes - reader.buffer_size;
            const ssize_t got = pread_retry(
                fd_, reader.buffer.data() + reader.buffer_size, space,
                reader.buffer_offset + reader.buffer_size);
            if (got < 0) fail("storage_error", errno_message(stage));
            if (got == 0) {
                fail("storage_error", std::string("unexpected EOF: ") + stage);
            }
            reader.buffer_size += static_cast<size_t>(got);
        }
    };

    ensure_bytes(kHeaderSize, "read row header");
    const size_t rel = static_cast<size_t>(offset - reader.buffer_offset);
    Header header;
    decode_header_bytes(reader.buffer.data() + rel, header);
    validate_row_record_header(header, offset);
    if (header.payload_length >
        SequentialWalReader::kWindowBytes - kHeaderSize) {
        read_row_uncached_into(table, offset, row, scratch_payload);
        return;
    }
    const size_t total =
        kHeaderSize + static_cast<size_t>(header.payload_length);
    ensure_bytes(total, "read row payload");
    const size_t payload_rel =
        static_cast<size_t>(offset - reader.buffer_offset) + kHeaderSize;
    decode_row_payload_into(table, header.crc,
                            reader.buffer.data() + payload_rel,
                            header.payload_length, row);
}

bool Database::compact_covers_all_table_scalars(
    const Table &table, uint32_t vector_column,
    const std::vector<CompactScalarColumn> &scalars,
    const std::vector<CompactScalarColumn> *extra) const noexcept {
    for (size_t col = 0; col < table.columns.size(); ++col) {
        const uint32_t col_id = static_cast<uint32_t>(col);
        if (col_id == table.pk_index || col_id == vector_column) continue;
        bool covered = false;
        for (const CompactScalarColumn &scalar : scalars) {
            if (scalar.column == col_id) {
                covered = true;
                break;
            }
        }
        if (!covered && extra != nullptr) {
            for (const CompactScalarColumn &scalar : *extra) {
                if (scalar.column == col_id) {
                    covered = true;
                    break;
                }
            }
        }
        if (!covered) return false;
    }
    return true;
}

Row Database::read_row_uncached(const Table &table, uint64_t offset) const {
    Row row;
    std::string payload;
    read_row_uncached_into(table, offset, row, payload);
    return row;
}

size_t Database::row_cache_dynamic_limit() const {
    // One fixed bound in every phase: compact data is charged separately, so
    // the combined cap remains 32 MiB + 16 MiB.  Building or publishing
    // compact data must not evict warm row entries on its own.
    return kRowCacheLimitBytes;
}

void Database::row_cache_trim_to(size_t limit) const {
    while (row_cache_bytes_ > limit && !row_cache_lru_.empty()) {
        row_cache_erase(row_cache_lru_.back());
    }
}

size_t Database::row_cache_cost(const Row &row) {
    // Conservative accounting: the entry object itself, fixed map/list and
    // allocator overhead, then all dynamic capacities held by the row.
    size_t cost = sizeof(RowCacheEntry) + 256;
    if (row.values.capacity() != 0) cost += 32;
    cost += row.values.capacity() * sizeof(Value);
    for (const Value &value : row.values) {
        cost += value.text.capacity();
        cost += value.vector.capacity() * sizeof(float);
        if (!value.text.empty()) cost += 32;
        if (!value.vector.empty()) cost += 32;
    }
    return cost;
}

void Database::row_cache_erase(uint64_t offset) const {
    auto it = row_cache_.find(offset);
    if (it == row_cache_.end()) return;
    if (row_cache_bytes_ < it->second.cost) {
        // Should not happen; clear both containers rather than continuing
        // with a cache-size accounting invariant that is known to be broken.
        row_cache_clear();
        return;
    }
    row_cache_bytes_ -= it->second.cost;
    row_cache_lru_.erase(it->second.lru_position);
    row_cache_.erase(it);
}

void Database::row_cache_clear() const {
    row_cache_.clear();
    row_cache_lru_.clear();
    row_cache_bytes_ = 0;
}

void Database::compact_discard_ivf() noexcept {
    static_assert(std::is_nothrow_move_assignable<CompactIvf>::value,
                  "compact IVF discard must not throw");
    if (ivf_.bytes != 0) {
        if (ivf_.bytes <= compact_cache_.bytes) {
            compact_cache_.bytes -= ivf_.bytes;
        } else {
            // Defensive: never leave the view with a negative/unknown
            // accounting remainder.  The raw compact data remains intact.
            compact_cache_.bytes = 0;
        }
    }
    ivf_ = CompactIvf();
}

void Database::compact_clear_data() {
    static_assert(std::is_nothrow_move_assignable<CompactCache>::value,
                  "compact cache clear must not throw");
    static_assert(std::is_nothrow_move_assignable<CompactIvf>::value,
                  "compact IVF clear must not throw");
    ivf_ = CompactIvf();
    compact_cache_ = CompactCache();
    compact_building_ = false;
    ++compact_epoch_;
    ann_negative_valid_ = false;
    ann_negative_count_ = 0;
}

void Database::compact_clear_negative_memos() noexcept {
    // Only the small validity flags are cleared.  The fixed 4096-column
    // payload arrays are deliberately not memset on this hot lifecycle path;
    // record/match bind every payload to an epoch.
    for (CompactNegativeEntry &entry : compact_negative_ring_) {
        entry.valid = false;
    }
    for (CompactKnownColumn &entry : compact_known_columns_) {
        entry.valid = false;
    }
    compact_negative_next_ = 0;
    compact_known_next_ = 0;
}

void Database::compact_stash_active() {
    if (!compact_cache_.valid) return;
    uint32_t tid = compact_cache_.table_id;
    auto it = compact_residents_.find(tid);
    if (it != compact_residents_.end()) {
        compact_stashed_bytes_ -= it->second.cache.bytes;
        compact_resident_lru_.erase(it->second.lru_position);
        compact_residents_.erase(it);
    }
    compact_resident_lru_.push_front(tid);
    CompactResident &res = compact_residents_[tid];
    res.lru_position = compact_resident_lru_.begin();
    res.cache = std::move(compact_cache_);
    res.ivf = std::move(ivf_);
    compact_stashed_bytes_ += res.cache.bytes;
    compact_cache_ = CompactCache();
    ivf_ = CompactIvf();
    compact_building_ = false;
}

bool Database::compact_restore(uint32_t table_id) {
    auto it = compact_residents_.find(table_id);
    if (it == compact_residents_.end()) return false;
    if (compact_cache_.valid) {
        compact_stash_active();
        it = compact_residents_.find(table_id);
        if (it == compact_residents_.end()) return false;
    }
    compact_stashed_bytes_ -= it->second.cache.bytes;
    compact_resident_lru_.erase(it->second.lru_position);
    compact_cache_ = std::move(it->second.cache);
    ivf_ = std::move(it->second.ivf);
    compact_residents_.erase(it);
    return true;
}

bool Database::compact_activate_table(Table &table) {
    if (compact_cache_.valid && compact_cache_.table_id == table.id) {
        return true;
    }
    if (compact_cache_.valid) {
        compact_stash_active();
    }
    return compact_restore(table.id);
}

void Database::compact_touch_resident(uint32_t table_id) {
    auto it = compact_residents_.find(table_id);
    if (it != compact_residents_.end()) {
        compact_resident_lru_.erase(it->second.lru_position);
        compact_resident_lru_.push_front(table_id);
        it->second.lru_position = compact_resident_lru_.begin();
    }
}

void Database::compact_evict_resident_lru() {
    if (compact_resident_lru_.empty()) return;
    uint32_t tid = compact_resident_lru_.back();
    compact_resident_lru_.pop_back();
    auto it = compact_residents_.find(tid);
    if (it != compact_residents_.end()) {
        compact_stashed_bytes_ -= it->second.cache.bytes;
        compact_residents_.erase(it);
    }
    for (Table &t : tables_) {
        if (t.id == tid) {
            if (t.compact_ever_published) t.compact_cooling = true;
            t.exact_rows_since_compact = 0;
            t.exact_rows_since_ann = 0;
            break;
        }
    }
}

void Database::compact_evict_all_residents() {
    compact_residents_.clear();
    compact_resident_lru_.clear();
    compact_stashed_bytes_ = 0;
}

void Database::compact_invalidate_table(uint32_t table_id) {
    if (compact_cache_.valid && compact_cache_.table_id == table_id) {
        compact_clear_data();
    }
    auto it = compact_residents_.find(table_id);
    if (it != compact_residents_.end()) {
        compact_stashed_bytes_ -= it->second.cache.bytes;
        compact_resident_lru_.erase(it->second.lru_position);
        compact_residents_.erase(it);
    }
}

void Database::compact_clear_all() {
    compact_clear_data();
    compact_evict_all_residents();
    compact_clear_negative_memos();
}

void Database::compact_invalidate() {
    // Full lifecycle clear (close/recover/truncate/WAL abort).
    compact_clear_all();
}

size_t Database::compact_available_bytes() const {
    size_t limit = compact_budget_limit();
    if (compact_stashed_bytes_ >= limit) return 0;
    return limit - compact_stashed_bytes_;
}

size_t Database::compact_budget_limit() const {
#ifdef MVDB_STAGE1_TEST_COUNTERS
    if (mvdb_stage1_test_compact_budget != 0) {
        return static_cast<size_t>(mvdb_stage1_test_compact_budget);
    }
#endif
    return kCompactCacheLimitBytes;
}

bool Database::ann_matching_index(const Table &table,
                                  uint32_t vector_column) const {
    // Table::vector_index only identifies the VECTOR column position.  ANN
    // routing requires an actual persisted vector index on that column.
    for (const IndexDef &index : table.indexes) {
        if (index.column == vector_column) return true;
    }
    return false;
}

bool Database::ann_negative_matches(uint32_t table_id,
                                    uint32_t vector_column,
                                    size_t count) const noexcept {
    return ann_negative_valid_ &&
           ann_negative_table_ == table_id &&
           ann_negative_column_ == vector_column &&
           ann_negative_compact_epoch_ == compact_epoch_ &&
           ann_negative_index_epoch_ == index_epoch_ &&
           ann_negative_count_ == count;
}

void Database::ann_record_negative(uint32_t table_id,
                                   uint32_t vector_column, size_t count,
                                   uint32_t clusters, size_t need,
                                   size_t budget) noexcept {
    ann_negative_valid_ = true;
    ann_negative_table_ = table_id;
    ann_negative_column_ = vector_column;
    ann_negative_compact_epoch_ = compact_epoch_;
    ann_negative_index_epoch_ = index_epoch_;
    ann_negative_clusters_ = clusters;
    ann_negative_count_ = count;
    ann_negative_need_ = need;
    ann_negative_budget_ = budget;
#ifdef MVDB_STAGE2_TEST_COUNTERS
    ++mvdb_stage2_ann_build_rejects;
    mvdb_stage2_ann_budget_need =
        need > std::numeric_limits<uint64_t>::max()
            ? std::numeric_limits<uint64_t>::max()
            : static_cast<uint64_t>(need);
    mvdb_stage2_ann_budget_limit =
        budget > std::numeric_limits<uint64_t>::max()
            ? std::numeric_limits<uint64_t>::max()
            : static_cast<uint64_t>(budget);
#endif
}

void Database::compact_record_negative(
    const Table &table, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) noexcept {
    if (scalars.size() > kCompactNegativeShapeMax) return;
    uint32_t canonical[kCompactNegativeShapeMax];
    size_t canonical_count = scalars.size();
    for (size_t i = 0; i < canonical_count; ++i) {
        canonical[i] = scalars[i];
    }
    // Canonical exact set: sorted, duplicate-free.  Sorting a fixed primitive
    // array is allocation-free, so this noexcept record path cannot throw.
    std::sort(canonical, canonical + canonical_count);
    size_t unique = 0;
    for (size_t i = 0; i < canonical_count; ++i) {
        if (unique == 0 || canonical[unique - 1] != canonical[i]) {
            canonical[unique++] = canonical[i];
        }
    }
    for (const CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid && entry.table_id == table.id &&
            entry.vector_column == vector_column &&
            entry.data_epoch == table.data_epoch &&
            entry.view_epoch == table.compact_view_epoch &&
            entry.scalar_count == unique) {
            bool same = true;
            for (size_t i = 0; i < unique; ++i) {
                if (entry.scalars[i] != canonical[i]) {
                    same = false;
                    break;
                }
            }
            if (same) return;
        }
    }
    const size_t slot =
        compact_negative_next_ % kCompactNegativeRingSlots;
    CompactNegativeEntry &entry = compact_negative_ring_[slot];
    if (entry.valid) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_negative_evictions;
#endif
    }
    compact_negative_next_ = (slot + 1) % kCompactNegativeRingSlots;
    entry.valid = false;
    entry.post_scan_backoff = false;
    entry.rows_since_backoff = 0;
    entry.table_id = table.id;
    entry.vector_column = vector_column;
    entry.data_epoch = table.data_epoch;
    entry.view_epoch = table.compact_view_epoch;
    entry.scalar_count = static_cast<uint32_t>(unique);
    for (size_t i = 0; i < unique; ++i) entry.scalars[i] = canonical[i];
    entry.valid = true;
}

bool Database::compact_negative_matches(
    const Table &table, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) const noexcept {
    if (scalars.size() > kCompactNegativeShapeMax) return false;
    for (const CompactNegativeEntry &entry : compact_negative_ring_) {
        if (!entry.valid || entry.table_id != table.id ||
            entry.vector_column != vector_column ||
            entry.data_epoch != table.data_epoch ||
            entry.view_epoch != table.compact_view_epoch ||
            entry.scalar_count != scalars.size()) {
            continue;
        }
        bool same = true;
        for (size_t i = 0; i < scalars.size(); ++i) {
            if (entry.scalars[i] != scalars[i]) {
                same = false;
                break;
            }
        }
        if (same) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_negative_hits;
#endif
            return true;
        }
    }
    return false;
}

void Database::compact_record_postscan_backoff(
    Table &table, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) noexcept {
    table.churn_active = true;
    table.churn_epoch = table.data_epoch;
    if (scalars.size() > kCompactNegativeShapeMax) return;
    uint32_t canonical[kCompactNegativeShapeMax];
    size_t canonical_count = scalars.size();
    for (size_t i = 0; i < canonical_count; ++i) canonical[i] = scalars[i];
    std::sort(canonical, canonical + canonical_count);
    size_t unique = 0;
    for (size_t i = 0; i < canonical_count; ++i) {
        if (unique == 0 || canonical[unique - 1] != canonical[i]) {
            canonical[unique++] = canonical[i];
        }
    }
    for (CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid && entry.post_scan_backoff && entry.table_id == table.id &&
            entry.vector_column == vector_column && entry.scalar_count == unique) {
            bool same = true;
            for (size_t i = 0; i < unique; ++i) {
                if (entry.scalars[i] != canonical[i]) {
                    same = false;
                    break;
                }
            }
            if (same) {
                entry.rows_since_backoff = 0;
                entry.data_epoch = table.data_epoch;
                entry.view_epoch = table.compact_view_epoch;
                return;
            }
        }
    }
    const size_t slot = compact_negative_next_ % kCompactNegativeRingSlots;
    CompactNegativeEntry &entry = compact_negative_ring_[slot];
    if (entry.valid) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_negative_evictions;
#endif
    }
    compact_negative_next_ = (slot + 1) % kCompactNegativeRingSlots;
    entry.valid = false;
    entry.post_scan_backoff = true;
    entry.rows_since_backoff = 0;
    entry.table_id = table.id;
    entry.vector_column = vector_column;
    entry.data_epoch = table.data_epoch;
    entry.view_epoch = table.compact_view_epoch;
    entry.scalar_count = static_cast<uint32_t>(unique);
    for (size_t i = 0; i < unique; ++i) entry.scalars[i] = canonical[i];
    entry.valid = true;
}

bool Database::compact_postscan_backoff_matches(
    const Table &table, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) const noexcept {
    if (scalars.size() > kCompactNegativeShapeMax) return false;
    uint32_t canonical[kCompactNegativeShapeMax];
    size_t canonical_count = scalars.size();
    for (size_t i = 0; i < canonical_count; ++i) canonical[i] = scalars[i];
    std::sort(canonical, canonical + canonical_count);
    size_t unique = 0;
    for (size_t i = 0; i < canonical_count; ++i) {
        if (unique == 0 || canonical[unique - 1] != canonical[i]) {
            canonical[unique++] = canonical[i];
        }
    }
    for (const CompactNegativeEntry &entry : compact_negative_ring_) {
        if (!entry.valid || !entry.post_scan_backoff || entry.table_id != table.id ||
            entry.vector_column != vector_column || entry.scalar_count != unique) {
            continue;
        }
        bool same = true;
        for (size_t i = 0; i < unique; ++i) {
            if (entry.scalars[i] != canonical[i]) {
                same = false;
                break;
            }
        }
        if (same) {
            const uint64_t threshold = static_cast<uint64_t>(table.live.size()) * kCompactRebuildScanFactor;
            if (entry.rows_since_backoff < threshold) {
                return true;
            }
        }
    }
    return false;
}

void Database::compact_note_exact_rows(const Table &table, size_t rows) noexcept {
    table.note_exact_rows_scanned(rows);
    for (CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid && entry.post_scan_backoff && entry.table_id == table.id) {
            if (entry.rows_since_backoff <= UINT64_MAX - rows) {
                entry.rows_since_backoff += rows;
            } else {
                entry.rows_since_backoff = UINT64_MAX;
            }
        }
    }
}

void Database::compact_clear_backoff_for_table(Table &table) noexcept {
    (void)table;
    for (CompactNegativeEntry &entry : compact_negative_ring_) {
        if (entry.valid && entry.post_scan_backoff && entry.table_id == table.id) {
            entry.valid = false;
        }
    }
}

void Database::compact_record_known_column(const Table &table,
                                           uint32_t column) noexcept {
    // An individual column whose own storage alone exceeds the whole total
    // budget is impossible for unchanged table data, independent of the
    // current compact view/IVF residency.  Only a data-epoch change (or the
    // test-only budget change) invalidates this proof.
    for (const CompactKnownColumn &entry : compact_known_columns_) {
        if (entry.valid && entry.table_id == table.id &&
            entry.column == column && entry.data_epoch == table.data_epoch) {
            return;
        }
    }
    const size_t slot = compact_known_next_ % kCompactKnownColumnSlots;
    CompactKnownColumn &entry = compact_known_columns_[slot];
    compact_known_next_ = (slot + 1) % kCompactKnownColumnSlots;
    entry.valid = true;
    entry.table_id = table.id;
    entry.column = column;
    entry.data_epoch = table.data_epoch;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++mvdb_stage8_known_col_marks;
#endif
}

bool Database::compact_known_column(const Table &table,
                                    uint32_t column) const noexcept {
    for (const CompactKnownColumn &entry : compact_known_columns_) {
        if (entry.valid && entry.table_id == table.id &&
            entry.column == column && entry.data_epoch == table.data_epoch) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_known_col_hits;
#endif
            return true;
        }
    }
    return false;
}

void Database::note_successful_data_mutation(
    Table &table, bool had_effective_compact) noexcept {
    if (table.data_epoch != std::numeric_limits<uint64_t>::max()) {
        ++table.data_epoch;
    }
    // A table that published a compact view earlier is no longer first-use,
    // even when another table currently occupies the single global compact
    // cache.  A never-published table keeps immediate first-use builds.
    if (had_effective_compact || table.compact_ever_published) {
        table.churn_active = true;
        table.compact_cooling = true;
    }
    // Every successful write resets both counters, even while compact is
    // already invalid/cooling, and churn_epoch always names the latest
    // successful mutation rather than only the first churn-entry event.
    if (table.churn_active) table.churn_epoch = table.data_epoch;
    table.query_epoch = table.data_epoch;
    table.topk_since_mutation = 0;
    table.ann_since_mutation = 0;
    table.exact_rows_since_compact = 0;
    table.exact_rows_since_ann = 0;
}

bool Database::compact_query_delayed(Table &table, bool ann_query,
                                     bool &allow_ann) noexcept {
    allow_ann = ann_query;
    if (!table.churn_active) return false;
    if (table.query_epoch != table.data_epoch) {
        table.query_epoch = table.data_epoch;
        table.topk_since_mutation = 0;
        table.ann_since_mutation = 0;
    }
    if (ann_query &&
        table.ann_since_mutation != std::numeric_limits<uint32_t>::max()) {
        ++table.ann_since_mutation;
    }
    if (table.topk_since_mutation != std::numeric_limits<uint32_t>::max()) {
        ++table.topk_since_mutation;
    }
    return false;
}

void Database::row_cache_insert(uint64_t offset, uint32_t table_id,
                                Row &&row) const {
    const size_t cost = row_cache_cost(row);
    const size_t limit = row_cache_dynamic_limit();
    if (cost > kRowCacheMaxEntryBytes || cost > limit) return;
    auto existing = row_cache_.find(offset);
    if (existing != row_cache_.end()) {
        if (existing->second.table_id == table_id) {
            row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                  existing->second.lru_position);
            return;
        }
        row_cache_erase(offset);
    }
    // Evict before insertion so the live cache never temporarily exceeds the
    // stated bound.  The new offset is not in the LRU list yet.
    while (!row_cache_lru_.empty() &&
           row_cache_bytes_ + cost > limit) {
        row_cache_erase(row_cache_lru_.back());
    }
    if (row_cache_bytes_ + cost > limit) {
        row_cache_clear();
        return;
    }
    RowCacheEntry entry;
    entry.table_id = table_id;
    entry.cost = cost;
    entry.row = std::move(row);  // may throw; caller treats cache insertion as best-effort
    row_cache_lru_.push_front(offset);
    entry.lru_position = row_cache_lru_.begin();
    auto inserted = row_cache_.emplace(offset, std::move(entry));
    if (!inserted.second) {
        // Defensive: do not leave an LRU entry without a matching map entry.
        row_cache_clear();
        return;
    }
    row_cache_bytes_ += inserted.first->second.cost;
    while (row_cache_bytes_ > limit && !row_cache_lru_.empty()) {
        row_cache_erase(row_cache_lru_.back());
    }
    if (row_cache_bytes_ > limit) row_cache_clear();
}

void Database::row_cache_insert(uint64_t offset, uint32_t table_id,
                                const Row &row) const {
    Row copy = row;
    row_cache_insert(offset, table_id, std::move(copy));
}

bool Database::row_cache_try_insert_if_fits(uint64_t offset, uint32_t table_id,
                                            Row &&row) const {
    const size_t cost = row_cache_cost(row);
    const size_t limit = row_cache_dynamic_limit();
    if (cost > kRowCacheMaxEntryBytes || cost > limit) return false;
    auto existing = row_cache_.find(offset);
    if (existing != row_cache_.end()) {
        if (existing->second.table_id == table_id) {
            row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                  existing->second.lru_position);
            return true;
        }
        row_cache_erase(offset);
    }
    if (row_cache_bytes_ + cost > limit) {
        return false;
    }
    RowCacheEntry entry;
    entry.table_id = table_id;
    entry.cost = cost;
    entry.row = std::move(row);
    row_cache_lru_.push_front(offset);
    try {
        entry.lru_position = row_cache_lru_.begin();
        auto inserted = row_cache_.emplace(offset, std::move(entry));
        if (!inserted.second) {
            row_cache_lru_.pop_front();
            return false;
        }
        row_cache_bytes_ += inserted.first->second.cost;
    } catch (...) {
        row_cache_lru_.pop_front();
        throw;
    }
    return true;
}

bool Database::compact_can_seed_row_cache(const Table &table) const noexcept {
    // Bound opportunistic cold-build row_cache seeding so large vector tables
    // served from CompactCache do not duplicate megabytes of heap Rows in
    // row_cache_, cutting peak RSS while keeping small-table cold seeding and
    // already-warm row_cache residency unchanged.
    constexpr size_t kCompactColdSeedMaxRows = 1024;
    if (table.live.empty() || table.live.size() > kCompactColdSeedMaxRows) {
        return false;
    }
    size_t min_row_cost = sizeof(RowCacheEntry) + 256;
    if (!table.columns.empty()) min_row_cost += 32;
    min_row_cost += table.columns.size() * sizeof(Value);
    for (const ColumnDef &col : table.columns) {
        if (col.type == ColumnType::Vector) {
            min_row_cost += static_cast<size_t>(col.parameter) * sizeof(float);
            if (col.parameter > 0) min_row_cost += 32;
        }
    }
    const size_t limit = row_cache_dynamic_limit();
    if (min_row_cost == 0 || min_row_cost > kRowCacheMaxEntryBytes ||
        min_row_cost > limit) {
        return false;
    }
    return table.live.size() <= limit / min_row_cost;
}

Row Database::read_row(const Table &table, uint64_t offset) const {
    auto cached = row_cache_.find(offset);
    if (cached != row_cache_.end() && cached->second.table_id == table.id) {
        row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                              cached->second.lru_position);
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++test_row_cache_hits_;
#endif
        return cached->second.row;
    }
    if (cached != row_cache_.end()) {
        // Defensive: a log offset belongs to one table.  Never let a stale or
        // mismatched entry answer a read.
        row_cache_erase(offset);
    }
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++test_row_cache_misses_;
#endif
    Row row = read_row_uncached(table, offset);
    try {
        row_cache_insert(offset, table.id, row);
    } catch (const std::exception &) {
        // A cache failure must not turn a valid row read into a query failure.
        row_cache_clear();
    }
    return row;
}

bool Database::load_visible_row(const Table &table, int64_t key,
                                Row &row) const {
    if (tx_active_) {
        auto table_it = tx_changes_.find(table.id);
        if (table_it != tx_changes_.end()) {
            auto change_it = table_it->second.find(key);
            if (change_it != table_it->second.end()) {
                if (change_it->second.deleted) return false;
                row = change_it->second.row;
                return true;
            }
        }
    }
    auto live_it = table.live.find(key);
    if (live_it == table.live.end()) return false;
    row = read_row(table, live_it->second);
    return true;
}

bool Database::visible_exists(const Table &table, int64_t key) const {
    if (tx_active_) {
        auto table_it = tx_changes_.find(table.id);
        if (table_it != tx_changes_.end()) {
            auto change_it = table_it->second.find(key);
            if (change_it != table_it->second.end()) {
                return !change_it->second.deleted;
            }
        }
    }
    return table.live.find(key) != table.live.end();
}

void Database::wal_begin(size_t capacity) {
    if (fd_ < 0 || poisoned_) {
        fail("storage_error", "database is not writable");
    }
    if (wal_active_) {
        fail("storage_error", "nested log transaction");
    }
    if (next_txid_ == std::numeric_limits<uint64_t>::max()) {
        fail("storage_error", "transaction id space exhausted");
    }
    if (capacity == 0) capacity = kHeaderSize + 4;
    capacity = std::min(capacity, kWalBatchLimitBytes);
    // Allocate the exact fixed capacity before publishing wal_active_.  A
    // failure here leaves the WAL inactive and retryable; no bytes have been
    // written.  std::unique_ptr<char[]> does not zero-initialize the array.
    std::unique_ptr<char[]> buffer(new char[capacity]);
    wal_buffer_ = std::move(buffer);
    wal_buffer_capacity_ = capacity;
    wal_buffer_size_ = 0;
    wal_active_ = true;
    wal_txid_ = next_txid_;
    wal_start_offset_ = end_offset_;
    wal_cursor_ = end_offset_;
    wal_buffer_offset_ = end_offset_;
    wal_item_count_ = 0;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    mvdb_stage1_wal_capacity_last = capacity;
    if (capacity > mvdb_stage1_wal_capacity_max) {
        mvdb_stage1_wal_capacity_max = capacity;
    }
#endif
}

void Database::wal_flush() {
    if (wal_buffer_size_ == 0) return;
    pwrite_all(fd_, wal_buffer_.get(), wal_buffer_size_, wal_buffer_offset_,
               "append log batch");
    wal_buffer_size_ = 0;
    wal_buffer_offset_ = wal_cursor_;
}

uint64_t Database::wal_append_record_impl(uint32_t type,
                                          const std::string &payload,
                                          bool count_item) {
    if (!wal_active_ || fd_ < 0 || poisoned_) {
        fail("storage_error", "log transaction is not active");
    }
    if (!valid_record_type(type)) {
        fail("storage_error", "invalid log record type");
    }
    if (payload.size() > kMaxPayload) {
        fail("storage_error", "log record payload is too large");
    }
    if (count_item &&
        wal_item_count_ >= std::numeric_limits<uint32_t>::max()) {
        fail("storage_error", "transaction record count exhausted");
    }
    const uint64_t record_size =
        static_cast<uint64_t>(kHeaderSize) + payload.size();
    const uint64_t max_offset =
        static_cast<uint64_t>(std::numeric_limits<off_t>::max());
    if (record_size > max_offset ||
        wal_cursor_ > max_offset - record_size) {
        fail("storage_error", "transaction log offset overflow");
    }
    Header header;
    header.magic = kLogMagic;
    header.type = type;
    header.txid = wal_txid_;
    header.payload_length = static_cast<uint32_t>(payload.size());
    header.crc = crc32(payload.data(), payload.size());
    const uint64_t offset = wal_cursor_;
    if (record_size > wal_buffer_capacity_) {
        // A record larger than the fixed batch allocation is streamed
        // directly.  The allocation itself never grows.
        wal_flush();
        char header_bytes[kHeaderSize];
        encode_header_into(header, header_bytes);
        pwrite_all(fd_, header_bytes, kHeaderSize, wal_cursor_,
                   "append log record header");
        if (!payload.empty()) {
            pwrite_all(fd_, payload.data(), payload.size(),
                       wal_cursor_ + kHeaderSize, "append log record payload");
        }
        wal_cursor_ += record_size;
        wal_buffer_offset_ = wal_cursor_;
    } else {
        const size_t size = static_cast<size_t>(record_size);
        if (wal_buffer_size_ > wal_buffer_capacity_ - size) {
            wal_flush();
        }
        if (wal_buffer_size_ == 0) wal_buffer_offset_ = wal_cursor_;
        char header_bytes[kHeaderSize];
        encode_header_into(header, header_bytes);
        std::memcpy(wal_buffer_.get() + wal_buffer_size_, header_bytes,
                    kHeaderSize);
        wal_buffer_size_ += kHeaderSize;
        if (!payload.empty()) {
            std::memcpy(wal_buffer_.get() + wal_buffer_size_, payload.data(),
                        payload.size());
            wal_buffer_size_ += payload.size();
        }
        wal_cursor_ += record_size;
    }
    if (count_item) ++wal_item_count_;
    return offset;
}

uint64_t Database::wal_append_record(uint32_t type,
                                     const std::string &payload) {
    return wal_append_record_impl(type, payload, true);
}

uint64_t Database::wal_append_put_row(const Table &table, const Row &row,
                                      size_t payload_size) {
    if (!wal_active_ || fd_ < 0 || poisoned_) {
        fail("storage_error", "log transaction is not active");
    }
    if (payload_size > kMaxPayload) {
        fail("storage_error", "log record payload is too large");
    }
    if (wal_item_count_ >= std::numeric_limits<uint32_t>::max()) {
        fail("storage_error", "transaction record count exhausted");
    }
    const uint64_t record_size =
        static_cast<uint64_t>(kHeaderSize) + payload_size;
    const uint64_t max_offset =
        static_cast<uint64_t>(std::numeric_limits<off_t>::max());
    if (record_size > max_offset ||
        wal_cursor_ > max_offset - record_size) {
        fail("storage_error", "transaction log offset overflow");
    }
    if (record_size > wal_buffer_capacity_) {
        std::string payload(payload_size, '\0');
        encode_put_into(table, row, &payload[0], payload_size);
        return wal_append_record_impl(kRowPutRecord, payload, true);
    }
    const size_t size = static_cast<size_t>(record_size);
    if (wal_buffer_size_ > wal_buffer_capacity_ - size) {
        wal_flush();
    }
    if (wal_buffer_size_ == 0) wal_buffer_offset_ = wal_cursor_;
    const uint64_t offset = wal_cursor_;
    char *record_dst = wal_buffer_.get() + wal_buffer_size_;
    char *payload_dst = record_dst + kHeaderSize;
    encode_put_into(table, row, payload_dst, payload_size);
    Header header;
    header.magic = kLogMagic;
    header.type = kRowPutRecord;
    header.txid = wal_txid_;
    header.payload_length = static_cast<uint32_t>(payload_size);
    header.crc = crc32(payload_dst, payload_size);
    encode_header_into(header, record_dst);
    wal_buffer_size_ += size;
    wal_cursor_ += record_size;
    ++wal_item_count_;
    return offset;
}

void Database::wal_append_commit() {
    if (!wal_active_) fail("storage_error", "log transaction is not active");
    std::string commit_payload;
    append_u32(commit_payload, static_cast<uint32_t>(wal_item_count_));
    wal_append_record_impl(kCommitRecord, commit_payload, false);
}

void Database::wal_finish() {
    if (!wal_active_) fail("storage_error", "log transaction is not active");
    wal_flush();
    if (fd_ < 0 || ::fdatasync(fd_) != 0) {
        fail("storage_error", errno_message("fdatasync committed transaction"));
    }
    // Publish the new tail and transaction id only after the commit marker is
    // durable.  A failed fdatasync leaves both at their pre-transaction values
    // and the caller truncates the uncommitted tail.
    end_offset_ = wal_cursor_;
    next_txid_ = wal_txid_ + 1;
    wal_active_ = false;
    wal_buffer_.reset();
    wal_buffer_capacity_ = 0;
    wal_buffer_size_ = 0;
}

bool Database::wal_abort() noexcept {
    if (!wal_active_) return true;
    wal_active_ = false;
    bool cleaned = false;
    if (fd_ >= 0) {
        if (::ftruncate(fd_, static_cast<off_t>(wal_start_offset_)) == 0 &&
            ::fsync(fd_) == 0) {
            cleaned = true;
        }
    }
    if (!cleaned) {
        // The tail cannot be proven removed.  Stop using this handle rather
        // than allow a later transaction to reuse the txid while orphaned
        // records remain in the log.
        poisoned_ = true;
        if (fd_ >= 0) {
            ::close(fd_);
            fd_ = -1;
        }
    }
    wal_cursor_ = wal_start_offset_;
    wal_buffer_.reset();
    wal_buffer_capacity_ = 0;
    wal_buffer_size_ = 0;
    compact_invalidate();
    row_cache_clear();
    return cleaned;
}

void Database::fail_stop_after_durable() noexcept {
    poisoned_ = true;
    wal_active_ = false;
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    compact_invalidate();
    row_cache_clear();
}

void Database::apply_staged_put(Table &table, int64_t key, uint64_t offset) {
    // The caller reserved the live-map node and refs capacity before writing
    // the durable transaction.  A failure here is post-commit corruption, so
    // callers turn any exception into a poisoned/closed handle.
    auto live = table.live.find(key);
    if (live == table.live.end()) {
        fail("storage_error", "staged primary key is missing");
    }
    // A replaced immutable offset is no longer reachable through this table.
    // Drop only that changed entry; unrelated warm rows remain valid.
    if (live->second != 0 && live->second != offset) {
        row_cache_erase(live->second);
    }
    live->second = offset;
    table.refs.emplace_back(key, offset);
}

uint64_t Database::append_transaction(std::vector<LogItem> &items) {
    if (fd_ < 0 || poisoned_) {
        fail("storage_error", "database is not writable");
    }
    if (items.size() > std::numeric_limits<uint32_t>::max()) {
        fail("storage_error", "transaction record count exhausted");
    }
    size_t capacity = kHeaderSize + 4;  // commit marker
    bool large = false;
    for (const LogItem &item : items) {
        if (item.payload.size() > kMaxPayload) {
            fail("storage_error", "log record payload is too large");
        }
        const size_t record = kHeaderSize + item.payload.size();
        if (record > kWalBatchLimitBytes) {
            large = true;
        } else if (!large) {
            if (record > kWalBatchLimitBytes - capacity) {
                large = true;
            } else {
                capacity += record;
            }
        }
    }
    compact_invalidate();
    wal_begin(large ? kWalBatchLimitBytes : capacity);
    const uint64_t txid = wal_txid_;
    try {
        for (LogItem &item : items) {
            item.offset = wal_append_record(item.type, item.payload);
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        wal_abort();
        throw;
    }
    return txid;
}

void Database::truncate_tail(uint64_t offset) {
    compact_invalidate();
    row_cache_clear();
    if (::ftruncate(fd_, static_cast<off_t>(offset)) != 0) {
        fail("storage_error", errno_message("truncate log tail"));
    }
    if (::fsync(fd_) != 0) {
        fail("storage_error", errno_message("fsync truncated log"));
    }
    end_offset_ = offset;
}

void Database::add_table(Table table) {
    if (table.name.empty()) fail("storage_error", "empty table name");
    if (find_table(table.name) != nullptr) {
        fail("table_exists", "table already exists: " + table.name);
    }
    if (table.id >= next_table_id_) {
        next_table_id_ = table.id == std::numeric_limits<uint32_t>::max()
                             ? table.id
                             : table.id + 1;
    }
    size_t index = tables_.size();
    table_by_name_[lower_ascii(table.name)] = index;
    tables_.push_back(std::move(table));
}

void Database::commit_table(const Table &table) {
    std::vector<LogItem> items;
    LogItem item;
    item.type = kTableRecord;
    item.payload = encode_table(table);
    items.push_back(std::move(item));
    append_transaction(items);
    try {
        add_table(table);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory table apply failed after durable commit");
    }
    if (table.id >= next_table_id_) {
        next_table_id_ = table.id + 1;
    }
}

void Database::commit_index(const Table &table, const IndexDef &index,
                            size_t table_index) {
    std::vector<LogItem> items;
    LogItem item;
    item.type = kIndexRecord;
    item.payload = encode_index(table.id, index);
    items.push_back(std::move(item));
    append_transaction(items);
    try {
        Table &stored = tables_[table_index];
        stored.indexes.push_back(index);
        ++index_epoch_;
        ann_negative_valid_ = false;
        ann_negative_count_ = 0;
        if (stored.churn_active) {
            stored.compact_cooling = true;
            stored.exact_rows_since_compact = 0;
            stored.exact_rows_since_ann = 0;
        }
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory index apply failed after durable commit");
    }
}

void Database::apply_row_put(Table &table, int64_t key, uint64_t offset) {
    compact_invalidate_table(table.id);
    auto existing = table.live.find(key);
    if (existing != table.live.end()) row_cache_erase(existing->second);
    table.live[key] = offset;
    table.refs.emplace_back(key, offset);
}

void Database::apply_row_delete(Table &table, int64_t key) {
    compact_invalidate_table(table.id);
    auto existing = table.live.find(key);
    if (existing != table.live.end()) row_cache_erase(existing->second);
    table.live.erase(key);
}

void Database::compact_refs(Table &table) {
    const size_t limit = table.live.size() > (std::numeric_limits<size_t>::max() - 1024) / 2
                             ? std::numeric_limits<size_t>::max()
                             : table.live.size() * 2 + 1024;
    if (table.refs.size() <= limit) return;
    std::vector<std::pair<int64_t, uint64_t>> rebuilt;
    rebuilt.reserve(table.live.size());
    for (const auto &entry : table.live) {
        rebuilt.emplace_back(entry.first, entry.second);
    }
    std::sort(rebuilt.begin(), rebuilt.end(),
              [](const auto &a, const auto &b) {
                  if (a.second != b.second) return a.second < b.second;
                  return a.first < b.first;
              });
    table.refs.swap(rebuilt);
}

void Database::commit_row_changes(Table &table,
                                  const std::map<int64_t, Change> &changes,
                                  size_t table_index) {
    (void)table_index;
    if (changes.empty()) return;
    size_t put_count = 0;
    size_t capacity = kHeaderSize + 4;  // commit marker
    bool large = false;
    for (const auto &entry : changes) {
        if (!entry.second.deleted) ++put_count;
        const size_t payload = entry.second.deleted
                                   ? 12
                                   : encoded_put_payload_size(table,
                                                             entry.second.row);
        const size_t record = kHeaderSize + payload;
        if (record > kWalBatchLimitBytes) {
            large = true;
        } else if (!large) {
            if (record > kWalBatchLimitBytes - capacity) {
                large = true;
            } else {
                capacity += record;
            }
        }
    }
    // Invalidate any compact view before staging live-map nodes.  The staged
    // nodes are internal until the commit marker is durable; on a failed
    // append (and successful cleanup) they are removed again.  Capture whether
    // this table's effective view is being invalidated, but publish the
    // successful-mutation bookkeeping only after durable apply.
    const bool had_effective_compact =
        (compact_cache_.valid && compact_cache_.table_id == table.id) ||
        (compact_residents_.find(table.id) != compact_residents_.end());
    compact_invalidate_table(table.id);
    std::vector<int64_t> staged;
    staged.reserve(put_count);
    std::vector<uint64_t> offsets;
    offsets.reserve(changes.size());
    table.live.reserve(table.live.size() + put_count);
    reserve_row_refs(table.refs, put_count);
    try {
        for (const auto &entry : changes) {
            if (entry.second.deleted) continue;
            if (table.live.find(entry.first) == table.live.end()) {
                table.live.emplace(entry.first, 0);
                staged.push_back(entry.first);
            }
        }
    } catch (...) {
        for (int64_t key : staged) table.live.erase(key);
        throw;
    }
    try {
        wal_begin(large ? kWalBatchLimitBytes : capacity);
        for (const auto &entry : changes) {
            std::string payload;
            uint32_t type = 0;
            if (entry.second.deleted) {
                type = kRowDeleteRecord;
                payload = encode_delete(table.id, entry.first);
            } else {
                type = kRowPutRecord;
                payload = encode_put(table, entry.second.row);
            }
            offsets.push_back(wal_append_record(type, payload));
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (int64_t key : staged) table.live.erase(key);
        }
        throw;
    }
    try {
        size_t index = 0;
        for (const auto &entry : changes) {
            if (entry.second.deleted) {
                apply_row_delete(table, entry.first);
            } else {
                apply_staged_put(table, entry.first, offsets[index]);
            }
            ++index;
        }
        compact_refs(table);
        note_successful_data_mutation(table, had_effective_compact);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory apply failed after durable commit");
    }
}

void Database::install_overlay_changes(
    uint32_t table_id, std::map<int64_t, Change> &changes) {
    if (changes.empty()) return;
    static_assert(std::is_nothrow_move_assignable<Change>::value,
                  "transaction overlay replacement must not throw");
    static_assert(std::is_nothrow_move_constructible<Change>::value,
                  "transaction overlay node transfer must not throw");
    // The caller builds the complete statement-local map first.  Creating the
    // outer per-table map is the only allocation before installation; every
    // subsequent replacement is a no-throw move and every new key transfers a
    // pre-built node without another allocation.
    auto table_it = tx_changes_.find(table_id);
    if (table_it == tx_changes_.end()) {
        table_it = tx_changes_.try_emplace(table_id).first;
    }
    auto &overlay = table_it->second;
    while (!changes.empty()) {
        auto it = changes.begin();
        auto existing = overlay.find(it->first);
        if (existing != overlay.end()) {
            existing->second = std::move(it->second);
            changes.erase(it);
        } else {
            auto inserted = overlay.insert(changes.extract(it));
            if (!inserted.inserted) {
                // Impossible in this single-threaded executor after the
                // find() above; retain a hard invariant check rather than
                // silently dropping a row.
                fail("storage_error", "transaction overlay install failed");
            }
        }
    }
}

void Database::validate_search_mode(const std::string &mode) const {
    if (!ascii_iequals(mode, "exact") && !ascii_iequals(mode, "ann")) {
        fail("invalid_search_mode", "search_mode must be exact or ann");
    }
}

ExecResult Database::execute(const std::string &sql,
                             const std::string &search_mode) {
    if (poisoned_) {
        fail("storage_error",
             "database is unavailable after failed log cleanup");
    }
    // parse_sql borrows unescaped text from `sql`.  The AST lives only inside
    // this call; the caller must keep `sql` alive and unchanged until execute
    // returns, and the Database never retains or caches these views.
    Statement statement = parse_sql(sql);
    if (auto *create_table = std::get_if<CreateTableStmt>(&statement)) {
        return execute_create_table(*create_table);
    }
    if (auto *create_index = std::get_if<CreateIndexStmt>(&statement)) {
        return execute_create_index(*create_index);
    }
    if (auto *insert = std::get_if<InsertStmt>(&statement)) {
        return execute_insert(*insert);
    }
    if (auto *select = std::get_if<SelectStmt>(&statement)) {
        return execute_select(*select, search_mode);
    }
    if (auto *update = std::get_if<UpdateStmt>(&statement)) {
        return execute_update(*update);
    }
    if (auto *remove = std::get_if<DeleteStmt>(&statement)) {
        return execute_delete(*remove);
    }
    if (auto *tx = std::get_if<TxStmt>(&statement)) {
        return execute_transaction(*tx);
    }
    fail("unsupported_sql", "unsupported SQL statement");
}


Value Database::convert_literal(const ColumnDef &column,
                                const Literal &literal,
                                bool enforce_varchar_length,
                                bool enforce_vector_dimension) const {
    Value value;
    value.type = column.type;
    if (column.type == ColumnType::BigInt) {
        if (literal.kind != Literal::Kind::Integer) {
            fail("type_mismatch", "BIGINT column requires an integer literal");
        }
        value.integer = literal.integer;
        return value;
    }
    if (literal.kind != Literal::Kind::String) {
        fail("type_mismatch", "text/vector column requires a string literal");
    }
    if (column.type == ColumnType::Varchar) {
        size_t codepoints = 0;
        if (!utf8_validate_and_count(literal.text.view(), codepoints)) {
            fail("invalid_utf8", "VARCHAR value is not valid UTF-8");
        }
        if (enforce_varchar_length && codepoints > column.parameter) {
            fail("value_too_long", "VARCHAR value exceeds declared length");
        }
        // Durable values own their bytes; never store the parser's view.
        value.text.assign(literal.text.view());
        return value;
    }
    std::string error;
    if (!parse_vector_literal(literal.text.view(), value.vector, error,
                              column.parameter)) {
        fail("invalid_vector", error.empty() ? "invalid vector literal" : error);
    }
    if (enforce_vector_dimension &&
        value.vector.size() != column.parameter) {
        fail("dimension_mismatch", "vector dimension does not match column");
    }
    return value;
}

Row Database::build_insert_row(const Table &table,
                               const std::vector<std::string> &columns,
                               const std::vector<Literal> &literals) const {
    Row row;
    row.values.resize(table.columns.size());
    if (columns.empty()) {
        if (literals.size() != table.columns.size()) {
            fail("invalid_value", "INSERT row has the wrong number of values");
        }
        for (size_t i = 0; i < table.columns.size(); ++i) {
            row.values[i] = convert_literal(table.columns[i], literals[i], true,
                                            true);
        }
    } else {
        std::vector<bool> filled(table.columns.size(), false);
        if (literals.size() != columns.size()) {
            fail("invalid_value", "INSERT column/value counts differ");
        }
        for (size_t i = 0; i < columns.size(); ++i) {
            uint32_t index = resolve_column(table, columns[i]);
            if (filled[index]) {
                fail("duplicate_column", "duplicate column in INSERT list");
            }
            row.values[index] =
                convert_literal(table.columns[index], literals[i], true, true);
            filled[index] = true;
        }
        for (size_t i = 0; i < table.columns.size(); ++i) {
            if (!filled[i]) {
                fail("missing_column", "INSERT must provide every column value");
            }
        }
    }
    row.pk = row.values[table.pk_index].integer;
    return row;
}

namespace {

int compare_values(const Value &a, const Value &b) {
    if (a.type != b.type) {
        fail("type_mismatch", "comparison between different types");
    }
    if (a.type == ColumnType::BigInt) {
        if (a.integer < b.integer) return -1;
        if (a.integer > b.integer) return 1;
        return 0;
    }
    if (a.type == ColumnType::Varchar) {
        return compare_utf8(a.text, b.text);
    }
    fail("unsupported_sql", "vector columns cannot be compared directly");
}

bool apply_comparison(int cmp, CompareOp op) {
    switch (op) {
        case CompareOp::Eq: return cmp == 0;
        case CompareOp::Ne: return cmp != 0;
        case CompareOp::Lt: return cmp < 0;
        case CompareOp::Le: return cmp <= 0;
        case CompareOp::Gt: return cmp > 0;
        case CompareOp::Ge: return cmp >= 0;
    }
    return false;
}

CompareOp reverse_comparison(CompareOp op) {
    switch (op) {
        case CompareOp::Eq: return CompareOp::Eq;
        case CompareOp::Ne: return CompareOp::Ne;
        case CompareOp::Lt: return CompareOp::Gt;
        case CompareOp::Le: return CompareOp::Ge;
        case CompareOp::Gt: return CompareOp::Lt;
        case CompareOp::Ge: return CompareOp::Le;
    }
    return CompareOp::Eq;
}

}  // namespace

std::vector<Database::ResolvedCondition> Database::resolve_condition(
    const Table &table, const Condition &condition) const {
    std::vector<ResolvedCondition> resolved;
    resolved.reserve(condition.size());
    for (const LeafCondition &leaf : condition) {
        ResolvedCondition item;
        const Operand *column_operand = nullptr;
        const Operand *literal_operand = nullptr;
        if (leaf.left.is_column) {
            column_operand = &leaf.left;
            literal_operand = &leaf.right;
            item.op = leaf.op;
        } else {
            column_operand = &leaf.right;
            literal_operand = &leaf.left;
            item.op = reverse_comparison(leaf.op);
        }
        item.column = resolve_column(table, column_operand->column);
        const ColumnDef &column = table.columns[item.column];
        if (column.type == ColumnType::Vector) {
            fail("unsupported_sql", "vector columns cannot be used in WHERE");
        }
        item.literal = convert_literal(column, literal_operand->literal, false, true);
        resolved.push_back(std::move(item));
    }
    return resolved;
}

bool Database::evaluate_condition(
    const std::vector<ResolvedCondition> &condition, const Row &row) const {
    for (const ResolvedCondition &item : condition) {
        int cmp = compare_values(row.values[item.column], item.literal);
        if (!apply_comparison(cmp, item.op)) return false;
    }
    return true;
}

ExecResult Database::execute_create_table(const CreateTableStmt &stmt) {
    if (tx_active_) {
        fail("unsupported_in_transaction",
             "CREATE TABLE inside an explicit transaction is not supported");
    }
    if (find_table(stmt.table) != nullptr) {
        if (stmt.if_not_exists) return ExecResult();
        fail("table_exists", "table already exists: " + stmt.table);
    }
    if (stmt.columns.size() > kMaxTableColumns) {
        fail("invalid_table_definition", "too many columns");
    }
    Table table;
    table.id = next_table_id_;
    table.name = stmt.table;
    table.columns.reserve(stmt.columns.size());
    for (const SqlColumnSpec &spec : stmt.columns) {
        ColumnDef def;
        def.name = spec.name;
        def.parameter = spec.parameter;
        def.primary = spec.primary;
        if (spec.type == SqlType::BigInt) {
            def.type = ColumnType::BigInt;
        } else if (spec.type == SqlType::Varchar) {
            def.type = ColumnType::Varchar;
        } else if (spec.type == SqlType::Vector) {
            def.type = ColumnType::Vector;
        } else {
            fail("unsupported_type", "unsupported column type");
        }
        table.columns.push_back(std::move(def));
    }
    if (table.name.size() > 65535) {
        fail("invalid_table_definition", "table name is too long");
    }
    int inline_primary = -1;
    int vector_count = 0;
    for (size_t i = 0; i < table.columns.size(); ++i) {
        ColumnDef &column = table.columns[i];
        if (column.name.empty()) {
            fail("invalid_table_definition", "empty column name");
        }
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar &&
            column.type != ColumnType::Vector) {
            fail("unsupported_type", "unsupported column type");
        }
        if (column.primary) {
            if (inline_primary != -1) {
                fail("invalid_table_definition", "multiple primary key columns");
            }
            inline_primary = static_cast<int>(i);
        }
        if (column.type == ColumnType::Vector) {
            ++vector_count;
            table.vector_index = static_cast<int>(i);
        }
        std::string normalized = lower_ascii(column.name);
        if (table.column_by_name.find(normalized) != table.column_by_name.end()) {
            fail("duplicate_column", "duplicate column name: " + column.name);
        }
        table.column_by_name[normalized] = static_cast<uint32_t>(i);
    }
    int table_primary = -1;
    if (!stmt.table_primary_key.empty()) {
        table_primary = static_cast<int>(
            resolve_column(table, stmt.table_primary_key));
    }
    if (inline_primary != -1 && table_primary != -1 &&
        inline_primary != table_primary) {
        fail("invalid_table_definition", "conflicting primary key definitions");
    }
    int primary = inline_primary != -1 ? inline_primary : table_primary;
    if (primary == -1) {
        fail("invalid_table_definition", "table requires one BIGINT primary key");
    }
    if (table.columns[static_cast<size_t>(primary)].type != ColumnType::BigInt) {
        fail("invalid_table_definition", "primary key must be BIGINT");
    }
    if (vector_count > 1) {
        fail("invalid_table_definition",
             "a table can have at most one VECTOR column");
    }
    for (ColumnDef &column : table.columns) column.primary = false;
    table.columns[static_cast<size_t>(primary)].primary = true;
    table.pk_index = static_cast<uint32_t>(primary);
    if (vector_count == 1) {
        for (size_t i = 0; i < table.columns.size(); ++i) {
            if (table.columns[i].type == ColumnType::Vector) {
                table.vector_index = static_cast<int>(i);
                break;
            }
        }
    } else {
        table.vector_index = -1;
    }
    commit_table(table);
    return ExecResult();
}

ExecResult Database::execute_create_index(const CreateIndexStmt &stmt) {
    if (tx_active_) {
        fail("unsupported_in_transaction",
             "CREATE VECTOR INDEX inside an explicit transaction is not supported");
    }
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    uint32_t column = resolve_column(*table, stmt.column);
    if (table->columns[column].type != ColumnType::Vector) {
        fail("type_mismatch", "vector index requires a VECTOR column");
    }
    std::string normalized = lower_ascii(stmt.index);
    for (const IndexDef &index : table->indexes) {
        if (lower_ascii(index.name) == normalized) {
            fail("index_exists", "index already exists: " + stmt.index);
        }
    }
    IndexDef index;
    index.name = stmt.index;
    index.column = column;
    size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
    commit_index(*table, index, table_index);
    ensure_index_ready(*table);
    return ExecResult();
}

ExecResult Database::execute_insert(const InsertStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    // One reserved row vector is sorted by primary key.  All parsing/type/
    // width checks and duplicate/visibility checks complete before any
    // table or transaction state changes.
    std::vector<Row> rows;
    rows.reserve(stmt.rows.size());
    bool use_fast_col_map = false;
    std::vector<uint32_t> col_map;
    if (!stmt.columns.empty() && stmt.columns.size() == table->columns.size()) {
        col_map.resize(stmt.columns.size());
        std::vector<uint8_t> seen(table->columns.size(), 0);
        use_fast_col_map = true;
        for (size_t i = 0; i < stmt.columns.size(); ++i) {
            auto it = table->column_by_name.find(lower_ascii(stmt.columns[i]));
            if (it == table->column_by_name.end() || seen[it->second] != 0) {
                use_fast_col_map = false;
                break;
            }
            seen[it->second] = 1;
            col_map[i] = it->second;
        }
    }
    if (use_fast_col_map) {
        for (const auto &literals : stmt.rows) {
            if (literals.size() != stmt.columns.size()) {
                fail("invalid_value", "INSERT column/value counts differ");
            }
            Row row;
            row.values.resize(table->columns.size());
            for (size_t i = 0; i < col_map.size(); ++i) {
                const uint32_t col_idx = col_map[i];
                row.values[col_idx] =
                    convert_literal(table->columns[col_idx], literals[i], true,
                                    true);
            }
            row.pk = row.values[table->pk_index].integer;
            rows.push_back(std::move(row));
        }
    } else {
        for (const auto &literals : stmt.rows) {
            rows.push_back(build_insert_row(*table, stmt.columns, literals));
        }
    }
    std::sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) {
        return a.pk < b.pk;
    });
    for (size_t i = 1; i < rows.size(); ++i) {
        if (rows[i - 1].pk == rows[i].pk) {
            fail("duplicate_key", "duplicate primary key in INSERT");
        }
    }
    for (const Row &row : rows) {
        if (visible_exists(*table, row.pk)) {
            fail("duplicate_key", "duplicate primary key");
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = static_cast<int64_t>(rows.size());
    if (rows.empty()) return result;

    if (tx_active_) {
        // Build every statement-local overlay node before touching the
        // transaction.  The final install is either a no-throw move
        // assignment (existing key, including a DELETE tombstone) or a
        // no-allocation map-node transfer (new key).  A validation failure
        // above therefore leaves all prior transaction changes untouched.
        std::map<int64_t, Change> statement_changes;
        for (Row &row : rows) {
            const int64_t key = row.pk;
            Change change;
            change.deleted = false;
            change.row = std::move(row);
            statement_changes.emplace(key, std::move(change));
        }
        install_overlay_changes(table->id, statement_changes);
        return result;
    }

    // Autocommit: stage live-map nodes before durability, stream encoded
    // records through the bounded WAL buffer, then install offsets without a
    // row copy or a deep-copied map<PK, Change>.
    size_t wal_capacity = kHeaderSize + 4;  // commit marker
    bool wal_large = false;
    std::vector<size_t> payload_sizes;
    payload_sizes.reserve(rows.size());
    for (const Row &row : rows) {
        const size_t payload = encoded_put_payload_size(*table, row);
        payload_sizes.push_back(payload);
        const size_t record = kHeaderSize + payload;
        if (record > kWalBatchLimitBytes) {
            wal_large = true;
        } else if (!wal_large) {
            if (record > kWalBatchLimitBytes - wal_capacity) {
                wal_large = true;
            } else {
                wal_capacity += record;
            }
        }
    }
    const bool had_effective_compact =
        (compact_cache_.valid && compact_cache_.table_id == table->id) ||
        (compact_residents_.find(table->id) != compact_residents_.end());
    compact_invalidate_table(table->id);
    std::vector<int64_t> staged;
    staged.reserve(rows.size());
    std::vector<uint64_t> offsets;
    offsets.reserve(rows.size());
    table->live.reserve(table->live.size() + rows.size());
    reserve_row_refs(table->refs, rows.size());
    try {
        for (const Row &row : rows) {
            auto live = table->live.find(row.pk);
            if (live == table->live.end()) {
                table->live.emplace(row.pk, 0);
                staged.push_back(row.pk);
            }
        }
    } catch (...) {
        for (int64_t key : staged) table->live.erase(key);
        throw;
    }
    try {
        wal_begin(wal_large ? kWalBatchLimitBytes : wal_capacity);
        for (size_t i = 0; i < rows.size(); ++i) {
            offsets.push_back(
                wal_append_put_row(*table, rows[i], payload_sizes[i]));
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (int64_t key : staged) table->live.erase(key);
        }
        throw;
    }
    try {
        for (size_t i = 0; i < rows.size(); ++i) {
            apply_staged_put(*table, rows[i].pk, offsets[i]);
        }
        note_successful_data_mutation(*table, had_effective_compact);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory INSERT apply failed after durable commit");
    }
    return result;
}

ExecResult Database::execute_update(const UpdateStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    std::vector<std::pair<uint32_t, Value>> sets;
    std::set<uint32_t> set_columns;
    for (const auto &assignment : stmt.sets) {
        uint32_t column = resolve_column(*table, assignment.first);
        if (column == table->pk_index) {
            fail("unsupported_primary_key_update",
                 "updating the primary key is not supported");
        }
        if (!set_columns.insert(column).second) {
            fail("duplicate_column", "duplicate column in UPDATE SET");
        }
        const ColumnDef &definition = table->columns[column];
        Value value = convert_literal(definition, assignment.second, true, true);
        sets.emplace_back(column, std::move(value));
    }
    std::vector<ResolvedCondition> condition =
        resolve_condition(*table, stmt.has_where ? stmt.where : Condition());
    std::map<int64_t, Change> changes;
    int64_t affected = 0;
    bool has_pk_eq = false;
    int64_t pk_target = 0;
    for (const ResolvedCondition &cond : condition) {
        if (cond.column == table->pk_index && cond.op == CompareOp::Eq &&
            cond.literal.type == ColumnType::BigInt) {
            has_pk_eq = true;
            pk_target = cond.literal.integer;
            break;
        }
    }
    if (has_pk_eq) {
        Row row;
        if (load_visible_row(*table, pk_target, row) &&
            evaluate_condition(condition, row)) {
            Row updated = std::move(row);
            for (const auto &assignment : sets) {
                updated.values[assignment.first] = assignment.second;
            }
            Change change;
            change.deleted = false;
            change.row = std::move(updated);
            changes[change.row.pk] = std::move(change);
            ++affected;
        }
    } else {
        for_each_visible_row(*table, [&](const Row &row) {
            if (!evaluate_condition(condition, row)) return true;
            Row updated = row;
            for (const auto &assignment : sets) {
                updated.values[assignment.first] = assignment.second;
            }
            Change change;
            change.deleted = false;
            change.row = std::move(updated);
            changes[change.row.pk] = std::move(change);
            ++affected;
            return true;
        });
    }
    if (!changes.empty()) {
        if (tx_active_) {
            install_overlay_changes(table->id, changes);
        } else {
            size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
            commit_row_changes(*table, changes, table_index);
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = affected;
    return result;
}

ExecResult Database::execute_delete(const DeleteStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    std::vector<ResolvedCondition> condition =
        resolve_condition(*table, stmt.has_where ? stmt.where : Condition());
    std::map<int64_t, Change> changes;
    bool has_pk_eq = false;
    int64_t pk_target = 0;
    for (const ResolvedCondition &cond : condition) {
        if (cond.column == table->pk_index && cond.op == CompareOp::Eq &&
            cond.literal.type == ColumnType::BigInt) {
            has_pk_eq = true;
            pk_target = cond.literal.integer;
            break;
        }
    }
    if (has_pk_eq) {
        Row row;
        if (load_visible_row(*table, pk_target, row) &&
            evaluate_condition(condition, row)) {
            Change change;
            change.deleted = true;
            changes[row.pk] = std::move(change);
        }
    } else {
        for_each_visible_row(*table, [&](const Row &row) {
            if (!evaluate_condition(condition, row)) return true;
            Change change;
            change.deleted = true;
            changes[row.pk] = std::move(change);
            return true;
        });
    }
    const int64_t affected = static_cast<int64_t>(changes.size());
    if (!changes.empty()) {
        if (tx_active_) {
            install_overlay_changes(table->id, changes);
        } else {
            size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
            commit_row_changes(*table, changes, table_index);
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = affected;
    return result;
}

ExecResult Database::execute_transaction(const TxStmt &stmt) {
    if (stmt.kind == TxStmt::Kind::Begin) {
        if (tx_active_) {
            fail("transaction_already_active", "explicit transaction already active");
        }
        tx_active_ = true;
        tx_changes_.clear();
        return ExecResult();
    }
    if (stmt.kind == TxStmt::Kind::Rollback) {
        tx_active_ = false;
        tx_changes_.clear();
        return ExecResult();
    }
    // COMMIT.  All changes from all tables are written as one framed
    // transaction and are applied only after the commit marker is durable.
    if (!tx_active_) return ExecResult();
    struct ApplyItem {
        Table *table = nullptr;
        int64_t key = 0;
        bool put = false;
        uint64_t offset = 0;
    };
    struct StagedKey {
        Table *table = nullptr;
        int64_t key = 0;
    };
    size_t item_count = 0;
    size_t put_count = 0;
    size_t wal_capacity = kHeaderSize + 4;  // commit marker
    bool wal_large = false;
    for (const auto &table_entry : tx_changes_) {
        if (table_entry.second.size() >
            std::numeric_limits<uint32_t>::max() - item_count) {
            fail("storage_error", "transaction record count exhausted");
        }
        item_count += table_entry.second.size();
        Table &table = table_by_id(table_entry.first);
        for (const auto &change : table_entry.second) {
            if (!change.second.deleted) ++put_count;
            const size_t payload = change.second.deleted
                                       ? 12
                                       : encoded_put_payload_size(
                                             table, change.second.row);
            const size_t record = kHeaderSize + payload;
            if (record > kWalBatchLimitBytes) {
                wal_large = true;
            } else if (!wal_large) {
                if (record > kWalBatchLimitBytes - wal_capacity) {
                    wal_large = true;
                } else {
                    wal_capacity += record;
                }
            }
        }
    }
    if (item_count == 0) {
        tx_active_ = false;
        tx_changes_.clear();
        return ExecResult();
    }
    std::vector<ApplyItem> applies;
    std::vector<StagedKey> staged;
    struct TouchedTable {
        Table *table = nullptr;
        bool had_effective_compact = false;
    };
    std::vector<TouchedTable> touched;
    applies.reserve(item_count);
    staged.reserve(put_count);
    touched.reserve(tx_changes_.size());
    for (const auto &table_entry : tx_changes_) {
        Table &table = table_by_id(table_entry.first);
        touched.push_back(TouchedTable{
            &table,
            (compact_cache_.valid && compact_cache_.table_id == table.id) ||
                (compact_residents_.find(table.id) != compact_residents_.end())});
    }
    for (const auto &entry : touched) {
        compact_invalidate_table(entry.table->id);
    }
    try {
        // Reserve all destination capacity and create all new live-map nodes
        // before the durable write.  The post-durable apply then only assigns
        // offsets and appends reserved refs.
        for (const auto &table_entry : tx_changes_) {
            Table &table = table_by_id(table_entry.first);
            size_t table_puts = 0;
            for (const auto &change : table_entry.second) {
                if (!change.second.deleted) ++table_puts;
            }
            table.live.reserve(table.live.size() + table_puts);
            reserve_row_refs(table.refs, table_puts);
            for (const auto &change : table_entry.second) {
                ApplyItem apply;
                apply.table = &table;
                apply.key = change.first;
                apply.put = !change.second.deleted;
                if (apply.put &&
                    table.live.find(apply.key) == table.live.end()) {
                    table.live.emplace(apply.key, 0);
                    staged.push_back(StagedKey{&table, apply.key});
                }
                applies.push_back(apply);
            }
        }
    } catch (...) {
        for (const StagedKey &entry : staged) {
            entry.table->live.erase(entry.key);
        }
        throw;
    }
    try {
        wal_begin(wal_large ? kWalBatchLimitBytes : wal_capacity);
        size_t index = 0;
        for (const auto &table_entry : tx_changes_) {
            Table &table = table_by_id(table_entry.first);
            for (const auto &change : table_entry.second) {
                std::string payload;
                uint32_t type = 0;
                if (change.second.deleted) {
                    type = kRowDeleteRecord;
                    payload = encode_delete(table.id, change.first);
                } else {
                    type = kRowPutRecord;
                    payload = encode_put(table, change.second.row);
                }
                applies[index].offset = wal_append_record(type, payload);
                ++index;
            }
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (const StagedKey &entry : staged) {
                entry.table->live.erase(entry.key);
            }
        }
        throw;
    }
    try {
        for (const ApplyItem &apply : applies) {
            if (apply.put) {
                apply_staged_put(*apply.table, apply.key, apply.offset);
            } else {
                apply_row_delete(*apply.table, apply.key);
            }
        }
        for (Table &table : tables_) compact_refs(table);
        for (const TouchedTable &entry : touched) {
            note_successful_data_mutation(*entry.table,
                                           entry.had_effective_compact);
        }
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory transaction apply failed after durable commit");
    }
    tx_active_ = false;
    tx_changes_.clear();
    return ExecResult();
}

void Database::ensure_index_ready(const Table &table) const {
    for (const IndexDef &index : table.indexes) {
        if (index.column >= table.columns.size() ||
            table.columns[index.column].type != ColumnType::Vector) {
            fail("storage_error", "vector index metadata is inconsistent");
        }
    }
}

Database::SelectPlan Database::build_select_plan(
    const SelectStmt &stmt, const std::string &search_mode) const {
    validate_search_mode(search_mode);
    SelectPlan plan;
    plan.table = find_table(stmt.table);
    if (plan.table == nullptr) {
        fail("table_not_found", "table not found: " + stmt.table);
    }
    const Table &table = *plan.table;
    for (const SelectItem &item : stmt.items) {
        if (item.kind == SelectItem::Kind::Star) {
            if (item.has_alias) {
                fail("unsupported_sql", "SELECT * cannot have an alias");
            }
            for (size_t i = 0; i < table.columns.size(); ++i) {
                SelectPlan::Output output;
                output.column = static_cast<uint32_t>(i);
                output.name = table.columns[i].name;
                plan.outputs.push_back(std::move(output));
                plan.columns.push_back(table.columns[i].name);
            }
            continue;
        }
        if (item.kind == SelectItem::Kind::Column) {
            SelectPlan::Output output;
            output.column = resolve_column(table, item.name);
            output.name = item.has_alias ? item.alias : table.columns[output.column].name;
            plan.outputs.push_back(std::move(output));
            plan.columns.push_back(plan.outputs.back().name);
            continue;
        }
        SelectPlan::Output output;
        output.distance = true;
        output.column = resolve_column(table, item.name);
        if (table.columns[output.column].type != ColumnType::Vector) {
            fail("type_mismatch", "L2_DISTANCE requires a VECTOR column");
        }
        std::string error;
        if (!parse_vector_literal(item.vector_text.view(), output.query, error,
                                  table.columns[output.column].parameter)) {
            fail("invalid_vector", error.empty() ? "invalid query vector" : error);
        }
        if (output.query.size() != table.columns[output.column].parameter) {
            fail("dimension_mismatch", "query vector dimension does not match column");
        }
        output.name = item.has_alias
                          ? item.alias
                          : join_vector_text(table.columns[output.column].name,
                                             item.vector_text.view());
        plan.outputs.push_back(std::move(output));
        plan.columns.push_back(plan.outputs.back().name);
    }
    if (plan.outputs.empty()) {
        fail("syntax_error", "SELECT requires at least one expression");
    }
    plan.condition = resolve_condition(
        table, stmt.has_where ? stmt.where : Condition());
    for (const OrderSpec &order : stmt.order) {
        SelectPlan::Order resolved;
        resolved.descending = order.descending;
        bool found_output = false;
        for (size_t i = 0; i < plan.outputs.size(); ++i) {
            if (ascii_iequals(plan.outputs[i].name, order.name)) {
                if (!plan.outputs[i].distance &&
                    table.columns[plan.outputs[i].column].type ==
                        ColumnType::Vector) {
                    fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
                }
                resolved.from_output = true;
                resolved.output_index = i;
                found_output = true;
                break;
            }
        }
        if (!found_output) {
            resolved.column = resolve_column(table, order.name);
            if (table.columns[resolved.column].type == ColumnType::Vector) {
                fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
            }
            // If the same column is selected under an alias, ORDER BY the
            // schema name still refers to the table column.
        }
        plan.order.push_back(resolved);
    }
    plan.has_limit = stmt.has_limit;
    plan.limit = stmt.limit;
    return plan;
}

double Database::l2_distance(const std::vector<float> &a,
                             const std::vector<float> &b) {
    if (a.size() != b.size()) {
        fail("dimension_mismatch", "vector dimension mismatch in distance");
    }
    double sum = 0.0;
    for (size_t i = 0; i < a.size(); ++i) {
        double difference = static_cast<double>(a[i]) - static_cast<double>(b[i]);
        sum += difference * difference;
    }
    double result = std::sqrt(sum);
    if (!std::isfinite(result)) {
        fail("value_out_of_range", "distance is not a finite number");
    }
    return result;
}

std::vector<OutValue> Database::evaluate_output(const SelectPlan &plan,
                                                const Row &row) const {
    std::vector<OutValue> values;
    values.reserve(plan.outputs.size());
    for (const SelectPlan::Output &output : plan.outputs) {
        OutValue value;
        if (output.distance) {
            value.kind = OutValue::Kind::Double;
            value.real = l2_distance(row.values[output.column].vector, output.query);
        } else {
            const Value &source = row.values[output.column];
            if (source.type == ColumnType::BigInt) {
                value.kind = OutValue::Kind::Integer;
                value.integer = source.integer;
            } else if (source.type == ColumnType::Varchar) {
                value.kind = OutValue::Kind::String;
                value.text = source.text;
            } else {
                value.kind = OutValue::Kind::Vector;
                value.vector = source.vector;
            }
        }
        values.push_back(std::move(value));
    }
    return values;
}

bool Database::compact_filter_supported(
    const Table &table,
    const std::vector<ResolvedCondition> &condition) const {
    for (const ResolvedCondition &item : condition) {
        if (item.column == table.pk_index) continue;
        if (item.column >= table.columns.size()) return false;
        const ColumnDef &column = table.columns[item.column];
        if (column.type == ColumnType::BigInt) continue;
        if (column.type == ColumnType::Varchar) continue;
        return false;
    }
    return true;
}

bool Database::compact_bind_predicates(
    const Table &table, const CompactCache &cache,
    const std::vector<ResolvedCondition> &condition,
    std::vector<BoundPredicate> &bound) const {
    bound.clear();
    bound.reserve(condition.size());
    for (size_t i = 0; i < condition.size(); ++i) {
        const ResolvedCondition &item = condition[i];
        BoundPredicate predicate;
        predicate.condition = &item;
        predicate.original_index = i;
        if (item.column == table.pk_index) {
            if (item.literal.type != ColumnType::BigInt) {
                fail("type_mismatch", "PK comparison type mismatch");
            }
            // The primary key is read from CompactCache::pks directly rather
            // than from a scalar sidecar; scalar remains null for this case.
        } else {
            const CompactScalarColumn *stored = nullptr;
            for (const CompactScalarColumn &candidate : cache.scalars) {
                if (candidate.column == item.column) {
                    stored = &candidate;
                    break;
                }
            }
            if (stored == nullptr) {
                fail("storage_error", "compact cache predicate column missing");
            }
            if (stored->type == ColumnType::BigInt) {
                if (item.literal.type != ColumnType::BigInt) {
                    fail("type_mismatch", "BIGINT comparison type mismatch");
                }
            } else if (stored->type == ColumnType::Varchar) {
                if (item.literal.type != ColumnType::Varchar) {
                    fail("type_mismatch", "VARCHAR comparison type mismatch");
                }
            } else {
                fail("storage_error", "invalid compact scalar type");
            }
            predicate.scalar = stored;
        }
        bound.push_back(predicate);
    }
    return true;
}

bool Database::compact_filter_match_bound(const Table &table,
                                          const CompactCache &cache,
                                          const BoundPredicate &predicate,
                                          size_t row) const {
    const ResolvedCondition &condition = *predicate.condition;
    int comparison = 0;
    if (condition.column == table.pk_index) {
        if (cache.pks[row] < condition.literal.integer) comparison = -1;
        else if (cache.pks[row] > condition.literal.integer) comparison = 1;
    } else {
        const CompactScalarColumn *stored = predicate.scalar;
        if (stored == nullptr) {
            fail("storage_error", "compact cache predicate column missing");
        }
        if (stored->type == ColumnType::BigInt) {
            if (stored->integers[row] < condition.literal.integer) {
                comparison = -1;
            } else if (stored->integers[row] > condition.literal.integer) {
                comparison = 1;
            }
        } else if (stored->type == ColumnType::Varchar) {
            if (condition.op == CompareOp::Eq) {
                // Stored rows and resolved literals are validated UTF-8, whose
                // byte representation is unique, so byte equality is exactly
                // compare_utf8()==0 for Eq.  Every inequality/order operator
                // still uses the authoritative Unicode comparator.
                if (stored->texts[row] == condition.literal.text) {
                    comparison = 0;
                } else {
                    comparison = stored->texts[row] < condition.literal.text
                                     ? -1
                                     : 1;
                }
            } else {
                comparison = compare_utf8(stored->texts[row],
                                          condition.literal.text);
            }
        } else {
            fail("storage_error", "invalid compact scalar type");
        }
    }
    return apply_comparison(comparison, condition.op);
}

// Full invariant checked once at build/extension publication.  For every
// equality sidecar:
//   * the matching scalar exists with the same type and row count;
//   * groups are nonempty, strictly ordered by key, and group_offsets start at
//     zero and end at postings.size()==count;
//   * each group's postings are strictly increasing row indices whose stored
//     scalar value equals that group's key.  Cross-group duplicates are
//     impossible because the group keys are distinct and each row has one
//     scalar value; together with the equal position/row counts this proves
//     postings is a permutation of [0,count);
//   * every bucket entry names an allocated group and every group key is
//     reachable through the production lookup path.
// It allocates nothing and is not called on the query hot path.
bool Database::compact_equality_invariants(
    const CompactCache &cache) const {
    const size_t count = cache.pks.size();
    for (const CompactEqualityIndex &index : cache.equality) {
        if (index.type != ColumnType::BigInt &&
            index.type != ColumnType::Varchar) {
            return false;
        }
        const CompactScalarColumn *scalar = nullptr;
        for (const CompactScalarColumn &candidate : cache.scalars) {
            if (candidate.column == index.column) {
                scalar = &candidate;
                break;
            }
        }
        if (scalar == nullptr || scalar->type != index.type) return false;
        const size_t scalar_count =
            index.type == ColumnType::BigInt ? scalar->integers.size()
                                             : scalar->texts.size();
        if (scalar_count != count) return false;
        const size_t groups =
            index.type == ColumnType::BigInt ? index.integer_keys.size()
                                             : index.text_key_rows.size();
        if (index.type == ColumnType::BigInt) {
            if (!index.text_key_rows.empty()) return false;
        } else if (!index.integer_keys.empty()) {
            return false;
        }
        if (index.buckets.empty() ||
            (index.buckets.size() & (index.buckets.size() - 1)) != 0) {
            return false;
        }
        if (index.group_offsets.size() != groups + 1 ||
            index.group_offsets.empty() ||
            index.group_offsets.front() != 0 ||
            index.group_offsets.back() != index.postings.size() ||
            index.postings.size() != count) {
            return false;
        }
        if (index.type == ColumnType::Varchar &&
            index.text_key_rows.size() != groups) {
            return false;
        }
        for (uint32_t encoded : index.buckets) {
            if (encoded > groups) return false;
        }
        if (index.type == ColumnType::BigInt) {
            for (size_t group = 0; group < groups; ++group) {
                if (group != 0 &&
                    !(index.integer_keys[group - 1] <
                      index.integer_keys[group])) {
                    return false;
                }
            }
        } else {
            for (size_t group = 0; group < groups; ++group) {
                if (index.text_key_rows[group] >= count) return false;
                if (group != 0 &&
                    !(scalar->texts[index.text_key_rows[group - 1]] <
                      scalar->texts[index.text_key_rows[group]])) {
                    return false;
                }
            }
        }
        for (size_t group = 0; group < groups; ++group) {
            const uint32_t start = index.group_offsets[group];
            const uint32_t end = index.group_offsets[group + 1];
            if (start >= end || static_cast<size_t>(end) > count) {
                return false;
            }
            bool has_previous = false;
            uint32_t previous = 0;
            for (uint32_t position = start; position < end; ++position) {
                const uint32_t row = index.postings[position];
                if (row >= count) return false;
                if (has_previous && row <= previous) return false;
                previous = row;
                has_previous = true;
                if (index.type == ColumnType::BigInt) {
                    if (scalar->integers[row] !=
                        index.integer_keys[group]) {
                        return false;
                    }
                } else if (scalar->texts[row] !=
                           scalar->texts[index.text_key_rows[group]]) {
                    return false;
                }
            }
        }
        for (size_t group = 0; group < groups; ++group) {
            uint32_t found = 0;
            const bool ok =
                index.type == ColumnType::BigInt
                    ? index.lookup_int(index.integer_keys[group], found)
                    : index.lookup_text(
                          scalar->texts[index.text_key_rows[group]], *scalar,
                          found);
            if (!ok || found != group) return false;
        }
    }
    return true;
}

bool Database::CompactEqualityIndex::lookup_int(int64_t value,
                                                uint32_t &group) const {
    if (type != ColumnType::BigInt || buckets.empty()) return false;
    const size_t mask = buckets.size() - 1;
    size_t slot = static_cast<size_t>(
                      mix_u64(static_cast<uint64_t>(value))) & mask;
    for (size_t probes = 0; probes < buckets.size(); ++probes) {
        const uint32_t encoded = buckets[slot];
        if (encoded == 0) return false;
        const uint32_t candidate = encoded - 1;
        if (candidate >= integer_keys.size()) return false;
        if (integer_keys[candidate] == value) {
            group = candidate;
            return true;
        }
        slot = (slot + 1) & mask;
    }
    return false;
}

bool Database::CompactEqualityIndex::lookup_text(
    const std::string &value, const CompactScalarColumn &scalar,
    uint32_t &group) const {
    if (type != ColumnType::Varchar || scalar.type != ColumnType::Varchar ||
        buckets.empty()) {
        return false;
    }
    const size_t mask = buckets.size() - 1;
    size_t slot = static_cast<size_t>(hash_bytes(value)) & mask;
    for (size_t probes = 0; probes < buckets.size(); ++probes) {
        const uint32_t encoded = buckets[slot];
        if (encoded == 0) return false;
        const uint32_t candidate = encoded - 1;
        if (candidate >= text_key_rows.size()) return false;
        const uint32_t row = text_key_rows[candidate];
        if (row >= scalar.texts.size()) return false;
        // Valid UTF-8 has a unique byte representation, so raw byte equality
        // is exactly the existing compare_utf8()==0 equality for stored and
        // validated VARCHAR values.  This lookup allocates nothing.
        if (scalar.texts[row] == value) {
            group = candidate;
            return true;
        }
        slot = (slot + 1) & mask;
    }
    return false;
}

size_t Database::CompactEqualityIndex::group_size(uint32_t group) const {
    if (group + 1 >= group_offsets.size()) return 0;
    const uint32_t start = group_offsets[group];
    const uint32_t end = group_offsets[group + 1];
    if (start > end || end > postings.size()) return 0;
    return static_cast<size_t>(end - start);
}

const Database::CompactEqualityIndex *Database::compact_equality(
    uint32_t column) const {
    for (const CompactEqualityIndex &index : compact_cache_.equality) {
        if (index.column == column) return &index;
    }
    return nullptr;
}

// Keep range planning outside the large distance/heap loop. The caller has
// already bound the predicate and checked this cache's publication invariant.
[[gnu::noinline]]
const Database::CompactEqualityIndex *Database::compact_range_span(
    const BoundPredicate &predicate, const std::vector<BoundPredicate> &bound,
    size_t &first, size_t &count) const {
    const uint32_t column = predicate.condition->column;
    const CompactEqualityIndex *index = compact_equality(column);
    if (index == nullptr) return nullptr;
    const size_t groups = index->group_offsets.size() - 1;
    size_t begin_group = 0;
    size_t end_group = groups;
    for (const BoundPredicate &other : bound) {
        const ResolvedCondition &condition = *other.condition;
        if (condition.column != column ||
            (condition.op != CompareOp::Lt && condition.op != CompareOp::Le &&
             condition.op != CompareOp::Gt && condition.op != CompareOp::Ge)) {
            continue;
        }
        // Only the first range predicate on a column plans its complete
        // intersection. No temporary posting list or row-sized bitmap.
        if (other.original_index < predicate.original_index) return nullptr;
        const bool upper_bound = condition.op == CompareOp::Le ||
                                 condition.op == CompareOp::Gt;
        size_t lo = 0;
        size_t hi = groups;
        while (lo < hi) {
            const size_t mid = lo + (hi - lo) / 2;
            int comparison = 0;
            if (index->type == ColumnType::BigInt) {
                const int64_t key = index->integer_keys[mid];
                comparison = key < condition.literal.integer ? -1 :
                             key > condition.literal.integer ? 1 : 0;
            } else {
                comparison = compare_utf8(
                    predicate.scalar->texts[index->text_key_rows[mid]],
                    condition.literal.text);
            }
            if (comparison < 0 || (upper_bound && comparison == 0)) lo = mid + 1;
            else hi = mid;
        }
        if (condition.op == CompareOp::Lt || condition.op == CompareOp::Le) {
            end_group = std::min(end_group, lo);
        } else {
            begin_group = std::max(begin_group, lo);
        }
    }
    first = index->group_offsets[begin_group];
    count = begin_group >= end_group ? 0 :
        index->group_offsets[end_group] - first;
    return index;
}

bool Database::build_equality_index(const CompactScalarColumn &scalar,
                                    size_t count,
                                    CompactEqualityIndex &index,
                                    size_t max_bytes,
                                    size_t &bytes) const {
    bytes = 0;
    if (count > std::numeric_limits<uint32_t>::max()) return false;
    if (scalar.type != ColumnType::BigInt &&
        scalar.type != ColumnType::Varchar) {
        return false;
    }
    if ((scalar.type == ColumnType::BigInt &&
         scalar.integers.size() != count) ||
        (scalar.type == ColumnType::Varchar &&
         scalar.texts.size() != count)) {
        return false;
    }
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    index.column = scalar.column;
    index.type = scalar.type;

    // Admit the bounded order/postings array first.  It is filled once and
    // then moved into the final postings vector, so there is no second row
    // index array and no copy.
    size_t order_requested = 0;
    if (!mul(count, sizeof(uint32_t), order_requested) ||
        order_requested > max_bytes) {
        return false;
    }
    std::vector<uint32_t> order;
    order.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        order.push_back(static_cast<uint32_t>(i));
    }
    size_t order_bytes = 0;
    if (!mul(order.capacity(), sizeof(uint32_t), order_bytes) ||
        order_bytes > max_bytes) {
        return false;
    }
    if (scalar.type == ColumnType::BigInt) {
        std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) {
            if (scalar.integers[a] != scalar.integers[b]) {
                return scalar.integers[a] < scalar.integers[b];
            }
            return a < b;
        });
    } else {
        // Raw byte lexicographic order preserves exact UTF-8 equality
        // grouping and allocates nothing.  Valid UTF-8 is uniquely encoded.
        std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) {
            const int comparison = scalar.texts[a].compare(scalar.texts[b]);
            if (comparison != 0) return comparison < 0;
            return a < b;
        });
    }

    // Preflight pass: determine the actual group count and the exact
    // capacities needed for every sidecar allocation.  No key/posting/bucket
    // storage has been allocated yet beyond the admitted order array.
    size_t group_count = 0;
    size_t position = 0;
    while (position < count) {
        size_t end = position + 1;
        if (scalar.type == ColumnType::BigInt) {
            const int64_t value = scalar.integers[order[position]];
            while (end < count && scalar.integers[order[end]] == value) ++end;
        } else {
            while (end < count &&
                   scalar.texts[order[position]] == scalar.texts[order[end]]) {
                ++end;
            }
        }
        ++group_count;
        position = end;
    }
    size_t wanted_buckets = 0;
    size_t bucket_capacity = 0;
    if (!mul(group_count, 2, wanted_buckets)) return false;
    if (wanted_buckets < 8) wanted_buckets = 8;
    if (!next_power_of_two(wanted_buckets, bucket_capacity)) return false;

    size_t predicted = sizeof(CompactEqualityIndex) + 64;
    size_t part = 0;
    if (!add(predicted, order_bytes) ||
        !mul(group_count + 1, sizeof(uint32_t), part) ||
        !add(predicted, part) ||
        (scalar.type == ColumnType::BigInt
             ? (!mul(group_count, sizeof(int64_t), part) ||
                !add(predicted, part))
             : (!mul(group_count, sizeof(uint32_t), part) ||
                !add(predicted, part))) ||
        !mul(bucket_capacity, sizeof(uint32_t), part) ||
        !add(predicted, part)) {
        return false;
    }
    if (predicted > max_bytes) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_equality_preflight_rejects;
        mvdb_stage1_equality_reject_need = predicted;
        mvdb_stage1_equality_reject_budget = max_bytes;
        mvdb_stage1_equality_order_requested = order_requested;
#endif
        return false;
    }

    // Allocate exactly by group count, then fill without subsequent growth.
    index.group_offsets.reserve(group_count + 1);
    if (scalar.type == ColumnType::BigInt) {
        index.integer_keys.reserve(group_count);
    } else {
        index.text_key_rows.reserve(group_count);
    }
    position = 0;
    while (position < count) {
        size_t end = position + 1;
        if (scalar.type == ColumnType::BigInt) {
            const int64_t value = scalar.integers[order[position]];
            while (end < count && scalar.integers[order[end]] == value) ++end;
            index.integer_keys.push_back(value);
        } else {
            while (end < count &&
                   scalar.texts[order[position]] == scalar.texts[order[end]]) {
                ++end;
            }
            index.text_key_rows.push_back(order[position]);
        }
        index.group_offsets.push_back(
            static_cast<uint32_t>(position));
        position = end;
    }
    index.group_offsets.push_back(static_cast<uint32_t>(count));
    index.postings = std::move(order);
    index.buckets.assign(bucket_capacity, 0);
    const size_t mask = bucket_capacity - 1;
    for (size_t group = 0; group < group_count; ++group) {
        uint64_t hash = 0;
        if (scalar.type == ColumnType::BigInt) {
            hash = mix_u64(static_cast<uint64_t>(index.integer_keys[group]));
        } else {
            hash = hash_bytes(scalar.texts[index.text_key_rows[group]]);
        }
        size_t slot = static_cast<size_t>(hash) & mask;
        while (index.buckets[slot] != 0) {
            slot = (slot + 1) & mask;
        }
        index.buckets[slot] = static_cast<uint32_t>(group + 1);
    }

    // Charge actual capacities after all reserves.  On the pinned GNU
    // library these reserve/assign calls allocate exactly their request; any
    // unexpected capacity increase still fails closed below rather than
    // publishing an unaccounted sidecar.
    size_t cost = sizeof(CompactEqualityIndex) + 64;
    if (!mul(index.integer_keys.capacity(), sizeof(int64_t), part) ||
        !add(cost, part) ||
        !mul(index.text_key_rows.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.buckets.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.group_offsets.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.postings.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        cost > max_bytes) {
        return false;
    }
    bytes = cost;
    return true;
}

bool Database::build_equality_indexes(CompactCache &cache, size_t max_bytes,
                                      size_t &bytes) const {
    bytes = 0;
    const size_t count = cache.pks.size();
    size_t predicted_meta = 0;
    if (cache.scalars.size() >
        std::numeric_limits<size_t>::max() / sizeof(CompactEqualityIndex)) {
        return false;
    }
    predicted_meta = cache.scalars.size() * sizeof(CompactEqualityIndex);
    if (predicted_meta > max_bytes) return false;
    cache.equality.clear();
    cache.equality.reserve(cache.scalars.size());
    size_t total = cache.equality.capacity() * sizeof(CompactEqualityIndex);
    if (total > max_bytes) return false;
    for (const CompactScalarColumn &scalar : cache.scalars) {
        if (total > max_bytes) return false;
        CompactEqualityIndex index;
        size_t one = 0;
        if (!build_equality_index(scalar, count, index, max_bytes - total,
                                  one)) {
            return false;
        }
        if (one > max_bytes - total) return false;
        total += one;
        cache.equality.push_back(std::move(index));
    }
    bytes = total;
    return true;
}

bool Database::compact_equality_worst_case(
    const Table &table, const std::vector<uint32_t> &columns,
    size_t count, size_t &bytes) const noexcept {
    bytes = 0;
    if (columns.empty() || count == 0) return true;
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };

    size_t total = 0;
    size_t meta_vector = 0;
    if (!mul(columns.size(), sizeof(CompactEqualityIndex), meta_vector) ||
        !add(total, meta_vector)) {
        return false;
    }

    for (uint32_t col_idx : columns) {
        if (col_idx >= table.columns.size()) return false;
        ColumnType type = table.columns[col_idx].type;
        if (type != ColumnType::BigInt && type != ColumnType::Varchar) {
            continue;
        }
        size_t meta = sizeof(CompactEqualityIndex) + 64;
        size_t postings = 0;
        if (!mul(count, sizeof(uint32_t), postings)) return false;
        size_t offsets = 0;
        if (!mul(count + 1, sizeof(uint32_t), offsets)) return false;
        size_t keys = 0;
        if (type == ColumnType::BigInt) {
            if (!mul(count, sizeof(int64_t), keys)) return false;
        } else {
            if (!mul(count, sizeof(uint32_t), keys)) return false;
        }
        size_t min_buckets = count <= max_size / 2 ? 2 * count : max_size;
        if (min_buckets < 8) min_buckets = 8;
        size_t bucket_count = 1;
        while (bucket_count < min_buckets) {
            if (bucket_count > max_size / 2) return false;
            bucket_count <<= 1;
        }
        size_t buckets = 0;
        if (!mul(bucket_count, sizeof(uint32_t), buckets)) return false;

        size_t one = meta;
        if (!add(one, postings) || !add(one, offsets) || !add(one, keys) ||
            !add(one, buckets)) {
            return false;
        }
        if (!add(total, one)) return false;
    }
    bytes = total;
    return true;
}

bool Database::compact_prove_overbudget(
    const Table &table, uint32_t vector_column, uint32_t expected_dim,
    const std::vector<uint32_t> &columns, const CompactCache *expected,
    size_t start_index, std::vector<size_t> &own_costs, size_t budget,
    const char *pk_error) const {
    if (own_costs.size() != columns.size()) return false;
    const size_t max_size = std::numeric_limits<size_t>::max();
    size_t varchar_columns = 0;
    size_t proven = 0;
    for (size_t i = 0; i < columns.size(); ++i) {
        if (columns[i] >= table.columns.size() ||
            table.columns[columns[i]].type != ColumnType::Varchar) {
            continue;
        }
        ++varchar_columns;
        if (own_costs[i] > budget) ++proven;
    }
    // BigInt-only or already fully proven failures need no row I/O.
    if (proven >= varchar_columns) return true;
    if (expected != nullptr &&
        (table.live.size() != expected->pks.size() ||
         expected->pks.size() != expected->offsets.size())) {
        return false;
    }
    auto scan_row = [&](uint64_t offset, int64_t expected_pk) {
        compact_read_row_borrowed(
            table, offset, [&](const Row &row) {
                if (row.pk != expected_pk) {
                    fail("storage_error", pk_error);
                }
                if (expected_dim != 0 &&
                    row.values[vector_column].vector.size() != expected_dim) {
                    fail("storage_error",
                         "compact build vector dimension mismatch");
                }
                for (size_t si = 0; si < columns.size(); ++si) {
                    const uint32_t column_id = columns[si];
                    if (table.columns[column_id].type != ColumnType::Varchar) {
                        continue;
                    }
                    if (own_costs[si] > budget) continue;
                    // A real decoded size, never the declared VARCHAR maximum
                    // and never an allocator capacity, is the proof unit.
                    const size_t text_size =
                        row.values[column_id].text.size();
                    size_t increment = 32;
                    if (text_size > max_size - increment) {
                        own_costs[si] = max_size;
                        ++proven;
                        continue;
                    }
                    increment += text_size;
                    if (increment > max_size - own_costs[si] ||
                        own_costs[si] + increment > budget) {
                        own_costs[si] = max_size;
                        ++proven;
                    } else {
                        own_costs[si] += increment;
                    }
                }
            });
    };
    if (expected != nullptr) {
        // A scalar extension is ordered by the captured compact pks/offsets,
        // not by unordered_map iteration order.  The prefix was already read
        // and validated by the failed materialize pass.
        for (size_t row_index = start_index;
             row_index < expected->pks.size(); ++row_index) {
            auto live = table.live.find(expected->pks[row_index]);
            if (live == table.live.end() ||
                live->second != expected->offsets[row_index] ||
                table.live.size() != expected->pks.size()) {
                return false;
            }
            scan_row(expected->offsets[row_index], expected->pks[row_index]);
            // The proof is complete for every requested VARCHAR; unrelated
            // later rows/metadata need not be read.
            if (proven >= varchar_columns) break;
        }
        return true;
    }
    size_t current_index = 0;
    for (const auto &ref : table.refs) {
        if (!is_live_ref(table, ref)) continue;
        const size_t row_index = current_index++;
        // The prefix is already included in own_costs by the failed materialize
        // pass; only the suffix is read here.
        if (row_index < start_index) continue;
        scan_row(ref.second, ref.first);
        // The proof is complete for every requested VARCHAR; unrelated later
        // rows/metadata need not be read.
        if (proven >= varchar_columns) break;
    }
    return true;
}

bool Database::compact_build(Table &table, uint32_t vector_column,
                              const std::vector<uint32_t> &scalar_columns) {
    if (tx_active_ || compact_building_) return false;
    if (vector_column >= table.columns.size() ||
        table.columns[vector_column].type != ColumnType::Vector) {
        return false;
    }
    for (size_t i = 0; i < scalar_columns.size(); ++i) {
        uint32_t column_id = scalar_columns[i];
        if (column_id >= table.columns.size() || column_id == table.pk_index) {
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        if (i > 0 && scalar_columns[i - 1] >= column_id) return false;
    }
    const uint32_t dim = table.columns[vector_column].parameter;
    const size_t count = table.live.size();
    size_t budget = compact_available_bytes();
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    auto set_negative = [&]() {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_compact_build_rejects;
#endif
        compact_clear_data();
        compact_record_negative(table, vector_column, scalar_columns);
    };
    // A previously proven individually impossible column is rejected before
    // any row read.  Only a column whose own minimum storage exceeds the whole
    // budget is memoized; aggregate failures and allocation failures never
    // poison a feasible narrow subset.
    for (uint32_t column_id : scalar_columns) {
        if (compact_known_column(table, column_id)) {
            compact_record_negative(table, vector_column, scalar_columns);
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_compact_build_rejects;
#endif
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        size_t own = sizeof(CompactScalarColumn) + 64;
        size_t per_row = 0;
        if (!mul(count,
                 column.type == ColumnType::BigInt
                     ? sizeof(int64_t)
                     : sizeof(std::string),
                 per_row) ||
            !add(own, per_row) || own > budget) {
            compact_record_known_column(table, column_id);
            compact_record_negative(table, vector_column, scalar_columns);
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_compact_build_rejects;
#endif
            return false;
        }
    }
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++mvdb_stage8_compact_build_attempts;
#endif
    size_t base = sizeof(CompactCache) + 512;
    size_t part = 0;
    if (!mul(count, 8, part) || !add(base, part) || !mul(count, 8, part) ||
        !add(base, part) || !mul(count, dim, part) ||
        !mul(part, sizeof(float), part) || !add(base, part) ||
        !mul(count, 32, part) || !add(base, part) ||
        !mul(scalar_columns.size(), sizeof(CompactScalarColumn), part) ||
        !add(base, part)) {
        set_negative();
        return false;
    }
    for (uint32_t column_id : scalar_columns) {
        const ColumnDef &column = table.columns[column_id];
        if (column.type == ColumnType::BigInt) {
            if (!mul(count, sizeof(int64_t), part) || !add(base, part)) {
                set_negative();
                return false;
            }
        } else if (!mul(count, sizeof(std::string), part) ||
                   !add(base, part)) {
            set_negative();
            return false;
        }
    }
    size_t equality_need = 0;
    if (!compact_equality_worst_case(table, scalar_columns, count, equality_need)) {
        set_negative();
        return false;
    }
    while (base + equality_need > compact_available_bytes() && !compact_resident_lru_.empty()) {
        compact_evict_resident_lru();
    }
    budget = compact_available_bytes();
    if (equality_need > budget || base > budget - equality_need) {
        set_negative();
        return false;
    }
    compact_clear_data();
    compact_building_ = true;
    row_cache_trim_to(kRowCacheCompactLimitBytes);
    size_t scanned_rows = 0;
    try {
        CompactCache built;
        built.valid = true;
        built.table_id = table.id;
        built.vector_column = vector_column;
        built.vector_dim = dim;
        built.pks.reserve(count);
        built.offsets.reserve(count);
        built.vectors.reserve(count * dim);
        built.scalars.reserve(scalar_columns.size());
        for (uint32_t column_id : scalar_columns) {
            const ColumnDef &column = table.columns[column_id];
            CompactScalarColumn scalar;
            scalar.column = column_id;
            scalar.type = column.type;
            if (column.type == ColumnType::BigInt) {
                scalar.integers.reserve(count);
            } else {
                scalar.texts.reserve(count);
            }
            built.scalars.push_back(std::move(scalar));
        }
        size_t cost = sizeof(CompactCache) + 512;
        if (!add(cost, built.pks.capacity() * sizeof(int64_t)) ||
            !add(cost, built.offsets.capacity() * sizeof(uint64_t)) ||
            !add(cost, built.vectors.capacity() * sizeof(float)) ||
            !add(cost, built.scalars.capacity() *
                          sizeof(CompactScalarColumn)) ||
            !add(cost, count * 32)) {
            set_negative();
            return false;
        }
        for (const CompactScalarColumn &scalar : built.scalars) {
            size_t capacity = 0;
            if (scalar.type == ColumnType::BigInt) {
                if (!mul(scalar.integers.capacity(), sizeof(int64_t), capacity) ||
                    !add(cost, capacity)) {
                    set_negative();
                    return false;
                }
            } else if (!mul(scalar.texts.capacity(), sizeof(std::string),
                            capacity) ||
                       !add(cost, capacity)) {
                set_negative();
                return false;
            }
        }
        if (cost > budget) {
            set_negative();
            return false;
        }
        std::vector<size_t> own_costs(built.scalars.size(), 0);
        for (size_t si = 0; si < built.scalars.size(); ++si) {
            const CompactScalarColumn &scalar = built.scalars[si];
            size_t own = sizeof(CompactScalarColumn) + 64;
            size_t per_row = 0;
            if (!mul(count,
                     scalar.type == ColumnType::BigInt
                         ? sizeof(int64_t)
                         : sizeof(std::string),
                     per_row) ||
                !add(own, per_row)) {
                set_negative();
                return false;
            }
            own_costs[si] = own;
        }
        auto reject_with_proof = [&](size_t scanned) {
            const bool view_matches = compact_prove_overbudget(
                table, vector_column, dim, scalar_columns, nullptr, scanned,
                own_costs, budget, "compact build PK mismatch");
            (void)view_matches;
            for (size_t si = 0; si < scalar_columns.size(); ++si) {
                if (table.columns[scalar_columns[si]].type ==
                        ColumnType::Varchar &&
                    own_costs[si] > budget) {
                    compact_record_known_column(table, scalar_columns[si]);
                }
            }
            set_negative();
        };
        bool failed = false;
        bool known_overbudget = false;
        bool aggregate_rejected = false;
        uint32_t known_column = 0;
        scanned_rows = 0;
        size_t live_refs_seen = 0;
        bool seed_row_cache = compact_can_seed_row_cache(table);
        SequentialWalReader seq_reader;
        const bool evict_wal_pages =
            tables_.size() == 1 && !table.churn_active && count >= 1024 &&
            !seed_row_cache &&
            compact_covers_all_table_scalars(table, built.vector_column,
                                             built.scalars);
        seq_reader.init(end_offset_, evict_wal_pages);
        Row scratch_row;
        std::string scratch_payload;
        for (const auto &ref : table.refs) {
            if (failed) break;
            if (!is_live_ref(table, ref)) continue;
            ++live_refs_seen;
            compact_read_row_borrowed(
                table, ref.second, [&](const Row &row) {
                    if (failed) return;
                    ++scanned_rows;
                    if (row.pk != ref.first) {
                        fail("storage_error", "compact build PK mismatch");
                    }
                    const Value &vector_value = row.values[vector_column];
                    if (vector_value.vector.size() != dim) {
                        fail("storage_error",
                             "compact build vector dimension mismatch");
                    }
                    size_t added = 0;
                    for (size_t si = 0; si < built.scalars.size(); ++si) {
                        CompactScalarColumn &scalar = built.scalars[si];
                        if (scalar.type != ColumnType::Varchar) continue;
                        const std::string &text =
                            row.values[scalar.column].text;
                        size_t own_value = 0;
                        if (!add(own_value, 32) ||
                            !add(own_value, text.size()) ||
                            !add(own_costs[si], own_value)) {
                            failed = true;
                            known_overbudget = true;
                            known_column = scalar.column;
                            break;
                        }
                        size_t value_cost = 0;
                        if (!add(value_cost, 32) ||
                            !add(value_cost, text.capacity()) ||
                            !add(added, value_cost)) {
                            failed = true;
                            aggregate_rejected = true;
                            break;
                        }
                        if (own_costs[si] > budget) {
                            failed = true;
                            known_overbudget = true;
                            known_column = scalar.column;
                            break;
                        }
                    }
                    if (failed) return;
                    if (cost > max_size - added ||
                        cost + added > budget) {
                        failed = true;
                        aggregate_rejected = true;
                        return;
                    }
                    cost += added;
                    built.pks.push_back(row.pk);
                    built.offsets.push_back(ref.second);
                    built.vectors.insert(built.vectors.end(),
                                         vector_value.vector.begin(),
                                         vector_value.vector.end());
                    for (CompactScalarColumn &scalar : built.scalars) {
                        const Value &value = row.values[scalar.column];
                        if (scalar.type == ColumnType::BigInt) {
                            scalar.integers.push_back(value.integer);
                        } else {
                            scalar.texts.push_back(value.text);
                        }
                    }
                },
                &seed_row_cache, &scratch_row, &scratch_payload, &seq_reader);
        }
        if (!failed) seq_reader.finish(fd_);
        if (!failed && live_refs_seen != count) {
            fail("storage_error", "compact build live-ref cardinality mismatch");
        }
        if (known_overbudget) {
            compact_record_known_column(table, known_column);
        }
        if (failed || built.pks.size() != count) {
            // Stop staging immediately.  Only the materialized prefix was
            // charged; the proof scan borrows rows without appending/caching.
            built = CompactCache();
            if (scanned_rows > 0) {
                compact_record_postscan_backoff(table, vector_column, scalar_columns);
            }
            if (!known_overbudget && aggregate_rejected) {
                reject_with_proof(scanned_rows);
            } else {
                set_negative();
            }
            return false;
        }
        size_t equality_bytes = 0;
        if (cost > budget ||
            !build_equality_indexes(
                built, budget - cost, equality_bytes) ||
            !add(cost, equality_bytes) ||
            cost > budget ||
            !compact_equality_invariants(built)) {
            if (scanned_rows > 0) {
                compact_record_postscan_backoff(table, vector_column, scalar_columns);
            }
            set_negative();
            return false;
        }
        built.bytes = cost;
        // Publish the fully validated equality dictionary.  This is the only
        // place (together with compact_extend) allowed to set the flag true.
        built.equality_validated = true;
        compact_cache_ = std::move(built);
        compact_building_ = false;
        ++table.compact_view_epoch;
        table.compact_ever_published = true;
        table.compact_cooling = false;
        compact_clear_backoff_for_table(table);
        table.exact_rows_since_compact = 0;
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_compact_build_successes;
#endif
        // The compact view is now active, but the row cache keeps its fixed
        // 32 MiB bound: warm immutable-offset entries are not cleared.
        row_cache_trim_to(kRowCacheCompactLimitBytes);
        return true;
    } catch (const std::bad_alloc &) {
        if (scanned_rows > 0) {
            compact_record_postscan_backoff(table, vector_column, scalar_columns);
        }
        set_negative();
        return false;
    } catch (...) {
        compact_clear_data();
        throw;
    }
}

bool Database::compact_extend(Table &table,
                              const std::vector<uint32_t> &new_scalars,
                              const std::vector<uint32_t> &target_scalars) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++mvdb_stage1_extension_attempts;
#endif
    if (tx_active_ || compact_building_ || !compact_cache_.valid ||
        compact_cache_.table_id != table.id || new_scalars.empty()) {
        return false;
    }
    // A scalar-only extension preserves the vector rows, dimension and table
    // identity.  It must not discard the derived IVF up front: the old view
    // (including equality certificates) remains in force until publication.
    // If the final additions cannot fit with the IVF charge but fit after
    // freeing it, that discard is deferred to the successful publication
    // point below.  The ANN negative memo stays bound to the old compact/index
    // epochs and becomes stale naturally only when publication advances them.
    const CompactCache &cache = compact_cache_;
    const uint32_t vector_column = cache.vector_column;
    for (size_t i = 0; i < new_scalars.size(); ++i) {
        uint32_t column_id = new_scalars[i];
        if (column_id >= table.columns.size() || column_id == table.pk_index) {
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        if (i > 0 && new_scalars[i - 1] >= column_id) return false;
        for (const CompactScalarColumn &existing : cache.scalars) {
            if (existing.column == column_id) return false;
        }
    }
    const size_t count = cache.pks.size();
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    size_t scanned_rows = 0;
    auto set_negative_keep = [&]() {
        compact_building_ = false;
        if (scanned_rows > 0) {
            compact_record_postscan_backoff(table, vector_column,
                                            target_scalars);
        }
        compact_record_negative(table, vector_column, target_scalars);
    };
    auto invalidate_keep_negative = [&]() {
        compact_clear_data();
    };
    auto invalidate_and_negative_keep = [&]() {
        compact_clear_data();
        if (scanned_rows > 0) {
            compact_record_postscan_backoff(table, vector_column,
                                            target_scalars);
        }
        compact_record_negative(table, vector_column, target_scalars);
    };
    size_t budget = compact_available_bytes();
    // The existing IVF remains allocated throughout construction, so every
    // scratch/addition peak below charges its live bytes too.  A shape that
    // would only fit after releasing the IVF is conservatively rejected here,
    // preserving the original view/IVF; release can happen only at a safe
    // successful publication if measured final accounting requires it.
    if (cache.bytes > budget || table.live.size() != cache.pks.size()) {
        if (table.live.size() != cache.pks.size()) {
            invalidate_keep_negative();
        } else {
            set_negative_keep();
        }
        return false;
    }
    size_t remaining = budget - cache.bytes;
    // Reject a known-overbudget column before reading any row.  The old valid
    // view and its IVF are deliberately preserved for narrow/unfiltered reuse.
    for (uint32_t column_id : new_scalars) {
        if (compact_known_column(table, column_id)) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_pre_mutation_rejects;
#endif
            set_negative_keep();
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        size_t own = sizeof(CompactScalarColumn) + 64;
        size_t per_row = 0;
        if (!mul(count,
                 column.type == ColumnType::BigInt
                     ? sizeof(int64_t)
                     : sizeof(std::string),
                 per_row) ||
            !add(own, per_row) || own > budget) {
            compact_record_known_column(table, column_id);
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_pre_mutation_rejects;
#endif
            set_negative_keep();
            return false;
        }
    }
    size_t base = sizeof(CompactCache) + 512;
    size_t part = 0;
    if (!mul(new_scalars.size(), sizeof(CompactScalarColumn), part) ||
        !add(base, part) || !mul(count, 32, part) || !add(base, part)) {
        set_negative_keep();
        return false;
    }
    for (uint32_t column_id : new_scalars) {
        const ColumnDef &column = table.columns[column_id];
        if (column.type == ColumnType::BigInt) {
            if (!mul(count, sizeof(int64_t), part) || !add(base, part)) {
                set_negative_keep();
                return false;
            }
        } else if (!mul(count, sizeof(std::string), part) ||
                   !add(base, part)) {
            set_negative_keep();
            return false;
        }
    }
    size_t equality_need = 0;
    if (!compact_equality_worst_case(table, new_scalars, count, equality_need)) {
        set_negative_keep();
        return false;
    }
    size_t pre_eq_temp_meta = 0;
    size_t pre_scalar_buf = 0;
    size_t pre_eq_buf = 0;
    const size_t pre_target_meta = cache.scalars.size() + new_scalars.size();
    const size_t pre_target_eq = cache.equality.size() + new_scalars.size();
    if (!mul(new_scalars.size(), sizeof(CompactEqualityIndex), pre_eq_temp_meta) ||
        (pre_target_meta > cache.scalars.capacity() &&
         !mul(pre_target_meta, sizeof(CompactScalarColumn), pre_scalar_buf)) ||
        (pre_target_eq > cache.equality.capacity() &&
         !mul(pre_target_eq, sizeof(CompactEqualityIndex), pre_eq_buf))) {
        set_negative_keep();
        return false;
    }
    size_t pre_peak_need = base;
    if (!add(pre_peak_need, equality_need) ||
        !add(pre_peak_need, pre_eq_temp_meta) ||
        !add(pre_peak_need, pre_scalar_buf) ||
        !add(pre_peak_need, pre_eq_buf)) {
        set_negative_keep();
        return false;
    }
    while (cache.bytes + pre_peak_need > compact_available_bytes() &&
           !compact_resident_lru_.empty()) {
        compact_evict_resident_lru();
    }
    budget = compact_available_bytes();
    if (cache.bytes > budget || pre_peak_need > budget - cache.bytes) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        // Early peak admission is the same rejection as the later measured
        // peak checks; count it even though no rows or additions were read.
        ++mvdb_stage1_extension_peak_rejects;
        mvdb_stage1_extension_peak_need =
            pre_peak_need > max_size - cache.bytes
                ? max_size : cache.bytes + pre_peak_need;
        mvdb_stage1_extension_peak_budget = budget;
        const size_t ivf_bytes = ivf_.bytes;
        const size_t raw_base =
            cache.bytes > ivf_bytes ? cache.bytes - ivf_bytes : 0;
        if (ivf_bytes != 0 && raw_base <= budget &&
            base <= budget - raw_base) {
            ++mvdb_stage8_ivf_peak_rejects;
        }
#endif
        set_negative_keep();
        return false;
    }
    remaining = budget - cache.bytes;
    compact_building_ = true;
    row_cache_trim_to(kRowCacheCompactLimitBytes);
    scanned_rows = 0;
    try {
        std::vector<CompactScalarColumn> additions;
        additions.reserve(new_scalars.size());
        size_t scalar_temp_meta = 0;
        if (!mul(additions.capacity(), sizeof(CompactScalarColumn),
                 scalar_temp_meta)) {
            set_negative_keep();
            return false;
        }
        for (uint32_t column_id : new_scalars) {
            const ColumnDef &column = table.columns[column_id];
            CompactScalarColumn scalar;
            scalar.column = column_id;
            scalar.type = column.type;
            if (column.type == ColumnType::BigInt) {
                scalar.integers.reserve(count);
            } else {
                scalar.texts.reserve(count);
            }
            additions.push_back(std::move(scalar));
        }
        size_t added_cost = sizeof(CompactCache) + 512;
        if (!add(added_cost, count * 32)) {
            set_negative_keep();
            return false;
        }
        for (const CompactScalarColumn &scalar : additions) {
            size_t capacity = 0;
            if (scalar.type == ColumnType::BigInt) {
                if (!mul(scalar.integers.capacity(), sizeof(int64_t), capacity) ||
                    !add(added_cost, capacity)) {
                    set_negative_keep();
                    return false;
                }
            } else if (!mul(scalar.texts.capacity(), sizeof(std::string),
                            capacity) ||
                       !add(added_cost, capacity)) {
                set_negative_keep();
                return false;
            }
        }
        const size_t old_meta_capacity =
            compact_cache_.scalars.capacity();
        const size_t target_meta_size =
            compact_cache_.scalars.size() + additions.size();
        size_t needed_meta = 0;
        size_t new_scalar_buffer_bytes = 0;
        if (target_meta_size > old_meta_capacity) {
            if (!mul(target_meta_size - old_meta_capacity,
                     sizeof(CompactScalarColumn), needed_meta) ||
                !mul(target_meta_size, sizeof(CompactScalarColumn),
                     new_scalar_buffer_bytes)) {
                set_negative_keep();
                return false;
            }
        }
        if (added_cost > remaining ||
            scalar_temp_meta > remaining - added_cost ||
            needed_meta > remaining - added_cost - scalar_temp_meta) {
            set_negative_keep();
            return false;
        }
        std::vector<size_t> own_costs(additions.size(), 0);
        for (size_t si = 0; si < additions.size(); ++si) {
            const CompactScalarColumn &scalar = additions[si];
            size_t own = sizeof(CompactScalarColumn) + 64;
            size_t per_row = 0;
            if (!mul(count,
                     scalar.type == ColumnType::BigInt
                         ? sizeof(int64_t)
                         : sizeof(std::string),
                     per_row) ||
                !add(own, per_row)) {
                set_negative_keep();
                return false;
            }
            own_costs[si] = own;
        }
        auto reject_with_proof = [&](size_t scanned) {
            // Drop private staged scalar data before borrowing table rows.
            {
                std::vector<CompactScalarColumn> discard;
                additions.swap(discard);
            }
            const bool view_matches = compact_prove_overbudget(
                table, vector_column, 0, new_scalars, &cache, scanned,
                own_costs, budget, "compact extension PK mismatch");
            if (!view_matches) {
                invalidate_keep_negative();
                return;
            }
            for (size_t si = 0; si < new_scalars.size(); ++si) {
                if (table.columns[new_scalars[si]].type ==
                        ColumnType::Varchar &&
                    own_costs[si] > budget) {
                    compact_record_known_column(table, new_scalars[si]);
                }
            }
            set_negative_keep();
        };
        bool failed = false;
        bool known_overbudget = false;
        bool aggregate_rejected = false;
        uint32_t known_column = 0;
        scanned_rows = 0;
        bool seed_row_cache = compact_can_seed_row_cache(table);
        SequentialWalReader seq_reader;
        const bool evict_wal_pages =
            tables_.size() == 1 && !table.churn_active && count >= 1024 &&
            !seed_row_cache &&
            compact_covers_all_table_scalars(table, cache.vector_column,
                                             cache.scalars, &additions);
        seq_reader.init(end_offset_, evict_wal_pages);
        Row scratch_row;
        std::string scratch_payload;
        for (size_t row_index = 0; row_index < count; ++row_index) {
            if (failed) break;
            auto live = table.live.find(cache.pks[row_index]);
            if (live == table.live.end() ||
                live->second != cache.offsets[row_index] ||
                table.live.size() != count) {
                invalidate_keep_negative();
                return false;
            }
            compact_read_row_borrowed(
                table, cache.offsets[row_index], [&](const Row &full) {
                    if (failed) return;
                    ++scanned_rows;
                    if (full.pk != cache.pks[row_index]) {
                        fail("storage_error",
                             "compact extension PK mismatch");
                    }
                    size_t string_cost = 0;
                    for (size_t si = 0; si < additions.size(); ++si) {
                        const CompactScalarColumn &scalar = additions[si];
                        if (scalar.type != ColumnType::Varchar) continue;
                        const std::string &text =
                            full.values[scalar.column].text;
                        size_t own_value = 0;
                        if (!add(own_value, 32) ||
                            !add(own_value, text.size()) ||
                            !add(own_costs[si], own_value)) {
                            failed = true;
                            known_overbudget = true;
                            known_column = scalar.column;
                            break;
                        }
                        size_t value_cost = 0;
                        if (!add(value_cost, 32) ||
                            !add(value_cost, text.capacity()) ||
                            !add(string_cost, value_cost)) {
                            failed = true;
                            aggregate_rejected = true;
                            break;
                        }
                        if (own_costs[si] > budget) {
                            failed = true;
                            known_overbudget = true;
                            known_column = scalar.column;
                            break;
                        }
                    }
                    if (failed) return;
                    if (added_cost > max_size - string_cost ||
                        scalar_temp_meta >
                            max_size - added_cost - string_cost ||
                        cache.bytes >
                            max_size - added_cost - string_cost -
                                scalar_temp_meta ||
                        cache.bytes + added_cost + string_cost +
                                scalar_temp_meta >
                            budget) {
                        failed = true;
                        aggregate_rejected = true;
                        return;
                    }
                    added_cost += string_cost;
                    for (CompactScalarColumn &scalar : additions) {
                        const Value &value = full.values[scalar.column];
                        if (scalar.type == ColumnType::BigInt) {
                            scalar.integers.push_back(value.integer);
                        } else {
                            scalar.texts.push_back(value.text);
                        }
                    }
                },
                &seed_row_cache, &scratch_row, &scratch_payload, &seq_reader);
        }
        if (!failed) seq_reader.finish(fd_);
        if (known_overbudget) {
            compact_record_known_column(table, known_column);
        }
        if (failed) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_pre_mutation_rejects;
#endif
            if (scanned_rows > 0) {
                compact_record_postscan_backoff(table, vector_column, target_scalars);
            }
            if (!known_overbudget && aggregate_rejected) {
                reject_with_proof(scanned_rows);
            } else {
                std::vector<CompactScalarColumn> discard;
                additions.swap(discard);
                set_negative_keep();
            }
            return false;
        }
        // Admit the temporary equality metadata vector and the destination
        // scalar/equality metadata growth before either vector is asked to
        // allocate.  The temporary vector is not charged to the permanent
        // compact bytes after it is freed, but it is part of the live
        // construction allowance while sidecars are built.
        const size_t old_eq_capacity = compact_cache_.equality.capacity();
        const size_t target_eq_size =
            compact_cache_.equality.size() + additions.size();
        size_t new_eq_buffer_bytes = 0;
        if (target_eq_size > old_eq_capacity) {
            if (!mul(target_eq_size, sizeof(CompactEqualityIndex),
                     new_eq_buffer_bytes)) {
                set_negative_keep();
                return false;
            }
        }
        size_t reserve_peak_headroom = 0;
        if (!add(reserve_peak_headroom, new_scalar_buffer_bytes) ||
            !add(reserve_peak_headroom, new_eq_buffer_bytes)) {
            set_negative_keep();
            return false;
        }
        size_t equality_temp_requested = 0;
        if (!mul(additions.size(), sizeof(CompactEqualityIndex),
                 equality_temp_requested)) {
            set_negative_keep();
            return false;
        }
        size_t live_temp_headroom = scalar_temp_meta;
        if (!add(live_temp_headroom, equality_temp_requested) ||
            added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = budget;
#endif
            set_negative_keep();
            return false;
        }
        std::vector<CompactEqualityIndex> equality_additions;
        equality_additions.reserve(additions.size());
        size_t equality_temp_meta = 0;
        if (!mul(equality_additions.capacity(),
                 sizeof(CompactEqualityIndex), equality_temp_meta)) {
            set_negative_keep();
            return false;
        }
        live_temp_headroom = scalar_temp_meta;
        if (!add(live_temp_headroom, equality_temp_meta) ||
            added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = budget;
#endif
            set_negative_keep();
            return false;
        }
        for (const CompactScalarColumn &scalar : additions) {
            if (added_cost > remaining ||
                live_temp_headroom > remaining - added_cost ||
                reserve_peak_headroom > remaining - added_cost -
                                            live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
                ++mvdb_stage1_extension_peak_rejects;
                mvdb_stage1_extension_peak_need =
                    cache.bytes + added_cost + live_temp_headroom +
                    reserve_peak_headroom;
                mvdb_stage1_extension_peak_budget = budget;
#endif
                set_negative_keep();
                return false;
            }
            CompactEqualityIndex index;
            size_t index_bytes = 0;
            if (!build_equality_index(
                    scalar, count, index,
                    budget - cache.bytes - added_cost - live_temp_headroom -
                        reserve_peak_headroom,
                    index_bytes)) {
                set_negative_keep();
                return false;
            }
            if (!add(added_cost, index_bytes)) {
                set_negative_keep();
                return false;
            }
            equality_additions.push_back(std::move(index));
        }
        if (added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = budget;
#endif
            set_negative_keep();
            return false;
        }
        const size_t old_capacity = compact_cache_.scalars.capacity();
        bool scalar_capacity_reserved = false;
        try {
            compact_cache_.scalars.reserve(target_meta_size);
            scalar_capacity_reserved = true;
            compact_cache_.equality.reserve(target_eq_size);
        } catch (const std::bad_alloc &) {
            if (scalar_capacity_reserved) {
                // A destination capacity already grew but no row data was
                // installed; clear the entire view so no capacity is left
                // outside compact_cache_.bytes accounting.
                invalidate_and_negative_keep();
            } else {
                set_negative_keep();
            }
            return false;
        }
        const size_t new_capacity = compact_cache_.scalars.capacity();
        const size_t new_eq_capacity = compact_cache_.equality.capacity();
        size_t actual_scalar_buffer_bytes = 0;
        size_t actual_eq_buffer_bytes = 0;
        if (new_capacity > old_meta_capacity) {
            if (!mul(new_capacity, sizeof(CompactScalarColumn),
                     actual_scalar_buffer_bytes)) {
                invalidate_and_negative_keep();
                return false;
            }
        }
        if (new_eq_capacity > old_eq_capacity) {
            if (!mul(new_eq_capacity, sizeof(CompactEqualityIndex),
                     actual_eq_buffer_bytes)) {
                invalidate_and_negative_keep();
                return false;
            }
        }
        size_t reserve_peak = cache.bytes + added_cost + scalar_temp_meta +
                              equality_temp_meta;
        if (!add(reserve_peak, actual_scalar_buffer_bytes) ||
            !add(reserve_peak, actual_eq_buffer_bytes) ||
            reserve_peak > budget) {
            // The vector reserve transiently held old and full new buffers.
            // Clear atomically rather than publish a view that exceeded the
            // construction allowance even if its final delta would fit.
            invalidate_and_negative_keep();
            return false;
        }
        size_t meta_growth = 0;
        size_t eq_meta_growth = 0;
        if ((new_capacity > old_capacity &&
             !mul(new_capacity - old_capacity,
                  sizeof(CompactScalarColumn), meta_growth)) ||
            (new_eq_capacity > old_eq_capacity &&
             !mul(new_eq_capacity - old_eq_capacity,
                  sizeof(CompactEqualityIndex), eq_meta_growth))) {
            invalidate_and_negative_keep();
            return false;
        }
        if (meta_growth > max_size - cache.bytes - added_cost ||
            eq_meta_growth >
                max_size - cache.bytes - added_cost - meta_growth ||
            cache.bytes + added_cost + meta_growth + eq_meta_growth >
                budget) {
            invalidate_and_negative_keep();
            return false;
        }
        static_assert(
            std::is_nothrow_move_constructible<CompactScalarColumn>::value,
            "compact scalar installation must not throw");
        static_assert(
            std::is_nothrow_move_constructible<CompactEqualityIndex>::value,
            "compact equality installation must not throw");
        compact_cache_.bytes += added_cost + meta_growth + eq_meta_growth;
        // The destination starts mutating now.  Until the complete combined
        // invariant has been revalidated, the equality flag must not certify
        // the previous shape.  Any exception below invalidates the whole view.
        compact_cache_.equality_validated = false;
        try {
            for (CompactScalarColumn &scalar : additions) {
                compact_cache_.scalars.push_back(std::move(scalar));
#ifdef MVDB_STAGE1_TEST_COUNTERS
                if (mvdb_stage1_test_extension_install_throw != 0) {
                    // Test-only, opt-in fault at the first committed
                    // destination move.  The normal catch below must clear the
                    // partially mutated view and never publish it.
                    mvdb_stage1_test_extension_install_throw = 0;
                    throw std::bad_alloc();
                }
#endif
            }
            for (CompactEqualityIndex &index : equality_additions) {
                compact_cache_.equality.push_back(std::move(index));
            }
        } catch (...) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_post_install_failures;
#endif
            invalidate_and_negative_keep();
            return false;
        }
        if (!compact_equality_invariants(compact_cache_)) {
            invalidate_and_negative_keep();
            return false;
        }
        if (compact_cache_.bytes > budget) {
            // Defensive measured-final check.  Live-charge admission above
            // already charges the existing IVF in every scratch/additions peak,
            // so this should be unreachable; if a measured final delta still
            // exceeds the budget, release the IVF only now (after all
            // allocation/validation/destination work succeeded) and only when
            // the final view without it fits.
            const size_t ivf_bytes = ivf_.bytes;
            if (ivf_bytes != 0 && ivf_bytes <= compact_cache_.bytes &&
                compact_cache_.bytes - ivf_bytes <= budget) {
                compact_discard_ivf();
            } else {
                invalidate_and_negative_keep();
                return false;
            }
        }
        compact_cache_.equality_validated = true;
        compact_building_ = false;
        ++compact_epoch_;
        ++table.compact_view_epoch;
        table.compact_ever_published = true;
        table.compact_cooling = false;
        compact_clear_backoff_for_table(table);
        table.exact_rows_since_compact = 0;
        row_cache_trim_to(kRowCacheCompactLimitBytes);
        return true;
    } catch (const std::bad_alloc &) {
        set_negative_keep();
        return false;
    } catch (...) {
        compact_clear_data();
        throw;
    }
}

bool Database::ann_build(const Table &table, const CompactCache &cache) {
    if (!exact_simd_state_ok() || cache.vector_dim > 4095) return false;
    const size_t count = cache.pks.size();
    const uint32_t dim = cache.vector_dim;
    if (count < 1024 || dim == 0 ||
        count > std::numeric_limits<uint32_t>::max() ||
        cache.vectors.size() != count * static_cast<size_t>(dim) ||
        cache.pks.size() != cache.offsets.size()) {
        return false;
    }
    const uint32_t clusters = 64;
    const size_t sample_count = std::min<size_t>(count, 2048);
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    size_t cluster_dim = 0;
    if (!mul(clusters, static_cast<size_t>(dim), cluster_dim)) return false;

    // Phase A: bounded training scratch only.  No N-sized assignment or
    // posting arrays are allocated until the sample quality decides whether a
    // Clustered index is justified.
    size_t phase_a_need = sizeof(CompactIvf) + 4096;
    size_t part = 0;
    if (!mul(cluster_dim, sizeof(float), part) || !add(phase_a_need, part) ||
        !mul(cluster_dim, sizeof(float), part) || !add(phase_a_need, part) ||
        !mul(cluster_dim, sizeof(double), part) || !add(phase_a_need, part) ||
        !mul(clusters, sizeof(uint64_t), part) || !add(phase_a_need, part) ||
        !mul(sample_count, sizeof(double), part) ||
        !add(phase_a_need, part) || !add(phase_a_need, sample_count)) {
        return false;
    }
    while ((compact_available_bytes() <= compact_cache_.bytes ||
            phase_a_need > compact_available_bytes() - compact_cache_.bytes) &&
           !compact_resident_lru_.empty()) {
        compact_evict_resident_lru();
    }
    const size_t budget = compact_available_bytes();
    if (compact_cache_.bytes > budget) return false;
    const size_t remaining = budget - compact_cache_.bytes;
    if (phase_a_need > remaining) {
        ann_record_negative(table.id, cache.vector_column, count, clusters,
                            phase_a_need, remaining);
        return false;
    }
#ifdef MVDB_STAGE2_TEST_COUNTERS
    ++mvdb_stage2_ann_build_attempts;
#endif
    size_t live_need = phase_a_need;
    try {
        std::vector<float> centroids(cluster_dim);
        std::vector<float> temp_centroids(cluster_dim);
        std::vector<double> sums(cluster_dim);
        std::vector<uint64_t> counts(clusters);
        std::vector<double> min_sq(sample_count);
        std::vector<uint8_t> chosen(sample_count, 0);

        auto sample_row = [&](size_t j) -> size_t {
            return static_cast<size_t>(
                (static_cast<unsigned long long>(j) * count) / sample_count);
        };
        auto sample_ptr = [&](size_t j) -> const float * {
            return cache.vectors.data() + sample_row(j) * dim;
        };
        auto reject = [&](size_t reject_need) -> bool {
            ann_record_negative(table.id, cache.vector_column, count, clusters,
                                reject_need, remaining);
            return false;
        };
        auto vector_max_abs = [&](const float *point, double &maximum) -> bool {
#ifdef MVDB_ANN_X86_INTRINSICS
            if (ann_simd_available()) {
                return ann_max_abs_avx2(point, dim, maximum);
            }
#endif
            double local = 0.0;
            for (uint32_t i = 0; i < dim; ++i) {
                const double value = static_cast<double>(point[i]);
                if (!std::isfinite(value)) return false;
                const double absolute = std::fabs(value);
                if (absolute > local) local = absolute;
            }
            maximum = local;
            return true;
        };
        auto squared = [&](const float *a, const float *b, bool use_float,
                           double &result) -> bool {
#ifdef MVDB_ANN_X86_INTRINSICS
            if (use_float) {
                const float approximate =
                    ann_l2_sq_float32_avx2(a, b, dim);
                if (std::isfinite(approximate) && approximate >= 0.0f) {
                    result = static_cast<double>(approximate);
                    return true;
                }
            }
#else
            (void)use_float;
#endif
            double sum = 0.0;
            for (uint32_t i = 0; i < dim; ++i) {
                const double difference =
                    static_cast<double>(a[i]) - static_cast<double>(b[i]);
                sum += difference * difference;
            }
            if (!std::isfinite(sum)) return false;
            result = sum;
            return true;
        };
        auto ratio = [](double numerator, double denominator) -> double {
            double value = 1.0;
            if (denominator > 0.0 && std::isfinite(denominator)) {
                value = numerator / denominator;
            }
            if (!std::isfinite(value) || value < 0.0) value = 1.0;
            if (value > 1.0) value = 1.0;
            return value;
        };

        const double safe_span =
            std::sqrt(static_cast<double>(FLT_MAX) /
                      (8.0 * static_cast<double>(dim)));
        double sample_max_abs = 0.0;
        for (size_t j = 0; j < sample_count; ++j) {
            double row_max = 0.0;
            if (!vector_max_abs(sample_ptr(j), row_max)) {
                return reject(phase_a_need);
            }
            if (row_max > sample_max_abs) sample_max_abs = row_max;
        }
        const bool sample_simd =
            ann_simd_available() && std::isfinite(safe_span) &&
            sample_max_abs <= safe_span / 2.0;

        // Deterministic farthest-first initialization from the bounded
        // sample, with lowest sample/centroid ties kept deterministic.
        std::fill(min_sq.begin(), min_sq.end(),
                  std::numeric_limits<double>::infinity());
        for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
            size_t pick = 0;
            if (cluster == 0) {
                const uint64_t seed =
                    mix_u64(static_cast<uint64_t>(count) *
                                1315423911ULL +
                            dim);
                pick = static_cast<size_t>(seed % sample_count);
            } else {
                double best = -1.0;
                bool found = false;
                for (size_t j = 0; j < sample_count; ++j) {
                    if (chosen[j] != 0) continue;
                    if (!found || min_sq[j] > best ||
                        (min_sq[j] == best && j < pick)) {
                        found = true;
                        best = min_sq[j];
                        pick = j;
                    }
                }
                if (!found) {
                    for (size_t j = 0; j < sample_count; ++j) {
                        if (chosen[j] == 0) {
                            pick = j;
                            found = true;
                            break;
                        }
                    }
                }
                if (!found) pick = cluster % sample_count;
            }
            chosen[pick] = 1;
            const float *seed_point = sample_ptr(pick);
            for (uint32_t i = 0; i < dim; ++i) {
                centroids[static_cast<size_t>(cluster) * dim + i] =
                    seed_point[i];
            }
#ifdef MVDB_ANN_X86_INTRINSICS
            if (sample_simd) {
                if (!ann_update_min_sq_avx2(
                        cache.vectors.data(), count, sample_count,
                        centroids.data() + static_cast<size_t>(cluster) * dim,
                        dim, min_sq.data())) {
                    return reject(phase_a_need);
                }
            } else
#endif
            for (size_t j = 0; j < sample_count; ++j) {
                double distance = 0.0;
                if (!squared(sample_ptr(j),
                             centroids.data() +
                                 static_cast<size_t>(cluster) * dim,
                             sample_simd, distance)) {
                    return reject(phase_a_need);
                }
                if (distance < min_sq[j]) min_sq[j] = distance;
            }
        }

        // Three bounded Lloyd iterations on the sample.
        for (int iteration = 0; iteration < 3; ++iteration) {
            std::fill(sums.begin(), sums.end(), 0.0);
            std::fill(counts.begin(), counts.end(), 0);
            for (size_t j = 0; j < sample_count; ++j) {
                const float *point = sample_ptr(j);
                uint32_t best_cluster = 0;
                double best = std::numeric_limits<double>::infinity();
#ifdef MVDB_ANN_X86_INTRINSICS
                if (sample_simd) {
                    if (!ann_nearest_centroid_avx2(point, centroids.data(),
                                                   clusters, dim, best_cluster,
                                                   best)) {
                        return reject(phase_a_need);
                    }
                } else
#endif
                for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
                    double distance = 0.0;
                    if (!squared(point,
                                 centroids.data() +
                                     static_cast<size_t>(cluster) * dim,
                                 sample_simd, distance)) {
                        return reject(phase_a_need);
                    }
                    if (distance < best) {
                        best = distance;
                        best_cluster = cluster;
                    }
                }
                ++counts[best_cluster];
                double *sum =
                    sums.data() + static_cast<size_t>(best_cluster) * dim;
#ifdef MVDB_ANN_X86_INTRINSICS
                if (sample_simd) {
                    ann_accum_f32_to_f64_avx2(point, sum, dim);
                } else
#endif
                for (uint32_t i = 0; i < dim; ++i) {
                    sum[i] += static_cast<double>(point[i]);
                }
            }
            for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
                float *target =
                    temp_centroids.data() +
                    static_cast<size_t>(cluster) * dim;
                if (counts[cluster] == 0) {
                    const float *old =
                        centroids.data() +
                        static_cast<size_t>(cluster) * dim;
                    for (uint32_t i = 0; i < dim; ++i) target[i] = old[i];
                    continue;
                }
                const double inverse =
                    1.0 / static_cast<double>(counts[cluster]);
                const double *sum =
                    sums.data() + static_cast<size_t>(cluster) * dim;
                for (uint32_t i = 0; i < dim; ++i) {
                    const double value = sum[i] * inverse;
                    if (!std::isfinite(value) ||
                        std::fabs(value) >
                            static_cast<double>(
                                std::numeric_limits<float>::max())) {
                        return reject(phase_a_need);
                    }
                    target[i] = static_cast<float>(value);
                }
            }
            centroids.swap(temp_centroids);
        }

        double sample_nearest = 0.0;
        double sample_global = 0.0;
        for (size_t j = 0; j < sample_count; ++j) {
            const float *point = sample_ptr(j);
            double global = 0.0;
            for (uint32_t i = 0; i < dim; ++i) {
                const double value = static_cast<double>(point[i]);
                global += value * value;
            }
            if (!std::isfinite(global)) return reject(phase_a_need);
            uint32_t best_cluster = 0;
            double best = std::numeric_limits<double>::infinity();
#ifdef MVDB_ANN_X86_INTRINSICS
            if (sample_simd) {
                if (!ann_nearest_centroid_avx2(point, centroids.data(),
                                               clusters, dim, best_cluster,
                                               best)) {
                    return reject(phase_a_need);
                }
            } else
#endif
            for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
                double distance = 0.0;
                if (!squared(point,
                             centroids.data() +
                                 static_cast<size_t>(cluster) * dim,
                             sample_simd, distance)) {
                    return reject(phase_a_need);
                }
                if (distance < best) {
                    best = distance;
                    best_cluster = cluster;
                }
            }
            (void)best_cluster;
            sample_nearest += best;
            sample_global += global;
        }
        const double sample_quality = ratio(sample_nearest, sample_global);

        // Full finite/max-abs pass.  It is required before any full-vector
        // assignment so the float SIMD path is used only in a safe range.
        double data_max_abs = 0.0;
#ifdef MVDB_ANN_X86_INTRINSICS
        if (ann_simd_available()) {
            if (!ann_max_abs_avx2(cache.vectors.data(),
                                  cache.vectors.size(), data_max_abs)) {
                return reject(phase_a_need);
            }
        } else
#endif
        for (size_t row = 0; row < count; ++row) {
            double row_max = 0.0;
            if (!vector_max_abs(
                    cache.vectors.data() + row * static_cast<size_t>(dim),
                    row_max)) {
                return reject(phase_a_need);
            }
            if (row_max > data_max_abs) data_max_abs = row_max;
        }
        const bool assign_simd =
            ann_simd_available() && std::isfinite(safe_span) &&
            data_max_abs <= safe_span / 2.0;

        auto publish_flat = [&](double quality, size_t reject_need) -> bool {
            const size_t flat_need = sizeof(CompactIvf) + 1024;
            if (flat_need > remaining) return reject(reject_need);
            CompactIvf built;
            built.valid = true;
            built.mode = IvfMode::FlatOnly;
            built.table_id = table.id;
            built.vector_column = cache.vector_column;
            built.vector_dim = dim;
            built.row_count = static_cast<uint32_t>(count);
            built.cluster_count = 0;
            built.quality = quality;
            built.max_cluster_fraction = 0.0;
            built.max_abs = data_max_abs;
            built.allow_pruning = false;
            built.bytes = flat_need;
            static_assert(std::is_nothrow_move_assignable<CompactIvf>::value,
                          "compact IVF publication must not throw");
            ivf_ = std::move(built);
            table.ann_ever_published = true;
            compact_cache_.bytes += ivf_.bytes;
            ann_negative_valid_ = false;
            ann_negative_count_ = 0;
#ifdef MVDB_STAGE2_TEST_COUNTERS
            ++mvdb_stage2_ann_builds;
            ++mvdb_stage2_ann_flat_builds;
#endif
            return true;
        };

        // Clearly dense/unclusterable sample: publish a positive FlatOnly
        // memo without allocating N assignment or posting arrays.
        if (sample_quality > 0.65) {
            return publish_flat(sample_quality, phase_a_need);
        }

        // Phase B: drop training-only scratch before preflighting the final
        // cluster arrays plus live N assignment scratch.
        std::vector<float>().swap(temp_centroids);
        std::vector<double>().swap(sums);
        std::vector<double>().swap(min_sq);
        std::vector<uint8_t>().swap(chosen);

        size_t phase_b_need = sizeof(CompactIvf) + 4096;
        if (!mul(centroids.capacity(), sizeof(float), part) ||
            !add(phase_b_need, part) ||
            !mul(clusters, sizeof(double), part) ||
            !add(phase_b_need, part) ||
            !mul(clusters + 1, sizeof(uint32_t), part) ||
            !add(phase_b_need, part) ||
            !mul(count, sizeof(uint32_t), part) || !add(phase_b_need, part) ||
            !mul(count, sizeof(uint32_t), part) || !add(phase_b_need, part) ||
            !mul(counts.capacity(), sizeof(uint64_t), part) ||
            !add(phase_b_need, part)) {
            return false;
        }
        if (phase_b_need > remaining) {
            ann_record_negative(table.id, cache.vector_column, count, clusters,
                                phase_b_need, remaining);
            return false;
        }
        live_need = phase_b_need;

        std::vector<uint32_t> assignment(count);
        std::vector<double> radii(clusters);
        std::vector<uint32_t> offsets(clusters + 1);
        std::vector<uint32_t> postings(count);
        std::fill(counts.begin(), counts.end(), 0);
        std::fill(radii.begin(), radii.end(), 0.0);
        double nearest_sum = 0.0;
        double global_sq_sum = 0.0;
        for (size_t row = 0; row < count; ++row) {
            const float *point =
                cache.vectors.data() + row * static_cast<size_t>(dim);
            double global = 0.0;
            for (uint32_t i = 0; i < dim; ++i) {
                const double value = static_cast<double>(point[i]);
                global += value * value;
            }
            if (!std::isfinite(global)) return reject(phase_b_need);
            uint32_t best_cluster = 0;
            double best = std::numeric_limits<double>::infinity();
#ifdef MVDB_ANN_X86_INTRINSICS
            if (assign_simd) {
                if (!ann_nearest_centroid_avx2(point, centroids.data(),
                                               clusters, dim, best_cluster,
                                               best)) {
                    return reject(phase_b_need);
                }
            } else
#endif
            for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
                double distance = 0.0;
                if (!squared(point,
                             centroids.data() +
                                 static_cast<size_t>(cluster) * dim,
                             assign_simd, distance)) {
                    return reject(phase_b_need);
                }
                if (distance < best) {
                    best = distance;
                    best_cluster = cluster;
                }
            }
            assignment[row] = best_cluster;
            ++counts[best_cluster];
            double radius_lower = 0.0, radius_upper = 0.0;
            if (!ann_norm_bounds(point, centroids.data() +
                                 static_cast<size_t>(best_cluster) * dim,
                                 dim, radius_lower, radius_upper)) {
                return reject(phase_b_need);
            }
            radii[best_cluster] = std::max(radii[best_cluster], radius_upper);
            nearest_sum += best;
            global_sq_sum += global;
        }
        const double full_quality = ratio(nearest_sum, global_sq_sum);
        size_t max_cluster_rows = 0;
        for (uint64_t value : counts) {
            if (value > max_cluster_rows) {
                max_cluster_rows = static_cast<size_t>(value);
            }
        }
        const double max_cluster_fraction =
            static_cast<double>(max_cluster_rows) /
            static_cast<double>(count);
        if (full_quality > 0.65 || max_cluster_fraction > 0.25) {
            return publish_flat(full_quality, phase_b_need);
        }

        size_t total = 0;
        for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
            offsets[cluster] = static_cast<uint32_t>(total);
            if (counts[cluster] > max_size - total) {
                return reject(phase_b_need);
            }
            total += static_cast<size_t>(counts[cluster]);
        }
        if (total != count) return reject(phase_b_need);
        offsets[clusters] = static_cast<uint32_t>(count);
        for (uint32_t cluster = 0; cluster < clusters; ++cluster) {
            counts[cluster] = offsets[cluster];
        }
        for (size_t row = 0; row < count; ++row) {
            const uint32_t cluster = assignment[row];
            if (cluster >= clusters ||
                counts[cluster] >= offsets[cluster + 1]) {
                return reject(phase_b_need);
            }
            postings[counts[cluster]++] = static_cast<uint32_t>(row);
        }

        size_t actual_final = sizeof(CompactIvf) + 1024;
        if (!mul(centroids.capacity(), sizeof(float), part) ||
            !add(actual_final, part) ||
            !mul(radii.capacity(), sizeof(double), part) ||
            !add(actual_final, part) ||
            !mul(offsets.capacity(), sizeof(uint32_t), part) ||
            !add(actual_final, part) ||
            !mul(postings.capacity(), sizeof(uint32_t), part) ||
            !add(actual_final, part) ||
            actual_final > remaining) {
            return reject(phase_b_need);
        }
        size_t scratch_live = 0;
        if (!mul(assignment.capacity(), sizeof(uint32_t), part) ||
            !add(scratch_live, part) ||
            !mul(counts.capacity(), sizeof(uint64_t), part) ||
            !add(scratch_live, part) ||
            scratch_live > remaining - actual_final) {
            return reject(phase_b_need);
        }
        CompactIvf built;
        built.valid = true;
        built.mode = IvfMode::Clustered;
        built.table_id = table.id;
        built.vector_column = cache.vector_column;
        built.vector_dim = dim;
        built.row_count = static_cast<uint32_t>(count);
        built.cluster_count = clusters;
        built.quality = full_quality;
        built.max_cluster_fraction = max_cluster_fraction;
        built.max_abs = data_max_abs;
        built.allow_pruning = true;
        built.centroids = std::move(centroids);
        built.radii = std::move(radii);
        built.offsets = std::move(offsets);
        built.postings = std::move(postings);
        built.bytes = actual_final;
        static_assert(std::is_nothrow_move_assignable<CompactIvf>::value,
                      "compact IVF publication must not throw");
        ivf_ = std::move(built);
        table.ann_ever_published = true;
        compact_cache_.bytes += ivf_.bytes;
        ann_negative_valid_ = false;
        ann_negative_count_ = 0;
#ifdef MVDB_STAGE2_TEST_COUNTERS
        ++mvdb_stage2_ann_builds;
        ++mvdb_stage2_ann_cluster_builds;
#endif
        return true;
    } catch (const std::bad_alloc &) {
        ann_record_negative(table.id, cache.vector_column, count, clusters,
                            live_need, remaining);
        return false;
    } catch (...) {
        compact_discard_ivf();
        throw;
    }
}

namespace {

// A shortlist of at most 256 candidates fits one contiguous query-frame array;
// larger shortlists retain the old vector-backed reserve path.  The active
// range is contiguous but never sorted: push/pop keep exactly the prior
// distance/PK/row admission order.
constexpr size_t kApproxStackShortlist = 256;

struct ApproxCandidate {
    float distance;
    int64_t pk;
    uint32_t row;
};

struct ApproxWorse {
    bool operator()(const ApproxCandidate &a,
                    const ApproxCandidate &b) const {
        if (a.distance != b.distance) return a.distance < b.distance;
        if (a.pk != b.pk) return a.pk < b.pk;
        return a.row < b.row;
    }
};

class ApproxBoundedHeap {
  public:
    explicit ApproxBoundedHeap(size_t capacity) : capacity_(capacity) {
        if (capacity_ > kApproxStackShortlist) {
            vector_.reserve(capacity_);
        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
        if (capacity_ <= kApproxStackShortlist) {
            ++mvdb_stage2_ann_heap_stack_queries;
        } else {
            ++mvdb_stage2_ann_heap_vector_queries;
        }
#endif
    }

    size_t size() const {
        return capacity_ <= kApproxStackShortlist ? size_ : vector_.size();
    }

    ApproxCandidate front() const {
        return capacity_ <= kApproxStackShortlist ? stack_[0] : vector_.front();
    }

    void push(const ApproxCandidate &candidate) {
        if (capacity_ <= kApproxStackShortlist) {
            stack_[size_] = candidate;
            ++size_;
            std::push_heap(stack_, stack_ + size_, ApproxWorse{});
        } else {
            vector_.push_back(candidate);
            std::push_heap(vector_.begin(), vector_.end(), ApproxWorse{});
        }
    }

    void replace_worst(const ApproxCandidate &candidate) {
        if (capacity_ <= kApproxStackShortlist) {
            std::pop_heap(stack_, stack_ + size_, ApproxWorse{});
            stack_[size_ - 1] = candidate;
            std::push_heap(stack_, stack_ + size_, ApproxWorse{});
        } else {
            std::pop_heap(vector_.begin(), vector_.end(), ApproxWorse{});
            vector_.back() = candidate;
            std::push_heap(vector_.begin(), vector_.end(), ApproxWorse{});
        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
        ++mvdb_stage2_ann_heap_replacements;
#endif
    }

    const ApproxCandidate *data() const {
        return capacity_ <= kApproxStackShortlist ? stack_ : vector_.data();
    }

  private:
    size_t capacity_;
    size_t size_ = 0;
    // Entries are assigned by push()/replace_worst() before the active range
    // exposes them, so the inactive tail is deliberately left uninitialized.
    ApproxCandidate stack_[kApproxStackShortlist];
    std::vector<ApproxCandidate> vector_;
};

// Exact reranks follow the approximate heap's stack/vector threshold.  Only
// push_back initializes stack entries; begin/end expose the initialized prefix.
struct ExactCandidate {
    double distance;
    int64_t pk;
    uint32_t row;
};

class ExactRerankBuffer {
  public:
    ExactRerankBuffer(size_t shortlist, size_t active_size)
        : stack_backed_(shortlist <= kApproxStackShortlist) {
        if (!stack_backed_) vector_.reserve(active_size);
    }

    void push_back(const ExactCandidate &candidate) {
        if (stack_backed_) stack_[size_++] = candidate;
        else vector_.push_back(candidate);
    }
    size_t size() const { return stack_backed_ ? size_ : vector_.size(); }
    ExactCandidate *begin() {
        return stack_backed_ || vector_.empty() ? stack_ : vector_.data();
    }
    ExactCandidate *end() { return size() == 0 ? begin() : begin() + size(); }
    ExactCandidate &operator[](size_t index) { return begin()[index]; }

  private:
    bool stack_backed_;
    size_t size_ = 0;
    // Trivial entries deliberately have no member initializers.  Capacity is
    // bounded by the shortlist, and heap.size() never exceeds that shortlist.
    ExactCandidate stack_[kApproxStackShortlist];
    std::vector<ExactCandidate> vector_;
};

}  // namespace

bool Database::ann_try_topk(const SelectPlan &plan, const Table &table,
                            const CompactCache &cache,
                            const std::vector<BoundPredicate> &residual,
                            const CompactEqualityIndex *eq_index,
                            uint32_t eq_group, size_t limit,
                            ExecResult &result) {
    // `residual` is the actual predicate slice for the candidate rows: it
    // excludes the selected Eq condition exactly when a verified eq bucket is
    // supplied, and is the complete bound list for a no-bucket full scan.
    const size_t count = cache.pks.size();
    const uint32_t dim = cache.vector_dim;
    auto fallback = [&]() -> bool {
#ifdef MVDB_STAGE2_TEST_COUNTERS
        ++mvdb_stage2_ann_exact_fallbacks;
#endif
        return false;
    };
    if (limit == 0 || count < 1024 || dim == 0) return fallback();
    // Global centroids cannot certify which clusters contain the nearest
    // eligible rows after residual filtering.  Without a complete equality
    // bucket, use the exact compact scanner rather than capped ANN probes.
    // Equality buckets retain their full-coverage candidate traversal.
    if (eq_index == nullptr && !residual.empty()) return fallback();
    // The float32 shortlist rejection envelope below is valid only under
    // ordinary IEEE/RNE arithmetic and this explicit dimension bound.
    // For <=4095 coordinates, four FMA chains, joins and scalar tail have
    // fewer than 160*u32 relative squared-error units (<1e-5).  Subnormal
    // squared error is bounded by 4096*FLT_MIN (<5e-35).  The existing
    // 1e-4 relative plus 1e-6 absolute distance margin dominates both.
    if (dim > 4095 || !exact_simd_state_ok()) return fallback();
    if (!ann_simd_available()) return fallback();
#ifdef MVDB_STAGE2_TEST_COUNTERS
    ++mvdb_stage2_ann_simd_queries;
#endif
    const size_t max_size = std::numeric_limits<size_t>::max();
    if (limit > max_size / 6) return fallback();
    size_t shortlist = limit * 6;
    if (shortlist < 64) shortlist = 64;
    // The shortlist is a hard query-memory bound; larger LIMIT shapes retain
    // the existing ordered exact scan rather than materializing an unbounded
    // candidate heap.
    if (shortlist > 65536 || shortlist >= count) return fallback();

    auto ivf_matches_current = [&]() -> bool {
        if (!ivf_.valid || ivf_.table_id != table.id ||
            ivf_.vector_column != cache.vector_column ||
            ivf_.vector_dim != dim || ivf_.row_count != count) {
            return false;
        }
        if (ivf_.mode == IvfMode::FlatOnly) {
            return ivf_.cluster_count == 0 && ivf_.centroids.empty() &&
                   ivf_.radii.empty() && ivf_.offsets.empty() &&
                   ivf_.postings.empty() && !ivf_.allow_pruning;
        }
        if (ivf_.mode == IvfMode::Clustered) {
            return ivf_.cluster_count == 64 &&
                   ivf_.postings.size() == count &&
                   ivf_.offsets.size() ==
                       static_cast<size_t>(ivf_.cluster_count) + 1 &&
                   ivf_.centroids.size() ==
                       static_cast<size_t>(ivf_.cluster_count) * dim &&
                   ivf_.radii.size() == ivf_.cluster_count &&
                   ivf_.allow_pruning;
        }
        return false;
    };
    bool ivf_matches = ivf_matches_current();
    if (ivf_.valid && !ivf_matches) compact_discard_ivf();
    if (!ivf_.valid) {
        if (ivf_.bytes != 0) compact_discard_ivf();
        if (ann_negative_matches(table.id, cache.vector_column, count)) {
            return fallback();
        }
        const size_t candidate_rows = (eq_index != nullptr) ? eq_index->group_size(eq_group) : count;
        const uint64_t ann_threshold = static_cast<uint64_t>(count) * kAnnRebuildScanFactor;
        const bool ann_first_use = !table.ann_ever_published && !table.churn_active;
        if (!ann_first_use && table.exact_rows_since_ann + candidate_rows < ann_threshold) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_ann_delayed;
#endif
            return fallback();
        }
        if (!ann_build(table, cache)) return fallback();
        table.exact_rows_since_ann = 0;
        ivf_matches = ivf_matches_current();
        if (!ivf_matches) return fallback();
    }

    // FlatOnly is a positive no-pruning memo.  Without a selected equality
    // span there is no ANN subset to rank, so leave the full scan to the
    // outer exact Stage2 SIMD lower-bound scanner instead of duplicating it
    // here.  The memoized build and its lifecycle metadata stay valid.
    if (ivf_.mode == IvfMode::FlatOnly && eq_index == nullptr) {
        return fallback();
    }

    const std::vector<float> &query =
        plan.outputs[plan.order[0].output_index].query;
    if (query.size() != dim || dim == 0) return fallback();
    double query_max = 0.0;
    for (float value : query) {
        const double real = static_cast<double>(value);
        if (!std::isfinite(real)) return fallback();
        const double absolute = std::fabs(real);
        if (absolute > query_max) query_max = absolute;
    }
    const double safe_combined =
        std::sqrt(static_cast<double>(std::numeric_limits<float>::max()) /
                  (8.0 * static_cast<double>(dim)));
    if (!std::isfinite(ivf_.max_abs) || !std::isfinite(safe_combined) ||
        ivf_.max_abs > safe_combined ||
        query_max > safe_combined - ivf_.max_abs) {
        return fallback();
    }

    struct SkippedCluster {
        uint32_t cluster = 0;
        double lower_bound = 0.0;
    };
    ApproxBoundedHeap heap(shortlist);
    // The clustered route validates cluster_count==64, so both probe orders
    // and exclusions fit fixed stack storage without query-path allocation.
    static constexpr size_t kStackClusters = 64;
    SkippedCluster skipped[kStackClusters];
    size_t skipped_count = 0;
    double min_rejected_sq = std::numeric_limits<double>::infinity();
    size_t candidate_visits = 0;
    auto consider_row = [&](uint32_t row) -> bool {
        if (row >= count) return false;
        ++candidate_visits;
        bool matches = true;
        for (const BoundPredicate &predicate : residual) {
            if (!compact_filter_match_bound(table, cache, predicate, row)) {
                matches = false;
                break;
            }
        }
        if (!matches) return true;
        const float distance = ann_l2_sq_float32_avx2(
            query.data(),
            cache.vectors.data() + static_cast<size_t>(row) * dim, dim);
        if (!std::isfinite(distance) || distance < 0.0f) {
            return false;
        }
        if (heap.size() < shortlist) {
            ApproxCandidate candidate;
            candidate.distance = distance;
            candidate.pk = cache.pks[row];
            candidate.row = row;
            heap.push(candidate);
            return true;
        }
        // Copy the current worst entry before any mutation; no reference to
        // inside the storage survives a push/pop.
        const ApproxCandidate worst = heap.front();
        if (distance > worst.distance) {
            // Distance-only rejection: the PK cannot change the comparator
            // outcome, so do not read cache.pks[row] for this row.
            min_rejected_sq =
                std::min(min_rejected_sq, static_cast<double>(distance));
            return true;
        }
        ApproxCandidate candidate;
        candidate.distance = distance;
        candidate.pk = cache.pks[row];
        candidate.row = row;
        if (ApproxWorse{}(candidate, worst)) {
            min_rejected_sq =
                std::min(min_rejected_sq,
                         static_cast<double>(worst.distance));
            heap.replace_worst(candidate);
        } else {
            min_rejected_sq =
                std::min(min_rejected_sq,
                         static_cast<double>(candidate.distance));
        }
        return true;
    };

    // A selected equality bucket is a complete, bounded full-coverage span and
    // is preferred over cluster probing even when a Clustered IVF exists.
    const bool clustered_probes =
        ivf_.mode == IvfMode::Clustered && eq_index == nullptr;
    bool coverage_complete = true;
    bool proactive_truncated = false;
    size_t probes = 0;
    if (!clustered_probes) {
        // Full-coverage EQ route: if the caller already selected a shortest
        // scalar-equality bucket, traverse only that bucket's bounded posting
        // span (already ordered by compact row index).  A FlatOnly view with
        // no equality span returned to the outer exact scanner above, so this
        // path covers every row it claims and coverage_complete stays true.
        if (eq_index != nullptr) {
            if (static_cast<size_t>(eq_group) + 1 >=
                eq_index->group_offsets.size()) {
                return fallback();
            }
            const uint32_t start = eq_index->group_offsets[eq_group];
            const uint32_t end = eq_index->group_offsets[eq_group + 1];
            if (start > end ||
                static_cast<size_t>(end) > eq_index->postings.size() ||
                static_cast<size_t>(end - start) <= 1500) {
                return fallback();
            }
            for (uint32_t position = start; position < end; ++position) {
                if (residual.empty() && end - position > 2) {
                    const uint32_t future_row =
                        eq_index->postings[position + 2];
                    if (future_row < count) {
                        prefetch_vector_row(cache.vectors.data(),
                                            cache.vectors.size(), dim,
                                            future_row);
                    }
                }
                if (!consider_row(eq_index->postings[position])) {
                    return fallback();
                }
            }
        } else {
            for (size_t row = 0; row < count; ++row) {
                if (!consider_row(static_cast<uint32_t>(row))) {
                    return fallback();
                }
            }
        }
    } else {
        struct ClusterProbe {
            double center_distance = 0.0;
            double center_lower = 0.0;
            uint32_t cluster = 0;
        };
        const size_t cluster_count = ivf_.cluster_count;
        if (cluster_count != kStackClusters) return fallback();
        ClusterProbe order[kStackClusters];
        for (uint32_t cluster = 0; cluster < cluster_count; ++cluster) {
            double lower = 0.0, upper = 0.0;
            if (!ann_norm_bounds(query.data(), ivf_.centroids.data() +
                                 static_cast<size_t>(cluster) * dim,
                                 dim, lower, upper)) return fallback();
            // Squared upper norm is only an ordering/seed-budget heuristic.
            order[cluster].center_distance = upper * upper;
            order[cluster].center_lower = lower;
            order[cluster].cluster = cluster;
        }
        std::sort(order, order + cluster_count,
                  [](const ClusterProbe &a, const ClusterProbe &b) {
                      if (a.center_distance != b.center_distance) {
                          return a.center_distance < b.center_distance;
                      }
                      return a.cluster < b.cluster;
                  });
        const size_t initial_probes =
            std::min<size_t>(12, cluster_count);
        const size_t max_probes = std::min<size_t>(16, cluster_count);
        // These are work budgets, not correctness criteria: reaching either
        // cap forces the exact scanner below.  A weak centroid boundary
        // disables the budgets and lets geometric certification finish the
        // search.  The lower-quartile ratio only chooses between these two
        // safe completion routes; it never certifies omitted candidates.
        constexpr size_t kReferenceQuartileDivisor = 4;
        constexpr double kWeakBoundarySquaredRatio = 4.0;
        bool weak_probe_boundary = false;
        if (initial_probes < cluster_count) {
            const size_t reference_index =
                initial_probes / kReferenceQuartileDivisor;
            const double reference_sq =
                static_cast<double>(order[reference_index].center_distance);
            const double boundary_sq =
                static_cast<double>(order[initial_probes].center_distance);
            if (!std::isfinite(reference_sq) ||
                !std::isfinite(boundary_sq) ||
                reference_sq < 0.0 || boundary_sq < 0.0) {
                weak_probe_boundary = true;
            } else if (reference_sq == 0.0) {
                weak_probe_boundary = boundary_sq == 0.0;
            } else {
                // Division keeps the comparison bounded for any future wider
                // squared-distance storage.
                weak_probe_boundary =
                    boundary_sq / kWeakBoundarySquaredRatio <= reference_sq;
            }
        }
        // Check only capped sweeps, outside the centroid-distance loop.
        // A zero triangle lower bound cannot exceed a nonnegative cutoff, so
        // >max_probes such clusters force the existing exact fallback. Empty
        // clusters also consume a probe in the traversal below. Stop as soon
        // as the necessary work exceeds the cap; no new storage is needed.
        const auto mandatory_probe_count = [&]() __attribute__((noinline)) {
            size_t mandatory = 0;
            for (size_t index = 0; index < cluster_count; ++index) {
                const ClusterProbe &probe = order[index];
                if (probe.center_lower <= ivf_.radii[probe.cluster] &&
                    ++mandatory > max_probes) break;
            }
            return mandatory;
        };
        size_t mandatory_probes = 0;
        if (!weak_probe_boundary) mandatory_probes = mandatory_probe_count();
#ifdef MVDB_STAGE2_TEST_COUNTERS
        // The diagnostic includes uncapped sweeps, unlike production, and
        // saturates at max_probes+1. This proves the weak-boundary bypass.
        else mandatory_probes = mandatory_probe_count();
        mvdb_stage2_ann_mandatory_probes_last = mandatory_probes;
#endif
        if (!weak_probe_boundary && mandatory_probes > max_probes) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
            ++mvdb_stage2_ann_preflight_fallbacks;
            ++mvdb_stage2_ann_proactive_truncations;
            ++mvdb_stage2_ann_probes;
            mvdb_stage2_ann_clusters += cluster_count;
            mvdb_stage2_ann_nprobe_last = 0;
            mvdb_stage2_ann_quality_ppm = static_cast<uint64_t>(
                std::max(0.0, std::min(1.0, ivf_.quality)) * 1000000.0);
#endif
            return fallback();
        }
        size_t order_index = 0;
        for (; order_index < cluster_count; ++order_index) {
            if (!weak_probe_boundary) {
                if (heap.size() >= shortlist && probes >= initial_probes) {
                    proactive_truncated = true;
                    coverage_complete = false;
                    break;
                }
                if (probes >= max_probes) {
                    proactive_truncated = true;
                    coverage_complete = false;
                    break;
                }
            }
            const ClusterProbe &probe = order[order_index];
            const uint32_t cluster = probe.cluster;
            const uint32_t start = ivf_.offsets[cluster];
            const uint32_t end = ivf_.offsets[cluster + 1];
            if (start > end ||
                end > static_cast<uint32_t>(ivf_.postings.size())) {
                return fallback();
            }
            bool should_probe = true;
            if (heap.size() == shortlist && start < end) {
                const double lower = ann_scalar_triangle_lower(
                    probe.center_lower, ivf_.radii[cluster]);
                const double cutoff = std::sqrt(std::max(
                    0.0, static_cast<double>(heap.front().distance)));
                // This provisional skip is checked against the authoritative
                // exact rerank cutoff below, never just the float heap cutoff.
                if (lower > cutoff) {
                    if (skipped_count >= kStackClusters) return fallback();
                    SkippedCluster entry;
                    entry.cluster = cluster;
                    entry.lower_bound = lower;
                    skipped[skipped_count++] = entry;
                    coverage_complete = false;
                    should_probe = false;
                }
            }
            if (!should_probe) continue;
            ++probes;
            for (uint32_t position = start; position < end; ++position) {
                // Prefetch only a proven in-range posting, and only when the
                // actual residual predicate list is empty.  A filtered
                // candidate is rejected before its vector is read, so prefetch
                // must not pull that vector into cache.  end-position > 2 also
                // prevents position+2 overflow; row < count and the validated
                // vectors.size()==count*dim keep the address in-bounds.
                // Non-x86 builds compile the no-op helper.
                if (residual.empty() && end - position > 2) {
                    const uint32_t future_row =
                        ivf_.postings[position + 2];
                    if (future_row < count) {
                        prefetch_vector_row(cache.vectors.data(),
                                            cache.vectors.size(), dim,
                                            future_row);
                    }
                }
                const uint32_t row = ivf_.postings[position];
                if (!consider_row(row)) return fallback();
            }
        }
        if (order_index < cluster_count) {
            proactive_truncated = true;
            coverage_complete = false;
        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
        ++mvdb_stage2_ann_probes;
        mvdb_stage2_ann_nprobe_last = probes;
        mvdb_stage2_ann_clusters += cluster_count;
        mvdb_stage2_ann_skipped_clusters += skipped_count;
        if (proactive_truncated) {
            ++mvdb_stage2_ann_proactive_truncations;
        }
#endif
    }
#ifdef MVDB_STAGE2_TEST_COUNTERS
    if (!clustered_probes) {
        if (eq_index != nullptr) {
            ++mvdb_stage2_ann_eq_bucket_queries;
            mvdb_stage2_ann_eq_bucket_rows += candidate_visits;
        } else {
            ++mvdb_stage2_ann_contiguous_queries;
            mvdb_stage2_ann_contiguous_rows += candidate_visits;
        }
        mvdb_stage2_ann_nprobe_last = 0;
    }
    mvdb_stage2_ann_candidates += candidate_visits;
    mvdb_stage2_ann_quality_ppm =
        static_cast<uint64_t>(
            std::max(0.0, std::min(1.0, ivf_.quality)) * 1000000.0);
#endif
    // Probe caps seed candidates but do not certify unvisited clusters.
    // Finish through the existing exact compact scanner when coverage was
    // truncated; do not present an unchecked prefix as the final answer.
    if (proactive_truncated) return fallback();
    const bool underfull = heap.size() < shortlist;
    if (underfull && !coverage_complete) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
        ++mvdb_stage2_ann_incomplete_underfulls;
#endif
        return fallback();
    }
#ifdef MVDB_STAGE2_TEST_COUNTERS
    if (underfull && coverage_complete) {
        ++mvdb_stage2_ann_complete_underfulls;
    }
#endif

    ExactRerankBuffer exact(shortlist, heap.size());
    // Rerank over the active contiguous storage in the same encounter order
    // as the former vector heap; no mutation occurs during this scan.
    const ApproxCandidate *active = heap.data();
    const size_t active_size = heap.size();
    const bool rerank_simd_ok = exact_simd_state_ok();
    ExactPreparedQuery prepared_rerank_query;
    if (rerank_simd_ok && active_size >= 4) {
        exact_prepare_query(query.data(), dim, prepared_rerank_query);
    }
    for (size_t active_index = 0; active_index < active_size; ++active_index) {
        const ApproxCandidate &candidate = active[active_index];
        const float *base = cache.vectors.data() +
                            static_cast<size_t>(candidate.row) * dim;
        const double sum = exact_l2_sq_authoritative(
            base, query.data(), prepared_rerank_query.data, dim,
            rerank_simd_ok);
        const double distance = std::sqrt(sum);
        if (!std::isfinite(distance)) {
            fail("value_out_of_range", "distance is not a finite number");
        }
        ExactCandidate item;
        item.distance = distance;
        item.pk = candidate.pk;
        item.row = candidate.row;
        exact.push_back(item);
    }
    if (limit == max_size) return fallback();
    // Only the first limit+1 exact candidates are needed: rows [0, limit)
    // are returned and exact[limit] is the true next candidate for the
    // cutoff-tie test.  The comparator is the same distance/PK order.
    const size_t exact_prefix = std::min(exact.size(), limit + 1);
    std::partial_sort(exact.begin(), exact.begin() + exact_prefix,
                      exact.end(),
                      [](const ExactCandidate &a, const ExactCandidate &b) {
                          if (a.distance != b.distance) {
                              return a.distance < b.distance;
                          }
                          return a.pk < b.pk;
                      });
    if (!underfull && exact.size() > limit) {
        const double cutoff = exact[limit - 1].distance;
        if (exact[limit].distance == cutoff) return fallback();
        // Every cap already falls back.  Certify geometric exclusions and
        // float-shortlist rejections against the authoritative reranked key.
        {
            const double epsilon = 1e-9 * std::max(1.0, cutoff);
            for (size_t i = 0; i < skipped_count; ++i) {
                if (skipped[i].lower_bound <= cutoff + epsilon) {
                    return fallback();
                }
            }
            if (std::isfinite(min_rejected_sq)) {
                const double rejected =
                    std::sqrt(std::max(0.0, min_rejected_sq));
                const double error =
                    1e-4 * std::max(1.0, rejected) + 1e-6;
                if (rejected - error <= cutoff + epsilon) return fallback();
            }
        }
    }

    const size_t take = std::min(limit, exact.size());
    std::vector<std::vector<OutValue>> selected;
    selected.reserve(take);
    for (size_t i = 0; i < take; ++i) {
        bool materialize_fallback = false;
        std::vector<OutValue> projected =
            compact_materialize(plan, table, cache, exact[i].row,
                                materialize_fallback,
                                plan.order[0].output_index,
                                exact[i].distance);
        if (materialize_fallback) return fallback();
        selected.push_back(std::move(projected));
    }
    result.rows = std::move(selected);
#ifdef MVDB_STAGE2_TEST_COUNTERS
    ++mvdb_stage2_ann_queries;
    mvdb_stage2_ann_shortlist += heap.size();
    mvdb_stage2_ann_exact_reranks += exact.size();
#endif
    return true;
}

std::vector<OutValue> Database::compact_materialize(
    const SelectPlan &plan, const Table &table, const CompactCache &cache,
    size_t row, bool &fallback, size_t reused_output_index,
    double reused_distance) {
    fallback = false;
    auto scalar_for = [&](uint32_t column_id) -> const CompactScalarColumn * {
        for (const CompactScalarColumn &scalar : cache.scalars) {
            if (scalar.column == column_id) return &scalar;
        }
        return nullptr;
    };
    const bool materialize_simd_ok = exact_simd_state_ok();
    auto compact_distance = [&](const std::vector<float> &query) -> double {
        if (query.size() != cache.vector_dim) {
            fail("dimension_mismatch", "compact distance dimension mismatch");
        }
        const float *base = &cache.vectors[row * cache.vector_dim];
        const double sum = exact_l2_sq_authoritative(
            base, query.data(), nullptr, cache.vector_dim, materialize_simd_ok);
        double result = std::sqrt(sum);
        if (!std::isfinite(result)) {
            fail("value_out_of_range", "distance is not a finite number");
        }
        return result;
    };
    std::vector<OutValue> values;
    values.reserve(plan.outputs.size());
    size_t output_index = 0;
    for (const SelectPlan::Output &output : plan.outputs) {
        const size_t current_index = output_index++;
        if (output.distance) {
            if (output.column != cache.vector_column) {
                fallback = true;
                break;
            }
            OutValue value;
            value.kind = OutValue::Kind::Double;
            if (current_index == reused_output_index) {
                // The caller supplies the exact sequential-double distance
                // only for the primary ordered output at this same row.  A
                // different L2 output index still takes the independent
                // computation below, so its query/column is never assumed
                // equal to the ordering output.
                if (output.query.size() != cache.vector_dim) {
                    fail("dimension_mismatch",
                         "compact distance dimension mismatch");
                }
                if (!std::isfinite(reused_distance)) {
                    fail("value_out_of_range",
                         "distance is not a finite number");
                }
                value.real = reused_distance;
            } else {
                value.real = compact_distance(output.query);
            }
            values.push_back(std::move(value));
            continue;
        }
        if (output.column == table.pk_index) {
            OutValue value;
            value.kind = OutValue::Kind::Integer;
            value.integer = cache.pks[row];
            values.push_back(std::move(value));
            continue;
        }
        const ColumnDef &column = table.columns[output.column];
        if (column.type == ColumnType::Vector) {
            if (output.column != cache.vector_column) {
                fallback = true;
                break;
            }
            OutValue value;
            value.kind = OutValue::Kind::Vector;
            const float *base = &cache.vectors[row * cache.vector_dim];
            value.vector.assign(base, base + cache.vector_dim);
            values.push_back(std::move(value));
            continue;
        }
        const CompactScalarColumn *stored = scalar_for(output.column);
        if (stored == nullptr) {
            fallback = true;
            break;
        }
        OutValue value;
        if (stored->type == ColumnType::BigInt) {
            value.kind = OutValue::Kind::Integer;
            value.integer = stored->integers[row];
        } else if (stored->type == ColumnType::Varchar) {
            value.kind = OutValue::Kind::String;
            value.text = stored->texts[row];
        } else {
            fallback = true;
            break;
        }
        values.push_back(std::move(value));
    }
    if (!fallback) return values;
    Row full;
    try {
        if (!load_visible_row(table, cache.pks[row], full)) {
            fallback = true;
            return {};
        }
    } catch (...) {
        compact_invalidate();
        throw;
    }
    fallback = false;
    return evaluate_output(plan, full);
}

bool Database::compact_prepare_byte_codes() noexcept {
    CompactCache &cache = compact_cache_;
    if (!exact_byte_state_ok() || !cache.valid || cache.vector_dim != 128 ||
        tx_active_ || compact_building_) return false;
    if (cache.byte_codes_valid) {
        return cache.byte_codes.size() == cache.vectors.size();
    }
    if (cache.byte_codes_attempted || !cache.byte_codes.empty()) return false;
    cache.byte_codes_attempted = true;
    const size_t count = cache.pks.size();
    if (count > std::numeric_limits<size_t>::max() / kExactByteDimension ||
        cache.vectors.size() != count * kExactByteDimension) return false;
    const size_t bytes = count * kExactByteDimension;
    // Includes local int16 codes and construction metadata, in addition to
    // the staged allocation. Do not evict another view for this optional path.
    constexpr size_t scratch_allowance = 1024;
    const size_t budget = compact_available_bytes();
    if (cache.bytes > budget || scratch_allowance > budget - cache.bytes ||
        bytes > budget - cache.bytes - scratch_allowance) return false;
    double largest = 0.0;
    for (float value : cache.vectors) {
        if (!std::isfinite(value)) return false;
        largest = std::max(largest, std::abs(static_cast<double>(value)));
    }
    int exponent = 0;
    if (largest != 0.0) {
        int binary_exponent = 0;
        std::frexp(largest, &binary_exponent);
        exponent = binary_exponent - 7;
        if (std::ldexp(largest, -exponent) > 127.0) ++exponent;
    }
    try {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        if (mvdb_test_byte_alloc_fail != 0) {
            mvdb_test_byte_alloc_fail = 0;
            throw std::bad_alloc();
        }
#endif
        // Pinned libstdc++13's size constructor allocates exactly bytes;
        // also verify actual capacity before accepting the staged buffer.
        std::vector<int8_t> pending(bytes);
        if (pending.capacity() > budget - cache.bytes - scratch_allowance) return false;
        int16_t codes[kExactByteDimension];
        double maximum_error = 0.0;
        for (size_t row = 0; row < count; ++row) {
            double radius = 0.0;
            if (!exact_byte_encode_128(cache.vectors.data() + row * 128,
                                       exponent, codes, radius)) return false;
            maximum_error = std::max(maximum_error, radius);
            for (size_t d = 0; d < kExactByteDimension; ++d) {
                pending[row * 128 + d] = static_cast<int8_t>(codes[d]);
            }
        }
        static_assert(noexcept(cache.byte_codes.swap(pending)),
                      "byte-code publication must not throw");
        const size_t charge = pending.capacity();
        cache.byte_codes.swap(pending);
        cache.bytes += charge;
        cache.byte_exponent = exponent;
        cache.byte_error_radius = maximum_error;
        cache.byte_codes_valid = true;
        return true;
    } catch (const std::bad_alloc &) {
        return false;
    } catch (const std::length_error &) {
        return false;
    }
}

bool Database::compact_prepare_byte_dot() noexcept {
    CompactCache &cache = compact_cache_;
    if (!exact_byte_dot_available() || !exact_byte_state_ok() || !cache.valid ||
        !cache.byte_codes_valid || cache.vector_dim != 128 ||
        tx_active_ || compact_building_) return false;
    const size_t count = cache.pks.size();
    if (count == 0 || count > std::numeric_limits<size_t>::max() / 128 ||
        cache.byte_codes.size() != count * 128) return false;
    if (!cache.byte_dot_corrections.empty()) {
        return cache.byte_dot_corrections.size() == count;
    }
    if (cache.byte_dot_attempted) return false;
    cache.byte_dot_attempted = true;
    const size_t bytes = count * sizeof(int32_t); // count*128 checked above.
    constexpr size_t scratch_allowance = 1024;
    const size_t budget = compact_available_bytes();
    if (cache.bytes > budget || scratch_allowance > budget - cache.bytes ||
        bytes > budget - cache.bytes - scratch_allowance) return false;
    try {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        if (mvdb_test_byte_dot_alloc_fail != 0) {
            mvdb_test_byte_dot_alloc_fail = 0;
            throw std::bad_alloc();
        }
#endif
        // Pinned libstdc++13 size construction uses count elements. Check the
        // actual allocation before installing; the old code view stays live.
        std::vector<int32_t> pending(count);
        if (pending.capacity() >
            (budget - cache.bytes - scratch_allowance) / sizeof(int32_t)) return false;
        for (size_t row = 0; row < count; ++row) {
            pending[row] = exact_byte_row_correction_128(cache.byte_codes.data() + row * 128);
        }
        static_assert(noexcept(cache.byte_dot_corrections.swap(pending)),
                      "dot-correction publication must not throw");
        const size_t charge = pending.capacity() * sizeof(int32_t);
        cache.byte_dot_corrections.swap(pending);
        cache.bytes += charge;
        return true;
    } catch (const std::bad_alloc &) {
        return false;
    } catch (const std::length_error &) {
        return false;
    }
}

void Database::CompactWinnerStore::push(const CompactWinner &winner) {
    if (count >= 64 || count >= limit) return;
    stack[count++] = winner;
    std::push_heap(stack, stack + count, [](const CompactWinner &a,
                                            const CompactWinner &b) {
        if (a.distance != b.distance) return a.distance < b.distance;
        return a.pk < b.pk;
    });
}

bool Database::CompactWinnerStore::accepts(const CompactWinner &winner) const {
    if (count < limit) return true;
    if (count == 0) return false;
    const CompactWinner &worst = stack[0];
    if (winner.distance != worst.distance) return winner.distance < worst.distance;
    return winner.pk < worst.pk;
}

void Database::CompactWinnerStore::replace_worst(const CompactWinner &winner) {
    if (count == 0 || !accepts(winner)) return;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    mvdb_counter_add(mvdb_stage1_compact_winner_replacements);
#endif
    std::pop_heap(stack, stack + count, [](const CompactWinner &a,
                                           const CompactWinner &b) {
        if (a.distance != b.distance) return a.distance < b.distance;
        return a.pk < b.pk;
    });
    stack[count - 1] = winner;
    std::push_heap(stack, stack + count, [](const CompactWinner &a,
                                            const CompactWinner &b) {
        if (a.distance != b.distance) return a.distance < b.distance;
        return a.pk < b.pk;
    });
}

void Database::CompactWinnerStore::sort() {
    std::sort_heap(stack, stack + count, [](const CompactWinner &a,
                                            const CompactWinner &b) {
        if (a.distance != b.distance) return a.distance < b.distance;
        return a.pk < b.pk;
    });
}

bool Database::compact_scan_range(const CompactScanContext &context,
                                  size_t begin, size_t end,
                                  CompactWinnerStore &winners, bool &failed) {
    failed = false;
    if (context.cache == nullptr || context.table == nullptr ||
        context.scan_bound == nullptr || begin > end ||
        end > context.candidate_rows) {
        failed = true;
        return false;
    }
    const CompactCache &cache = *context.cache;
    const Table &table = *context.table;
    const std::vector<BoundPredicate> &scan_bound = *context.scan_bound;
    const size_t total_rows = context.total_rows;
    const size_t limit = context.limit;
    const uint32_t *postings = context.scan_index == nullptr
                                   ? nullptr
                                   : context.scan_index->postings.data() +
                                         context.posting_start;
    bool exact_screen_enabled = context.exact_screen_enabled &&
                                context.prepared_data != nullptr;
    const int16_t *byte_query = context.byte_query;
    const double byte_query_error = context.byte_query_error;
    const bool byte_screen_enabled = context.byte_screen_enabled &&
                                     context.byte_query_ready &&
                                     byte_query != nullptr;
    const uint8_t *byte_dot_query = context.byte_dot_query;
    const int32_t byte_dot_norm = context.byte_dot_norm;
    const bool byte_dot_enabled = byte_screen_enabled &&
                                  context.byte_dot_enabled &&
                                  byte_dot_query != nullptr;
    uint32_t byte_cutoff = kExactByteMaximum;
    double exact_cutoff_sq = 0.0;
    double exact_cutoff_worst = 0.0;
    bool exact_cutoff_valid = false;
    float exact_float_cutoff = 0.0f;
    bool exact_float_cutoff_valid = false;
    ExactScreenSelector selector;
    unsigned exact_screen_misses = 0;
    size_t exact_screen_retry_at = 0;
    auto refresh = [&]() {
        const double worst = winners.worst().distance;
        exact_cutoff_valid = exact_screen_cutoff(worst, exact_cutoff_sq);
        exact_cutoff_worst = worst;
        if (byte_screen_enabled) {
            byte_cutoff = exact_byte_cutoff_128(worst, cache.byte_exponent,
                                                cache.byte_error_radius,
                                                byte_query_error);
        }
        exact_float_cutoff_valid =
            exact_cutoff_valid && selector.misses < 16 &&
            exact_float_screen_cutoff(exact_cutoff_sq, cache.vector_dim,
                                      exact_float_cutoff);
    };
    for (size_t candidate = begin; candidate < end; ++candidate) {
#ifdef MVDB_ANN_X86_INTRINSICS
        bool float_checked = false;
        if (byte_screen_enabled && winners.size() == limit &&
            candidate >= exact_screen_retry_at &&
            byte_cutoff < kExactByteMaximum) {
            if (byte_dot_enabled) {
                const ExactByteFloatAdvanceResult advanced =
                    compact_advance_byte_float_128(
                        cache.byte_codes.data(), total_rows, byte_dot_query,
                        cache.byte_dot_corrections.data(), byte_dot_norm,
                        postings, candidate, end, byte_cutoff,
                        context.prepared_kind, selector.misses,
                        exact_screen_misses,
                        cache.vectors.data(), context.exact_query,
                        exact_float_cutoff_valid, exact_float_cutoff);
                candidate = advanced.candidate;
                float_checked = advanced.float_checked;
#ifdef MVDB_STAGE1_TEST_COUNTERS
                if (float_checked) mvdb_counter_add(mvdb_fused_float_checked);
#endif
            } else {
                candidate = compact_advance_byte_128(
                    cache.byte_codes.data(), total_rows, byte_query, postings,
                    candidate, end, byte_cutoff, context.prepared_kind,
                    selector.misses, exact_screen_misses);
            }
            if (candidate >= end) break;
        } else if (!byte_screen_enabled && scan_bound.empty() &&
                   cache.vector_dim == 128 && exact_screen_enabled &&
                   winners.size() == limit && candidate >= exact_screen_retry_at &&
                   exact_float_cutoff_valid && selector.misses < 16 &&
                   ann_simd_available()) {
            candidate = compact_advance_coarse_128(
                cache.vectors.data(), total_rows, context.exact_query, postings,
                candidate, end, exact_float_cutoff, context.prepared_kind,
                selector.misses, exact_screen_misses);
            if (candidate >= end) break;
        }
#endif
#ifdef MVDB_STAGE1_TEST_COUNTERS
        mvdb_counter_add(mvdb_stage1_candidate_rows);
        if (postings == nullptr) mvdb_counter_add(mvdb_stage1_full_scan_rows);
#endif
        size_t row = candidate;
        if (postings != nullptr) {
            if (scan_bound.empty() && candidate + 2 < end) {
                const uint32_t future_row = postings[candidate + 2];
                if (future_row < total_rows) {
                    prefetch_vector_row(cache.vectors.data(), cache.vectors.size(),
                                        cache.vector_dim, future_row);
                }
            }
            row = postings[candidate];
            if (row >= total_rows) {
                failed = true;
                return false;
            }
        }
        bool matches = true;
        for (const BoundPredicate &predicate : scan_bound) {
            if (!compact_filter_match_bound(table, cache, predicate, row)) {
                matches = false;
                break;
            }
        }
        if (!matches) continue;
        const float *base = &cache.vectors[row * cache.vector_dim];
        if (exact_screen_enabled && winners.size() == limit &&
            candidate >= exact_screen_retry_at) {
            const double worst = winners.worst().distance;
            if (!exact_cutoff_valid || exact_cutoff_worst != worst) {
                exact_cutoff_valid = exact_screen_cutoff(worst, exact_cutoff_sq);
                exact_cutoff_worst = worst;
                exact_float_cutoff_valid =
                    exact_cutoff_valid && selector.misses < 16 &&
                    exact_float_screen_cutoff(exact_cutoff_sq, cache.vector_dim,
                                              exact_float_cutoff);
            }
            if (exact_cutoff_valid) {
                double simd_sum = 0.0;
                double lower_bound = 0.0;
                bool coarse_reject = false;
#ifdef MVDB_ANN_X86_INTRINSICS
                if (selector.misses < 16) {
                    if (exact_float_cutoff_valid && !float_checked) {
                        const float sum = ann_l2_sq_float32_avx2(
                            base, context.exact_query, cache.vector_dim);
                        coarse_reject =
                            std::isfinite(sum) && sum > exact_float_cutoff;
                    }
                    if (coarse_reject) selector.misses = 0;
                    else ++selector.misses;
                }
#endif
                if (coarse_reject || exact_screen_lower_bound_prepared(
                                         base, context.exact_query,
                                         context.prepared_data, cache.vector_dim,
                                         simd_sum, lower_bound)) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                    mvdb_counter_add(mvdb_stage2_exact_simd_rows);
                    record_exact_prepared_row(context.prepared_kind);
#endif
                    if (coarse_reject || lower_bound > exact_cutoff_sq) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                        mvdb_counter_add(mvdb_stage2_exact_certified_skips);
                        if (exact_screen_misses == 16) {
                            mvdb_counter_add(mvdb_stage2_exact_screen_recoveries);
                        }
#endif
                        exact_screen_misses = 0;
                        continue;
                    }
#ifdef MVDB_STAGE2_TEST_COUNTERS
                    mvdb_counter_add(mvdb_stage2_exact_scalar_rechecks);
#endif
                }
            }
            if (exact_screen_misses < 16) ++exact_screen_misses;
            if (exact_screen_misses == 16) exact_screen_retry_at = candidate + 65;
        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
        else if (exact_screen_enabled && winners.size() == limit) {
            mvdb_counter_add(mvdb_stage2_exact_screen_backoff_rows);
        }
#endif
        const double sum = exact_l2_sq_authoritative(
            base, context.exact_query, context.prepared_data, cache.vector_dim,
            exact_simd_state_ok());
        const double distance = std::sqrt(sum);
        if (!std::isfinite(distance)) {
            failed = true;
            return false;
        }
        CompactWinner winner;
        winner.distance = distance;
        winner.pk = cache.pks[row];
        winner.row = row;
        if (winners.size() < limit) {
            winners.push(winner);
            if (exact_screen_enabled && winners.size() == limit) refresh();
        } else if (winners.accepts(winner)) {
            winners.replace_worst(winner);
            if (exact_screen_enabled) refresh();
        }
    }
    return true;
}

bool Database::parallel_cpu_ready() const {
#ifdef MVDB_STAGE1_TEST_COUNTERS
    if (mvdb_test_parallel_mode < 0) return false;
#endif
    std::unique_lock<std::mutex> lock(scan_mutex_);
    if (!scan_resources_.initialized) {
        ScanResourceSnapshot snapshot;
        snapshot.initialized = true;
#ifdef MVDB_STAGE1_TEST_COUNTERS
        __atomic_fetch_add(&mvdb_test_parallel_resource_reads, 1,
                           __ATOMIC_RELAXED);
#endif
        cpu_set_t set;
        CPU_ZERO(&set);
        if (::sched_getaffinity(0, sizeof(set), &set) == 0) {
            snapshot.affinity_cpus = CPU_COUNT(&set);
            std::FILE *file = std::fopen("/sys/fs/cgroup/cpu.max", "r");
            if (file != nullptr) {
                char line[128] = {};
                if (std::fgets(line, sizeof(line), file) != nullptr) {
                    char *p = line;
                    while (*p == ' ' || *p == '\t') ++p;
                    bool max_quota = false;
                    long long quota_value = 0;
                    char *end = nullptr;
                    if (std::strncmp(p, "max", 3) == 0) {
                        max_quota = true;
                        p += 3;
                        if (*p != ' ' && *p != '\t' && *p != '\0' &&
                            *p != '\n') {
                            p = nullptr;
                        }
                    } else {
                        errno = 0;
                        quota_value = std::strtoll(p, &end, 10);
                        if (end == p || errno == ERANGE ||
                            (*end != ' ' && *end != '\t' && *end != '\0' &&
                             *end != '\n')) {
                            p = nullptr;
                        } else {
                            p = end;
                        }
                    }
                    if (p != nullptr) {
                        while (*p == ' ' || *p == '\t') ++p;
                        errno = 0;
                        const long long period = std::strtoll(p, &end, 10);
                        if (end != p && errno != ERANGE && period > 0) {
                            char *tail = end;
                            while (*tail == ' ' || *tail == '\t' ||
                                   *tail == '\n' || *tail == '\r') {
                                ++tail;
                            }
                            if (*tail == '\0') {
                                snapshot.quota_known = true;
                                snapshot.period = period;
                                if (max_quota) {
                                    snapshot.base_eligible =
                                        snapshot.affinity_cpus >= 2;
                                } else if (quota_value > 0 &&
                                           quota_value / period >= 2) {
                                    snapshot.quota = quota_value;
                                    snapshot.base_eligible =
                                        snapshot.affinity_cpus >= 2;
                                }
                            }
                        }
                    }
                }
                std::fclose(file);
            }
        }
        scan_resources_ = snapshot;
    }
    const bool base_eligible = scan_resources_.base_eligible;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    if (mvdb_test_parallel_mode > 0) return true;
#endif
    return base_eligible;
}

void Database::reset_scan_resources() {
    std::lock_guard<std::mutex> lock(scan_mutex_);
    scan_resources_ = ScanResourceSnapshot{};
}

#ifdef MVDB_STAGE1_TEST_COUNTERS
bool Database::test_parallel_resource_initialized() const {
    std::lock_guard<std::mutex> lock(scan_mutex_);
    return scan_resources_.initialized;
}
#endif

void *Database::scan_worker_entry(void *self) {
    static_cast<Database *>(self)->scan_worker_loop();
    return nullptr;
}

namespace {

bool configure_worker_fp() noexcept {
    if (std::fesetround(FE_TONEAREST) != 0) return false;
#if defined(MVDB_ANN_X86_INTRINSICS)
    unsigned csr = _mm_getcsr();
    csr &= ~0x8040u;  // clear FTZ and DAZ
    csr |= 0x1F80u;   // mask all SSE exceptions
    _mm_setcsr(csr);
    unsigned short control = 0;
    __asm__ volatile("fnstcw %0" : "=m"(control));
    control = static_cast<unsigned short>((control & ~0x3fu) | 0x3fu);
    __asm__ volatile("fldcw %0" : : "m"(control));
#else
    return false;  // unknown architecture: conservative serial fallback
#endif
    return exact_simd_state_ok() && exact_byte_state_ok();
}

}  // namespace

void Database::scan_worker_loop() {
    const bool fp_ok = configure_worker_fp();
    {
        std::unique_lock<std::mutex> lock(scan_mutex_);
        scan_thread_ready_ = true;
        scan_thread_fp_ok_ = fp_ok;
        scan_cv_.notify_all();
    }
    for (;;) {
        ScanTask *task = nullptr;
        {
            std::unique_lock<std::mutex> lock(scan_mutex_);
            scan_cv_.wait(lock, [&]() {
                return scan_thread_stop_ || scan_task_ != nullptr;
            });
            if (scan_thread_stop_) break;
            task = scan_task_;
        }
        try {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            if (mvdb_test_parallel_task_throw != 0) {
                mvdb_test_parallel_task_throw = 0;
                throw std::runtime_error("injected scan worker failure");
            }
#endif
            bool range_failed = false;
            const bool range_ok = compact_scan_range(
                *task->context, task->begin, task->end, *task->winners,
                range_failed);
            task->failed = !range_ok || range_failed;
        } catch (...) {
            task->failed = true;
            task->error = std::current_exception();
        }
        {
            std::unique_lock<std::mutex> lock(scan_mutex_);
            task->done = true;
            scan_task_ = nullptr;
            scan_cv_.notify_all();
        }
    }
}

bool Database::start_scan_worker() {
#ifdef MVDB_STAGE1_TEST_COUNTERS
    if (mvdb_test_parallel_start_fail != 0) return false;
#endif
    if (scan_thread_started_) return scan_thread_fp_ok_;
    pthread_attr_t attr;
    if (pthread_attr_init(&attr) != 0) return false;
    bool created = false;
    if (pthread_attr_setstacksize(&attr, 256U * 1024U) == 0) {
        created = pthread_create(&scan_thread_, &attr, scan_worker_entry,
                                 this) == 0;
    }
    pthread_attr_destroy(&attr);
    if (!created) return false;
    scan_thread_started_ = true;
    {
        std::unique_lock<std::mutex> lock(scan_mutex_);
        scan_cv_.wait(lock, [&]() { return scan_thread_ready_; });
    }
    if (!scan_thread_fp_ok_) {
        stop_scan_worker();
        return false;
    }
    return true;
}

void Database::wait_scan_task() {
    std::unique_lock<std::mutex> lock(scan_mutex_);
    scan_cv_.wait(lock, [&]() { return scan_task_ == nullptr; });
}

void Database::stop_scan_worker() {
    if (!scan_thread_started_) return;
    {
        std::unique_lock<std::mutex> lock(scan_mutex_);
        scan_thread_stop_ = true;
        scan_cv_.notify_all();
    }
    pthread_join(scan_thread_, nullptr);
    scan_thread_started_ = false;
    scan_thread_ready_ = false;
    scan_thread_fp_ok_ = false;
    scan_thread_stop_ = false;
}

bool Database::compact_parallel_topk(const SelectPlan &plan, Table &table,
                                     size_t limit,
                                     const CompactScanContext &context,
                                     ExecResult &result) {
    if (limit == 0 || limit > 64 || context.candidate_rows < 4096 ||
        !exact_simd_state_ok() || !parallel_cpu_ready() ||
        !start_scan_worker()) {
        return false;
    }
    CompactWinnerStore main_winners;
    CompactWinnerStore worker_winners;
    main_winners.limit = limit;
    worker_winners.limit = limit;
    const size_t split = context.candidate_rows / 2;
    ScanTask task;
    task.context = &context;
    task.begin = split;
    task.end = context.candidate_rows;
    task.winners = &worker_winners;
    struct WaitGuard {
        Database *database;
        ~WaitGuard() { database->wait_scan_task(); }
    } guard{this};
    {
        std::unique_lock<std::mutex> lock(scan_mutex_);
        if (scan_thread_stop_ || !scan_thread_fp_ok_) return false;
        scan_task_ = &task;
        scan_cv_.notify_one();
    }
    bool main_failed = false;
    const bool main_ok = compact_scan_range(context, 0, split, main_winners,
                                             main_failed);
    wait_scan_task();
    if (!main_ok || main_failed || !task.done || task.failed || task.error) {
        return false;
    }
#ifdef MVDB_STAGE1_TEST_COUNTERS
    __atomic_fetch_add(&mvdb_test_parallel_queries, 1, __ATOMIC_RELAXED);
    __atomic_fetch_add(&mvdb_test_parallel_main_rows, split, __ATOMIC_RELAXED);
    __atomic_fetch_add(&mvdb_test_parallel_worker_rows,
                       context.candidate_rows - split, __ATOMIC_RELAXED);
#endif
    std::vector<CompactWinner> merged;
    merged.reserve(main_winners.size() + worker_winners.size());
    for (size_t i = 0; i < main_winners.size(); ++i) {
        merged.push_back(main_winners.stack[i]);
    }
    for (size_t i = 0; i < worker_winners.size(); ++i) {
        merged.push_back(worker_winners.stack[i]);
    }
    std::sort(merged.begin(), merged.end(),
              [](const CompactWinner &a, const CompactWinner &b) {
                  if (a.distance != b.distance) return a.distance < b.distance;
                  return a.pk < b.pk;
              });
    if (merged.size() > limit) merged.resize(limit);
    std::vector<std::vector<OutValue>> selected;
    selected.reserve(merged.size());
    for (const CompactWinner &winner : merged) {
        bool fallback = false;
        std::vector<OutValue> projected = compact_materialize(
            plan, table, *context.cache, winner.row, fallback,
            plan.order[0].output_index, winner.distance);
        if (fallback) return false;
        selected.push_back(std::move(projected));
    }
    result.rows = std::move(selected);
    compact_note_exact_rows(table, context.candidate_rows);
#ifdef MVDB_STAGE1_TEST_COUNTERS
    mvdb_counter_add(mvdb_stage8_compact_topk_successes);
#endif
    return true;
}

bool Database::compact_try_topk(const SelectPlan &plan, Table &table,
                                size_t limit, bool allow_ann,
                                ExecResult &result) {
    if (tx_active_ || compact_building_ || plan.order.empty()) return false;
    if (!compact_filter_supported(table, plan.condition)) return false;
    const SelectPlan::Order &order = plan.order[0];
    if (!order.from_output || order.output_index >= plan.outputs.size() ||
        !plan.outputs[order.output_index].distance) {
        return false;
    }
    const SelectPlan::Output &distance_output =
        plan.outputs[order.output_index];
    const uint32_t vector_column = distance_output.column;
    if (vector_column >= table.columns.size() ||
        table.columns[vector_column].type != ColumnType::Vector) {
        return false;
    }
    std::vector<uint32_t> required_scalars;
    for (const ResolvedCondition &condition : plan.condition) {
        if (condition.column == table.pk_index) continue;
        if (condition.column >= table.columns.size()) return false;
        const ColumnDef &column = table.columns[condition.column];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        required_scalars.push_back(condition.column);
    }
    std::sort(required_scalars.begin(), required_scalars.end());
    required_scalars.erase(
        std::unique(required_scalars.begin(), required_scalars.end()),
        required_scalars.end());
    auto cache_has = [&](uint32_t column_id) {
        for (const CompactScalarColumn &scalar : compact_cache_.scalars) {
            if (scalar.column == column_id) return true;
        }
        return false;
    };
    auto cache_has_required = [&]() {
        for (uint32_t column_id : required_scalars) {
            if (!cache_has(column_id)) return false;
        }
        return true;
    };
    auto negative_matches = [&](const std::vector<uint32_t> &target) {
        return compact_negative_matches(table, vector_column, target);
    };
    // Churn-active tables delay the first compact build and, independently,
    // the first IVF build.  Queries below the TopK threshold return false so
    // the unchanged exact/borrowed-row lane serves them.  A table that never
    // published a compact view is not churn-active and keeps immediate
    // first-use builds.
    bool allow_ann_now = allow_ann;
    if (compact_query_delayed(table, allow_ann, allow_ann_now)) {
        return false;
    }
    compact_activate_table(table);

    if (compact_cache_.valid &&
        compact_cache_.table_id == table.id &&
        compact_cache_.vector_column == vector_column) {
        if (!cache_has_required()) {
            std::vector<uint32_t> target = required_scalars;
            for (const CompactScalarColumn &scalar : compact_cache_.scalars) {
                target.push_back(scalar.column);
            }
            std::sort(target.begin(), target.end());
            target.erase(std::unique(target.begin(), target.end()),
                         target.end());
            if (negative_matches(target)) return false;
            if (compact_postscan_backoff_matches(table, vector_column, target)) return false;
            std::vector<uint32_t> missing;
            for (uint32_t column_id : target) {
                if (!cache_has(column_id)) missing.push_back(column_id);
            }
            if (!compact_extend(table, missing, target)) return false;
        }
    } else {
        std::vector<uint32_t> target = required_scalars;
        if (negative_matches(target)) return false;
        if (compact_postscan_backoff_matches(table, vector_column, target)) return false;
        const size_t N = table.live.size();
        if (table.compact_cooling) {
            const uint64_t threshold = static_cast<uint64_t>(N) * kCompactRebuildScanFactor;
            if (table.exact_rows_since_compact + N < threshold) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
                ++mvdb_stage8_topk_delayed;
#endif
                return false;
            }
        }
        if (compact_cache_.valid) {
            compact_stash_active();
        }
        if (!compact_build(table, vector_column, target)) return false;
    }
    const CompactCache &cache = compact_cache_;
    if (!cache.valid || cache.table_id != table.id ||
        cache.vector_column != vector_column ||
        cache.vector_dim != table.columns[vector_column].parameter ||
        cache.pks.size() != cache.offsets.size() ||
        cache.pks.size() != table.live.size() ||
        cache.vectors.size() != cache.pks.size() * cache.vector_dim) {
        compact_clear_data();
        return false;
    }
    for (const CompactScalarColumn &scalar : cache.scalars) {
        if ((scalar.type == ColumnType::BigInt &&
             scalar.integers.size() != cache.pks.size()) ||
            (scalar.type == ColumnType::Varchar &&
             scalar.texts.size() != cache.pks.size())) {
            compact_clear_data();
            return false;
        }
    }
    // Publication validates the complete equality invariant once.  Queries
    // may therefore use O(1) shape checks only; a missing/cleared flag means
    // the sidecar has not been certified for this view shape, so fall back
    // instead of doing an O(all key rows) scan on the hot path.
    if (!cache.equality_validated) {
        compact_clear_data();
        return false;
    }
    for (const CompactEqualityIndex &index : cache.equality) {
        bool has_scalar = false;
        for (const CompactScalarColumn &scalar : cache.scalars) {
            if (scalar.column == index.column && scalar.type == index.type) {
                has_scalar = true;
                break;
            }
        }
        const size_t groups = index.type == ColumnType::BigInt
                                  ? index.integer_keys.size()
                                  : index.text_key_rows.size();
        if (!has_scalar || index.buckets.empty() ||
            (index.buckets.size() & (index.buckets.size() - 1)) != 0 ||
            index.group_offsets.size() != groups + 1 ||
            index.group_offsets.empty() ||
            index.group_offsets.front() != 0 ||
            index.group_offsets.back() != index.postings.size() ||
            index.postings.size() != cache.pks.size()) {
            compact_clear_data();
            return false;
        }
    }
    if (!cache_has_required()) return false;
    std::vector<BoundPredicate> bound;
    try {
        if (!compact_bind_predicates(table, cache, plan.condition, bound)) {
            return false;
        }
    } catch (const std::bad_alloc &) {
        // Query-local binding is an optimization only; allocation failure
        // falls back to the unchanged exact scan.
        return false;
    }
    struct Winner {
        double distance = 0.0;
        int64_t pk = 0;
        size_t row = 0;
    };
    struct WinnerLess {
        bool operator()(const Winner &a, const Winner &b) const {
            if (a.distance != b.distance) return a.distance < b.distance;
            return a.pk < b.pk;
        }
    };
    if (limit == 0) {
        result.rows.clear();
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage8_compact_topk_successes;
#endif
        return true;
    }
    // A conjunction can start from the shortest available equality posting
    // bucket.  Every other predicate is still evaluated before distance and
    // heap admission, so ranges, contradictory equalities and Unicode
    // comparisons keep their original semantics.  An absent dictionary value
    // makes the whole AND empty without scanning rows.
    const CompactEqualityIndex *eq_index = nullptr;
    uint32_t eq_group = 0;
    size_t eq_count = 0;
    // Original resolved-condition index of the ONE equality predicate whose
    // verified posting bucket generated the candidate span.  After selection
    // the exact and ANN scans receive a residual vector with exactly that
    // bound entry removed once; duplicate same-column equalities and every
    // other predicate retain their original order and semantics.
    size_t eq_condition_index = bound.size();
    for (const BoundPredicate &predicate : bound) {
        const ResolvedCondition &condition = *predicate.condition;
        if (condition.op != CompareOp::Eq ||
            condition.column == table.pk_index ||
            predicate.scalar == nullptr ||
            condition.column >= table.columns.size()) {
            continue;
        }
        const ColumnDef &column = table.columns[condition.column];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            continue;
        }
        const CompactEqualityIndex *index = compact_equality(condition.column);
        if (index == nullptr) continue;
        const CompactScalarColumn *scalar = predicate.scalar;
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_eq_lookups;
#endif
        uint32_t group = 0;
        bool found = false;
        if (column.type == ColumnType::BigInt) {
            found = index->lookup_int(condition.literal.integer, group);
        } else {
            found = index->lookup_text(condition.literal.text, *scalar,
                                       group);
        }
        if (!found) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_eq_absent;
#endif
            result.rows.clear();
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_compact_topk_successes;
#endif
            return true;
        }
        const size_t rows = index->group_size(group);
        if (rows == 0) {
            // A present dictionary key with no posting is an internal
            // invariant failure, not an empty SQL result.  Fall back to the
            // exact scan after atomically dropping the bad view.
            compact_clear_data();
            return false;
        }
        if (eq_index == nullptr || rows < eq_count) {
            eq_index = index;
            eq_group = group;
            eq_count = rows;
            eq_condition_index = predicate.original_index;
        }
    }
    // The equality dictionary also has strictly ordered, distinct group keys
    // and contiguous postings per group (certified at publication). A range
    // can therefore borrow an existing posting span without a new index or a
    // query-sized row array. Prefer it only for small filter results, where
    // avoiding the full scalar scan outweighs potentially scattered vectors.
    const size_t total_rows = cache.pks.size();
    const CompactEqualityIndex *scan_index = eq_index;
    size_t candidate_rows = eq_index == nullptr ? total_rows : eq_count;
    size_t posting_start =
        eq_index == nullptr ? 0 : eq_index->group_offsets[eq_group];
    size_t posting_condition_index = eq_condition_index;
    bool range_selected = false;
    for (const BoundPredicate &predicate : bound) {
        const ResolvedCondition &condition = *predicate.condition;
        if (predicate.scalar == nullptr ||
            (condition.op != CompareOp::Lt && condition.op != CompareOp::Le &&
             condition.op != CompareOp::Gt && condition.op != CompareOp::Ge)) {
            continue;
        }
        size_t first = 0;
        size_t rows = 0;
        const CompactEqualityIndex *index =
            compact_range_span(predicate, bound, first, rows);
        if (index == nullptr) continue;
        if (rows == 0) {
            result.rows.clear();
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage8_compact_topk_successes;
#endif
            return true;
        }
        if (rows <= total_rows / 4 && rows < candidate_rows) {
            scan_index = index;
            candidate_rows = rows;
            posting_start = first;
            posting_condition_index = predicate.original_index;
            range_selected = true;
        }
    }
    // Materialize the residual slice ONCE, removing only predicates proved by
    // the chosen span: one equality, or every range on the selected column.
    // Other columns and non-range predicates remain. A full scan keeps every
    // original condition.  Allocation failure abandons only the optimization;
    // the outer exact scan still evaluates the unchanged plan conditions.
    std::vector<BoundPredicate> residual;
    if (scan_index != nullptr) {
        if (bound.empty()) return false;
        try {
            residual.reserve(bound.size() - 1);
            for (const BoundPredicate &predicate : bound) {
                if (predicate.original_index == posting_condition_index) continue;
                const ResolvedCondition &condition = *predicate.condition;
                if (range_selected && condition.column == scan_index->column &&
                    (condition.op == CompareOp::Lt || condition.op == CompareOp::Le ||
                     condition.op == CompareOp::Gt || condition.op == CompareOp::Ge)) {
                    continue;
                }
                residual.push_back(predicate);
            }
        } catch (const std::bad_alloc &) {
            return false;
        }
    }
    const std::vector<BoundPredicate> &scan_bound =
        scan_index == nullptr ? bound : residual;
    // An equality bucket is already the complete candidate set. Its ANN
    // route does not prune clusters: it scans this same set into a 6*K
    // shortlist and reranks it. For the float-screen/small-heap shape, reuse
    // the exact scanner directly and avoid training an unused global IVF.
    // Narrow buckets retain the existing policy at all dimensions/LIMITs.
    const size_t exact_eq_limit =
        std::max<size_t>(1500, total_rows / 4);
    // A multi-group range span is consumed completely by the exact scanner;
    // it must never be passed to ANN as if it were a single equality group.
    if (!range_selected && allow_ann_now && total_rows >= 1024 &&
        (eq_index == nullptr || (eq_count > exact_eq_limit &&
            !(limit <= 64 && cache.vector_dim >= 32 &&
              cache.vector_dim <= 4096))) &&
        ann_matching_index(table, vector_column)) {
        // eq_index is borrowed from cache.equality.  The ANN path may build or
        // discard IVF and record a negative memo, but never mutates equality
        // storage, so the caller's selected bucket remains valid for the exact
        // fallback below.  The exact fallback iterates the same residual.
        if (ann_try_topk(plan, table, cache, scan_bound,
                         eq_index, eq_group, limit, result)) {
            return true;
        }
    }
    // Small LIMIT shapes keep the winner heap in fixed stack storage: the
    // comparator, PK tie-break, push/pop/admission order and final sorted order
    // are identical to the bounded priority queue below.  Larger LIMIT keeps
    // the existing dynamically bounded heap path.
    struct WinnerStore {
        size_t limit = 0;
        Winner stack[64];
        size_t stack_count = 0;
        std::priority_queue<Winner, std::vector<Winner>, WinnerLess> heap;

        bool small() const { return limit <= 64; }
        size_t size() const { return small() ? stack_count : heap.size(); }
        const Winner &worst() const {
            return small() ? static_cast<const Winner &>(stack[0])
                           : heap.top();
        }
        void push(const Winner &winner) {
            if (small()) {
                // The caller only pushes while size() < limit <= 64.
                stack[stack_count++] = winner;
                std::push_heap(stack, stack + stack_count, WinnerLess{});
            } else {
                heap.push(winner);
            }
        }
        void replace_worst(const Winner &winner) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_compact_winner_replacements;
#endif
            if (small()) {
                std::pop_heap(stack, stack + stack_count, WinnerLess{});
                stack[stack_count - 1] = winner;
                std::push_heap(stack, stack + stack_count, WinnerLess{});
            } else {
                heap.pop();
                heap.push(winner);
            }
        }
        void sort_small() {
            std::sort_heap(stack, stack + stack_count, WinnerLess{});
        }
    };
    WinnerStore winners;
    winners.limit = limit;
    const bool exact_simd_ok = exact_simd_state_ok();
    const bool exact_screen_enabled =
        cache.vector_dim >= 8 && cache.vector_dim <= 65536 && exact_simd_ok;
    const float *exact_query = distance_output.query.data();
    // Sparse/large-K shapes retain the existing path. This optional code
    // matrix belongs to the cache; the encoded query is bounded stack data.
    int16_t byte_query[kExactByteDimension];
    double byte_query_error = 0.0;
    const bool byte_screen_enabled = exact_simd_ok && cache.vector_dim == 128 &&
        scan_bound.empty() && candidate_rows >= 2048 && limit <= 64 &&
        compact_prepare_byte_codes() &&
        exact_byte_encode_128(exact_query, cache.byte_exponent,
                              byte_query, byte_query_error);
    uint8_t byte_dot_query[kExactByteDimension];
    int32_t byte_dot_norm = 0;
    const bool byte_dot_enabled = byte_screen_enabled && compact_prepare_byte_dot();
    if (byte_dot_enabled) {
        byte_dot_norm = exact_byte_prepare_dot_query_128(byte_query, byte_dot_query);
    }
    ExactPreparedQuery prepared_exact_query;
    if (exact_screen_enabled) {
        exact_prepare_query(exact_query, cache.vector_dim, prepared_exact_query);
    }
    if (candidate_rows >= 4096 && limit > 0 && limit <= 64) {
        CompactScanContext context;
        context.table = &table;
        context.cache = &cache;
        context.scan_bound = &scan_bound;
        context.scan_index = scan_index;
        context.posting_start = posting_start;
        context.candidate_rows = candidate_rows;
        context.total_rows = total_rows;
        context.limit = limit;
        context.byte_screen_enabled = byte_screen_enabled;
        context.byte_query_ready = byte_screen_enabled;
        context.byte_query = byte_query;
        context.byte_query_error = byte_query_error;
        context.byte_dot_enabled = byte_dot_enabled;
        context.byte_dot_query = byte_dot_query;
        context.byte_dot_norm = byte_dot_norm;
        context.exact_screen_enabled = exact_screen_enabled;
        context.prepared_data = prepared_exact_query.data;
        context.prepared_kind = prepared_exact_query.kind;
        context.exact_query = exact_query;
        if (compact_parallel_topk(plan, table, limit, context, result)) {
            return true;
        }
    }
    uint32_t byte_cutoff = kExactByteMaximum;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    if (byte_screen_enabled) ++mvdb_byte_screen_queries;
    if (byte_dot_enabled) ++mvdb_byte_dot_queries;
#endif

    double exact_cutoff_sq = 0.0;
    double exact_cutoff_worst = 0.0;
    bool exact_cutoff_valid = false;
    float exact_float_cutoff = 0.0f;
    bool exact_float_cutoff_valid = false;
    // Materialize the immutable query once for this enabled exact scan.  A
    // failed heap allocation leaves data null and the scan falls back to the
    // unchanged f32/f32 kernel per row; it never disables the whole screen and
    // never changes SQL error semantics.
    ExactScreenSelector exact_screen_selector;
    // If screening repeatedly fails to save an ordered distance, temporarily
    // do that distance directly. Periodic probes restore screening when the
    // distribution changes; this controls work only, never row eligibility.
    unsigned exact_screen_misses = 0;
    size_t exact_screen_retry_at = 0;
    auto refresh_exact_cutoffs = [&]() {
        const double worst = winners.worst().distance;
        exact_cutoff_valid = exact_screen_cutoff(worst, exact_cutoff_sq);
        exact_cutoff_worst = worst;
        if (byte_screen_enabled) {
            byte_cutoff = exact_byte_cutoff_128(worst, cache.byte_exponent,
                                               cache.byte_error_radius,
                                               byte_query_error);
        }
        exact_float_cutoff_valid =
            exact_cutoff_valid && exact_screen_selector.misses < 16 &&
            exact_float_screen_cutoff(exact_cutoff_sq, cache.vector_dim,
                                      exact_float_cutoff);
    };
    // The O(1) cardinality checks above bind this built view to the current
    // table state. Every visibility mutation/lifecycle invalidates the view
    // before changing table.live, explicit transactions bypass it, and this
    // synchronous scan cannot interleave with a write. Per-row offset
    // revalidation would therefore be redundant.
    for (size_t candidate = 0; candidate < candidate_rows; ++candidate) {
#ifdef MVDB_ANN_X86_INTRINSICS
        bool float_checked = false;
        if (byte_screen_enabled && winners.size() == limit &&
            candidate >= exact_screen_retry_at && byte_cutoff < kExactByteMaximum) {
            const uint32_t *postings = scan_index == nullptr
                ? nullptr : scan_index->postings.data() + posting_start;
            if (byte_dot_enabled) {
                const ExactByteFloatAdvanceResult advanced = compact_advance_byte_float_128(
                    cache.byte_codes.data(), total_rows, byte_dot_query,
                    cache.byte_dot_corrections.data(), byte_dot_norm, postings,
                    candidate, candidate_rows, byte_cutoff, prepared_exact_query.kind,
                    exact_screen_selector.misses, exact_screen_misses,
                    cache.vectors.data(), exact_query,
                    exact_float_cutoff_valid, exact_float_cutoff);
                candidate = advanced.candidate;
                float_checked = advanced.float_checked;
#ifdef MVDB_STAGE1_TEST_COUNTERS
                if (float_checked) ++mvdb_fused_float_checked;
#endif
            } else {
                candidate = compact_advance_byte_128(
                    cache.byte_codes.data(), total_rows, byte_query, postings,
                    candidate, candidate_rows, byte_cutoff, prepared_exact_query.kind,
                    exact_screen_selector.misses, exact_screen_misses);
            }
            if (candidate >= candidate_rows) break;
        } else if (!byte_screen_enabled && scan_bound.empty() && cache.vector_dim == 128 &&
            exact_screen_enabled && winners.size() == limit &&
            candidate >= exact_screen_retry_at && exact_float_cutoff_valid &&
            exact_screen_selector.misses < 16 && ann_simd_available()) {
            candidate = compact_advance_coarse_128(
                cache.vectors.data(), total_rows, exact_query,
                scan_index == nullptr
                    ? nullptr
                    : scan_index->postings.data() + posting_start,
                candidate, candidate_rows, exact_float_cutoff,
                prepared_exact_query.kind, exact_screen_selector.misses,
                exact_screen_misses);
            if (candidate >= candidate_rows) break;
        }
#endif
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_candidate_rows;
        if (scan_index == nullptr) ++mvdb_stage1_full_scan_rows;
#endif
        size_t row = candidate;
        if (scan_index != nullptr) {
            if (scan_bound.empty() && candidate + 2 < candidate_rows) {
                const uint32_t future_row =
                    scan_index->postings[posting_start + candidate + 2];
                if (future_row < total_rows) {
                    prefetch_vector_row(cache.vectors.data(),
                                        cache.vectors.size(),
                                        cache.vector_dim, future_row);
                }
            }
            row = scan_index->postings[posting_start + candidate];
            if (row >= total_rows) {
                compact_clear_data();
                return false;
            }
        }
        bool matches = true;
        for (const BoundPredicate &predicate : scan_bound) {
            if (!compact_filter_match_bound(table, cache, predicate, row)) {
                matches = false;
                break;
            }
        }
        if (!matches) continue;
        const float *base = &cache.vectors[row * cache.vector_dim];
        if (exact_screen_enabled && winners.size() == limit &&
            candidate >= exact_screen_retry_at) {
            const double worst = winners.worst().distance;
            if (!exact_cutoff_valid || exact_cutoff_worst != worst) {
                exact_cutoff_valid =
                    exact_screen_cutoff(worst, exact_cutoff_sq);
                exact_cutoff_worst = worst;
                exact_float_cutoff_valid = exact_cutoff_valid &&
                    exact_screen_selector.misses < 16 &&
                    exact_float_screen_cutoff(exact_cutoff_sq, cache.vector_dim,
                                               exact_float_cutoff);
            }
            if (exact_cutoff_valid) {
                double simd_sum = 0.0;
                double lower_bound = 0.0;
                bool coarse_reject = false;
#ifdef MVDB_ANN_X86_INTRINSICS
                if (exact_screen_selector.misses < 16) {
                    if (exact_float_cutoff_valid && !float_checked) {
                        const float sum = ann_l2_sq_float32_avx2(
                            base, exact_query, cache.vector_dim);
                        coarse_reject = std::isfinite(sum) && sum > exact_float_cutoff;
                    }
                    if (coarse_reject) exact_screen_selector.misses = 0;
                    else ++exact_screen_selector.misses;
                }
#endif
                if (coarse_reject || exact_screen_lower_bound_prepared(
                        base, exact_query, prepared_exact_query.data,
                        cache.vector_dim, simd_sum, lower_bound)) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                    ++mvdb_stage2_exact_simd_rows;
                    record_exact_prepared_row(prepared_exact_query.kind);
#endif
                    if (coarse_reject || lower_bound > exact_cutoff_sq) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                        ++mvdb_stage2_exact_certified_skips;
                        if (exact_screen_misses == 16)
                            ++mvdb_stage2_exact_screen_recoveries;
#endif
                        exact_screen_misses = 0;
                        continue;
                    }
#ifdef MVDB_STAGE2_TEST_COUNTERS
                    ++mvdb_stage2_exact_scalar_rechecks;
#endif
                }
            }
            if (exact_screen_misses < 16) ++exact_screen_misses;
            if (exact_screen_misses == 16) {
                // Compact candidate count is bounded by the cache budget.
                // Try again after at most 64 candidate positions, even if
                // the current near-tie/winner-heavy run lasts much longer.
                exact_screen_retry_at = candidate + 65;
            }
        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
        else if (exact_screen_enabled && winners.size() == limit) {
            ++mvdb_stage2_exact_screen_backoff_rows;
        }
#endif
        const double sum = exact_l2_sq_authoritative(
            base, exact_query, prepared_exact_query.data, cache.vector_dim,
            exact_simd_ok);
        double distance = std::sqrt(sum);
        if (!std::isfinite(distance)) {
            fail("value_out_of_range", "distance is not a finite number");
        }
        Winner winner;
        winner.distance = distance;
        winner.pk = cache.pks[row];
        winner.row = row;
        if (winners.size() < limit) {
            winners.push(winner);
            if (exact_screen_enabled && winners.size() == limit) {
                refresh_exact_cutoffs();
            }
        } else if (WinnerLess{}(winner, winners.worst())) {
            winners.replace_worst(winner);
            if (exact_screen_enabled) {
                refresh_exact_cutoffs();
            }
        }
    }
    compact_note_exact_rows(table, candidate_rows);
    std::vector<std::vector<OutValue>> selected;
    selected.reserve(winners.size());
    auto project_winner = [&](const Winner &winner) -> bool {
        bool fallback = false;
        std::vector<OutValue> projected =
            compact_materialize(plan, table, cache, winner.row, fallback,
                                plan.order[0].output_index,
                                winner.distance);
        if (fallback) {
            compact_clear_data();
            return false;
        }
        selected.push_back(std::move(projected));
        return true;
    };
    if (winners.small()) {
        winners.sort_small();
        for (size_t i = 0; i < winners.stack_count; ++i) {
            if (!project_winner(winners.stack[i])) return false;
        }
    } else {
        std::vector<Winner> sorted;
        sorted.reserve(winners.heap.size());
        while (!winners.heap.empty()) {
            sorted.push_back(winners.heap.top());
            winners.heap.pop();
        }
        std::sort(sorted.begin(), sorted.end(), WinnerLess{});
        for (const Winner &winner : sorted) {
            if (!project_winner(winner)) return false;
        }
    }
    result.rows = std::move(selected);
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ++mvdb_stage8_compact_topk_successes;
#endif
    return true;
}

namespace {

int compare_out_values(const OutValue &a, const OutValue &b) {
    auto numeric = [](const OutValue &value, double &out) {
        if (value.kind == OutValue::Kind::Integer) {
            out = static_cast<double>(value.integer);
            return true;
        }
        if (value.kind == OutValue::Kind::Float) {
            out = static_cast<double>(value.number);
            return true;
        }
        if (value.kind == OutValue::Kind::Double) {
            out = value.real;
            return true;
        }
        return false;
    };
    if (a.kind == OutValue::Kind::String || b.kind == OutValue::Kind::String) {
        if (a.kind != OutValue::Kind::String || b.kind != OutValue::Kind::String) {
            fail("type_mismatch", "cannot compare string and non-string values");
        }
        return compare_utf8(a.text, b.text);
    }
    if (a.kind == OutValue::Kind::Vector || b.kind == OutValue::Kind::Vector) {
        fail("unsupported_sql", "VECTOR values cannot be ordered");
    }
    if (a.kind == OutValue::Kind::Integer &&
        b.kind == OutValue::Kind::Integer) {
        if (a.integer < b.integer) return -1;
        if (a.integer > b.integer) return 1;
        return 0;
    }
    double av = 0.0;
    double bv = 0.0;
    if (!numeric(a, av) || !numeric(b, bv)) {
        fail("type_mismatch", "cannot compare values");
    }
    if (av < bv) return -1;
    if (av > bv) return 1;
    return 0;
}

}  // namespace

ExecResult Database::execute_select(const SelectStmt &stmt,
                                    const std::string &search_mode) {
    SelectPlan plan = build_select_plan(stmt, search_mode);
    // The selected plan owns a stable table identity; the mutable reference is
    // only used for bounded runtime query/churn bookkeeping.
    Table &table = table_by_id(plan.table->id);
    ExecResult result;
    result.has_columns = true;
    result.columns = plan.columns;

    struct Candidate {
        int64_t pk = 0;
        std::vector<OutValue> out;
        std::vector<OutValue> keys;
    };
    auto compare_candidates = [&plan](const Candidate &a, const Candidate &b) {
        for (size_t i = 0; i < plan.order.size(); ++i) {
            const SelectPlan::Order &order = plan.order[i];
            const OutValue &av = order.from_output ? a.out[order.output_index]
                                                   : a.keys[i];
            const OutValue &bv = order.from_output ? b.out[order.output_index]
                                                   : b.keys[i];
            int cmp = compare_out_values(av, bv);
            if (order.descending) cmp = -cmp;
            if (cmp != 0) return cmp;
        }
        if (a.pk < b.pk) return -1;
        if (a.pk > b.pk) return 1;
        return 0;
    };
    struct Better {
        decltype(compare_candidates) *comparator;
        bool operator()(const Candidate &a, const Candidate &b) const {
            return (*comparator)(a, b) < 0;
        }
    };

    if (plan.has_limit && plan.limit == 0) return result;

    for (const ResolvedCondition &cond : plan.condition) {
        if (cond.column == table.pk_index && cond.op == CompareOp::Eq &&
            cond.literal.type == ColumnType::BigInt) {
            Row row;
            if (load_visible_row(table, cond.literal.integer, row) &&
                evaluate_condition(plan.condition, row)) {
                for (const SelectPlan::Order &ord : plan.order) {
                    if (!ord.from_output &&
                        table.columns[ord.column].type == ColumnType::Vector) {
                        fail("unsupported_sql",
                             "cannot ORDER BY a VECTOR column");
                    }
                }
                result.rows.push_back(evaluate_output(plan, row));
            }
            return result;
        }
    }

    if (!plan.has_limit && plan.order.empty()) {
        for_each_visible_row(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            result.rows.push_back(evaluate_output(plan, row));
            return true;
        });
        return result;
    }

    auto limit_to_size = [](int64_t limit) -> size_t {
        if (static_cast<uint64_t>(limit) >
            static_cast<uint64_t>(std::numeric_limits<size_t>::max())) {
            return std::numeric_limits<size_t>::max();
        }
        return static_cast<size_t>(limit);
    };
    if (plan.has_limit && plan.order.empty()) {
        const size_t limit = limit_to_size(plan.limit);
        for_each_visible_row(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            result.rows.push_back(evaluate_output(plan, row));
            return result.rows.size() < limit;
        });
        return result;
    }

    // Narrow exact-result TopK fast path.  Both validated modes use exact
    // results, so exact and ann may share it.  The key must be one selected
    // L2_DISTANCE output ASC with LIMIT, optionally followed by the redundant
    // primary-key ASC key (selected/aliased or hidden): the latter is exactly
    // the implicit PK tie-break.  Other secondary keys, DESC, no LIMIT and all
    // other shapes keep the general fallback.
    bool exact_topk_shape =
        plan.has_limit && plan.limit > 0 &&
        (plan.order.size() == 1 || plan.order.size() == 2);
    if (exact_topk_shape) {
        const SelectPlan::Order &first = plan.order[0];
        exact_topk_shape = first.from_output && !first.descending &&
            first.output_index < plan.outputs.size() &&
            plan.outputs[first.output_index].distance;
    }
    if (exact_topk_shape && plan.order.size() == 2) {
        const SelectPlan::Order &second = plan.order[1];
        if (second.descending) {
            exact_topk_shape = false;
        } else if (second.from_output) {
            exact_topk_shape =
                second.output_index < plan.outputs.size() &&
                !plan.outputs[second.output_index].distance &&
                plan.outputs[second.output_index].column == table.pk_index;
        } else {
            exact_topk_shape = second.column == table.pk_index;
        }
    }
    if (exact_topk_shape) {
        const SelectPlan::Order &order = plan.order[0];
        const SelectPlan::Output &distance_output =
            plan.outputs[order.output_index];
        const size_t limit = limit_to_size(plan.limit);
        if (!tx_active_ &&
            compact_try_topk(plan, table, limit,
                             ascii_iequals(search_mode, "ann"), result)) {
            return result;
        }
        compact_note_exact_rows(table, table.live.size());
        struct TopCandidate {
            double distance = 0.0;
            int64_t pk = 0;
            std::vector<OutValue> out;
        };
        struct TopCandidateLess {
            bool operator()(const TopCandidate &a,
                            const TopCandidate &b) const {
                if (a.distance != b.distance) {
                    return a.distance < b.distance;
                }
                return a.pk < b.pk;
            }
        };
        std::priority_queue<TopCandidate, std::vector<TopCandidate>,
                            TopCandidateLess>
            heap;
        const size_t exact_dim = distance_output.query.size();
        const bool exact_screen_enabled =
            exact_dim >= 8 && exact_dim <= 65536 && exact_simd_state_ok();
        const float *exact_query = distance_output.query.data();
        double exact_cutoff_sq = 0.0;
        double exact_cutoff_worst = 0.0;
        bool exact_cutoff_valid = false;
        // One prepared query per enabled exact scan, kept alive by this stack
        // frame for the entire borrowed-row callback.  The lambda captures it
        // by reference so the prepared stack/heap pointer is never copied.
        ExactPreparedQuery prepared_exact_query;
        ExactScreenSelector exact_screen_selector;
        if (exact_screen_enabled) {
            exact_prepare_query(exact_query, exact_dim,
                                prepared_exact_query);
        }
        for_each_visible_row_borrowed(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            const std::vector<float> &candidate_vector =
                row.values[distance_output.column].vector;
            if (exact_screen_enabled && heap.size() == limit &&
                candidate_vector.size() == exact_dim) {
                const double worst = heap.top().distance;
                if (!exact_cutoff_valid || exact_cutoff_worst != worst) {
                    exact_cutoff_valid =
                        exact_screen_cutoff(worst, exact_cutoff_sq);
                    exact_cutoff_worst = worst;
                }
                if (exact_cutoff_valid) {
                    double simd_sum = 0.0;
                    double lower_bound = 0.0;
                    if (exact_screen_selector.lower_bound(
                            candidate_vector.data(), exact_query,
                            prepared_exact_query.data, exact_dim, exact_cutoff_sq,
                            simd_sum, lower_bound)) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                        ++mvdb_stage2_exact_simd_rows;
                        record_exact_prepared_row(prepared_exact_query.kind);
#endif
                        if (lower_bound > exact_cutoff_sq) {
#ifdef MVDB_STAGE2_TEST_COUNTERS
                            ++mvdb_stage2_exact_certified_skips;
#endif
                            return true;
                        }
#ifdef MVDB_STAGE2_TEST_COUNTERS
                        ++mvdb_stage2_exact_scalar_rechecks;
#endif
                    }
                }
            }
            const double distance = l2_distance(candidate_vector,
                                                distance_output.query);
            if (heap.size() == limit) {
                const TopCandidate &worst = heap.top();
                if (distance > worst.distance ||
                    (distance == worst.distance && row.pk >= worst.pk)) {
                    return true;
                }
            }
            TopCandidate candidate;
            candidate.distance = distance;
            candidate.pk = row.pk;
            candidate.out = evaluate_output(plan, row);
            heap.push(std::move(candidate));
            if (heap.size() > limit) heap.pop();
            return true;
        });
        std::vector<TopCandidate> candidates;
        candidates.reserve(heap.size());
        while (!heap.empty()) {
            candidates.push_back(heap.top());
            heap.pop();
        }
        std::sort(candidates.begin(), candidates.end(),
                  TopCandidateLess{});
        result.rows.reserve(candidates.size());
        for (TopCandidate &candidate : candidates) {
            result.rows.push_back(std::move(candidate.out));
        }
        return result;
    }

    std::vector<Candidate> candidates;
    std::priority_queue<Candidate, std::vector<Candidate>, Better> heap(
        Better{&compare_candidates});
    const bool bounded = plan.has_limit;
    const size_t limit = bounded ? limit_to_size(plan.limit) : 0;
    for_each_visible_row(table, [&](const Row &row) {
        if (!evaluate_condition(plan.condition, row)) return true;
        Candidate candidate;
        candidate.pk = row.pk;
        candidate.out = evaluate_output(plan, row);
        candidate.keys.resize(plan.order.size());
        for (size_t i = 0; i < plan.order.size(); ++i) {
            const SelectPlan::Order &order = plan.order[i];
            if (order.from_output) continue;
            const Value &source = row.values[order.column];
            if (source.type == ColumnType::BigInt) {
                candidate.keys[i].kind = OutValue::Kind::Integer;
                candidate.keys[i].integer = source.integer;
            } else if (source.type == ColumnType::Varchar) {
                candidate.keys[i].kind = OutValue::Kind::String;
                candidate.keys[i].text = source.text;
            } else {
                fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
            }
        }
        if (bounded) {
            heap.push(std::move(candidate));
            if (heap.size() > limit) heap.pop();
        } else {
            candidates.push_back(std::move(candidate));
        }
        return true;
    });
    if (bounded) {
        candidates.reserve(heap.size());
        while (!heap.empty()) {
            candidates.push_back(heap.top());
            heap.pop();
        }
    }
    std::sort(candidates.begin(), candidates.end(),
              [&](const Candidate &a, const Candidate &b) {
                  return compare_candidates(a, b) < 0;
              });
    result.rows.reserve(candidates.size());
    for (Candidate &candidate : candidates) {
        result.rows.push_back(std::move(candidate.out));
    }
    return result;
}

#ifdef MVDB_STAGE2_TEST_COUNTERS
// Test-only oracle for the shared bounded candidate storage above.  It feeds
// the exact production wrapper and the former vector-backed heap the same
// deterministic stream, then compares the front after every admission and the
// final active order/set.  Return values distinguish the failed invariant.
extern "C" int mvdb_stage2_ann_heap_oracle() {
    static const float kDistances[8] = {1.0f, 1.0f, 0.0f, 2.0f,
                                        1.0f, 0.5f, 3.0f, 0.5f};
    static const int64_t kPks[8] = {
        std::numeric_limits<int64_t>::min(),
        std::numeric_limits<int64_t>::max(),
        std::numeric_limits<int64_t>::min() + 1,
        -1,
        1,
        0,
        std::numeric_limits<int64_t>::max() - 1,
        -1};
    auto same = [](const ApproxCandidate &a, const ApproxCandidate &b) {
        return a.distance == b.distance && a.pk == b.pk && a.row == b.row;
    };
    const size_t capacities[4] = {64, 252, 256, 258};
    for (size_t capacity : capacities) {
        std::vector<ApproxCandidate> old_heap;
        old_heap.reserve(capacity);
        ApproxBoundedHeap new_heap(capacity);
        size_t old_replacements = 0;
        const size_t admissions = capacity * 3 + 17;
        for (size_t index = 0; index < admissions; ++index) {
            ApproxCandidate candidate;
            candidate.distance = kDistances[index % 8];
            candidate.pk = kPks[index % 8];
            // index+8 repeats distance/PK with a different row, exercising
            // the row tiebreak as well as the signed PK extremes.
            candidate.row = static_cast<uint32_t>(index);
            bool old_replaced = false;
            if (old_heap.size() < capacity) {
                old_heap.push_back(candidate);
                std::push_heap(old_heap.begin(), old_heap.end(),
                               ApproxWorse{});
            } else {
                const ApproxCandidate worst = old_heap.front();
                if (candidate.distance <= worst.distance &&
                    ApproxWorse{}(candidate, worst)) {
                    std::pop_heap(old_heap.begin(), old_heap.end(),
                                  ApproxWorse{});
                    old_heap.back() = candidate;
                    std::push_heap(old_heap.begin(), old_heap.end(),
                                   ApproxWorse{});
                    old_replaced = true;
                }
            }
            bool new_replaced = false;
            if (new_heap.size() < capacity) {
                new_heap.push(candidate);
            } else {
                const ApproxCandidate worst = new_heap.front();
                if (candidate.distance <= worst.distance &&
                    ApproxWorse{}(candidate, worst)) {
                    new_heap.replace_worst(candidate);
                    new_replaced = true;
                }
            }
            if (old_heap.size() != new_heap.size()) return 1;
            if (!old_heap.empty() && !same(old_heap.front(), new_heap.front()))
                return 2;
            if (old_replaced != new_replaced) return 3;
            if (old_replaced) ++old_replacements;
            const ApproxCandidate *active = new_heap.data();
            for (size_t i = 0; i < old_heap.size(); ++i) {
                if (!same(old_heap[i], active[i])) return 4;
            }
        }
        if (old_replacements == 0) return 5;
        if (old_heap.size() != capacity) return 6;
        const ApproxCandidate *active = new_heap.data();
        for (size_t i = 0; i < old_heap.size(); ++i) {
            if (!same(old_heap[i], active[i])) return 7;
        }
    }
    return 0;
}
#endif

}  // namespace mvdb
