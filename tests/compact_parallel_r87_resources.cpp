// R87 cache-only resource snapshot test: same Database close/open, affinity=1,
// atomic counter reads, and full serial/parallel distance/ID equality.
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "db.h"
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <sched.h>
#include <string>
#include <system_error>
#include <unistd.h>

extern "C" {
extern int mvdb_test_parallel_mode;
extern uint64_t mvdb_test_parallel_queries;
extern uint64_t mvdb_test_parallel_resource_reads;
}

namespace {
int failures = 0;
uint64_t load_u64(const uint64_t &v) {
    return __atomic_load_n(&v, __ATOMIC_RELAXED);
}
void check(bool ok, const char *m) { if (!ok) { std::fprintf(stderr, "FAIL: %s\n", m); ++failures; } }
std::string vec() {
    std::string s = "[0.25";
    for (int i = 1; i < 128; ++i) s += ",0";
    s.push_back(']');
    return s;
}
std::string zero() {
    std::string s = "[0";
    for (int i = 1; i < 128; ++i) s += ",0";
    s.push_back(']');
    return s;
}
void fill(mvdb::Database &db) {
    const std::string v = vec();
    db.execute("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "embedding VECTOR(128));", "exact");
    for (int start = 1; start <= 4096; start += 100) {
        std::string sql = "INSERT INTO docs VALUES ";
        for (int id = start; id < start + 100; ++id) {
            if (id != start) sql.push_back(',');
            sql += "(" + std::to_string(id) + ",'keep','" + v + "')";
        }
        sql.push_back(';');
        db.execute(sql, "exact");
    }
}
mvdb::ExecResult query(mvdb::Database &db) {
    return db.execute("SELECT id, L2_DISTANCE(embedding, '" + zero() +
                      "') AS distance FROM docs ORDER BY distance, id LIMIT 10;",
                      "exact");
}
bool numeric(const mvdb::OutValue &v, double &out) {
    if (v.kind == mvdb::OutValue::Kind::Integer) { out = v.integer; return true; }
    if (v.kind == mvdb::OutValue::Kind::Float) { out = v.number; return true; }
    if (v.kind == mvdb::OutValue::Kind::Double) { out = v.real; return true; }
    return false;
}
void same(const mvdb::ExecResult &a, const mvdb::ExecResult &b, const char *m) {
    check(a.rows.size() == b.rows.size(), m);
    const size_t n = std::min(a.rows.size(), b.rows.size());
    for (size_t i = 0; i < n; ++i) {
        check(a.rows[i].size() == 2 && b.rows[i].size() == 2, m);
        if (a.rows[i].size() < 2 || b.rows[i].size() < 2) continue;
        check(a.rows[i][0].kind == mvdb::OutValue::Kind::Integer &&
                  b.rows[i][0].kind == mvdb::OutValue::Kind::Integer, m);
        check(a.rows[i][0].integer == b.rows[i][0].integer, m);
        double da = 0.0, db = 0.0;
        check(numeric(a.rows[i][1], da) && numeric(b.rows[i][1], db), m);
        check(std::memcmp(&da, &db, sizeof(double)) == 0, m);
    }
}
}  // namespace

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const std::filesystem::path base(argv[1]);
    std::error_code ec;
    std::filesystem::create_directories(base, ec);
    if (ec) return 2;
    std::filesystem::path data =
        base / ("r87-resources-" + std::to_string(static_cast<long long>(::getpid())));
    for (int n = 1; std::filesystem::exists(data); ++n)
        data = base / ("r87-resources-" + std::to_string(static_cast<long long>(::getpid())) + "-" + std::to_string(n));
    std::filesystem::create_directories(data, ec);
    if (ec) return 2;
    cpu_set_t saved;
    CPU_ZERO(&saved);
    const bool saved_ok = ::sched_getaffinity(0, sizeof(saved), &saved) == 0;
    bool changed = false;
    try {
        mvdb::Database db(data.string());
        db.open();
        fill(db);
        check(!db.test_parallel_resource_initialized(), "resource lazy before query");
        const uint64_t reads0 = load_u64(mvdb_test_parallel_resource_reads);
        const uint64_t act0 = load_u64(mvdb_test_parallel_queries);
        mvdb_test_parallel_mode = 1;
        const auto parallel = query(db);
        check(parallel.rows.size() == 10, "parallel result");
        check(db.test_parallel_resource_initialized(), "resource initialized");
        check(load_u64(mvdb_test_parallel_resource_reads) == reads0 + 1,
              "one resource read");
        check(load_u64(mvdb_test_parallel_queries) > act0, "parallel activated");
        const uint64_t reads1 = load_u64(mvdb_test_parallel_resource_reads);
        mvdb_test_parallel_mode = -1;
        const auto serial = query(db);
        same(serial, parallel, "serial/parallel bits and ids");
        check(load_u64(mvdb_test_parallel_resource_reads) == reads1,
              "resource snapshot reused");
        const uint64_t act_serial = load_u64(mvdb_test_parallel_queries);
        query(db);
        check(load_u64(mvdb_test_parallel_queries) == act_serial,
              "forced serial fallback");
        db.close();
        check(!db.test_parallel_resource_initialized(),
              "close invalidates snapshot");

        check(saved_ok, "affinity readable");
        int one_cpu = -1;
        for (int cpu = 0; cpu < CPU_SETSIZE && saved_ok; ++cpu) {
            if (CPU_ISSET(cpu, &saved)) { one_cpu = cpu; break; }
        }
        check(one_cpu >= 0, "affinity has a CPU");
        cpu_set_t only;
        CPU_ZERO(&only);
        if (one_cpu >= 0) CPU_SET(one_cpu, &only);
        if (one_cpu < 0 || ::sched_setaffinity(0, sizeof(only), &only) != 0) {
            std::fprintf(stderr, "AFFINITY1_INFRA: sched_setaffinity failed\n");
            std::filesystem::remove_all(data, ec);
            return 77;
        }
        changed = true;
        mvdb_test_parallel_mode = 0;
        db.open();
        const uint64_t reads_aff = load_u64(mvdb_test_parallel_resource_reads);
        const uint64_t act_aff = load_u64(mvdb_test_parallel_queries);
        const auto affinity = query(db);
        same(serial, affinity, "affinity1 serial bits and ids");
        check(db.test_parallel_resource_initialized(), "affinity1 snapshot read");
        check(load_u64(mvdb_test_parallel_resource_reads) == reads_aff + 1,
              "affinity1 one resource read");
        check(load_u64(mvdb_test_parallel_queries) == act_aff,
              "affinity1 cannot activate parallel");
        check(!db.test_parallel_worker_started(),
              "affinity1 did not start worker");
        db.close();
        if (::sched_setaffinity(0, sizeof(saved), &saved) != 0) {
            std::fprintf(stderr, "AFFINITY1_INFRA: restore failed\n");
            std::filesystem::remove_all(data, ec);
            return 77;
        }
        changed = false;
        const uint64_t reads2 = load_u64(mvdb_test_parallel_resource_reads);
        mvdb_test_parallel_mode = 1;
        db.open();
        const auto reopened = query(db);
        same(serial, reopened, "same-object reopen bits and ids");
        check(load_u64(mvdb_test_parallel_resource_reads) == reads2 + 1,
              "same-object reopen resource read");
        db.close();
        mvdb_test_parallel_mode = 0;
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL: %s\n", e.what());
        ++failures;
    }
    if (changed && saved_ok) {
        ::sched_setaffinity(0, sizeof(saved), &saved);
    }
    std::filesystem::remove_all(data, ec);
    if (failures) return 1;
    std::puts("compact_parallel_r87_resources: PASS");
    return 0;
}
