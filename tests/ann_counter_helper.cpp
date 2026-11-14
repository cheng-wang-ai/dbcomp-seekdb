// Test-only focused ANN harness.  It links the production database sources
// with MVDB_STAGE1_TEST_COUNTERS and MVDB_STAGE2_TEST_COUNTERS so routing, IVF
// eligibility, probe counts, exact-rerank counts and compact extension/stack
// winner counters can be asserted without changing public JSONL output.
// Lines are "E <sql>", "A <sql>", "#state", "#table <name>",
// "#budget <bytes>", or the opt-in one-shot
// "#fail-next-extension-install"/"#fail-next-exact-prep" fault commands;
// query rows are printed as JSON.
#include <cstdint>
#include <iostream>
#include <string>
#include <vector>

#include "db.h"
#include "json.h"
#include "util.h"

extern "C" {
extern uint64_t mvdb_stage2_ann_build_attempts;
extern uint64_t mvdb_stage2_ann_builds;
extern uint64_t mvdb_stage2_ann_build_rejects;
extern uint64_t mvdb_stage2_ann_queries;
extern uint64_t mvdb_stage2_ann_exact_fallbacks;
extern uint64_t mvdb_stage2_ann_simd_queries;
extern uint64_t mvdb_stage2_ann_probes;
extern uint64_t mvdb_stage2_ann_clusters;
extern uint64_t mvdb_stage2_ann_candidates;
extern uint64_t mvdb_stage2_ann_shortlist;
extern uint64_t mvdb_stage2_ann_exact_reranks;
extern uint64_t mvdb_stage2_ann_nprobe_last;
extern uint64_t mvdb_stage2_ann_contiguous_queries;
extern uint64_t mvdb_stage2_ann_contiguous_rows;
extern uint64_t mvdb_stage2_ann_eq_bucket_queries;
extern uint64_t mvdb_stage2_ann_eq_bucket_rows;
extern uint64_t mvdb_stage2_ann_quality_ppm;
extern uint64_t mvdb_stage2_ann_skipped_clusters;
extern uint64_t mvdb_stage2_ann_proactive_truncations;
extern uint64_t mvdb_stage2_ann_preflight_fallbacks;
extern uint64_t mvdb_stage2_ann_mandatory_probes_last;
extern uint64_t mvdb_stage2_ann_complete_underfulls;
extern uint64_t mvdb_stage2_ann_incomplete_underfulls;
extern uint64_t mvdb_stage2_ann_flat_builds;
extern uint64_t mvdb_stage2_ann_cluster_builds;
extern uint64_t mvdb_stage2_ann_budget_need;
extern uint64_t mvdb_stage2_ann_budget_limit;
extern uint64_t mvdb_stage2_ann_heap_stack_queries;
extern uint64_t mvdb_stage2_ann_heap_vector_queries;
extern uint64_t mvdb_stage2_ann_heap_replacements;
extern uint64_t mvdb_stage2_exact_simd_rows;
extern uint64_t mvdb_stage2_exact_certified_skips;
extern uint64_t mvdb_stage2_exact_scalar_rechecks;
extern uint64_t mvdb_stage2_exact_screen_backoff_rows;
extern uint64_t mvdb_stage2_exact_screen_recoveries;
extern uint64_t mvdb_stage2_exact_query_prep_stack_queries;
extern uint64_t mvdb_stage2_exact_query_prep_heap_queries;
extern uint64_t mvdb_stage2_exact_query_prep_failures;
extern uint64_t mvdb_stage2_exact_prepared_stack_rows;
extern uint64_t mvdb_stage2_exact_prepared_heap_rows;
extern uint64_t mvdb_stage2_exact_float_query_rows;
extern int mvdb_stage2_test_exact_prep_throw;
extern uint64_t mvdb_stage1_candidate_rows;
extern uint64_t mvdb_stage1_full_scan_rows;
extern uint64_t mvdb_stage1_extension_peak_rejects;
extern uint64_t mvdb_stage1_extension_peak_need;
extern uint64_t mvdb_stage1_extension_peak_budget;
extern uint64_t mvdb_stage1_compact_winner_replacements;
extern uint64_t mvdb_stage1_extension_attempts;
extern uint64_t mvdb_stage1_extension_pre_mutation_rejects;
extern uint64_t mvdb_stage1_extension_post_install_failures;
extern int mvdb_stage1_test_extension_install_throw;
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
extern int mvdb_stage2_test_exact_state();
extern int mvdb_stage2_ann_heap_oracle();
}

namespace {

void append_value(std::string &out, const mvdb::OutValue &value) {
    switch (value.kind) {
        case mvdb::OutValue::Kind::Integer:
            out += mvdb::format_int(value.integer);
            break;
        case mvdb::OutValue::Kind::String:
            mvdb::append_json_string(out, value.text);
            break;
        case mvdb::OutValue::Kind::Float:
            out += mvdb::format_float(value.number);
            break;
        case mvdb::OutValue::Kind::Double:
            out += mvdb::format_double(value.real);
            break;
        case mvdb::OutValue::Kind::Vector:
            out.push_back('[');
            for (size_t i = 0; i < value.vector.size(); ++i) {
                if (i != 0) out.push_back(',');
                out += mvdb::format_float(value.vector[i]);
            }
            out.push_back(']');
            break;
    }
}

void print_state(const mvdb::Database &db) {
    std::cout << "STATE ivf_valid=" << (db.test_ann_ivf_valid() ? 1 : 0)
              << " ivf_bytes=" << db.test_ann_ivf_bytes()
              << " ivf_clusters=" << db.test_ann_ivf_clusters()
              << " ivf_postings=" << db.test_ann_ivf_postings()
              << " ivf_mode=" << db.test_ann_ivf_mode()
              << " ivf_row_count=" << db.test_ann_ivf_row_count()
              << " allow_pruning=" << (db.test_ann_ivf_allow_pruning() ? 1 : 0)
              << " max_radius_ppm="
              << static_cast<uint64_t>(db.test_ann_ivf_max_radius() * 1000000.0)
              << " compact=" << db.test_compact_bytes()
              << " resident_tables=" << db.test_compact_resident_tables()
              << " stashed_bytes=" << db.test_compact_stashed_bytes()
              << " compact_valid=" << (db.test_compact_valid() ? 1 : 0)
              << " compact_scalars=" << db.test_compact_scalars()
              << " compact_equality=" << db.test_compact_equality()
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
              << " cache_entries=" << db.test_row_cache_entries()
              << " cache_hits=" << db.test_row_cache_hits()
              << " cache_misses=" << db.test_row_cache_misses()
              << " eq_validated="
              << (db.test_compact_equality_validated() ? 1 : 0)
              << " compact_epoch=" << db.test_compact_epoch()
              << " index_epoch=" << db.test_index_epoch()
              << " extension_peak_rejects="
              << mvdb_stage1_extension_peak_rejects
              << " extension_peak_need=" << mvdb_stage1_extension_peak_need
              << " extension_peak_budget="
              << mvdb_stage1_extension_peak_budget
              << " extension_attempts=" << mvdb_stage1_extension_attempts
              << " extension_pre_mutation_rejects="
              << mvdb_stage1_extension_pre_mutation_rejects
              << " extension_post_install_failures="
              << mvdb_stage1_extension_post_install_failures
              << " exact_candidates=" << mvdb_stage1_candidate_rows
              << " exact_full_scan_rows=" << mvdb_stage1_full_scan_rows
              << " winner_replacements="
              << mvdb_stage1_compact_winner_replacements
              << " extension_failure_armed="
              << mvdb_stage1_test_extension_install_throw
              << " ann_negative=" << (db.test_ann_negative_valid() ? 1 : 0)
              << " ann_negative_need=" << db.test_ann_negative_need()
              << " ann_negative_budget=" << db.test_ann_negative_budget()
              << " build_attempts=" << mvdb_stage2_ann_build_attempts
              << " builds=" << mvdb_stage2_ann_builds
              << " build_rejects=" << mvdb_stage2_ann_build_rejects
              << " queries=" << mvdb_stage2_ann_queries
              << " fallbacks=" << mvdb_stage2_ann_exact_fallbacks
              << " simd=" << mvdb_stage2_ann_simd_queries
              << " probes=" << mvdb_stage2_ann_probes
              << " clusters=" << mvdb_stage2_ann_clusters
              << " candidates=" << mvdb_stage2_ann_candidates
              << " shortlist=" << mvdb_stage2_ann_shortlist
              << " reranks=" << mvdb_stage2_ann_exact_reranks
              << " nprobe_last=" << mvdb_stage2_ann_nprobe_last
              << " contiguous_queries="
              << mvdb_stage2_ann_contiguous_queries
              << " contiguous_rows=" << mvdb_stage2_ann_contiguous_rows
              << " eq_bucket_queries="
              << mvdb_stage2_ann_eq_bucket_queries
              << " eq_bucket_rows=" << mvdb_stage2_ann_eq_bucket_rows
              << " quality_ppm=" << mvdb_stage2_ann_quality_ppm
              << " skipped=" << mvdb_stage2_ann_skipped_clusters
              << " proactive_truncations="
              << mvdb_stage2_ann_proactive_truncations
              << " preflight_fallbacks=" << mvdb_stage2_ann_preflight_fallbacks
              << " mandatory_probes_last=" << mvdb_stage2_ann_mandatory_probes_last
              << " complete_underfulls="
              << mvdb_stage2_ann_complete_underfulls
              << " incomplete_underfulls="
              << mvdb_stage2_ann_incomplete_underfulls
              << " flat_builds=" << mvdb_stage2_ann_flat_builds
              << " cluster_builds=" << mvdb_stage2_ann_cluster_builds
              << " exact_simd_rows=" << mvdb_stage2_exact_simd_rows
              << " exact_certified_skips="
              << mvdb_stage2_exact_certified_skips
              << " exact_scalar_rechecks="
              << mvdb_stage2_exact_scalar_rechecks
              << " exact_screen_backoff_rows="
              << mvdb_stage2_exact_screen_backoff_rows
              << " exact_screen_recoveries="
              << mvdb_stage2_exact_screen_recoveries
              << " exact_prep_stack_queries="
              << mvdb_stage2_exact_query_prep_stack_queries
              << " exact_prep_heap_queries="
              << mvdb_stage2_exact_query_prep_heap_queries
              << " exact_prep_failures="
              << mvdb_stage2_exact_query_prep_failures
              << " exact_prepared_stack_rows="
              << mvdb_stage2_exact_prepared_stack_rows
              << " exact_prepared_heap_rows="
              << mvdb_stage2_exact_prepared_heap_rows
              << " exact_float_query_rows="
              << mvdb_stage2_exact_float_query_rows
              << " exact_state=" << mvdb_stage2_test_exact_state()
              << " budget_need=" << mvdb_stage2_ann_budget_need
              << " budget_limit=" << mvdb_stage2_ann_budget_limit
              << " heap_stack_queries="
              << mvdb_stage2_ann_heap_stack_queries
              << " heap_vector_queries="
              << mvdb_stage2_ann_heap_vector_queries
              << " heap_replacements=" << mvdb_stage2_ann_heap_replacements
              << "\n";
}

void print_table_state(const mvdb::Database &db, const std::string &name) {
    std::cout << "TSTATE name=" << name
              << " data_epoch=" << db.test_table_data_epoch(name)
              << " churn=" << (db.test_table_churn_active(name) ? 1 : 0)
              << " churn_epoch=" << db.test_table_churn_epoch(name)
              << " ever_published="
              << (db.test_table_compact_ever_published(name) ? 1 : 0)
              << " view_epoch=" << db.test_table_compact_view_epoch(name)
              << " topk=" << db.test_table_topk_queries(name)
              << " ann=" << db.test_table_ann_queries(name) << "\n";
}

}  // namespace

int main(int argc, char **argv) {
    if (argc == 2 && std::string(argv[1]) == "--heap-oracle") {
        // The shared production storage oracle runs before any Database is
        // opened and does not touch the on-disk format or JSONL protocol.
        const int status = mvdb_stage2_ann_heap_oracle();
        std::cout << "HEAP-ORACLE " << (status == 0 ? "PASS" : "FAIL")
                  << " status=" << status << "\n";
        return status == 0 ? 0 : 1;
    }
    if (argc != 2) {
        std::cerr << "usage: ann_counter_helper <data-dir>|--heap-oracle\n";
        return 2;
    }
    try {
        mvdb::Database db(argv[1]);
        db.open();
        std::string line;
        size_t step = 0;
        while (std::getline(std::cin, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.empty()) continue;
            if (line == "#state") {
                print_state(db);
                continue;
            }
            if (line.rfind("#budget ", 0) == 0) {
                const size_t budget =
                    static_cast<size_t>(std::stoull(line.substr(8)));
                db.test_set_compact_budget(budget);
                std::cout << "HOOK budget=" << budget << "\n";
                continue;
            }
            if (line.rfind("#table ", 0) == 0) {
                print_table_state(db, line.substr(7));
                continue;
            }
            if (line == "#fail-next-extension-install") {
                // Test-only one-shot fault injection at the first committed
                // destination move of the next compact scalar extension.
                mvdb_stage1_test_extension_install_throw = 1;
                std::cout << "HOOK extension-install-failure armed\n";
                continue;
            }
            if (line == "#fail-next-exact-prep") {
                // Test-only one-shot fault injection into the next heap
                // prepared-query allocation; the production catch must fall
                // back to the float-query kernel without an SQL error.
                mvdb_stage2_test_exact_prep_throw = 1;
                std::cout << "HOOK exact-query-prep-failure armed\n";
                continue;
            }
            if (line.rfind("E ", 0) == 0 || line.rfind("A ", 0) == 0) {
                const bool ann = line[0] == 'A';
                const std::string sql = line.substr(2);
                ++step;
                try {
                    mvdb::ExecResult result =
                        db.execute(sql, ann ? "ann" : "exact");
                    std::cout << "STEP " << step << " MODE "
                              << (ann ? "A" : "E") << " ROWS "
                              << result.rows.size() << "\n";
                    for (const auto &row : result.rows) {
                        std::string out = "ROW [";
                        for (size_t i = 0; i < row.size(); ++i) {
                            if (i != 0) out.push_back(',');
                            append_value(out, row[i]);
                        }
                        out += "]";
                        std::cout << out << "\n";
                    }
                    std::cout << "END\n";
                } catch (const mvdb::DbError &error) {
                    std::cout << "ERROR code=" << error.code << " message="
                              << mvdb::json_quote(error.what()) << "\n";
                }
                continue;
            }
            std::cout << "ERROR code=bad_helper_command message="
                      << mvdb::json_quote(line) << "\n";
        }
        print_state(db);
        db.close();
        std::cout << "FINAL\n";
        return 0;
    } catch (const std::exception &error) {
        std::cerr << "fatal: " << error.what() << "\n";
        return 1;
    }
}
