#ifndef MINIVECTORD_B_DB_H
#define MINIVECTORD_B_DB_H

#include <condition_variable>
#include <cstdint>
#include <exception>
#include <mutex>
#include <pthread.h>
#include <list>
#include <map>
#include <memory>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include "sql.h"

namespace mvdb {

enum class ExactPreparedKind : uint8_t { None, Stack, Heap };

enum class ColumnType : uint8_t { BigInt = 1, Varchar = 2, Vector = 3 };

struct ColumnDef {
    std::string name;
    ColumnType type = ColumnType::BigInt;
    uint32_t parameter = 0;
    bool primary = false;
};

struct Value {
    ColumnType type = ColumnType::BigInt;
    int64_t integer = 0;
    std::string text;
    std::vector<float> vector;
};

struct Row {
    int64_t pk = 0;
    std::vector<Value> values;
};

struct OutValue {
    enum class Kind { Integer, String, Float, Double, Vector };
    Kind kind = Kind::Integer;
    int64_t integer = 0;
    std::string text;
    float number = 0.0f;
    double real = 0.0;
    std::vector<float> vector;
};

struct ExecResult {
    bool has_columns = false;
    std::vector<std::string> columns;
    std::vector<std::vector<OutValue>> rows;
    bool has_affected = false;
    int64_t affected = 0;
};

class Database {
public:
    explicit Database(std::string data_dir);
    ~Database();

    Database(const Database &) = delete;
    Database &operator=(const Database &) = delete;

    void open();
    void close();

    ExecResult execute(const std::string &sql, const std::string &search_mode);

#ifdef MVDB_STAGE1_TEST_COUNTERS
    // Compiled only into the test-only counter harness.  The production
    // binary has no accessors and no counter state.
    size_t test_row_cache_bytes() const { return row_cache_bytes_; }
    size_t test_row_cache_limit() const { return row_cache_dynamic_limit(); }
    size_t test_compact_bytes() const { return compact_cache_.bytes; }
    bool test_compact_valid() const { return compact_cache_.valid; }
    bool test_byte_codes_valid() const { return compact_cache_.byte_codes_valid; }
    bool test_byte_codes_attempted() const { return compact_cache_.byte_codes_attempted; }
    size_t test_byte_codes_bytes() const { return compact_cache_.byte_codes.capacity(); }
    size_t test_byte_dot_bytes() const {
        return compact_cache_.byte_dot_corrections.capacity() * sizeof(int32_t);
    }
    bool test_byte_dot_attempted() const { return compact_cache_.byte_dot_attempted; }
    size_t test_compact_scalars() const { return compact_cache_.scalars.size(); }
    size_t test_compact_equality() const { return compact_cache_.equality.size(); }
    bool test_compact_equality_validated() const {
        return compact_cache_.equality_validated;
    }
    size_t test_wal_buffer_capacity() const { return wal_buffer_capacity_; }
    size_t test_wal_buffer_size() const { return wal_buffer_size_; }
    bool test_parallel_worker_started() const { return scan_thread_started_; }
    bool test_parallel_resource_initialized() const;
    size_t test_row_cache_entries() const { return row_cache_.size(); }
    uint64_t test_row_cache_hits() const { return test_row_cache_hits_; }
    uint64_t test_row_cache_misses() const { return test_row_cache_misses_; }
    bool test_table_churn_active(const std::string &name) const {
        const Table *table = find_table(name);
        return table != nullptr && table->churn_active;
    }
    uint64_t test_table_data_epoch(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->data_epoch;
    }
    uint64_t test_table_churn_epoch(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->churn_epoch;
    }
    bool test_table_compact_ever_published(const std::string &name) const {
        const Table *table = find_table(name);
        return table != nullptr && table->compact_ever_published;
    }
    uint64_t test_table_compact_view_epoch(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->compact_view_epoch;
    }
    uint32_t test_table_topk_queries(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->topk_since_mutation;
    }
    uint32_t test_table_ann_queries(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->ann_since_mutation;
    }
    uint64_t test_table_exact_rows_since_compact(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->exact_rows_since_compact;
    }
    uint64_t test_table_exact_rows_since_ann(const std::string &name) const {
        const Table *table = find_table(name);
        return table == nullptr ? 0 : table->exact_rows_since_ann;
    }
    size_t test_compact_resident_tables() const {
        return compact_residents_.size();
    }
    size_t test_compact_stashed_bytes() const { return compact_stashed_bytes_; }
    size_t test_compact_backoff_slots() const;
    size_t test_compact_negative_slots() const;
    size_t test_compact_known_columns() const;
    // Direct uncached row decode for focused I/O tests.  This deliberately
    // bypasses the row cache so a neighbour record cannot be read as a side
    // effect of a SQL full scan.
    bool test_read_row_uncached_by_key(const std::string &name, int64_t key,
                                       Row &row) const;
    // Test-only lowered-budget hook.  Changing the budget changes every
    // shape's feasibility, so this clears the bounded memos.
    void test_set_compact_budget(size_t budget);
#endif

#ifdef MVDB_STAGE2_TEST_COUNTERS
    // Compiled only into the focused ANN counter harness.  No production
    // binary exposes these values and no public output is changed.
    bool test_ann_ivf_valid() const { return ivf_.valid; }
    int test_ann_ivf_mode() const { return static_cast<int>(ivf_.mode); }
    size_t test_ann_ivf_row_count() const { return ivf_.row_count; }
    size_t test_ann_ivf_bytes() const { return ivf_.bytes; }
    size_t test_ann_ivf_clusters() const { return ivf_.cluster_count; }
    size_t test_ann_ivf_postings() const { return ivf_.postings.size(); }
    bool test_ann_ivf_allow_pruning() const { return ivf_.allow_pruning; }
    double test_ann_ivf_max_radius() const {
        double value = 0.0;
        for (double radius : ivf_.radii) {
            if (radius > value) value = radius;
        }
        return value;
    }
    uint64_t test_compact_epoch() const { return compact_epoch_; }
    uint64_t test_index_epoch() const { return index_epoch_; }
    bool test_ann_negative_valid() const { return ann_negative_valid_; }
    size_t test_ann_negative_need() const { return ann_negative_need_; }
    size_t test_ann_negative_budget() const { return ann_negative_budget_; }
#endif

private:
    struct IndexDef {
        std::string name;
        uint32_t column = 0;
    };

    struct Table {
        uint32_t id = 0;
        std::string name;
        std::vector<ColumnDef> columns;
        uint32_t pk_index = 0;
        int vector_index = -1;
        std::unordered_map<std::string, uint32_t> column_by_name;
        std::unordered_map<int64_t, uint64_t> live;
        std::vector<std::pair<int64_t, uint64_t>> refs;
        std::vector<IndexDef> indexes;
        // Runtime-only data-stability state.  `data_epoch` advances exactly
        // once per successful INSERT/UPDATE/DELETE (or per touched table in a
        // durable multi-table COMMIT).  A table enters churn when such an
        // applied mutation targets a table that ever published a compact view
        // (or whose view is currently effective).  The two saturating counters
        // are bound to `query_epoch`; an epoch mismatch restarts them so
        // counts never leak into newer data.
        uint64_t data_epoch = 0;
        uint64_t churn_epoch = 0;
        bool churn_active = false;
        // Set only by a successful compact publication for this table.  A
        // later table switch or cache eviction must not make a previously
        // published table look like a first-use table again.
        bool compact_ever_published = false;
        bool compact_cooling = false;
        mutable bool ann_ever_published = false;
        // Per-table publication generation used by the failed-shape ring.
        // Failed build attempts do not advance it.  Known-overbudget columns
        // are bound to the data epoch only, because an individual column that
        // does not fit the total budget stays impossible across view changes.
        uint64_t compact_view_epoch = 0;
        uint64_t query_epoch = 0;
        uint32_t topk_since_mutation = 0;
        uint32_t ann_since_mutation = 0;
        mutable uint64_t exact_rows_since_compact = 0;
        mutable uint64_t exact_rows_since_ann = 0;
        void note_exact_rows_scanned(size_t rows) const noexcept {
            if (exact_rows_since_compact <= UINT64_MAX - rows) {
                exact_rows_since_compact += rows;
            } else {
                exact_rows_since_compact = UINT64_MAX;
            }
            if (exact_rows_since_ann <= UINT64_MAX - rows) {
                exact_rows_since_ann += rows;
            } else {
                exact_rows_since_ann = UINT64_MAX;
            }
        }
    };

    struct Change {
        bool deleted = false;
        Row row;
    };

    // Rows are immutable once appended to the WAL, so the log offset is a
    // stable cache key.  A cache entry is deliberately conservative: the
    // estimate includes the entry object, map/list/allocator overhead, vector
    // capacities and string capacities.  A row above the per-entry bound is
    // never cached, and the total is evicted LRU-style at the global bound.
    struct RowCacheEntry {
        uint32_t table_id = 0;
        std::list<uint64_t>::iterator lru_position;
        Row row;
        size_t cost = 0;
    };

    struct CompactScalarColumn {
        uint32_t column = 0;
        ColumnType type = ColumnType::BigInt;
        std::vector<int64_t> integers;
        std::vector<std::string> texts;
    };

    // A flat scalar equality dictionary.  Buckets store group+1 (zero means
    // empty); postings are row indices grouped by dictionary key.  The keys,
    // buckets, offsets, postings and capacities are all charged to the
    // compact budget by the builder.  Lookup is expected O(1) even when the
    // value is absent.
    struct CompactEqualityIndex {
        uint32_t column = 0;
        ColumnType type = ColumnType::BigInt;
        std::vector<int64_t> integer_keys;
        // VARCHAR dictionary groups store representative row indices in the
        // authoritative raw scalar array, not duplicated key strings.
        std::vector<uint32_t> text_key_rows;
        std::vector<uint32_t> buckets;
        std::vector<uint32_t> group_offsets;
        std::vector<uint32_t> postings;

        bool lookup_int(int64_t value, uint32_t &group) const;
        bool lookup_text(const std::string &value,
                         const CompactScalarColumn &scalar,
                         uint32_t &group) const;
        size_t group_size(uint32_t group) const;
    };

    struct CompactCache {
        bool valid = false;
        // Set only at a successful build/extend publication after the complete
        // equality dictionary invariant has been checked.  It is cleared by
        // every lifecycle/invalidation path, so a query can trust O(1) shape
        // checks instead of re-scanning every text key row.  Keeping this
        // adjacent to `valid` preserves the published CompactCache footprint.
        bool equality_validated = false;
        uint32_t table_id = 0;
        uint32_t vector_column = 0;
        uint32_t vector_dim = 0;
        std::vector<int64_t> pks;
        std::vector<uint64_t> offsets;
        std::vector<float> vectors;
        // Optional exact-screen sidecar. Its capacity is charged in bytes;
        // ordinary CompactCache moves/clears preserve or invalidate it with
        // the source vectors. Scalar-only extensions leave it valid.
        std::vector<int8_t> byte_codes;
        // Optional VNNI correction sum(x*x + 256*x), separately charged.
        // Failure leaves byte_codes available for the AVX2 integer path.
        std::vector<int32_t> byte_dot_corrections;
        bool byte_dot_attempted = false;
        double byte_error_radius = 0.0;
        int byte_exponent = 0;
        bool byte_codes_attempted = false;
        bool byte_codes_valid = false;
        std::vector<CompactScalarColumn> scalars;
        std::vector<CompactEqualityIndex> equality;
        size_t bytes = 0;
    };

    struct CompactWinner {
        double distance = 0.0;
        int64_t pk = 0;
        size_t row = 0;
    };

    // Fixed storage for the small-LIMIT exact scan (parallel path requires
    // limit <= 64, so no per-query heap allocation).
    struct CompactWinnerStore {
        size_t limit = 0;
        CompactWinner stack[64];
        size_t count = 0;

        size_t size() const { return count; }
        const CompactWinner &worst() const { return stack[0]; }
        void push(const CompactWinner &winner);
        bool accepts(const CompactWinner &winner) const;
        void replace_worst(const CompactWinner &winner);
        void sort();
    };


    enum class IvfMode : uint8_t {
        Empty = 0,
        FlatOnly = 1,
        Clustered = 2,
    };

    // Compact IVF state derived from the current CompactCache.  FlatOnly is a
    // positive memo for dense/low-quality data: it carries no centroids or N
    // postings.  Clustered stores centroids, Euclidean radii, offsets and row
    // postings for conservative/approx capped probing.  Neither mode
    // duplicates the full vector matrix.  Final bytes are charged to
    // compact_cache_.bytes; construction is lazy, local and published by a
    // no-throw move.
    struct CompactIvf {
        bool valid = false;
        IvfMode mode = IvfMode::Empty;
        uint32_t table_id = 0;
        uint32_t vector_column = 0;
        uint32_t vector_dim = 0;
        uint32_t row_count = 0;
        uint32_t cluster_count = 0;
        double quality = 1.0;
        double max_cluster_fraction = 0.0;
        double max_abs = 0.0;
        bool allow_pruning = false;
        std::vector<float> centroids;
        // Euclidean (not squared) maximum center-to-member distance.
        std::vector<double> radii;
        std::vector<uint32_t> offsets;
        std::vector<uint32_t> postings;
        size_t bytes = 0;
    };

    struct CompactResident {
        CompactCache cache;
        CompactIvf ivf;
        std::list<uint32_t>::iterator lru_position;
    };

    static constexpr size_t kRowCacheLimitBytes = 32U * 1024U * 1024U;
    // The same fixed row-cache bound applies while compact data is being built
    // or is active.  Compact data keeps its own 16 MiB charge, so the combined
    // upper bound is 48 MiB in every phase.
    static constexpr size_t kRowCacheCompactLimitBytes = kRowCacheLimitBytes;
    static constexpr size_t kCompactCacheLimitBytes = 16U * 1024U * 1024U;
    static constexpr size_t kRowCacheMaxEntryBytes = 1U * 1024U * 1024U;
    static constexpr size_t kRowReadPrefixBytes = 256U;
    static constexpr uint64_t kCompactRebuildScanFactor = 8U;
    static constexpr uint64_t kAnnRebuildScanFactor = 64U;
    static constexpr size_t kCompactNegativeShapeMax = 4096U;
    static constexpr size_t kCompactNegativeRingSlots = 32U;
    static constexpr size_t kCompactKnownColumnSlots = 8U;
    // The first seven eligible TopK queries after a churn-activating mutation
    // use the bounded row-cache/exact lane.  Query eight may build compact.
    // Independently, the first thirty-one ANN queries use that exact compact
    // lane; ANN query thirty-two may build the IVF.
    static constexpr uint32_t kTopkFirstBuildQuery = 7U;
    static constexpr uint32_t kAnnFirstBuildQuery = 31U;
    static constexpr size_t kWalBatchLimitBytes = 1U * 1024U * 1024U;
    mutable std::list<uint64_t> row_cache_lru_;
    mutable std::unordered_map<uint64_t, RowCacheEntry> row_cache_;
    mutable size_t row_cache_bytes_ = 0;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    mutable uint64_t test_row_cache_hits_ = 0;
    mutable uint64_t test_row_cache_misses_ = 0;
#endif
    CompactCache compact_cache_;
    bool compact_building_ = false;

    std::unordered_map<uint32_t, CompactResident> compact_residents_;
    std::list<uint32_t> compact_resident_lru_;
    size_t compact_stashed_bytes_ = 0;

    struct CompactNegativeEntry {
        bool valid = false;
        bool post_scan_backoff = false;
        uint64_t rows_since_backoff = 0;
        uint32_t table_id = 0;
        uint32_t vector_column = 0;
        uint64_t data_epoch = 0;
        uint64_t view_epoch = 0;
        uint32_t scalar_count = 0;
        uint32_t scalars[kCompactNegativeShapeMax] = {};
    };
    struct CompactKnownColumn {
        bool valid = false;
        uint32_t table_id = 0;
        uint32_t column = 0;
        uint64_t data_epoch = 0;
    };
    CompactNegativeEntry compact_negative_ring_[kCompactNegativeRingSlots];
    size_t compact_negative_next_ = 0;
    CompactKnownColumn compact_known_columns_[kCompactKnownColumnSlots];
    size_t compact_known_next_ = 0;
    CompactIvf ivf_;
    uint64_t compact_epoch_ = 0;
    uint64_t index_epoch_ = 0;
    // Allocation-free negative memo for a failed IVF construction or an
    // unsuitable dense/unsafe view.  It is bound to the compact-view and
    // vector-index epochs, so a view extension, mutation, recovery or index
    // creation retries construction.
    bool ann_negative_valid_ = false;
    uint32_t ann_negative_table_ = 0;
    uint32_t ann_negative_column_ = 0;
    uint64_t ann_negative_compact_epoch_ = 0;
    uint64_t ann_negative_index_epoch_ = 0;
    uint32_t ann_negative_clusters_ = 0;
    size_t ann_negative_count_ = 0;
    size_t ann_negative_need_ = 0;
    size_t ann_negative_budget_ = 0;

    struct LogRecord {
        uint32_t type = 0;
        uint64_t txid = 0;
        std::string payload;
        uint64_t offset = 0;
        uint64_t next_offset = 0;
    };

    struct LogItem {
        uint32_t type = 0;
        std::string payload;
        uint64_t offset = 0;
    };

    std::string data_dir_;
    std::string log_path_;
    int fd_ = -1;
    uint64_t end_offset_ = 0;
    uint64_t next_txid_ = 1;
    uint32_t next_table_id_ = 1;
    std::vector<Table> tables_;
    std::unordered_map<std::string, size_t> table_by_name_;
    bool tx_active_ = false;
    bool poisoned_ = false;
    std::unordered_map<uint32_t, std::map<int64_t, Change>> tx_changes_;

    // A transaction is assembled in a bounded contiguous buffer.  Records
    // larger than the buffer are streamed in place; end_offset_ and
    // next_txid_ stay unpublished until the commit marker is durable.
    bool wal_active_ = false;
    uint64_t wal_txid_ = 0;
    uint64_t wal_start_offset_ = 0;
    uint64_t wal_cursor_ = 0;
    uint64_t wal_buffer_offset_ = 0;
    uint64_t wal_item_count_ = 0;
    // Fixed-capacity, uninitialized byte storage.  The capacity is chosen and
    // allocated once before wal_active_ is published; record appends never
    // grow the allocation.  A record larger than the cap streams directly.
    std::unique_ptr<char[]> wal_buffer_;
    size_t wal_buffer_capacity_ = 0;
    size_t wal_buffer_size_ = 0;


    void recover();
    void load_metadata_and_rows(uint64_t valid_end,
                                const std::unordered_set<uint64_t> &tx_committed);
    void rebuild_refs();

    Table *find_table(const std::string &name);
    const Table *find_table(const std::string &name) const;
    Table &table_by_id(uint32_t id);
    uint32_t resolve_column(const Table &table, const std::string &name) const;

    Row read_row(const Table &table, uint64_t offset) const;
    Row read_row_uncached(const Table &table, uint64_t offset) const;
    void read_row_uncached_into(const Table &table, uint64_t offset,
                                Row &row, std::string &scratch_payload) const;
    static size_t row_cache_cost(const Row &row);
    size_t row_cache_dynamic_limit() const;
    void row_cache_trim_to(size_t limit) const;
    void row_cache_insert(uint64_t offset, uint32_t table_id,
                          const Row &row) const;
    void row_cache_insert(uint64_t offset, uint32_t table_id,
                          Row &&row) const;
    bool row_cache_try_insert_if_fits(uint64_t offset, uint32_t table_id,
                                      Row &&row) const;
    bool compact_can_seed_row_cache(const Table &table) const noexcept;
    void row_cache_erase(uint64_t offset) const;
    void row_cache_clear() const;
    void compact_clear_data();
    void compact_invalidate();
    void compact_clear_negative_memos() noexcept;
    void compact_stash_active();
    bool compact_restore(uint32_t table_id);
    bool compact_activate_table(Table &table);
    void compact_touch_resident(uint32_t table_id);
    void compact_evict_resident_lru();
    void compact_evict_all_residents();
    void compact_invalidate_table(uint32_t table_id);
    void compact_clear_all();
    size_t compact_available_bytes() const;
    void compact_record_postscan_backoff(
        Table &table, uint32_t vector_column,
        const std::vector<uint32_t> &scalars) noexcept;
    bool compact_postscan_backoff_matches(
        const Table &table, uint32_t vector_column,
        const std::vector<uint32_t> &scalars) const noexcept;
    void compact_note_exact_rows(const Table &table, size_t rows) noexcept;
    void compact_clear_backoff_for_table(Table &table) noexcept;
    bool compact_equality_worst_case(
        const Table &table, const std::vector<uint32_t> &columns,
        size_t count, size_t &bytes) const noexcept;
    static bool is_live_ref(const Table &table,
                            const std::pair<int64_t, uint64_t> &ref) noexcept {
        auto it = table.live.find(ref.first);
        return it != table.live.end() && it->second == ref.second;
    }
    size_t compact_budget_limit() const;
    // Rejection-only completion of the per-column proof.  After an aggregate
    // compact admission/peak rejection, this borrows rows (never materializes
    // or seeds the row cache) and accumulates independent lower bounds for
    // the requested VARCHAR columns.  `start_index` skips the live rows
    // already reflected in own_costs, so a failed row scan continues with a
    // bounded suffix pass instead of rereading its prefix.  When `expected` is
    // non-null, its pks/offsets must still match live rows in order; false is
    // returned for the caller to invalidate a stale view.  Storage errors are
    // not suppressed.  A column with own_costs > budget is proven impossible.
    bool compact_prove_overbudget(
        const Table &table, uint32_t vector_column, uint32_t expected_dim,
        const std::vector<uint32_t> &columns, const CompactCache *expected,
        size_t start_index, std::vector<size_t> &own_costs, size_t budget,
        const char *pk_error) const;
    void compact_record_negative(const Table &table, uint32_t vector_column,
                                 const std::vector<uint32_t> &scalars) noexcept;
    bool compact_negative_matches(
        const Table &table, uint32_t vector_column,
        const std::vector<uint32_t> &scalars) const noexcept;
    void compact_record_known_column(const Table &table,
                                     uint32_t column) noexcept;
    bool compact_known_column(const Table &table,
                              uint32_t column) const noexcept;
    void note_successful_data_mutation(Table &table,
                                       bool had_effective_compact) noexcept;
    // Returns true when this eligible TopK query must stay on the exact/row
    // lane.  `allow_ann` is set to false while the independent ANN counter is
    // below its first-build threshold.
    bool compact_query_delayed(Table &table, bool ann_query,
                               bool &allow_ann) noexcept;
    // Borrowed cache read for query-local callbacks.  The callback may use the
    // row reference only until it returns; it must not perform nested database
    // reads or otherwise mutate/evict the cache.  A cache miss is decoded into
    // a local row, passed to the callback, and not inserted.  Compact builders
    // therefore reuse hot entries without seeding a second full row cache.
    struct SequentialWalReader {
        static constexpr size_t kWindowBytes = 64U * 1024U;
        static constexpr uint64_t kPageBytes = 4096U;
        uint64_t buffer_offset = 0;
        size_t buffer_size = 0;
        uint64_t advised_until = 0;
        uint64_t end_offset = 0;
        bool evict_pages = false;
        std::vector<char> buffer;

        void init(uint64_t wal_end, bool evict) {
            buffer_offset = 0;
            buffer_size = 0;
            advised_until = 0;
            end_offset = wal_end;
            evict_pages = evict;
            if (buffer.empty()) buffer.resize(kWindowBytes);
        }
        void evict_up_to(int fd, uint64_t limit) noexcept;
        void finish(int fd) noexcept;
    };

    void decode_row_payload_into(const Table &table, uint32_t expected_crc,
                                 const char *payload_data, size_t payload_size,
                                 Row &row) const;
    void read_row_uncached_seq(const Table &table, uint64_t offset, Row &row,
                               std::string &scratch_payload,
                               SequentialWalReader &reader) const;
    bool compact_covers_all_table_scalars(
        const Table &table, uint32_t vector_column,
        const std::vector<CompactScalarColumn> &scalars,
        const std::vector<CompactScalarColumn> *extra = nullptr) const noexcept;

    template <typename Callback>
    void compact_read_row_borrowed(const Table &table, uint64_t offset,
                                   Callback &&callback,
                                   bool *seed_row_cache = nullptr,
                                   Row *scratch_row = nullptr,
                                   std::string *scratch_payload = nullptr,
                                   SequentialWalReader *seq_reader =
                                       nullptr) const {
        auto cached = row_cache_.find(offset);
        if (cached != row_cache_.end()) {
            if (cached->second.table_id == table.id) {
                row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                      cached->second.lru_position);
#ifdef MVDB_STAGE1_TEST_COUNTERS
                ++test_row_cache_hits_;
#endif
                callback(cached->second.row);
                return;
            }
            row_cache_erase(offset);
        }
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++test_row_cache_misses_;
#endif
        Row local_row;
        std::string local_payload;
        Row &row_ref = scratch_row != nullptr ? *scratch_row : local_row;
        std::string &payload_ref =
            scratch_payload != nullptr ? *scratch_payload : local_payload;
        if (seq_reader != nullptr) {
            read_row_uncached_seq(table, offset, row_ref, payload_ref,
                                  *seq_reader);
        } else {
            read_row_uncached_into(table, offset, row_ref, payload_ref);
        }
        callback(row_ref);
        if (seed_row_cache != nullptr && *seed_row_cache) {
            try {
                if (!row_cache_try_insert_if_fits(offset, table.id,
                                                  std::move(row_ref))) {
                    *seed_row_cache = false;
                }
            } catch (const std::exception &) {
                *seed_row_cache = false;
            }
        }
    }
    // Borrowed cache read for query-local callbacks.  The callback may use the
    // row reference only until it returns; it must not perform nested database
    // reads or otherwise mutate/evict the cache.  A cache miss is decoded into
    // a local row, passed to the callback, and only then inserted.
    template <typename Callback>
    bool read_row_borrowed(const Table &table, uint64_t offset,
                           Callback &&callback,
                           Row *scratch_row = nullptr,
                           std::string *scratch_payload = nullptr) const {
        auto cached = row_cache_.find(offset);
        if (cached != row_cache_.end()) {
            if (cached->second.table_id == table.id) {
                row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                      cached->second.lru_position);
#ifdef MVDB_STAGE1_TEST_COUNTERS
                ++test_row_cache_hits_;
#endif
                return callback(cached->second.row);
            }
            row_cache_erase(offset);
        }
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++test_row_cache_misses_;
#endif
        Row local_row;
        std::string local_payload;
        Row &row_ref = scratch_row != nullptr ? *scratch_row : local_row;
        std::string &payload_ref =
            scratch_payload != nullptr ? *scratch_payload : local_payload;
        read_row_uncached_into(table, offset, row_ref, payload_ref);
        const bool keep_going = callback(row_ref);
        if (!keep_going) return false;
        try {
            row_cache_insert(offset, table.id, std::move(row_ref));
        } catch (const std::exception &) {
            row_cache_clear();
        }
        return true;
    }

    bool load_visible_row(const Table &table, int64_t key, Row &row) const;
    bool visible_exists(const Table &table, int64_t key) const;

    template <typename Callback>
    void for_each_visible_row(const Table &table, Callback &&callback) const {
        auto change_it = tx_changes_.find(table.id);
        const std::map<int64_t, Change> *overlay = nullptr;
        if (tx_active_ && change_it != tx_changes_.end()) {
            overlay = &change_it->second;
        }
        Row scratch_row;
        std::string scratch_payload;
        for (const auto &ref : table.refs) {
            if (overlay != nullptr && overlay->find(ref.first) != overlay->end()) {
                continue;
            }
            auto live_it = table.live.find(ref.first);
            if (live_it == table.live.end() || live_it->second != ref.second) {
                continue;
            }
            // The current visible offset has been established before the
            // cached reader is consulted; a stale ref never reaches it.
            if (!read_row_borrowed(table, ref.second, callback, &scratch_row,
                                   &scratch_payload)) {
                return;
            }
        }
        if (overlay != nullptr) {
            for (const auto &entry : *overlay) {
                if (entry.second.deleted) continue;
                if (!callback(entry.second.row)) return;
            }
        }
    }

    // Same visibility sequence as for_each_visible_row, but cache hits are
    // passed by reference for the duration of the callback only.  Do not
    // retain that reference after the callback returns.
    template <typename Callback>
    void for_each_visible_row_borrowed(const Table &table,
                                       Callback &&callback) const {
        auto change_it = tx_changes_.find(table.id);
        const std::map<int64_t, Change> *overlay = nullptr;
        if (tx_active_ && change_it != tx_changes_.end()) {
            overlay = &change_it->second;
        }
        Row scratch_row;
        std::string scratch_payload;
        for (const auto &ref : table.refs) {
            if (overlay != nullptr && overlay->find(ref.first) != overlay->end()) {
                continue;
            }
            auto live_it = table.live.find(ref.first);
            if (live_it == table.live.end() || live_it->second != ref.second) {
                continue;
            }
            // Visibility is established before the borrowed/cached read.
            if (!read_row_borrowed(table, ref.second, callback, &scratch_row,
                                   &scratch_payload)) {
                return;
            }
        }
        if (overlay != nullptr) {
            for (const auto &entry : *overlay) {
                if (entry.second.deleted) continue;
                if (!callback(entry.second.row)) return;
            }
        }
    }

    std::string encode_table(const Table &table) const;
    Table decode_table(const std::string &payload) const;
    std::string encode_index(uint32_t table_id, const IndexDef &index) const;
    IndexDef decode_index(const std::string &payload, uint32_t *table_id) const;
    std::string encode_put(const Table &table, const Row &row) const;
    void encode_put_into(const Table &table, const Row &row, char *dst,
                         size_t payload_size) const;
    std::string encode_delete(uint32_t table_id, int64_t key) const;
    size_t encoded_put_payload_size(const Table &table, const Row &row) const;

    uint64_t append_transaction(std::vector<LogItem> &items);
    void wal_begin(size_t reserve_hint);
    void wal_flush();
    uint64_t wal_append_record(uint32_t type, const std::string &payload);
    uint64_t wal_append_put_row(const Table &table, const Row &row,
                                size_t payload_size);
    uint64_t wal_append_record_impl(uint32_t type,
                                    const std::string &payload,
                                    bool count_item);
    void wal_append_commit();
    void wal_finish();
    bool wal_abort() noexcept;
    void fail_stop_after_durable() noexcept;
    void apply_staged_put(Table &table, int64_t key, uint64_t offset);
    void truncate_tail(uint64_t offset);

    ExecResult execute_create_table(const CreateTableStmt &stmt);
    ExecResult execute_create_index(const CreateIndexStmt &stmt);
    ExecResult execute_insert(const InsertStmt &stmt);
    ExecResult execute_select(const SelectStmt &stmt,
                              const std::string &search_mode);
    ExecResult execute_update(const UpdateStmt &stmt);
    ExecResult execute_delete(const DeleteStmt &stmt);
    ExecResult execute_transaction(const TxStmt &stmt);

    Value convert_literal(const ColumnDef &column, const Literal &literal,
                          bool enforce_varchar_length,
                          bool enforce_vector_dimension) const;
    Row build_insert_row(const Table &table,
                         const std::vector<std::string> &columns,
                         const std::vector<Literal> &literals) const;

    struct ResolvedCondition {
        uint32_t column = 0;
        CompareOp op = CompareOp::Eq;
        Value literal;
    };

    // Query-local view of one resolved predicate.  The condition pointer and
    // original index preserve the exact resolved order and identity; the
    // scalar pointer is null only for the primary-key special case.  Bounds
    // are built once after the final compact build/extension has published its
    // scalar storage and are not reused across cache mutations.
    struct BoundPredicate {
        const ResolvedCondition *condition = nullptr;
        const CompactScalarColumn *scalar = nullptr;
        size_t original_index = 0;
    };

    struct CompactScanContext {
        const Table *table = nullptr;
        const CompactCache *cache = nullptr;
        const std::vector<BoundPredicate> *scan_bound = nullptr;
        const CompactEqualityIndex *scan_index = nullptr;
        size_t posting_start = 0;
        size_t candidate_rows = 0;
        size_t total_rows = 0;
        size_t limit = 0;
        bool byte_screen_enabled = false;
        bool byte_query_ready = false;
        const int16_t *byte_query = nullptr;
        double byte_query_error = 0.0;
        bool byte_dot_enabled = false;
        const uint8_t *byte_dot_query = nullptr;
        int32_t byte_dot_norm = 0;
        bool exact_screen_enabled = false;
        const double *prepared_data = nullptr;
        ExactPreparedKind prepared_kind = ExactPreparedKind::None;
        const float *exact_query = nullptr;
    };

    struct ScanResourceSnapshot {
        bool initialized = false;
        bool base_eligible = false;
        int affinity_cpus = 0;
        bool quota_known = false;
        long long quota = 0;
        long long period = 0;
    };

    struct ScanTask {
        const CompactScanContext *context = nullptr;
        size_t begin = 0;
        size_t end = 0;
        CompactWinnerStore *winners = nullptr;
        bool failed = false;
        bool done = false;
        std::exception_ptr error;
    };

    // One lazy persistent exact-scan worker.  It is created only when a
    // parallel-eligible compact query runs and is joined only by stop/close.
    mutable std::mutex scan_mutex_;
    std::condition_variable scan_cv_;
    pthread_t scan_thread_{};
    bool scan_thread_started_ = false;
    bool scan_thread_ready_ = false;
    bool scan_thread_fp_ok_ = false;
    bool scan_thread_stop_ = false;
    ScanTask *scan_task_ = nullptr;
    mutable ScanResourceSnapshot scan_resources_;

    std::vector<ResolvedCondition> resolve_condition(
        const Table &table, const Condition &condition) const;
    bool evaluate_condition(const std::vector<ResolvedCondition> &condition,
                            const Row &row) const;

    struct SelectPlan {
        struct Output {
            bool distance = false;
            uint32_t column = 0;
            std::vector<float> query;
            std::string name;
        };
        struct Order {
            bool from_output = false;
            size_t output_index = 0;
            uint32_t column = 0;
            bool descending = false;
        };
        const Table *table = nullptr;
        std::vector<Output> outputs;
        std::vector<std::string> columns;
        std::vector<ResolvedCondition> condition;
        std::vector<Order> order;
        bool has_limit = false;
        int64_t limit = 0;
    };

    bool compact_filter_supported(
        const Table &table,
        const std::vector<ResolvedCondition> &condition) const;
    bool compact_bind_predicates(
        const Table &table, const CompactCache &cache,
        const std::vector<ResolvedCondition> &condition,
        std::vector<BoundPredicate> &bound) const;
    bool compact_filter_match_bound(const Table &table,
                                    const CompactCache &cache,
                                    const BoundPredicate &predicate,
                                    size_t row) const;
    bool compact_equality_invariants(const CompactCache &cache) const;
    const CompactEqualityIndex *compact_equality(uint32_t column) const;
    const CompactEqualityIndex *compact_range_span(
        const BoundPredicate &predicate, const std::vector<BoundPredicate> &bound,
        size_t &first, size_t &count) const;
    bool build_equality_index(const CompactScalarColumn &scalar, size_t count,
                              CompactEqualityIndex &index, size_t max_bytes,
                              size_t &bytes) const;
    bool build_equality_indexes(CompactCache &cache, size_t max_bytes,
                                size_t &bytes) const;
    bool compact_build(Table &table, uint32_t vector_column,
                       const std::vector<uint32_t> &scalar_columns);
    bool compact_extend(Table &table,
                        const std::vector<uint32_t> &new_scalars,
                        const std::vector<uint32_t> &target_scalars);
    bool compact_prepare_byte_codes() noexcept;
    bool compact_prepare_byte_dot() noexcept;
    bool compact_scan_range(const CompactScanContext &context, size_t begin,
                            size_t end, CompactWinnerStore &winners,
                            bool &failed);
    bool compact_parallel_topk(const SelectPlan &plan, Table &table, size_t limit,
                               const CompactScanContext &context,
                               ExecResult &result);
    bool parallel_cpu_ready() const;
    void reset_scan_resources();
    bool start_scan_worker();
    void stop_scan_worker();
    void wait_scan_task();
    void scan_worker_loop();
    static void *scan_worker_entry(void *self);
    bool compact_try_topk(const SelectPlan &plan, Table &table,
                          size_t limit, bool allow_ann, ExecResult &result);
    void compact_discard_ivf() noexcept;
    bool ann_matching_index(const Table &table,
                            uint32_t vector_column) const;
    bool ann_negative_matches(uint32_t table_id, uint32_t vector_column,
                              size_t count) const noexcept;
    void ann_record_negative(uint32_t table_id, uint32_t vector_column,
                             size_t count, uint32_t clusters, size_t need,
                             size_t budget) noexcept;
    bool ann_build(const Table &table, const CompactCache &cache);
    bool ann_try_topk(const SelectPlan &plan, const Table &table,
                      const CompactCache &cache,
                      const std::vector<BoundPredicate> &residual,
                      const CompactEqualityIndex *eq_index,
                      uint32_t eq_group, size_t limit,
                      ExecResult &result);
    std::vector<OutValue> compact_materialize(
        const SelectPlan &plan, const Table &table, const CompactCache &cache,
        size_t row, bool &fallback,
        size_t reused_output_index = static_cast<size_t>(-1),
        double reused_distance = 0.0);

    SelectPlan build_select_plan(const SelectStmt &stmt,
                                 const std::string &search_mode) const;
    std::vector<OutValue> evaluate_output(const SelectPlan &plan,
                                          const Row &row) const;
    static double l2_distance(const std::vector<float> &a,
                              const std::vector<float> &b);

    void commit_table(const Table &table);
    void commit_index(const Table &table, const IndexDef &index,
                      size_t table_index);
    void commit_row_changes(Table &table,
                            const std::map<int64_t, Change> &changes,
                            size_t table_index);
    void install_overlay_changes(uint32_t table_id,
                                 std::map<int64_t, Change> &changes);
    void apply_row_put(Table &table, int64_t key, uint64_t offset);
    void apply_row_delete(Table &table, int64_t key);
    void compact_refs(Table &table);

    void add_table(Table table);
    void ensure_index_ready(const Table &table) const;
    void validate_search_mode(const std::string &mode) const;
};

}  // namespace mvdb

#endif
