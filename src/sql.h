#ifndef MINIVECTORD_B_SQL_H
#define MINIVECTORD_B_SQL_H

#include <cstdint>
#include <memory>
#include <string>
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

struct Literal {
    enum class Kind { Integer, String } kind = Kind::Integer;
    int64_t integer = 0;
    std::string text;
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
    std::string vector_text;  // query vector literal (Distance)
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

Statement parse_sql(const std::string &sql);

}  // namespace mvdb

#endif
