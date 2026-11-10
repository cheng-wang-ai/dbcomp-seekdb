#include "sql.h"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <limits>
#include <string>
#include <string_view>
#include <vector>

namespace mvdb {
namespace {

enum class TokKind { Identifier, QuotedIdentifier, String, Number, Symbol, End };

struct Token {
    TokKind kind = TokKind::End;
    std::string text;
    size_t position = 0;
};

bool ascii_space(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' ||
           c == '\v';
}

bool ident_start(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_' ||
           c == '$' || c >= 0x80;
}

bool ident_continue(unsigned char c) {
    return ident_start(c) || (c >= '0' && c <= '9');
}

class Lexer {
public:
    explicit Lexer(const std::string &input) : input_(input) {}

    std::vector<Token> run() {
        std::vector<Token> tokens;
        if (input_.size() >= 3 &&
            static_cast<unsigned char>(input_[0]) == 0xEF &&
            static_cast<unsigned char>(input_[1]) == 0xBB &&
            static_cast<unsigned char>(input_[2]) == 0xBF) {
            pos_ = 3;
        }
        while (true) {
            skip_space_and_comments();
            if (pos_ >= input_.size()) {
                tokens.push_back(Token{TokKind::End, "", pos_});
                break;
            }
            size_t start = pos_;
            unsigned char c = static_cast<unsigned char>(input_[pos_]);
            if (ident_start(c)) {
                ++pos_;
                while (pos_ < input_.size() &&
                       ident_continue(static_cast<unsigned char>(input_[pos_]))) {
                    ++pos_;
                }
                tokens.push_back(
                    Token{TokKind::Identifier, input_.substr(start, pos_ - start),
                          start});
                continue;
            }
            if (c >= '0' && c <= '9') {
                ++pos_;
                while (pos_ < input_.size() && input_[pos_] >= '0' &&
                       input_[pos_] <= '9') {
                    ++pos_;
                }
                tokens.push_back(Token{TokKind::Number,
                                       input_.substr(start, pos_ - start), start});
                continue;
            }
            if (c == '\'') {
                tokens.push_back(
                    Token{TokKind::String, parse_quoted('\'', "string"), start});
                continue;
            }
            if (c == '"') {
                tokens.push_back(
                    Token{TokKind::String, parse_quoted('"', "string"), start});
                continue;
            }
            if (c == '`') {
                tokens.push_back(Token{TokKind::QuotedIdentifier,
                                       parse_quoted('`', "identifier"), start});
                continue;
            }
            if (c == '=' || c == '(' || c == ')' || c == ',' || c == ';' ||
                c == '*' || c == '.' || c == '+' || c == '-') {
                ++pos_;
                tokens.push_back(
                    Token{TokKind::Symbol, std::string(1, static_cast<char>(c)),
                          start});
                continue;
            }
            if (c == '<' || c == '>' || c == '!') {
                std::string symbol(1, static_cast<char>(c));
                if (pos_ + 1 < input_.size()) {
                    char next = input_[pos_ + 1];
                    if ((c == '<' && (next == '=' || next == '>')) ||
                        (c == '>' && next == '=') ||
                        (c == '!' && next == '=')) {
                        symbol.push_back(next);
                        pos_ += 2;
                        tokens.push_back(Token{TokKind::Symbol, symbol, start});
                        continue;
                    }
                }
                if (c == '!') {
                    fail("syntax_error", "unexpected '!' in SQL");
                }
                ++pos_;
                tokens.push_back(Token{TokKind::Symbol, symbol, start});
                continue;
            }
            fail("syntax_error",
                 std::string("unexpected character in SQL: '") +
                     static_cast<char>(c) + "'");
        }
        return tokens;
    }

private:
    const std::string &input_;
    size_t pos_ = 0;

    void skip_space_and_comments() {
        while (pos_ < input_.size()) {
            unsigned char c = static_cast<unsigned char>(input_[pos_]);
            if (ascii_space(c)) {
                ++pos_;
                continue;
            }
            if (c == '-' && pos_ + 1 < input_.size() && input_[pos_ + 1] == '-') {
                pos_ += 2;
                while (pos_ < input_.size() && input_[pos_] != '\n') ++pos_;
                continue;
            }
            if (c == '#') {
                ++pos_;
                while (pos_ < input_.size() && input_[pos_] != '\n') ++pos_;
                continue;
            }
            if (c == '/' && pos_ + 1 < input_.size() && input_[pos_ + 1] == '*') {
                pos_ += 2;
                bool found = false;
                while (pos_ + 1 < input_.size()) {
                    if (input_[pos_] == '*' && input_[pos_ + 1] == '/') {
                        pos_ += 2;
                        found = true;
                        break;
                    }
                    ++pos_;
                }
                if (!found) fail("syntax_error", "unterminated SQL comment");
                continue;
            }
            break;
        }
    }

    std::string parse_quoted(char quote, const char *what) {
        ++pos_;  // opening quote
        std::string out;
        while (pos_ < input_.size()) {
            char c = input_[pos_++];
            if (c == quote) {
                if (pos_ < input_.size() && input_[pos_] == quote) {
                    out.push_back(quote);
                    ++pos_;
                    continue;
                }
                return out;
            }
            if (c == '\\' && quote != '`') {
                if (pos_ >= input_.size()) {
                    fail("syntax_error", "truncated escape in SQL string");
                }
                char esc = input_[pos_++];
                switch (esc) {
                    case '0': out.push_back('\0'); break;
                    case 'n': out.push_back('\n'); break;
                    case 'r': out.push_back('\r'); break;
                    case 't': out.push_back('\t'); break;
                    case 'b': out.push_back('\b'); break;
                    case 'f': out.push_back('\f'); break;
                    case '\\': out.push_back('\\'); break;
                    case '\'': out.push_back('\''); break;
                    case '"': out.push_back('"'); break;
                    case '%': out.push_back('%'); break;
                    case '_': out.push_back('_'); break;
                    default: out.push_back(esc); break;
                }
                continue;
            }
            out.push_back(c);
        }
        fail("syntax_error", std::string("unterminated ") + what);
    }
};

class Parser {
public:
    explicit Parser(std::vector<Token> tokens) : tokens_(std::move(tokens)) {}

    Statement parse() {
        if (peek().kind == TokKind::End) {
            fail("invalid_sql", "empty SQL statement");
        }
        if (peek_kw("CREATE")) return parse_create();
        if (peek_kw("INSERT")) return parse_insert();
        if (peek_kw("SELECT")) return parse_select();
        if (peek_kw("UPDATE")) return parse_update();
        if (peek_kw("DELETE")) return parse_delete();
        if (peek_kw("BEGIN")) return parse_begin();
        if (peek_kw("START")) return parse_start();
        if (peek_kw("COMMIT")) return parse_commit_rollback(TxStmt::Kind::Commit);
        if (peek_kw("ROLLBACK")) {
            return parse_commit_rollback(TxStmt::Kind::Rollback);
        }
        if (peek_kw("ALTER") || peek_kw("DROP") || peek_kw("TRUNCATE") ||
            peek_kw("JOIN") || peek_kw("WITH") || peek_kw("SET") ||
            peek_kw("SHOW") || peek_kw("DESCRIBE") || peek_kw("EXPLAIN")) {
            fail("unsupported_sql", "unsupported SQL statement");
        }
        fail("unsupported_sql", "unsupported SQL statement");
    }

private:
    std::vector<Token> tokens_;
    size_t pos_ = 0;

    const Token &peek(size_t ahead = 0) const {
        size_t index = pos_ + ahead;
        if (index >= tokens_.size()) return tokens_.back();
        return tokens_[index];
    }

    Token take() {
        Token token = peek();
        if (token.kind != TokKind::End && pos_ < tokens_.size()) ++pos_;
        return token;
    }

    bool peek_kw(std::string_view keyword, size_t ahead = 0) const {
        const Token &token = peek(ahead);
        return token.kind == TokKind::Identifier && iequals(token.text, keyword);
    }

    bool accept_kw(std::string_view keyword) {
        if (!peek_kw(keyword)) return false;
        ++pos_;
        return true;
    }

    void expect_kw(std::string_view keyword) {
        if (!accept_kw(keyword)) {
            fail("syntax_error", "expected keyword " + std::string(keyword));
        }
    }

    bool peek_symbol(std::string_view symbol, size_t ahead = 0) const {
        const Token &token = peek(ahead);
        return token.kind == TokKind::Symbol && token.text == symbol;
    }

    bool accept_symbol(std::string_view symbol) {
        if (!peek_symbol(symbol)) return false;
        ++pos_;
        return true;
    }

    void expect_symbol(std::string_view symbol) {
        if (!accept_symbol(symbol)) {
            fail("syntax_error", "expected '" + std::string(symbol) + "'");
        }
    }

    bool at_end() const { return peek().kind == TokKind::End; }

    void finish() {
        accept_symbol(";");
        if (!at_end()) {
            if (peek_symbol(";")) {
                fail("unsupported_sql", "multiple SQL statements are not supported");
            }
            fail("unsupported_sql", "unexpected tokens after SQL statement");
        }
    }

    std::string parse_identifier(const char *what) {
        Token token = take();
        if (token.kind != TokKind::Identifier &&
            token.kind != TokKind::QuotedIdentifier) {
            fail("syntax_error", std::string("expected ") + what);
        }
        return token.text;
    }

    std::string parse_column_name() {
        std::string first = parse_identifier("column name");
        if (peek_symbol(".")) {
            // Never discard a qualifier: doing so could turn a cross-table
            // reference into a destructive mutation on the selected table.
            fail("unsupported_sql", "qualified column names are not supported");
        }
        return first;
    }

    uint64_t parse_unsigned_integer(const char *what) {
        Token token = take();
        if (token.kind != TokKind::Number) {
            fail("syntax_error", std::string("expected integer for ") + what);
        }
        uint64_t value = 0;
        auto result = std::from_chars(token.text.data(),
                                      token.text.data() + token.text.size(), value);
        if (result.ec != std::errc() ||
            result.ptr != token.text.data() + token.text.size()) {
            fail("invalid_value", std::string("invalid integer for ") + what);
        }
        return value;
    }

    Literal parse_literal() {
        if (peek().kind == TokKind::String) {
            Literal lit;
            lit.kind = Literal::Kind::String;
            lit.text = take().text;
            return lit;
        }
        bool negative = false;
        if (peek_symbol("+") || peek_symbol("-")) {
            negative = take().text == "-";
        }
        if (peek().kind != TokKind::Number) {
            if (peek_kw("NULL")) {
                fail("unsupported_sql", "NULL is not supported");
            }
            fail("syntax_error", "expected SQL literal");
        }
        std::string digits = take().text;
        std::string text = negative ? "-" + digits : digits;
        int64_t value = 0;
        auto result = std::from_chars(text.data(), text.data() + text.size(), value);
        if (result.ec == std::errc::result_out_of_range) {
            fail("bigint_out_of_range", "BIGINT literal out of 64-bit range");
        }
        if (result.ec != std::errc() ||
            result.ptr != text.data() + text.size()) {
            fail("invalid_value", "invalid BIGINT literal");
        }
        Literal lit;
        lit.kind = Literal::Kind::Integer;
        lit.integer = value;
        return lit;
    }

    static bool clause_keyword(std::string_view text) {
        static const char *words[] = {
            "FROM",  "WHERE", "ORDER", "LIMIT", "AND",  "OR",
            "ASC",   "DESC",  "SET",   "VALUES", "GROUP", "HAVING"};
        std::string lower = lower_ascii(text);
        for (const char *word : words) {
            if (lower == lower_ascii(word)) return true;
        }
        return false;
    }

    bool parse_alias(SelectItem &item) {
        if (accept_kw("AS")) {
            item.alias = parse_identifier("alias");
            item.has_alias = true;
            return true;
        }
        if (peek().kind == TokKind::QuotedIdentifier) {
            item.alias = take().text;
            item.has_alias = true;
            return true;
        }
        if (peek().kind == TokKind::Identifier && !clause_keyword(peek().text)) {
            item.alias = take().text;
            item.has_alias = true;
            return true;
        }
        return false;
    }

    Statement parse_create() {
        expect_kw("CREATE");
        if (accept_kw("TABLE")) return parse_create_table_rest();
        if (accept_kw("VECTOR")) return parse_create_vector_index_rest();
        fail("unsupported_sql", "only CREATE TABLE and CREATE VECTOR INDEX are supported");
    }

    Statement parse_create_table_rest() {
        CreateTableStmt stmt;
        if (peek_kw("IF")) {
            take();
            expect_kw("NOT");
            expect_kw("EXISTS");
            stmt.if_not_exists = true;
        }
        stmt.table = parse_identifier("table name");
        expect_symbol("(");
        bool saw_item = false;
        while (true) {
            if (peek_symbol(")")) {
                if (!saw_item) fail("syntax_error", "empty table definition");
                ++pos_;
                break;
            }
            if (peek_kw("PRIMARY") && peek_kw("KEY", 1)) {
                take();
                take();
                expect_symbol("(");
                std::string name = parse_column_name();
                expect_symbol(")");
                if (!stmt.table_primary_key.empty()) {
                    fail("syntax_error", "multiple primary key definitions");
                }
                stmt.table_primary_key = name;
                saw_item = true;
            } else if (peek_kw("UNIQUE") || peek_kw("FOREIGN") ||
                       peek_kw("CHECK") || peek_kw("CONSTRAINT")) {
                fail("unsupported_sql", "unsupported table constraint");
            } else {
                SqlColumnSpec column;
                column.name = parse_identifier("column name");
                Token type = take();
                if (type.kind != TokKind::Identifier) {
                    fail("syntax_error", "expected column type");
                }
                std::string type_name = lower_ascii(type.text);
                if (type_name == "bigint") {
                    column.type = SqlType::BigInt;
                } else if (type_name == "varchar") {
                    column.type = SqlType::Varchar;
                    expect_symbol("(");
                    uint64_t length = parse_unsigned_integer("VARCHAR length");
                    expect_symbol(")");
                    if (length == 0 ||
                        length > std::numeric_limits<uint32_t>::max()) {
                        fail("invalid_type_parameter", "invalid VARCHAR length");
                    }
                    column.parameter = static_cast<uint32_t>(length);
                } else if (type_name == "vector") {
                    column.type = SqlType::Vector;
                    expect_symbol("(");
                    uint64_t dim = parse_unsigned_integer("VECTOR dimension");
                    expect_symbol(")");
                    if (dim == 0 || dim > 65536) {
                        fail("invalid_type_parameter", "invalid VECTOR dimension");
                    }
                    column.parameter = static_cast<uint32_t>(dim);
                } else {
                    fail("unsupported_type", "unsupported column type: " + type.text);
                }
                if (accept_kw("PRIMARY")) {
                    expect_kw("KEY");
                    column.primary = true;
                }
                if (peek_kw("NOT")) {
                    take();
                    expect_kw("NULL");
                } else if (peek_kw("NULL")) {
                    fail("unsupported_sql", "NULL columns are not supported");
                }
                if (peek_kw("DEFAULT") || peek_kw("UNIQUE") ||
                    peek_kw("AUTO_INCREMENT") || peek_kw("REFERENCES") ||
                    peek_kw("COLLATE") || peek_kw("COMMENT")) {
                    fail("unsupported_sql", "unsupported column modifier");
                }
                stmt.columns.push_back(std::move(column));
                saw_item = true;
            }
            if (accept_symbol(",")) {
                if (peek_symbol(")")) {
                    fail("syntax_error", "trailing comma in table definition");
                }
                continue;
            }
            if (accept_symbol(")")) break;
            fail("syntax_error", "expected ',' or ')' in table definition");
        }
        finish();
        return stmt;
    }

    Statement parse_create_vector_index_rest() {
        expect_kw("INDEX");
        CreateIndexStmt stmt;
        stmt.index = parse_identifier("index name");
        expect_kw("ON");
        stmt.table = parse_identifier("table name");
        expect_symbol("(");
        stmt.column = parse_column_name();
        expect_symbol(")");
        finish();
        return stmt;
    }

    Statement parse_insert() {
        expect_kw("INSERT");
        expect_kw("INTO");
        InsertStmt stmt;
        stmt.table = parse_identifier("table name");
        if (accept_symbol("(")) {
            if (accept_symbol(")")) {
                fail("syntax_error", "empty INSERT column list");
            }
            while (true) {
                stmt.columns.push_back(parse_column_name());
                if (accept_symbol(",")) continue;
                expect_symbol(")");
                break;
            }
        }
        expect_kw("VALUES");
        do {
            expect_symbol("(");
            std::vector<Literal> row;
            if (accept_symbol(")")) {
                fail("syntax_error", "empty INSERT row");
            }
            while (true) {
                row.push_back(parse_literal());
                if (accept_symbol(",")) continue;
                expect_symbol(")");
                break;
            }
            stmt.rows.push_back(std::move(row));
        } while (accept_symbol(","));
        finish();
        return stmt;
    }

    Statement parse_select() {
        expect_kw("SELECT");
        SelectStmt stmt;
        while (true) {
            SelectItem item;
            if (accept_symbol("*")) {
                item.kind = SelectItem::Kind::Star;
            } else if (peek().kind == TokKind::Identifier &&
                       peek_symbol(".", 1) && peek_symbol("*", 2)) {
                fail("unsupported_sql", "qualified '*' is not supported");
            } else {
                Token name = take();
                if (name.kind != TokKind::Identifier &&
                    name.kind != TokKind::QuotedIdentifier) {
                    fail("unsupported_sql", "unsupported SELECT expression");
                }
                if (accept_symbol("(")) {
                    if (!iequals(name.text, "L2_DISTANCE")) {
                        fail("unsupported_sql",
                             "unsupported function in SELECT: " + name.text);
                    }
                    item.kind = SelectItem::Kind::Distance;
                    auto parse_arg = [&](bool &is_column, std::string &column,
                                         std::string &literal) {
                        if (peek().kind == TokKind::String) {
                            is_column = false;
                            literal = take().text;
                        } else {
                            is_column = true;
                            column = parse_column_name();
                        }
                    };
                    bool first_col = false;
                    bool second_col = false;
                    std::string first_col_name;
                    std::string second_col_name;
                    std::string first_lit;
                    std::string second_lit;
                    parse_arg(first_col, first_col_name, first_lit);
                    expect_symbol(",");
                    parse_arg(second_col, second_col_name, second_lit);
                    expect_symbol(")");
                    if (first_col == second_col) {
                        fail("unsupported_sql",
                             "L2_DISTANCE requires one column and one vector literal");
                    }
                    if (first_col) {
                        item.name = first_col_name;
                        item.vector_text = second_lit;
                    } else {
                        item.name = second_col_name;
                        item.vector_text = first_lit;
                    }
                } else {
                    item.kind = SelectItem::Kind::Column;
                    item.name = name.text;
                    if (peek_symbol(".")) {
                        fail("unsupported_sql",
                             "qualified column names are not supported");
                    }
                }
            }
            parse_alias(item);
            stmt.items.push_back(std::move(item));
            if (accept_symbol(",")) continue;
            break;
        }
        expect_kw("FROM");
        stmt.table = parse_identifier("table name");
        if (accept_symbol(".")) {
            // No table aliases or qualified sources.
            fail("unsupported_sql", "unsupported FROM syntax");
        }
        if (!at_end() && !peek_kw("WHERE") && !peek_kw("ORDER") &&
            !peek_kw("LIMIT") && !peek_symbol(";")) {
            fail("unsupported_sql", "unsupported FROM clause");
        }
        if (accept_kw("WHERE")) {
            stmt.has_where = true;
            parse_condition(stmt.where);
        }
        if (accept_kw("ORDER")) {
            expect_kw("BY");
            while (true) {
                OrderSpec order;
                order.name = parse_column_name();
                if (accept_kw("ASC")) {
                    order.descending = false;
                } else if (accept_kw("DESC")) {
                    order.descending = true;
                }
                stmt.order.push_back(std::move(order));
                if (accept_symbol(",")) continue;
                break;
            }
        }
        if (accept_kw("LIMIT")) {
            uint64_t value = parse_unsigned_integer("LIMIT");
            if (value > static_cast<uint64_t>(std::numeric_limits<int64_t>::max())) {
                fail("invalid_limit", "LIMIT is too large");
            }
            stmt.has_limit = true;
            stmt.limit = static_cast<int64_t>(value);
        }
        finish();
        return stmt;
    }

    void parse_condition(Condition &out) {
        parse_condition_atom(out);
        while (accept_kw("AND")) {
            parse_condition_atom(out);
        }
        if (peek_kw("OR")) {
            fail("unsupported_sql", "OR is not supported");
        }
    }

    void parse_condition_atom(Condition &out) {
        if (accept_symbol("(")) {
            parse_condition(out);
            expect_symbol(")");
            return;
        }
        if (peek_kw("NOT") || peek_kw("EXISTS")) {
            fail("unsupported_sql", "unsupported WHERE expression");
        }
        LeafCondition leaf;
        leaf.left = parse_operand();
        Token op = take();
        if (op.kind != TokKind::Symbol) {
            fail("syntax_error", "expected comparison operator");
        }
        if (op.text == "=") {
            leaf.op = CompareOp::Eq;
        } else if (op.text == "<") {
            leaf.op = CompareOp::Lt;
        } else if (op.text == "<=") {
            leaf.op = CompareOp::Le;
        } else if (op.text == ">") {
            leaf.op = CompareOp::Gt;
        } else if (op.text == ">=") {
            leaf.op = CompareOp::Ge;
        } else if (op.text == "!=" || op.text == "<>") {
            leaf.op = CompareOp::Ne;
        } else {
            fail("unsupported_sql", "unsupported comparison operator");
        }
        leaf.right = parse_operand();
        if (leaf.left.is_column == leaf.right.is_column) {
            fail("unsupported_sql",
                 "each comparison must contain exactly one column and one literal");
        }
        out.push_back(std::move(leaf));
    }

    Operand parse_operand() {
        Operand operand;
        if (peek().kind == TokKind::String || peek().kind == TokKind::Number ||
            peek_symbol("+") || peek_symbol("-")) {
            operand.is_column = false;
            operand.literal = parse_literal();
            return operand;
        }
        if (peek_kw("NULL")) {
            fail("unsupported_sql", "NULL is not supported");
        }
        operand.is_column = true;
        operand.column = parse_column_name();
        if (peek_symbol("(")) {
            fail("unsupported_sql", "function calls in WHERE are not supported");
        }
        return operand;
    }

    Statement parse_update() {
        expect_kw("UPDATE");
        UpdateStmt stmt;
        stmt.table = parse_identifier("table name");
        expect_kw("SET");
        while (true) {
            std::string column = parse_column_name();
            expect_symbol("=");
            Literal literal = parse_literal();
            stmt.sets.emplace_back(std::move(column), std::move(literal));
            if (accept_symbol(",")) continue;
            break;
        }
        if (accept_kw("WHERE")) {
            stmt.has_where = true;
            parse_condition(stmt.where);
        }
        finish();
        return stmt;
    }

    Statement parse_delete() {
        expect_kw("DELETE");
        expect_kw("FROM");
        DeleteStmt stmt;
        stmt.table = parse_identifier("table name");
        if (accept_kw("WHERE")) {
            stmt.has_where = true;
            parse_condition(stmt.where);
        }
        finish();
        return stmt;
    }

    Statement parse_begin() {
        expect_kw("BEGIN");
        accept_kw("TRANSACTION");
        accept_kw("WORK");
        finish();
        TxStmt stmt;
        stmt.kind = TxStmt::Kind::Begin;
        return stmt;
    }

    Statement parse_start() {
        expect_kw("START");
        expect_kw("TRANSACTION");
        finish();
        TxStmt stmt;
        stmt.kind = TxStmt::Kind::Begin;
        return stmt;
    }

    Statement parse_commit_rollback(TxStmt::Kind kind) {
        take();
        accept_kw("TRANSACTION");
        accept_kw("WORK");
        finish();
        TxStmt stmt;
        stmt.kind = kind;
        return stmt;
    }
};

}  // namespace

Statement parse_sql(const std::string &sql) {
    Lexer lexer(sql);
    Parser parser(lexer.run());
    return parser.parse();
}

}  // namespace mvdb
