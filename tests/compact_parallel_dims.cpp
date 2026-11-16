// Lightweight 127/129 exact-path parallel differential; 128 is covered by
// compact_parallel_state.  Needs an argv workspace data directory.
#include "db.h"
#include <cstdio>
#include <cstring>
#include <exception>
#include <filesystem>
#include <string>
#include <unistd.h>
#include <vector>

extern "C" {
extern int mvdb_test_parallel_mode;
extern uint64_t mvdb_test_parallel_queries;
}

namespace {
int failures = 0;
uint64_t load_u64(const uint64_t &v) { return __atomic_load_n(&v, __ATOMIC_RELAXED); }
void check(bool ok, const char *m) { if (!ok) { std::fprintf(stderr, "FAIL: %s\n", m); ++failures; } }
std::string vec(int dim, const char *first) {
    std::string s = std::string("[") + first;
    for (int i = 1; i < dim; ++i) s += ",0";
    s.push_back(']');
    return s;
}
struct Row { int64_t id; double d; };
std::vector<Row> result(const mvdb::ExecResult &r) {
    std::vector<Row> out;
    for (const auto &row : r.rows) {
        double d = 0.0;
        if (row.size() < 2 || row[0].kind != mvdb::OutValue::Kind::Integer) continue;
        if (row[1].kind == mvdb::OutValue::Kind::Double) d = row[1].real;
        else if (row[1].kind == mvdb::OutValue::Kind::Float) d = row[1].number;
        else if (row[1].kind == mvdb::OutValue::Kind::Integer) d = row[1].integer;
        out.push_back({row[0].integer, d});
    }
    return out;
}
void run_dim(mvdb::Database &db, int dim) {
    const std::string table = "docs_" + std::to_string(dim);
    db.execute("CREATE TABLE " + table +
               " (id BIGINT PRIMARY KEY, category VARCHAR(8), embedding VECTOR(" +
               std::to_string(dim) + "));", "exact");
    const std::string v = vec(dim, "0.25");
    for (int start = 1; start <= 4096; start += 100) {
        std::string sql = "INSERT INTO " + table + " VALUES ";
        for (int id = start; id < start + 100; ++id) {
            if (id != start) sql.push_back(',');
            sql += "(" + std::to_string(id) + ",'keep','" + v + "')";
        }
        sql.push_back(';');
        db.execute(sql, "exact");
    }
    const std::string q = "SELECT id, L2_DISTANCE(embedding, '" + vec(dim, "0") +
                          "') AS distance FROM " + table +
                          " ORDER BY distance, id LIMIT 10;";
    mvdb_test_parallel_mode = -1;
    const auto serial = result(db.execute(q, "exact"));
    const uint64_t before = load_u64(mvdb_test_parallel_queries);
    mvdb_test_parallel_mode = 1;
    const auto parallel = result(db.execute(q, "exact"));
    check(load_u64(mvdb_test_parallel_queries) > before, "dim parallel activation");
    check(serial.size() == parallel.size(), "dim result size");
    for (size_t i = 0; i < serial.size() && i < parallel.size(); ++i) {
        check(serial[i].id == parallel[i].id, "dim id order");
        check(std::memcmp(&serial[i].d, &parallel[i].d, sizeof(double)) == 0,
              "dim distance bits");
    }
    mvdb_test_parallel_mode = 0;
}
}  // namespace
int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const std::filesystem::path base(argv[1]);
    std::error_code ec;
    std::filesystem::create_directories(base, ec);
    if (ec) return 1;
    std::filesystem::path data =
        base / ("r85-dims-" + std::to_string(static_cast<long long>(::getpid())));
    for (int n = 1; std::filesystem::exists(data); ++n)
        data = base / ("r85-dims-" + std::to_string(static_cast<long long>(::getpid())) + "-" + std::to_string(n));
    std::filesystem::create_directories(data, ec);
    if (ec) return 1;
    try {
        mvdb::Database db(data.string());
        db.open();
        run_dim(db, 127);
        run_dim(db, 129);
        db.close();
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL: %s\n", e.what());
        ++failures;
    }
    std::filesystem::remove_all(data, ec);
    if (failures) return 1;
    std::puts("compact_parallel_dims: PASS");
    return 0;
}
