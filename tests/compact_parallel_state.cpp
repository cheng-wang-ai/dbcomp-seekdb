// Focused R85 parallel compact scan differential/state test.
// Uses only an argv workspace directory; creates/removes its own child.
#include "db.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cfenv>
#include <exception>
#include <filesystem>
#include <string>
#include <system_error>
#include <unistd.h>
#include <vector>

extern "C" {
extern int mvdb_test_parallel_mode;
extern int mvdb_test_parallel_start_fail;
extern int mvdb_test_parallel_task_throw;
extern uint64_t mvdb_test_parallel_queries;
extern uint64_t mvdb_test_parallel_main_rows;
extern uint64_t mvdb_test_parallel_worker_rows;
}

namespace {
int failures = 0;
uint64_t load_u64(const uint64_t &v) { return __atomic_load_n(&v, __ATOMIC_RELAXED); }
void check(bool ok, const char *msg) {
    if (!ok) { std::fprintf(stderr, "FAIL: %s\n", msg); ++failures; }
}
std::string vector_literal() {
    std::string out = "[0.25";
    for (int i = 1; i < 128; ++i) out += ",0";
    out.push_back(']');
    return out;
}
std::string zero_vector() {
    std::string out = "[0";
    for (int i = 1; i < 128; ++i) out += ",0";
    out.push_back(']');
    return out;
}
void create_table(mvdb::Database &db) {
    db.execute("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "embedding VECTOR(128));", "exact");
}
void insert_batch(mvdb::Database &db, int start) {
    const std::string v = vector_literal();
    std::string sql = "INSERT INTO docs VALUES ";
    for (int id = start; id < start + 100; ++id) {
        if (id != start) sql.push_back(',');
        sql += "(" + std::to_string(id) + ",'" +
               (id % 2 == 0 ? "keep" : "other") + "','" + v + "')";
    }
    sql.push_back(';');
    db.execute(sql, "exact");
}
void fill(mvdb::Database &db, int rows) {
    for (int start = 1; start <= rows; start += 100) insert_batch(db, start);
}
mvdb::ExecResult query(mvdb::Database &db, int k, bool filtered) {
    return db.execute("SELECT id, L2_DISTANCE(embedding, '" + zero_vector() +
                          "') AS distance FROM docs" +
                          (filtered ? " WHERE category='keep'" : "") +
                          " ORDER BY distance, id LIMIT " + std::to_string(k) + ";",
                      "exact");
}
bool numeric(const mvdb::OutValue &v, double &out) {
    if (v.kind == mvdb::OutValue::Kind::Integer) { out = v.integer; return true; }
    if (v.kind == mvdb::OutValue::Kind::Float) { out = v.number; return true; }
    if (v.kind == mvdb::OutValue::Kind::Double) { out = v.real; return true; }
    return false;
}
void same(const mvdb::ExecResult &a, const mvdb::ExecResult &b, const char *label) {
    check(a.rows.size() == b.rows.size(), label);
    const size_t n = std::min(a.rows.size(), b.rows.size());
    for (size_t i = 0; i < n; ++i) {
        check(a.rows[i].size() == 2 && b.rows[i].size() == 2, label);
        if (a.rows[i].size() < 2 || b.rows[i].size() < 2) continue;
        check(a.rows[i][0].kind == mvdb::OutValue::Kind::Integer &&
                  b.rows[i][0].kind == mvdb::OutValue::Kind::Integer,
              label);
        check(a.rows[i][0].integer == b.rows[i][0].integer, label);
        double da = 0.0, db = 0.0;
        check(numeric(a.rows[i][1], da) && numeric(b.rows[i][1], db), label);
        check(std::memcmp(&da, &db, sizeof(double)) == 0, label);
    }
}
void differential(mvdb::Database &db, int k, bool filtered, const char *label) {
    mvdb_test_parallel_mode = -1;
    const auto serial = query(db, k, filtered);
    const uint64_t before = load_u64(mvdb_test_parallel_queries);
    mvdb_test_parallel_mode = 1;
    const auto parallel = query(db, k, filtered);
    check(load_u64(mvdb_test_parallel_queries) > before, "parallel activation");
    same(serial, parallel, label);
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
        base / ("r85-parallel-" + std::to_string(static_cast<long long>(::getpid())));
    for (int n = 1; std::filesystem::exists(data); ++n) {
        data = base / ("r85-parallel-" +
                       std::to_string(static_cast<long long>(::getpid())) +
                       "-" + std::to_string(n));
    }
    std::filesystem::create_directories(data, ec);
    if (ec) return 1;
    try {
        mvdb::Database db(data.string());
        db.open();
        create_table(db);
        fill(db, 8200);
        differential(db, 1, false, "k1 unfiltered");
        differential(db, 10, false, "k10 unfiltered");
        differential(db, 64, false, "k64 unfiltered");
        differential(db, 10, true, "k10 filtered");
        differential(db, 64, true, "k64 filtered");
        check(load_u64(mvdb_test_parallel_main_rows) > 0, "main rows scanned");
        check(load_u64(mvdb_test_parallel_worker_rows) > 0, "worker rows scanned");

        db.execute("UPDATE docs SET embedding='" + vector_literal() +
                       "' WHERE id=2;", "exact");
        for (int i = 0; i < 8; ++i) query(db, 10, true);
        differential(db, 10, true, "post-update");

        db.execute("BEGIN;", "exact");
        insert_batch(db, 8201);
        check(query(db, 10, false).rows.size() == 10, "tx query result");
        db.execute("ROLLBACK;", "exact");
        differential(db, 10, false, "post-rollback");

        mvdb_test_parallel_mode = -1;
        const auto fallback_expected = query(db, 10, false);
        mvdb_test_parallel_start_fail = 1;
        mvdb_test_parallel_mode = 1;
        const uint64_t no_start = load_u64(mvdb_test_parallel_queries);
        const auto fallback = query(db, 10, false);
        check(load_u64(mvdb_test_parallel_queries) == no_start, "start failure fallback");
        same(fallback_expected, fallback, "start failure bits/ids");
        mvdb_test_parallel_start_fail = 0;

        mvdb_test_parallel_task_throw = 1;
        mvdb_test_parallel_mode = 1;
        const auto after_throw = query(db, 10, false);
        same(fallback_expected, after_throw, "worker exception bits/ids");
        mvdb_test_parallel_mode = 0;
        mvdb_test_parallel_task_throw = 0;

        // Forced activation must still respect the main FP guard: non-default
        // rounding is conservatively serial and must not start the worker.
        std::fesetround(FE_UPWARD);
        mvdb_test_parallel_mode = -1;
        const auto fp_expected = query(db, 10, false);
        mvdb_test_parallel_mode = 1;
        const uint64_t no_fp = load_u64(mvdb_test_parallel_queries);
        const auto fp_fallback = query(db, 10, false);
        check(load_u64(mvdb_test_parallel_queries) == no_fp, "non-RNE fallback");
        same(fp_expected, fp_fallback, "non-RNE bits/ids");
        std::fesetround(FE_TONEAREST);
        mvdb_test_parallel_mode = 0;

        check(db.test_parallel_worker_started(), "persistent worker exists");
        db.close();
        check(!db.test_parallel_worker_started(), "close joined worker");

        mvdb::Database reopened(data.string());
        reopened.open();
        differential(reopened, 10, true, "reopen");
        reopened.close();
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL: exception %s\n", e.what());
        ++failures;
    }
    std::filesystem::remove_all(data, ec);
    if (failures != 0) return 1;
    std::puts("compact_parallel_state: PASS");
    return 0;
}
