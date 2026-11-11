// Test-only harness: links the production source with MVDB_STAGE1_TEST_COUNTERS
// so a focused test can prove equality postings reduce examined rows.  It is
// never part of the runtime image or normal Makefile target.
#include <cstdint>
#include <iostream>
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
}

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
                std::cout << "STATE row_cache=" << db.test_row_cache_bytes()
                          << " limit=" << db.test_row_cache_limit()
                          << " compact=" << db.test_compact_bytes()
                          << " valid=" << (db.test_compact_valid() ? 1 : 0)
                          << " scalars=" << db.test_compact_scalars()
                          << " equality=" << db.test_compact_equality()
                          << " walcap_last=" << mvdb_stage1_wal_capacity_last
                          << " walcap_max=" << mvdb_stage1_wal_capacity_max
                          << " eq_rejects=" << mvdb_stage1_equality_preflight_rejects
                          << " eq_reject_need=" << mvdb_stage1_equality_reject_need
                          << " eq_reject_budget=" << mvdb_stage1_equality_reject_budget
                          << " eq_order=" << mvdb_stage1_equality_order_requested
                          << " ext_peak_rejects=" << mvdb_stage1_extension_peak_rejects
                          << " ext_peak_need=" << mvdb_stage1_extension_peak_need
                          << " ext_peak_budget=" << mvdb_stage1_extension_peak_budget
                          << "\n";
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
                      << " ABSENT=" << mvdb_stage1_eq_absent
                      << " row_cache=" << db.test_row_cache_bytes()
                      << " limit=" << db.test_row_cache_limit()
                      << " compact=" << db.test_compact_bytes()
                      << " valid=" << (db.test_compact_valid() ? 1 : 0)
                      << " scalars=" << db.test_compact_scalars()
                      << " equality=" << db.test_compact_equality()
                      << " walcap_last=" << mvdb_stage1_wal_capacity_last
                      << " walcap_max=" << mvdb_stage1_wal_capacity_max
                      << " eq_rejects=" << mvdb_stage1_equality_preflight_rejects
                      << " eq_reject_need=" << mvdb_stage1_equality_reject_need
                      << " eq_reject_budget=" << mvdb_stage1_equality_reject_budget
                      << " eq_order=" << mvdb_stage1_equality_order_requested
                          << " ext_peak_rejects=" << mvdb_stage1_extension_peak_rejects
                          << " ext_peak_need=" << mvdb_stage1_extension_peak_need
                          << " ext_peak_budget=" << mvdb_stage1_extension_peak_budget
                      << "\n";
        }
        std::cout << "STATE row_cache=" << db.test_row_cache_bytes()
                  << " limit=" << db.test_row_cache_limit()
                  << " compact=" << db.test_compact_bytes()
                  << " valid=" << (db.test_compact_valid() ? 1 : 0)
                  << " scalars=" << db.test_compact_scalars()
                  << " equality=" << db.test_compact_equality()
                  << " walcap_last=" << mvdb_stage1_wal_capacity_last
                  << " walcap_max=" << mvdb_stage1_wal_capacity_max
                  << " eq_rejects=" << mvdb_stage1_equality_preflight_rejects
                  << " eq_reject_need=" << mvdb_stage1_equality_reject_need
                  << " eq_reject_budget=" << mvdb_stage1_equality_reject_budget
                  << " eq_order=" << mvdb_stage1_equality_order_requested
                          << " ext_peak_rejects=" << mvdb_stage1_extension_peak_rejects
                          << " ext_peak_need=" << mvdb_stage1_extension_peak_need
                          << " ext_peak_budget=" << mvdb_stage1_extension_peak_budget
                  << "\n";
        db.close();
        std::cout << "CANDIDATES=" << mvdb_stage1_candidate_rows
                  << " FULL=" << mvdb_stage1_full_scan_rows
                  << " LOOKUPS=" << mvdb_stage1_eq_lookups
                  << " ABSENT=" << mvdb_stage1_eq_absent
                  << " row_cache=" << db.test_row_cache_bytes()
                  << " limit=" << db.test_row_cache_limit()
                  << " compact=" << db.test_compact_bytes()
                  << " valid=" << (db.test_compact_valid() ? 1 : 0)
                  << " scalars=" << db.test_compact_scalars()
                  << " equality=" << db.test_compact_equality()
                  << " walcap_last=" << mvdb_stage1_wal_capacity_last
                  << " walcap_max=" << mvdb_stage1_wal_capacity_max
                  << " eq_rejects=" << mvdb_stage1_equality_preflight_rejects
                  << " eq_reject_need=" << mvdb_stage1_equality_reject_need
                  << " eq_reject_budget=" << mvdb_stage1_equality_reject_budget
                  << " eq_order=" << mvdb_stage1_equality_order_requested
                  << " ext_peak_rejects=" << mvdb_stage1_extension_peak_rejects
                  << " ext_peak_need=" << mvdb_stage1_extension_peak_need
                  << " ext_peak_budget=" << mvdb_stage1_extension_peak_budget
                  << "\n";
        return 0;
    } catch (const std::exception &error) {
        std::cerr << "fatal: " << error.what() << "\n";
        return 1;
    }
}
