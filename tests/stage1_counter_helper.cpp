// Test-only harness: links the production source with MVDB_STAGE1_TEST_COUNTERS
// so a focused test can prove equality postings reduce examined rows.  It is
// never part of the runtime image or normal Makefile target.
#include <cstdint>
#include <iostream>
#include <sstream>
#include <string>

#include "db.h"
#include "util.h"

extern "C" {
extern uint64_t mvdb_stage1_candidate_rows;
extern uint64_t mvdb_stage1_full_scan_rows;
extern uint64_t mvdb_stage1_eq_lookups;
extern uint64_t mvdb_stage1_eq_absent;
extern uint64_t mvdb_stage1_wal_capacity_last;
extern uint64_t mvdb_stage1_wal_capacity_max;
extern uint64_t mvdb_stage1_equality_preflight_rejects;
extern uint64_t mvdb_stage1_equality_reject_need;
extern uint64_t mvdb_stage1_equality_reject_budget;
extern uint64_t mvdb_stage1_equality_order_requested;
extern uint64_t mvdb_stage1_extension_peak_rejects;
extern uint64_t mvdb_stage1_extension_peak_need;
extern uint64_t mvdb_stage1_extension_peak_budget;
extern uint64_t mvdb_stage1_test_compact_budget;
extern uint64_t mvdb_stage8_compact_build_attempts;
extern uint64_t mvdb_stage8_compact_build_successes;
extern uint64_t mvdb_stage8_compact_build_rejects;
extern uint64_t mvdb_stage8_compact_topk_successes;
extern uint64_t mvdb_stage8_topk_delayed;
extern uint64_t mvdb_stage8_ann_delayed;
extern uint64_t mvdb_stage8_negative_hits;
extern uint64_t mvdb_stage8_negative_evictions;
extern uint64_t mvdb_stage8_known_col_marks;
extern uint64_t mvdb_stage8_known_col_hits;
extern uint64_t mvdb_stage8_ivf_peak_rejects;
extern uint64_t mvdb_stage8_pread_attempts;
extern uint64_t mvdb_stage8_row_decodes;
extern uint64_t mvdb_stage8_recovery_window_fills;
}

namespace {

void print_table_state(const mvdb::Database &db, const std::string &name) {
    std::cout << "TSTATE name=" << name
              << " data_epoch=" << db.test_table_data_epoch(name)
              << " churn=" << (db.test_table_churn_active(name) ? 1 : 0)
              << " churn_epoch=" << db.test_table_churn_epoch(name)
              << " ever_published="
              << (db.test_table_compact_ever_published(name) ? 1 : 0)
              << " view_epoch=" << db.test_table_compact_view_epoch(name)
              << " topk=" << db.test_table_topk_queries(name)
              << " ann=" << db.test_table_ann_queries(name)
              << " exact_rows_compact="
              << db.test_table_exact_rows_since_compact(name)
              << " exact_rows_ann="
              << db.test_table_exact_rows_since_ann(name) << "\n";
}

void print_state_fields(const mvdb::Database &db) {
    std::cout << " row_cache=" << db.test_row_cache_bytes()
              << " limit=" << db.test_row_cache_limit()
              << " cache_entries=" << db.test_row_cache_entries()
              << " cache_hits=" << db.test_row_cache_hits()
              << " cache_misses=" << db.test_row_cache_misses()
              << " compact=" << db.test_compact_bytes()
              << " resident_tables=" << db.test_compact_resident_tables()
              << " stashed_bytes=" << db.test_compact_stashed_bytes()
              << " valid=" << (db.test_compact_valid() ? 1 : 0)
              << " scalars=" << db.test_compact_scalars()
              << " equality=" << db.test_compact_equality()
              << " neg_slots=" << db.test_compact_negative_slots()
              << " backoff_slots=" << db.test_compact_backoff_slots()
              << " known_cols=" << db.test_compact_known_columns()
              << " compact_build_attempts="
              << mvdb_stage8_compact_build_attempts
              << " compact_build_successes="
              << mvdb_stage8_compact_build_successes
              << " compact_build_rejects="
              << mvdb_stage8_compact_build_rejects
              << " compact_topk=" << mvdb_stage8_compact_topk_successes
              << " topk_delayed=" << mvdb_stage8_topk_delayed
              << " ann_delayed=" << mvdb_stage8_ann_delayed
              << " neg_hits=" << mvdb_stage8_negative_hits
              << " neg_evictions=" << mvdb_stage8_negative_evictions
              << " known_marks=" << mvdb_stage8_known_col_marks
              << " known_hits=" << mvdb_stage8_known_col_hits
              << " ivf_peak_rejects=" << mvdb_stage8_ivf_peak_rejects
              << " preads=" << mvdb_stage8_pread_attempts
              << " rowdecodes=" << mvdb_stage8_row_decodes
              << " recfills=" << mvdb_stage8_recovery_window_fills
              << " walcap_last=" << mvdb_stage1_wal_capacity_last
              << " walcap_max=" << mvdb_stage1_wal_capacity_max
              << " eq_rejects=" << mvdb_stage1_equality_preflight_rejects
              << " eq_reject_need=" << mvdb_stage1_equality_reject_need
              << " eq_reject_budget=" << mvdb_stage1_equality_reject_budget
              << " eq_order=" << mvdb_stage1_equality_order_requested
              << " ext_peak_rejects=" << mvdb_stage1_extension_peak_rejects
              << " ext_peak_need=" << mvdb_stage1_extension_peak_need
              << " ext_peak_budget=" << mvdb_stage1_extension_peak_budget;
}

}  // namespace

int main(int argc, char **argv) {
    if (argc != 2) {
        std::cerr << "usage: stage1_counter_helper <data-dir>\n";
        return 2;
    }
    try {
        mvdb::Database db(argv[1]);
        db.open();
        std::string sql;
        size_t step = 0;
        while (std::getline(std::cin, sql)) {
            if (sql.empty()) continue;
            if (sql == "#state") {
                std::cout << "STATE";
                print_state_fields(db);
                std::cout << "\n";
                continue;
            }
            if (sql.rfind("#budget ", 0) == 0) {
                const size_t budget =
                    static_cast<size_t>(std::stoull(sql.substr(8)));
                db.test_set_compact_budget(budget);
                std::cout << "HOOK budget=" << budget << "\n";
                continue;
            }
            if (sql.rfind("#table ", 0) == 0) {
                print_table_state(db, sql.substr(7));
                continue;
            }
            if (sql.rfind("#readrow ", 0) == 0) {
                std::istringstream fields(sql.substr(9));
                std::string table;
                long long key = 0;
                fields >> table >> key;
                try {
                    mvdb::Row row;
                    if (!db.test_read_row_uncached_by_key(
                            table, static_cast<int64_t>(key), row)) {
                        std::cout << "ROWREAD missing table=" << table
                                  << " key=" << key << "\n";
                    } else {
                        std::cout << "ROWREAD ok table=" << table
                                  << " pk=" << row.pk
                                  << " values=" << row.values.size() << "\n";
                    }
                } catch (const mvdb::DbError &error) {
                    std::cout << "ROWREAD error table=" << table
                              << " key=" << key
                              << " code=" << error.code << "\n";
                }
                continue;
            }
            try {
                db.execute(sql, "exact");
            } catch (const mvdb::DbError &error) {
                std::cerr << "SQL error " << error.code << ": "
                          << error.what() << "\n";
                return 1;
            }
            ++step;
            std::cout << "STEP " << step
                      << " CANDIDATES=" << mvdb_stage1_candidate_rows
                      << " FULL=" << mvdb_stage1_full_scan_rows
                      << " LOOKUPS=" << mvdb_stage1_eq_lookups
                      << " ABSENT=" << mvdb_stage1_eq_absent;
            print_state_fields(db);
            std::cout << "\n";
        }
        std::cout << "STATE";
        print_state_fields(db);
        std::cout << "\n";
        db.close();
        std::cout << "CANDIDATES=" << mvdb_stage1_candidate_rows
                  << " FULL=" << mvdb_stage1_full_scan_rows
                  << " LOOKUPS=" << mvdb_stage1_eq_lookups
                  << " ABSENT=" << mvdb_stage1_eq_absent;
        print_state_fields(db);
        std::cout << "\n";
        return 0;
    } catch (const std::exception &error) {
        std::cerr << "fatal: " << error.what() << "\n";
        return 1;
    }
}
