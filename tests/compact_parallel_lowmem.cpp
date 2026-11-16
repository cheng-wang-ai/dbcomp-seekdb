// Bounded compact-budget fallback/activation; not a cgroup OOM substitute.
#include "db.h"
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <string>
#include <system_error>
#include <unistd.h>

extern "C" {
extern int mvdb_test_parallel_mode;
extern uint64_t mvdb_test_parallel_queries;
}

namespace {
uint64_t load_u64(const uint64_t &v) { return __atomic_load_n(&v, __ATOMIC_RELAXED); }
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const std::filesystem::path base(argv[1]);
    std::error_code ec;
    std::filesystem::create_directories(base, ec);
    if (ec) return 1;
    std::filesystem::path data =
        base / ("r85-lowmem-" + std::to_string(static_cast<long long>(::getpid())));
    for (int n = 1; std::filesystem::exists(data); ++n)
        data = base / ("r85-lowmem-" + std::to_string(static_cast<long long>(::getpid())) + "-" + std::to_string(n));
    std::filesystem::create_directories(data, ec);
    if (ec) return 1;
    std::string vector = "[0.25";
    for (int i = 1; i < 128; ++i) vector += ",0";
    vector.push_back(']');
    std::string zero = "[0";
    for (int i = 1; i < 128; ++i) zero += ",0";
    zero.push_back(']');
    try {
        mvdb::Database db(data.string());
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
        const std::string q = "SELECT id, L2_DISTANCE(embedding, '" + zero +
                              "') AS distance FROM docs ORDER BY distance, id LIMIT 10;";
        db.test_set_compact_budget(64 * 1024);
        mvdb_test_parallel_mode = 1;
        const uint64_t before = load_u64(mvdb_test_parallel_queries);
        const auto tight = db.execute(q, "exact");
        if (tight.rows.size() != 10 || load_u64(mvdb_test_parallel_queries) != before) return 1;
        db.test_set_compact_budget(16 * 1024 * 1024);
        const auto normal = db.execute(q, "exact");
        if (normal.rows.size() != 10 || load_u64(mvdb_test_parallel_queries) <= before) return 1;
        db.close();
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL: %s\n", e.what());
        std::filesystem::remove_all(data, ec);
        return 1;
    }
    std::filesystem::remove_all(data, ec);
    std::puts("compact_parallel_lowmem: PASS");
    return 0;
}
