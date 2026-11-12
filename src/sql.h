#ifndef MINIVECTORD_B_SQL_H
#define MINIVECTORD_B_SQL_H

#include <cstdint>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <variant>
#include <vector>

#include "util.h"

namespace mvdb {

enum class SqlType : uint8_t { BigInt, Varchar, Vector, Unsupported };

struct SqlColumnSpec {
    std::string name;
    SqlType type = SqlType::Unsupported;
    uint32_t parameter = 0;
    bool primary = false;
};

// A piece of SQL text that either borrows the immutable caller-owned SQL
// buffer or owns a decoded copy.  The alternatives are mutually exclusive:
// view() always derives from the currently active alternative, so implicit
// copies, moves and vector reallocation cannot leave a stale string_view that
// points into a moved-from owned buffer.  Lexing therefore allocates only
// when an escape or a doubled quote actually has to be decoded.
class SqlText {
public:
    SqlText() = default;
    explicit SqlText(std::string_view borrowed)
        : content_(std::in_place_index<0>, borrowed) {}
    explicit SqlText(std::string &&owned)
        : content_(std::in_place_index<1>, std::move(owned)) {}
    // Do not silently borrow from an lvalue string whose lifetime is unclear.
    // Owning text must be passed as a moved string, borrowed text as a view.
    SqlText(const std::string &) = delete;

    std::string_view view() const noexcept {
        if (const std::string *owned = std::get_if<std::string>(&content_)) {
            return std::string_view(*owned);
        }
        if (const std::string_view *borrowed =
                std::get_if<std::string_view>(&content_)) {
            return *borrowed;
        }
        // A valueless variant is only possible after an allocation failure
        // during variant assignment; never throw from this accessor.
        return std::string_view();
    }

    bool owned() const noexcept {
        return std::holds_alternative<std::string>(content_);
    }

    // Materialize an owning string for AST fields that deliberately stay
    // owning (table/column/alias names).  An already-owned alternative is
    // moved out rather than copied.
    std::string into_string() {
        if (std::string *owned = std::get_if<std::string>(&content_)) {
            return std::move(*owned);
        }
        if (const std::string_view *borrowed =
                std::get_if<std::string_view>(&content_)) {
            return std::string(*borrowed);
        }
        return std::string();
    }

private:
    std::variant<std::string_view, std::string> content_;
};

struct Literal {
    enum class Kind { Integer, String } kind = Kind::Integer;
    int64_t integer = 0;
    SqlText text;
};

struct Operand {
    bool is_column = false;
    std::string column;
    Literal literal;
};

enum class CompareOp { Eq, Ne, Lt, Le, Gt, Ge };

struct LeafCondition {
    Operand left;
    Operand right;
    CompareOp op = CompareOp::Eq;
};
using Condition = std::vector<LeafCondition>;

struct SelectItem {
    enum class Kind { Star, Column, Distance };
    Kind kind = Kind::Column;
    std::string name;         // column name (Column) or vector column (Distance)
    SqlText vector_text;      // query vector literal (Distance)
    bool has_alias = false;
    std::string alias;
};

struct OrderSpec {
    std::string name;
    bool descending = false;
};

struct CreateTableStmt {
    std::string table;
    bool if_not_exists = false;
    std::vector<SqlColumnSpec> columns;
    std::string table_primary_key;
};

struct CreateIndexStmt {
    std::string index;
    std::string table;
    std::string column;
};

struct InsertStmt {
    std::string table;
    std::vector<std::string> columns;
    std::vector<std::vector<Literal>> rows;
};

struct SelectStmt {
    std::string table;
    std::vector<SelectItem> items;
    bool has_where = false;
    Condition where;
    std::vector<OrderSpec> order;
    bool has_limit = false;
    int64_t limit = 0;
};

struct UpdateStmt {
    std::string table;
    std::vector<std::pair<std::string, Literal>> sets;
    bool has_where = false;
    Condition where;
};

struct DeleteStmt {
    std::string table;
    bool has_where = false;
    Condition where;
};

struct TxStmt {
    enum class Kind { Begin, Commit, Rollback } kind = Kind::Begin;
};

using Statement = std::variant<CreateTableStmt, CreateIndexStmt, InsertStmt,
                               SelectStmt, UpdateStmt, DeleteStmt, TxStmt>;

// Parse one SQL statement.  Unescaped identifiers, numbers, symbols and
// string/vector literals are borrowed from `sql`; the returned Statement is
// therefore only valid while `sql` is alive and its bytes are unchanged.
// Database::execute satisfies this by consuming the complete AST inside the
// execute call and never caching or retaining it.  The rvalue overload is
// deleted so a returned AST cannot silently borrow a destroyed temporary.
Statement parse_sql(const std::string &sql);
Statement parse_sql(std::string &&sql) = delete;
Statement parse_sql(const std::string &&sql) = delete;

}  // namespace mvdb

#endif
