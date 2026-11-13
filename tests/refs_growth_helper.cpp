// Source-bound regression: includes the production implementation, not a
// duplicated growth algorithm. Compile this TU instead of src/db.cpp.
#include "../src/db.cpp"
#include <iostream>
#include <stdexcept>

static void check(bool ok, const char *message) {
    if (!ok) throw std::runtime_error(message);
}
static int64_t scalar(mvdb::Database &db, int64_t key) {
    auto result = db.execute("SELECT value FROM t WHERE id=" + std::to_string(key), "exact");
    check(result.rows.size() == 1, "expected exactly one row");
    return result.rows[0][0].integer;
}
int main(int argc, char **argv) {
    try {
        check(argc == 2, "supply an empty test data directory");
        std::vector<std::pair<int64_t, uint64_t>> refs;
        uint64_t reallocations = 0, copied = 0;
        for (int64_t i = 0; i < 10000; ++i) {
            size_t previous = refs.capacity();
            mvdb::reserve_row_refs(refs, 1);
            if (previous != refs.capacity()) { ++reallocations; copied += refs.size(); }
            check(refs.capacity() >= refs.size() + 1, "insufficient pre-WAL reserve");
            refs.emplace_back(i, i + 1);
        }
        check(reallocations < 30, "single-row growth is not geometric");
        check(copied < 30000, "single-row growth copies too many references");
        for (size_t i = 0; i < refs.size(); ++i) {
            check(refs[i].first == static_cast<int64_t>(i) && refs[i].second == i + 1,
                  "growth changed existing references");
        }
        size_t capacity = refs.capacity();
        mvdb::reserve_row_refs(refs, 0);
        check(refs.capacity() == capacity, "zero reserve changed capacity");
        bool rejected = false;
        try { mvdb::reserve_row_refs(refs, refs.max_size()); }
        catch (const std::length_error &) { rejected = true; }
        check(rejected && refs.capacity() == capacity && refs.size() == 10000,
              "oversized reservation must reject without mutation");
        mvdb::reserve_row_refs(refs, 50000);
        check(refs.capacity() >= 60000, "large batch not admitted");
        std::cout << "growth: reallocations=" << reallocations
                  << " copied_entries=" << copied << '\n';
        {
            mvdb::Database db(argv[1]); db.open();
            db.execute("CREATE TABLE t (id BIGINT PRIMARY KEY, value BIGINT)", "exact");
            for (int i = 0; i < 16; ++i)
                db.execute("INSERT INTO t VALUES (" + std::to_string(i) + "," + std::to_string(i) + ")", "exact");
            db.execute("UPDATE t SET value=99 WHERE id=0", "exact");
            check(scalar(db, 0) == 99, "autocommit update invisible");
            db.execute("BEGIN", "exact");
            db.execute("UPDATE t SET value=100 WHERE id=0", "exact");
            db.execute("INSERT INTO t VALUES (16,160)", "exact");
            bool duplicate = false;
            try { db.execute("INSERT INTO t VALUES (17,170),(16,999)", "exact"); }
            catch (const std::exception &) { duplicate = true; }
            check(duplicate, "expected duplicate rejection");
            check(scalar(db, 0) == 100 && scalar(db, 16) == 160, "transaction lost prior changes");
            check(db.execute("SELECT id FROM t WHERE id=17", "exact").rows.empty(), "failed statement leaked row");
            db.execute("COMMIT", "exact");
            db.execute("BEGIN", "exact");
            db.execute("DELETE FROM t WHERE id=0", "exact");
            db.execute("INSERT INTO t VALUES (0,101)", "exact");
            db.execute("COMMIT", "exact");
            db.execute("BEGIN", "exact");
            db.execute("UPDATE t SET value=999 WHERE id=0", "exact");
            db.close(); // Uncommitted change must not survive reopen.
        }
        {
            mvdb::Database db(argv[1]); db.open();
            check(scalar(db, 0) == 101 && scalar(db, 16) == 160, "durable state differs after reopen");
            check(db.execute("SELECT id FROM t", "exact").rows.size() == 17, "recovered row count differs");
            db.close();
        }
        std::cout << "PASS: growth, oversized/batch reserves, visibility, statement atomicity, rollback, reopen\n";
    } catch (const std::exception &error) {
        std::cerr << "FAIL: " << error.what() << '\n'; return 1;
    }
}
