// Text-only targeted proof source for the DSH27 streaming/borrowed-SQL change.
// This file is deliberately not compiled or run by DSH27.  Root can build it
// as a standalone helper, for example:
//
//   g++ -std=c++17 -O2 -I src tests/sql_borrow_helper.cpp src/util.o ...
//
// It includes src/sql.cpp into this translation unit so the real Lexer/Parser
// are exercised without adding production test-only accessors.  Do not also
// link sql.o (duplicate definitions); util.o is sufficient.
#include "../src/sql.cpp"

#include "../src/db.h"

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <new>
#include <string>
#include <string_view>
#include <type_traits>
#include <utility>
#include <vector>

using namespace mvdb;

// Helper-only allocation probe.  It replaces the ordinary global allocation
// functions, counts while armed, and delegates storage to malloc/free.  The
// matching sized and array deletes are defined below; aligned allocation is
// left to the standard library because this proof never uses over-aligned
// types.
static bool g_count_allocations = false;
static std::size_t g_allocation_count = 0;

static void *checked_malloc(std::size_t size) {
    if (size == 0) size = 1;
    if (void *memory = std::malloc(size)) return memory;
    throw std::bad_alloc();
}

void *operator new(std::size_t size) {
    if (g_count_allocations) ++g_allocation_count;
    return checked_malloc(size);
}

void *operator new[](std::size_t size) {
    if (g_count_allocations) ++g_allocation_count;
    return checked_malloc(size);
}

void operator delete(void *memory) noexcept { std::free(memory); }
void operator delete[](void *memory) noexcept { std::free(memory); }
void operator delete(void *memory, std::size_t) noexcept { std::free(memory); }
void operator delete[](void *memory, std::size_t) noexcept { std::free(memory); }

namespace {

class AllocationCountScope {
public:
    AllocationCountScope() : previous_(g_count_allocations) {
        g_allocation_count = 0;
        g_count_allocations = true;
    }
    ~AllocationCountScope() {
        g_count_allocations = previous_;
        g_allocation_count = 0;
    }
    AllocationCountScope(const AllocationCountScope &) = delete;
    AllocationCountScope &operator=(const AllocationCountScope &) = delete;

    std::size_t count() const { return g_allocation_count; }

private:
    bool previous_;
};

// The public parser must reject rvalue SQL strings so a borrowed AST cannot
// outlive the caller's statement text.  These are compile-time-only checks.
template <class T, class = void>
struct CanParse : std::false_type {};

template <class T>
struct CanParse<T, std::void_t<decltype(mvdb::parse_sql(std::declval<T>()))>>
    : std::true_type {};

static_assert(CanParse<std::string &>::value,
              "parse_sql must accept a mutable lvalue string");
static_assert(CanParse<const std::string &>::value,
              "parse_sql must accept a const lvalue string");
static_assert(!CanParse<std::string &&>::value,
              "parse_sql must reject a mutable rvalue string");
static_assert(!CanParse<const std::string &&>::value,
              "parse_sql must reject a const rvalue string");

int g_failures = 0;
std::size_t g_positive_control_allocations = 0;
std::size_t g_plain_lexer_allocations = 0;

void check(bool condition, const char *message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++g_failures;
    }
}

// An explicit call exercises the replaced ordinary global new/delete.  A
// new-expression alone could be elided and would not prove the probe is live.
std::size_t test_allocation_probe_positive_control() {
    std::size_t allocations = 0;
    {
        AllocationCountScope scope;
        void *memory = ::operator new(64);
        ::operator delete(memory);
        allocations = scope.count();
    }
    check(allocations == 1,
          "allocation probe positive control must count exactly one new");
    return allocations;
}

bool same_bytes(std::string_view actual, std::string_view expected) {
    return actual.size() == expected.size() &&
           (actual.empty() ||
            std::memcmp(actual.data(), expected.data(), actual.size()) == 0);
}

bool points_into(std::string_view piece, const std::string &source) {
    if (piece.empty()) return false;
    const std::uintptr_t begin =
        reinterpret_cast<std::uintptr_t>(source.data());
    const std::uintptr_t end = begin + source.size();
    const std::uintptr_t pointer =
        reinterpret_cast<std::uintptr_t>(piece.data());
    return pointer >= begin && pointer <= end &&
           piece.size() <= static_cast<std::size_t>(end - pointer);
}

std::string make_long_vector() {
    std::string text = "[";
    for (int i = 0; i < 200; ++i) {
        if (i != 0) text.push_back(',');
        text += "0.125";
    }
    text.push_back(']');
    return text;
}

struct ErrorProbe {
    bool threw = false;
    std::string code;
    std::string message;
};

ErrorProbe probe_error(const std::string &sql) {
    ErrorProbe probe;
    try {
        Statement statement = parse_sql(sql);
        (void)statement;
    } catch (const DbError &error) {
        probe.threw = true;
        probe.code = error.code;
        probe.message = error.what();
    }
    return probe;
}

void expect_error(const std::string &sql, const char *code,
                  const char *message) {
    const ErrorProbe probe = probe_error(sql);
    if (!probe.threw) {
        std::fprintf(stderr, "FAIL: expected %s for [%s]\n", code,
                     sql.c_str());
        ++g_failures;
        return;
    }
    if (probe.code != code || probe.message != message) {
        std::fprintf(stderr, "FAIL: [%s] expected %s/%s, got %s/%s\n",
                     sql.c_str(), code, message, probe.code.c_str(),
                     probe.message.c_str());
        ++g_failures;
    }
}

const Literal &insert_literal(const Statement &statement, std::size_t row,
                              std::size_t column) {
    return std::get<InsertStmt>(statement).rows.at(row).at(column);
}

int64_t parse_single_integer(const std::string &literal) {
    std::string sql = "INSERT INTO t VALUES (" + literal + ");";
    Statement statement = parse_sql(sql);
    return insert_literal(statement, 0, 0).integer;
}

void expect_bigint_error(const std::string &literal) {
    std::string sql = "INSERT INTO t VALUES (" + literal + ");";
    const ErrorProbe probe = probe_error(sql);
    if (!probe.threw || probe.code != "bigint_out_of_range" ||
        probe.message != "BIGINT literal out of 64-bit range") {
        std::fprintf(stderr, "FAIL: expected bigint_out_of_range for [%s]\n",
                     literal.c_str());
        ++g_failures;
    }
}

// Stored rows, resolved plan conditions and transactions must remain owning;
// only parser-internal AST text may borrow.  The DB integration that copies a
// Literal view into Value::text is root-owned; these assertions pin the type
// boundary that makes a borrowed view impossible in durable storage.
void test_storage_boundary_types() {
    static_assert(
        std::is_same_v<
            std::remove_reference_t<decltype(std::declval<Literal &>().text)>,
            SqlText>,
        "Literal text must be borrowed-or-owned");
    static_assert(
        std::is_same_v<std::remove_reference_t<
                           decltype(std::declval<SelectItem &>().vector_text)>,
                       SqlText>,
        "distance vector text must be borrowed-or-owned");
    static_assert(
        std::is_same_v<
            std::remove_reference_t<decltype(std::declval<Value &>().text)>,
            std::string>,
        "durable Value text must own its bytes");
    static_assert(
        std::is_same_v<
            std::remove_reference_t<decltype(std::declval<OutValue &>().text)>,
            std::string>,
        "output text must own its bytes");
    static_assert(
        std::is_same_v<
            std::remove_reference_t<decltype(std::declval<Row &>().values)>,
            std::vector<Value>>,
        "rows must store owning Values");
}

// Plain identifiers/operators and quoted text without folding must be pointer
// slices of the input.  Lexing the 1201-byte vector literal and the 1400-byte
// plain string must perform zero heap allocations.
void test_lexer_borrows_plain_text_without_allocations() {
    const std::string vector_text = make_long_vector();
    const std::string plain_text(1400, 'q');
    std::string sql;
    sql.reserve(4096);
    sql += "SELECT L2_DISTANCE(v, '";
    sql += vector_text;
    sql += "') FROM t WHERE s = '";
    sql += plain_text;
    sql += "' LIMIT 12345;";

    const std::size_t vector_offset = sql.find(vector_text);
    const std::size_t plain_offset = sql.find(plain_text);
    check(vector_offset != std::string::npos, "vector literal offset found");
    check(plain_offset != std::string::npos, "plain literal offset found");

    const char *select_begin = nullptr;
    const char *number_begin = nullptr;
    const char *comma_begin = nullptr;
    const char *vector_begin = nullptr;
    std::size_t vector_size = 0;
    const char *plain_begin = nullptr;
    std::size_t plain_size = 0;
    bool select_owned = false;
    bool number_owned = false;
    bool comma_owned = false;
    bool vector_owned = false;
    bool plain_owned = false;
    std::size_t symbol_commas = 0;
    std::size_t allocations = 0;
    {
        AllocationCountScope scope;
        Lexer lexer(sql);
        while (true) {
            Token token = lexer.next();
            if (token.kind == TokKind::End) break;
            if (token.kind == TokKind::Identifier &&
                token.text.view() == "SELECT" && select_begin == nullptr) {
                select_begin = token.text.view().data();
                select_owned = token.text.owned();
            } else if (token.kind == TokKind::Number &&
                       token.text.view() == "12345") {
                number_begin = token.text.view().data();
                number_owned = token.text.owned();
            } else if (token.kind == TokKind::String) {
                const std::string_view text = token.text.view();
                if (text.size() == vector_text.size()) {
                    vector_begin = text.data();
                    vector_size = text.size();
                    vector_owned = token.text.owned();
                } else if (text.size() == plain_text.size()) {
                    plain_begin = text.data();
                    plain_size = text.size();
                    plain_owned = token.text.owned();
                }
            } else if (token.kind == TokKind::Symbol &&
                       token.text.view() == ",") {
                if (comma_begin == nullptr) {
                    comma_begin = token.text.view().data();
                    comma_owned = token.text.owned();
                }
                ++symbol_commas;
            }
        }
        allocations = scope.count();
        g_plain_lexer_allocations = allocations;
    }

    check(allocations == 0,
          "lexing plain/long-quoted text must not allocate");
    check(!select_owned && select_begin == sql.data(),
          "plain identifier token must borrow and point into SQL");
    check(!number_owned && number_begin != nullptr,
          "plain number token must borrow");
    if (!number_owned && number_begin != nullptr) {
        check(points_into(std::string_view(number_begin, 5), sql),
              "plain number token must point into SQL");
    }
    check(!comma_owned && comma_begin != nullptr,
          "plain operator token must borrow");
    if (!comma_owned && comma_begin != nullptr) {
        check(points_into(std::string_view(comma_begin, 1), sql),
              "plain operator token must point into SQL");
    }
    check(!vector_owned && vector_begin != nullptr &&
              vector_size == vector_text.size(),
          "long vector string token must borrow");
    check(!plain_owned && plain_begin != nullptr &&
              plain_size == plain_text.size(),
          "long plain string token must borrow");
    if (!vector_owned && vector_begin != nullptr &&
        vector_offset != std::string::npos) {
        const std::string_view borrowed(vector_begin, vector_size);
        check(borrowed.data() == sql.data() + vector_offset,
              "long vector token must point directly into SQL");
        check(same_bytes(borrowed, vector_text),
              "long vector token bytes differ");
    }
    if (!plain_owned && plain_begin != nullptr &&
        plain_offset != std::string::npos) {
        const std::string_view borrowed(plain_begin, plain_size);
        check(borrowed.data() == sql.data() + plain_offset,
              "long plain token must point directly into SQL");
        check(same_bytes(borrowed, plain_text),
              "long plain token bytes differ");
    }
    check(symbol_commas == 1, "expected one function-argument comma symbol");
}

// The 1201-byte plain vector argument must reach SelectItem as a view into the
// original SQL string in both argument orders.  A folded escape must own its
// decoded bytes instead.
void test_select_distance_borrow_both_orders() {
    const std::string vector_text = make_long_vector();

    {
        std::string sql =
            "SELECT L2_DISTANCE(v, '" + vector_text + "') AS d FROM t;";
        Statement statement = parse_sql(sql);
        const SelectStmt &select = std::get<SelectStmt>(statement);
        check(select.items.size() == 1, "distance item count");
        if (select.items.size() == 1) {
            const SelectItem &item = select.items[0];
            check(item.kind == SelectItem::Kind::Distance,
                  "column-first distance kind");
            check(item.name == "v", "column-first distance column");
            check(!item.vector_text.owned(),
                  "plain distance vector must borrow");
            check(points_into(item.vector_text.view(), sql),
                  "plain distance vector must point into SQL");
            check(same_bytes(item.vector_text.view(), vector_text),
                  "plain distance vector bytes");
            check(item.has_alias && item.alias == "d",
                  "distance alias preserved");
        }
    }

    {
        std::string sql =
            "SELECT L2_DISTANCE('" + vector_text + "', v) FROM t;";
        Statement statement = parse_sql(sql);
        const SelectStmt &select = std::get<SelectStmt>(statement);
        check(select.items.size() == 1, "reversed distance item count");
        if (select.items.size() == 1) {
            const SelectItem &item = select.items[0];
            check(item.name == "v", "literal-first distance column");
            check(!item.vector_text.owned(),
                  "literal-first plain vector must borrow");
            check(points_into(item.vector_text.view(), sql),
                  "literal-first vector points into SQL");
            check(same_bytes(item.vector_text.view(), vector_text),
                  "literal-first vector bytes");
        }
    }

    {
        std::string sql =
            "SELECT L2_DISTANCE(v, '[0,\\t1,2]') FROM t;";
        Statement statement = parse_sql(sql);
        const SelectStmt &select = std::get<SelectStmt>(statement);
        const std::string expected = "[0,\t1,2]";
        check(select.items.size() == 1, "escaped distance item count");
        if (select.items.size() == 1) {
            const SelectItem &item = select.items[0];
            check(item.vector_text.owned(),
                  "escaped distance vector must own decoded text");
            check(same_bytes(item.vector_text.view(), expected),
                  "escaped distance vector bytes");
        }
    }
}

// A plain long vector literal must be a borrowed Literal view in the INSERT
// AST as well, so the DB bridge can pass it directly to parse_vector_literal.
void test_insert_vector_literal_borrows() {
    const std::string vector_text = make_long_vector();
    std::string sql = "INSERT INTO t VALUES ('" + vector_text + "');";
    Statement statement = parse_sql(sql);
    const Literal &literal = insert_literal(statement, 0, 0);
    check(literal.kind == Literal::Kind::String,
          "long vector insert literal kind");
    check(!literal.text.owned(), "long vector insert literal must borrow");
    check(points_into(literal.text.view(), sql),
          "long vector insert literal points into SQL");
    check(same_bytes(literal.text.view(), vector_text),
          "long vector insert literal bytes");
}

// SSO and long escaped/doubled strings must decode correctly and survive
// Statement copies, moves and vector reallocation without a self-view.
void test_owned_folding_and_statement_moves() {
    const std::string plain_long(1500, 'p');
    const std::string escaped_prefix(240, 'a');
    const std::string escaped_suffix(240, 'z');
    const std::string escaped_input = escaped_prefix + "\\t" + escaped_suffix;
    const std::string escaped_expected = escaped_prefix + "\t" + escaped_suffix;
    const std::string doubled_input = escaped_prefix + "''" + escaped_suffix;
    const std::string doubled_expected = escaped_prefix + "'" + escaped_suffix;
    const std::string unicode_text = "\345\260\276\360\237\230\200";
    const std::string nul_expected("a\0b", 3);

    std::string sql = "INSERT INTO t VALUES ('" + plain_long + "'), ('" +
                      escaped_input + "'), ('" + doubled_input +
                      "'), ('a''b'), ('a\\0b'), ('" + unicode_text + "');";
    Statement statement = parse_sql(sql);
    const InsertStmt &insert = std::get<InsertStmt>(statement);
    check(insert.rows.size() == 6, "insert row count");
    if (insert.rows.size() != 6) return;

    const Literal &plain = insert.rows[0][0];
    check(!plain.text.owned(), "plain long literal must borrow");
    check(points_into(plain.text.view(), sql),
          "plain long literal points into SQL");
    check(same_bytes(plain.text.view(), plain_long),
          "plain long literal bytes");

    const Literal &escaped = insert.rows[1][0];
    check(escaped.text.owned(), "escaped long literal must own");
    check(same_bytes(escaped.text.view(), escaped_expected),
          "escaped long literal bytes");

    const Literal &doubled = insert.rows[2][0];
    check(doubled.text.owned(), "doubled long literal must own");
    check(same_bytes(doubled.text.view(), doubled_expected),
          "doubled long literal bytes");

    const Literal &short_doubled = insert.rows[3][0];
    check(short_doubled.text.owned(), "short doubled literal must own");
    check(same_bytes(short_doubled.text.view(), "a'b"),
          "short doubled literal bytes");

    const Literal &nul = insert.rows[4][0];
    check(nul.text.owned(), "escaped NUL literal must own");
    check(same_bytes(nul.text.view(), nul_expected),
          "escaped NUL literal bytes");

    const Literal &unicode = insert.rows[5][0];
    check(!unicode.text.owned(), "unescaped Unicode literal must borrow");
    check(same_bytes(unicode.text.view(), unicode_text),
          "unescaped Unicode literal bytes");

    SqlText copied_owned;
    SqlText moved_owned;
    SqlText copied_borrowed;
    {
        Statement local = parse_sql(sql);
        InsertStmt &local_insert = std::get<InsertStmt>(local);
        copied_owned = local_insert.rows[1][0].text;
        moved_owned = std::move(local_insert.rows[2][0].text);
        copied_borrowed = local_insert.rows[0][0].text;
    }
    check(copied_owned.owned(), "copied owned SqlText stays owned");
    check(same_bytes(copied_owned.view(), escaped_expected),
          "copied owned SqlText bytes after source destruction");
    check(moved_owned.owned(), "moved owned SqlText stays owned");
    check(same_bytes(moved_owned.view(), doubled_expected),
          "moved owned SqlText bytes after source destruction");
    check(!copied_borrowed.owned(), "copied borrowed SqlText stays borrowed");
    check(points_into(copied_borrowed.view(), sql),
          "copied borrowed SqlText still points into SQL");
    check(same_bytes(copied_borrowed.view(), plain_long),
          "copied borrowed SqlText bytes");

    std::vector<Statement> statements;
    for (int i = 0; i < 7; ++i) statements.push_back(statement);
    statements.push_back(std::move(statement));
    for (const Statement &stored : statements) {
        const InsertStmt &stored_insert = std::get<InsertStmt>(stored);
        check(stored_insert.rows.size() == 6,
              "reallocated insert row count");
        if (stored_insert.rows.size() != 6) continue;
        check(!stored_insert.rows[0][0].text.owned(),
              "reallocated plain literal stays borrowed");
        check(points_into(stored_insert.rows[0][0].text.view(), sql),
              "reallocated plain literal points into SQL");
        check(same_bytes(stored_insert.rows[0][0].text.view(), plain_long),
              "reallocated plain literal bytes");
        check(stored_insert.rows[1][0].text.owned(),
              "reallocated escaped literal stays owned");
        check(same_bytes(stored_insert.rows[1][0].text.view(),
                         escaped_expected),
              "reallocated escaped literal bytes");
        check(stored_insert.rows[2][0].text.owned(),
              "reallocated doubled literal stays owned");
        check(same_bytes(stored_insert.rows[2][0].text.view(),
                         doubled_expected),
              "reallocated doubled literal bytes");
    }
}

// SelectItem vectors copied and grown through vector reallocation must keep the
// plain distance literal as a pointer slice of the original SQL.
void test_select_items_survive_copy_and_reallocation() {
    const std::string vector_text = make_long_vector();
    std::string sql = "SELECT id, s, L2_DISTANCE(v, '" + vector_text +
                      "'), id FROM t;";
    Statement statement = parse_sql(sql);
    const SelectStmt &select = std::get<SelectStmt>(statement);
    check(select.items.size() == 4, "select item count");
    if (select.items.size() != 4) return;

    std::vector<SelectStmt> copies;
    for (int i = 0; i < 6; ++i) copies.push_back(select);
    for (const SelectStmt &stored : copies) {
        check(stored.items.size() == 4, "copied select item count");
        if (stored.items.size() != 4) continue;
        const SelectItem &item = stored.items[2];
        check(item.kind == SelectItem::Kind::Distance,
              "copied distance item kind");
        check(item.name == "v", "copied distance item column");
        check(!item.vector_text.owned(),
              "copied distance vector stays borrowed");
        check(points_into(item.vector_text.view(), sql),
              "copied distance vector points into SQL");
        check(same_bytes(item.vector_text.view(), vector_text),
              "copied distance vector bytes");
    }
}

// Backtick backslash is literal; only a doubled backtick folds and allocates.
void test_quoted_identifier_backtick_rules() {
    {
        std::string sql = "'plain'";
        Lexer lexer(sql);
        Token token = lexer.next();
        check(token.kind == TokKind::String, "short plain string kind");
        check(!token.text.owned(), "short plain string must borrow");
        check(points_into(token.text.view(), sql),
              "short plain string points into SQL");
        check(same_bytes(token.text.view(), "plain"),
              "short plain string bytes");
    }
    {
        std::string sql = "`a\\b`";
        Lexer lexer(sql);
        Token token = lexer.next();
        check(token.kind == TokKind::QuotedIdentifier,
              "backtick identifier kind");
        check(!token.text.owned(),
              "backtick backslash must not trigger folding");
        check(points_into(token.text.view(), sql),
              "backtick backslash identifier borrows SQL");
        check(same_bytes(token.text.view(), "a\\b"),
              "backtick backslash identifier bytes");
    }
    {
        std::string sql = "`a``b`";
        Lexer lexer(sql);
        Token token = lexer.next();
        check(token.kind == TokKind::QuotedIdentifier,
              "doubled backtick identifier kind");
        check(token.text.owned(),
              "doubled backtick identifier must own");
        check(same_bytes(token.text.view(), "a`b"),
              "doubled backtick identifier bytes");
    }
    {
        std::string sql = "\"a\"\"b\"";
        Lexer lexer(sql);
        Token token = lexer.next();
        check(token.kind == TokKind::String, "double-quoted string kind");
        check(token.text.owned(),
              "doubled double-quoted string must own");
        check(same_bytes(token.text.view(), "a\"b"),
              "doubled double-quoted string bytes");
    }
    {
        std::string sql = "SELECT `a\\b`, `a``b` FROM t;";
        Statement statement = parse_sql(sql);
        const SelectStmt &select = std::get<SelectStmt>(statement);
        check(select.items.size() == 2, "backtick select item count");
        if (select.items.size() == 2) {
            check(select.items[0].name == "a\\b",
                  "backtick backslash name preserved");
            check(select.items[1].name == "a`b",
                  "doubled backtick name decoded");
        }
    }
}

void test_signed_integer_extrema() {
    const int64_t min_value = std::numeric_limits<int64_t>::min();
    const int64_t max_value = std::numeric_limits<int64_t>::max();
    check(parse_single_integer("-9223372036854775808") == min_value,
          "INT64_MIN literal");
    check(parse_single_integer("9223372036854775807") == max_value,
          "INT64_MAX literal");
    check(parse_single_integer("+9223372036854775807") == max_value,
          "plus INT64_MAX literal");
    check(parse_single_integer("-0009223372036854775808") == min_value,
          "leading-zero INT64_MIN literal");
    check(parse_single_integer("0009223372036854775807") == max_value,
          "leading-zero INT64_MAX literal");
    check(parse_single_integer("-0") == 0, "negative zero literal");
    check(parse_single_integer("+0") == 0, "plus zero literal");
    check(parse_single_integer("0000") == 0, "all-zero literal");

    expect_bigint_error("9223372036854775808");
    expect_bigint_error("+9223372036854775808");
    expect_bigint_error("-9223372036854775809");
    expect_bigint_error("18446744073709551615");
    expect_bigint_error("18446744073709551616");
    expect_bigint_error("-18446744073709551616");
}

void test_error_precedence_and_qualified_names() {
    // Eager lexical precedence: a trailing lexical error must beat an early
    // parser/unsupported error, exactly as when the old lexer validated the
    // whole input before parsing.
    expect_error("DROP t @", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("DROP t /* unfinished", "syntax_error",
                 "unterminated SQL comment");
    expect_error("DROP t 'unfinished", "syntax_error",
                 "unterminated string");
    expect_error("SELECT id FROM t; @", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("SELECT id FROM t; 'unfinished", "syntax_error",
                 "unterminated string");
    expect_error("SELECT id FROM t; /* unfinished", "syntax_error",
                 "unterminated SQL comment");
    expect_error("SELECT COUNT(*) FROM t @", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("SELECT t.* FROM t @", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("BEGIN; @", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("COMMIT /* unfinished", "syntax_error",
                 "unterminated SQL comment");
    expect_error("garbage prefix 'unterminated", "syntax_error",
                 "unterminated string");
    expect_error("/* unfinished", "syntax_error",
                 "unterminated SQL comment");
    expect_error("SELECT id FROM t WHERE /* unfinished", "syntax_error",
                 "unterminated SQL comment");
    expect_error("SELECT id FROM t WHERE @ 'unfinished", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("SELECT id FROM t; SELECT id FROM t @", "syntax_error",
                 "unexpected character in SQL: '@'");

    // The first lexical error must never be drained past or replaced.
    expect_error("SELECT @ 'unterminated", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("DROP @ 'unterminated", "syntax_error",
                 "unexpected character in SQL: '@'");
    expect_error("SELECT 'unterminated @", "syntax_error",
                 "unterminated string");

    // Parser errors are unchanged when the remaining stream is clean.
    expect_error("DROP t", "unsupported_sql", "unsupported SQL statement");
    expect_error("SELECT id FROM t; SELECT id FROM t", "unsupported_sql",
                 "unexpected tokens after SQL statement");
    expect_error("SELECT id FROM t;;", "unsupported_sql",
                 "multiple SQL statements are not supported");

    // Qualified-star keeps its distinct unquoted error; quoted qualifiers and
    // qualified columns use the qualified-column error.
    expect_error("SELECT t.* FROM t", "unsupported_sql",
                 "qualified '*' is not supported");
    expect_error("SELECT `t`.* FROM t", "unsupported_sql",
                 "qualified column names are not supported");
    expect_error("SELECT t.id FROM t", "unsupported_sql",
                 "qualified column names are not supported");
    expect_error("SELECT id FROM t WHERE t.id = 1", "unsupported_sql",
                 "qualified column names are not supported");
    expect_error("SELECT id FROM t ORDER BY t.id", "unsupported_sql",
                 "qualified column names are not supported");
    expect_error("DELETE FROM t WHERE t.id = 1", "unsupported_sql",
                 "qualified column names are not supported");
}

int run_tests() {
    test_storage_boundary_types();
    g_positive_control_allocations = test_allocation_probe_positive_control();
    test_lexer_borrows_plain_text_without_allocations();
    test_select_distance_borrow_both_orders();
    test_insert_vector_literal_borrows();
    test_owned_folding_and_statement_moves();
    test_select_items_survive_copy_and_reallocation();
    test_quoted_identifier_backtick_rules();
    test_signed_integer_extrema();
    test_error_precedence_and_qualified_names();

    if (g_failures != 0) {
        std::fprintf(stderr, "sql_borrow_helper: %d failure(s)\n", g_failures);
        return 1;
    }
    std::printf(
        "sql_borrow_helper: PASS (positive-control allocations=%zu, "
        "plainLexer allocations=%zu)\n",
        g_positive_control_allocations, g_plain_lexer_allocations);
    return 0;
}

}  // namespace

int main() { return run_tests(); }
