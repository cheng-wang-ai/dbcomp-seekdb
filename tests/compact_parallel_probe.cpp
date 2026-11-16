// Docker 2CPU/1CPU activation probe; not part of product performance runs.
#include "db.h"
#include <cstdint>
#include <cstdio>
#include <string>

namespace {
uint64_t load_u64(const uint64_t &v) { return __atomic_load_n(&v, __ATOMIC_RELAXED); }
}

extern "C" {
extern uint64_t mvdb_test_parallel_queries;
extern uint64_t mvdb_test_parallel_main_rows;
extern uint64_t mvdb_test_parallel_worker_rows;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    std::string vector = "[0.25";
    for (int i = 1; i < 128; ++i) vector += ",0";
    vector.push_back(']');
    std::string query_vector = "[0";
    for (int i = 1; i < 128; ++i) query_vector += ",0";
    query_vector.push_back(']');
    mvdb::Database db(argv[1]);
    db.open();
    db.execute("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "embedding VECTOR(128));", "exact");
    for (int start = 1; start <= 4096; start += 100) {
        std::string sql = "INSERT INTO docs VALUES ";
        for (int id = start; id < start + 100; ++id) {
            if (id != start) sql.push_back(',');
            sql += "(" + std::to_string(id) + ",'keep','" + vector + "')";
        }
        sql.push_back(';');
        db.execute(sql, "exact");
    }
    const auto result = db.execute(
        "SELECT id, L2_DISTANCE(embedding, '" + query_vector +
            "') AS distance FROM docs ORDER BY distance, id LIMIT 10;",
        "exact");
    std::printf("PARALLEL_QUERIES=%llu MAIN_ROWS=%llu WORKER_ROWS=%llu "
                "WORKER_STARTED=%d ROWS=%zu\n",
                static_cast<unsigned long long>(load_u64(mvdb_test_parallel_queries)),
                static_cast<unsigned long long>(load_u64(mvdb_test_parallel_main_rows)),
                static_cast<unsigned long long>(load_u64(mvdb_test_parallel_worker_rows)),
                db.test_parallel_worker_started() ? 1 : 0, result.rows.size());
    db.close();
    return result.rows.size() == 10 ? 0 : 1;
}
