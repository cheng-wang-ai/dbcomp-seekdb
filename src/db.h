#ifndef MINIVECTORD_B_DB_H
#define MINIVECTORD_B_DB_H

#include <cstdint>
#include <exception>
#include <list>
#include <map>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include "sql.h"

namespace mvdb {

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

    struct CompactCache {
        bool valid = false;
        uint32_t table_id = 0;
        uint32_t vector_column = 0;
        uint32_t vector_dim = 0;
        std::vector<int64_t> pks;
        std::vector<uint64_t> offsets;
        std::vector<float> vectors;
        std::vector<CompactScalarColumn> scalars;
        size_t bytes = 0;
    };

    static constexpr size_t kRowCacheLimitBytes = 32U * 1024U * 1024U;
    static constexpr size_t kCompactCacheLimitBytes = 16U * 1024U * 1024U;
    static constexpr size_t kRowCacheMaxEntryBytes = 1U * 1024U * 1024U;
    static constexpr size_t kCompactNegativeShapeMax = 4096U;
    mutable std::list<uint64_t> row_cache_lru_;
    mutable std::unordered_map<uint64_t, RowCacheEntry> row_cache_;
    mutable size_t row_cache_bytes_ = 0;
    CompactCache compact_cache_;
    bool compact_building_ = false;
    bool compact_negative_valid_ = false;
    uint32_t compact_negative_table_ = 0;
    uint32_t compact_negative_column_ = 0;
    size_t compact_negative_scalar_count_ = 0;
    uint32_t compact_negative_scalars_[kCompactNegativeShapeMax] = {};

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
    static size_t row_cache_cost(const Row &row);
    size_t row_cache_dynamic_limit() const;
    void row_cache_trim_to(size_t limit) const;
    void row_cache_insert(uint64_t offset, uint32_t table_id,
                          const Row &row) const;
    void row_cache_erase(uint64_t offset) const;
    void row_cache_clear() const;
    void compact_clear_data();
    void compact_invalidate();
    void compact_record_negative(uint32_t table_id, uint32_t vector_column,
                                 const std::vector<uint32_t> &scalars) noexcept;
    bool compact_negative_matches(
        uint32_t table_id, uint32_t vector_column,
        const std::vector<uint32_t> &scalars) const noexcept;
    // Borrowed cache read for query-local callbacks.  The callback may use the
    // row reference only until it returns; it must not perform nested database
    // reads or otherwise mutate/evict the cache.  A cache miss is decoded into
    // a local row, passed to the callback, and only then inserted.
    template <typename Callback>
    bool read_row_borrowed(const Table &table, uint64_t offset,
                           Callback &&callback) const {
        auto cached = row_cache_.find(offset);
        if (cached != row_cache_.end()) {
            if (cached->second.table_id == table.id) {
                row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                      cached->second.lru_position);
                return callback(cached->second.row);
            }
            row_cache_erase(offset);
        }
        Row row = read_row_uncached(table, offset);
        const bool keep_going = callback(row);
        if (!keep_going) return false;
        try {
            row_cache_insert(offset, table.id, row);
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
            Row row = read_row(table, ref.second);
            if (!callback(row)) return;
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
        for (const auto &ref : table.refs) {
            if (overlay != nullptr && overlay->find(ref.first) != overlay->end()) {
                continue;
            }
            auto live_it = table.live.find(ref.first);
            if (live_it == table.live.end() || live_it->second != ref.second) {
                continue;
            }
            // Visibility is established before the borrowed/cached read.
            if (!read_row_borrowed(table, ref.second, callback)) return;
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
    std::string encode_delete(uint32_t table_id, int64_t key) const;

    uint64_t append_transaction(std::vector<LogItem> &items);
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
    bool compact_filter_match(const Table &table, const CompactCache &cache,
                              const ResolvedCondition &condition,
                              size_t row) const;
    bool compact_build(const Table &table, uint32_t vector_column,
                       const std::vector<uint32_t> &scalar_columns);
    bool compact_extend(const Table &table,
                        const std::vector<uint32_t> &new_scalars,
                        const std::vector<uint32_t> &target_scalars);
    bool compact_try_topk(const SelectPlan &plan, const Table &table,
                          size_t limit, ExecResult &result);
    std::vector<OutValue> compact_materialize(const SelectPlan &plan,
                                              const Table &table,
                                              const CompactCache &cache,
                                              size_t row, bool &fallback);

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
    void apply_row_put(Table &table, int64_t key, uint64_t offset);
    void apply_row_delete(Table &table, int64_t key);
    void compact_refs(Table &table);

    void add_table(Table table);
    void ensure_index_ready(const Table &table) const;
    void validate_search_mode(const std::string &mode) const;
};

}  // namespace mvdb

#endif
