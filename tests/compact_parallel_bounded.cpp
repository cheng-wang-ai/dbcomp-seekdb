// True bounded-memory regression: database file > 96 MiB RLIMIT_AS.
// The 16 KiB payload is neither filtered nor projected, so the compact view
// remains usable while only batched SQL is materialized in the test process.
#include "db.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <string>
#include <system_error>
#include <sys/resource.h>
#include <unistd.h>
#include <vector>

extern "C" {
extern int mvdb_test_parallel_mode;
extern uint64_t mvdb_test_parallel_queries;
extern uint64_t mvdb_test_parallel_main_rows;
extern uint64_t mvdb_test_parallel_worker_rows;
}

namespace {
uint64_t load_u64(const uint64_t &v) { return __atomic_load_n(&v, __ATOMIC_RELAXED); }
constexpr size_t kRows = 10000;
constexpr size_t kPayloadBytes = 16 * 1024;
constexpr size_t kRlimitBytes = 96 * 1024 * 1024;
int failures = 0;

void check(bool ok, const char *msg) {
    if (!ok) { std::fprintf(stderr, "FAIL: %s\n", msg); ++failures; }
}
std::string vector_literal(int64_t id) {
    const double first = static_cast<double>(id % 1000) * 0.001;
    std::string s = "[" + std::to_string(first);
    for (int i = 1; i < 128; ++i) s += ",0";
    s.push_back(']');
    return s;
}
std::string zero_vector() {
    std::string s = "[0";
    for (int i = 1; i < 128; ++i) s += ",0";
    s.push_back(']');
    return s;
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
                  b.rows[i][0].kind == mvdb::OutValue::Kind::Integer, label);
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
    rlimit limit{};
    limit.rlim_cur = kRlimitBytes;
    limit.rlim_max = kRlimitBytes;
    if (::setrlimit(RLIMIT_AS, &limit) != 0) {
        std::perror("setrlimit(RLIMIT_AS)");
        return 2;
    }
    rlimit actual{};
    if (::getrlimit(RLIMIT_AS, &actual) != 0 || actual.rlim_cur != kRlimitBytes) {
        std::fprintf(stderr, "FAIL: RLIMIT_AS not applied\n");
        return 1;
    }
    const std::filesystem::path base(argv[1]);
    std::error_code ec;
    std::filesystem::create_directories(base, ec);
    if (ec) return 2;
    std::filesystem::path data =
        base / ("r85-bounded-" + std::to_string(static_cast<long long>(::getpid())));
    for (int n = 1; std::filesystem::exists(data); ++n)
        data = base / ("r85-bounded-" + std::to_string(static_cast<long long>(::getpid())) + "-" + std::to_string(n));
    std::filesystem::create_directories(data, ec);
    if (ec) return 2;
    const std::string payload(kPayloadBytes, 'x');
    try {
        mvdb::Database db(data.string());
        db.open();
        db.execute("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
                   "payload VARCHAR(16384), embedding VECTOR(128));", "exact");
        for (size_t start = 1; start <= kRows; start += 100) {
            std::string sql;
            sql.reserve(2 * 1024 * 1024);
            sql = "INSERT INTO docs VALUES ";
            for (size_t id = start; id < start + 100 && id <= kRows; ++id) {
                if (id != start) sql.push_back(',');
                sql += "(" + std::to_string(id) + ",'" +
                       (id % 2 == 0 ? "keep" : "other") + "','" + payload +
                       "','" + vector_literal(static_cast<int64_t>(id)) + "')";
            }
            sql.push_back(';');
            db.execute(sql, "exact");
        }
        const uint64_t disk_bytes =
            std::filesystem::file_size(data / "minivectordb.log", ec);
        check(!ec && disk_bytes > 128ULL * 1024ULL * 1024ULL,
              "database file >128MiB");
        differential(db, 10, false, "bounded unfiltered");
        differential(db, 10, true, "bounded filtered");
        check(load_u64(mvdb_test_parallel_main_rows) > 0, "bounded main range");
        check(load_u64(mvdb_test_parallel_worker_rows) > 0, "bounded worker range");
        check(db.test_parallel_worker_started(), "bounded worker started");
        rusage self{};
        getrusage(RUSAGE_SELF, &self);
        std::printf("BOUNDED RLIMIT_AS=%zu DISK_BYTES=%llu PEAK_RSS_KB=%ld "
                    "PARALLEL_QUERIES=%llu MAIN_ROWS=%llu WORKER_ROWS=%llu\n",
                    kRlimitBytes,
                    static_cast<unsigned long long>(disk_bytes),
                    static_cast<long>(self.ru_maxrss),
                    static_cast<unsigned long long>(load_u64(mvdb_test_parallel_queries)),
                    static_cast<unsigned long long>(load_u64(mvdb_test_parallel_main_rows)),
                    static_cast<unsigned long long>(load_u64(mvdb_test_parallel_worker_rows)));
        db.close();
        check(!db.test_parallel_worker_started(), "bounded close joined worker");

        mvdb::Database reopened(data.string());
        reopened.open();
        differential(reopened, 10, true, "bounded reopen filtered");
        reopened.close();
    } catch (const std::exception &e) {
        std::fprintf(stderr, "FAIL: exception %s\n", e.what());
        ++failures;
    }
    std::filesystem::remove_all(data, ec);
    if (failures != 0) return 1;
    std::puts("compact_parallel_bounded: PASS");
    return 0;
}
