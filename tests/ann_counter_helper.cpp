// Test-only focused ANN harness.  It links the production database sources
// with MVDB_STAGE2_TEST_COUNTERS so routing, IVF eligibility, probe counts and
// exact-rerank counts can be asserted without changing public JSONL output.
// Lines are "E <sql>", "A <sql>" or "#state"; query rows are printed as JSON.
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
extern uint64_t mvdb_stage2_ann_complete_underfulls;
extern uint64_t mvdb_stage2_ann_incomplete_underfulls;
extern uint64_t mvdb_stage2_ann_flat_builds;
extern uint64_t mvdb_stage2_ann_cluster_builds;
extern uint64_t mvdb_stage2_ann_budget_need;
extern uint64_t mvdb_stage2_ann_budget_limit;
extern uint64_t mvdb_stage2_exact_simd_rows;
extern uint64_t mvdb_stage2_exact_certified_skips;
extern uint64_t mvdb_stage2_exact_scalar_rechecks;
extern int mvdb_stage2_test_exact_state();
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
              << " compact_valid=" << (db.test_compact_valid() ? 1 : 0)
              << " compact_epoch=" << db.test_compact_epoch()
              << " index_epoch=" << db.test_index_epoch()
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
              << " exact_state=" << mvdb_stage2_test_exact_state()
              << " budget_need=" << mvdb_stage2_ann_budget_need
              << " budget_limit=" << mvdb_stage2_ann_budget_limit << "\n";
}

}  // namespace

int main(int argc, char **argv) {
    if (argc != 2) {
        std::cerr << "usage: ann_counter_helper <data-dir>\n";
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
