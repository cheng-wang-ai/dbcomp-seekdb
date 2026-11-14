#include "sql.h"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace mvdb {
namespace {

enum class TokKind { Identifier, QuotedIdentifier, String, Number, Symbol, End };

struct Token {
    TokKind kind = TokKind::End;
    SqlText text;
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

// Incremental lexer.  There is deliberately no token vector: the parser owns a
// fixed two-slot lookahead ring and pulls one token at a time.  Text that needs
// no escape decoding is a string_view into the caller's immutable SQL buffer;
// only folded text is copied into an owned string.
class Lexer {
public:
    explicit Lexer(std::string_view input) : input_(input) {
        if (input_.size() >= 3 &&
            static_cast<unsigned char>(input_[0]) == 0xEF &&
            static_cast<unsigned char>(input_[1]) == 0xBB &&
            static_cast<unsigned char>(input_[2]) == 0xBF) {
            pos_ = 3;
        }
    }

    Token next() {
        skip_space_and_comments();
        if (pos_ >= input_.size()) {
            return Token{TokKind::End, SqlText(), pos_};
        }
        const size_t start = pos_;
        const unsigned char c = static_cast<unsigned char>(input_[pos_]);
        if (ident_start(c)) {
            ++pos_;
            while (pos_ < input_.size() &&
                   ident_continue(static_cast<unsigned char>(input_[pos_]))) {
                ++pos_;
            }
            return borrowed(TokKind::Identifier, start, pos_);
        }
        if (c >= '0' && c <= '9') {
            ++pos_;
            while (pos_ < input_.size() && input_[pos_] >= '0' &&
                   input_[pos_] <= '9') {
                ++pos_;
            }
            return borrowed(TokKind::Number, start, pos_);
        }
        if (c == '\'') {
            return Token{TokKind::String, parse_quoted('\'', "string"), start};
        }
        if (c == '"') {
            return Token{TokKind::String, parse_quoted('"', "string"), start};
        }
        if (c == '`') {
            return Token{TokKind::QuotedIdentifier,
                         parse_quoted('`', "identifier"), start};
        }
        if (c == '=' || c == '(' || c == ')' || c == ',' || c == ';' ||
            c == '*' || c == '.' || c == '+' || c == '-') {
            ++pos_;
            return borrowed(TokKind::Symbol, start, pos_);
        }
        if (c == '<' || c == '>' || c == '!') {
            if (pos_ + 1 < input_.size()) {
                const char next = input_[pos_ + 1];
                if ((c == '<' && (next == '=' || next == '>')) ||
                    (c == '>' && next == '=') ||
                    (c == '!' && next == '=')) {
                    pos_ += 2;
                    return borrowed(TokKind::Symbol, start, pos_);
                }
            }
            if (c == '!') {
                lex_fail("syntax_error", "unexpected '!' in SQL");
            }
            ++pos_;
            return borrowed(TokKind::Symbol, start, pos_);
        }
        lex_fail("syntax_error",
                 std::string("unexpected character in SQL: '") +
                     static_cast<char>(c) + "'");
    }

    // True once this lexer has reported a lexical error.  The parser uses
    // this to avoid draining/overwriting an error that already came from the
    // lexer.
    bool failed() const { return failed_; }

private:
    std::string_view input_;
    size_t pos_ = 0;
    bool failed_ = false;

    Token borrowed(TokKind kind, size_t start, size_t end) const {
        return Token{kind, SqlText(input_.substr(start, end - start)), start};
    }

    [[noreturn]] void lex_fail(const char *code, const std::string &message) {
        failed_ = true;
        fail(code, message);
    }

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
                if (!found) lex_fail("syntax_error", "unterminated SQL comment");
                continue;
            }
            break;
        }
    }

    SqlText parse_quoted(char quote, const char *what) {
        const bool escapes = quote != '`';
        ++pos_;  // opening quote
        const size_t content_start = pos_;
        std::string owned;
        bool owning = false;
        // Remember the next quote across ordinary backslash escapes. Each
        // quote-search starts after the previous quote was consumed; escapes
        // search only the remaining prefix. Neither scan revisits a long tail.
        size_t next_quote = input_.find(quote, pos_);
        while (true) {
            const size_t segment_start = pos_;
            if (next_quote < pos_) next_quote = input_.find(quote, pos_);
            size_t stop = next_quote == std::string_view::npos
                              ? input_.size() : next_quote;
            if (escapes && pos_ < stop) {
                if (input_[pos_] == '\\') {
                    stop = pos_;
                } else {
                    const char *slash = static_cast<const char *>(std::memchr(
                        input_.data() + pos_, '\\', stop - pos_));
                    if (slash != nullptr) {
                        stop = static_cast<size_t>(slash - input_.data());
                    }
                }
            }
            pos_ = stop;
            if (!owning) {
                if (pos_ >= input_.size()) {
                    lex_fail("syntax_error", std::string("unterminated ") + what);
                }
                if (input_[pos_] == quote) {
                    const size_t close = pos_;
                    ++pos_;
                    if (pos_ < input_.size() && input_[pos_] == quote) {
                        // First fold: copy the prefix exactly once, then
                        // continue in the owning branch.
                        owned.assign(input_.data() + content_start,
                                     close - content_start);
                        owned.push_back(quote);
                        owning = true;
                        ++pos_;
                        continue;
                    }
                    return SqlText(input_.substr(content_start,
                                                 close - content_start));
                }
                // A backslash (non-backtick only) starts the first escape.
                owned.assign(input_.data() + content_start,
                             pos_ - content_start);
                owning = true;
            } else {
                // Plain segments after the first fold still belong to the
                // decoded value; append the one just scanned.
                if (pos_ > segment_start) {
                    owned.append(input_.data() + segment_start,
                                 pos_ - segment_start);
                }
                if (pos_ >= input_.size()) {
                    lex_fail("syntax_error", std::string("unterminated ") + what);
                }
                if (input_[pos_] == quote) {
                    ++pos_;
                    if (pos_ < input_.size() && input_[pos_] == quote) {
                        owned.push_back(quote);
                        ++pos_;
                        continue;
                    }
                    return SqlText(std::move(owned));
                }
                // Otherwise this is a backslash escape (the scan above only
                // stops for a backslash when escapes are enabled).
            }
            ++pos_;  // backslash
            if (pos_ >= input_.size()) {
                lex_fail("syntax_error", "truncated escape in SQL string");
            }
            const char esc = input_[pos_++];
            switch (esc) {
                case '0': owned.push_back('\0'); break;
                case 'n': owned.push_back('\n'); break;
                case 'r': owned.push_back('\r'); break;
                case 't': owned.push_back('\t'); break;
                case 'b': owned.push_back('\b'); break;
                case 'f': owned.push_back('\f'); break;
                case '\\': owned.push_back('\\'); break;
                case '\'': owned.push_back('\''); break;
                case '"': owned.push_back('"'); break;
                case '%': owned.push_back('%'); break;
                case '_': owned.push_back('_'); break;
                default: owned.push_back(esc); break;
            }
        }
    }
};

class Parser {
public:
    explicit Parser(Lexer &lexer) : lexer_(lexer) {}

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
    Lexer &lexer_;

    // Exactly two slots: current token plus one-token lookahead.  Nothing
    // retains a reference to a slot across an advance/refill; take() returns a
    // stable move-owned Token and the End token is never moved or overwritten.
    Token ring_[2];
    size_t head_ = 0;
    size_t count_ = 0;
    bool end_loaded_ = false;
    size_t end_slot_ = 0;

    void ensure(size_t wanted) {
        while (count_ < wanted) {
            if (end_loaded_) return;
            const size_t slot = (head_ + count_) % 2;
            ring_[slot] = lexer_.next();
            ++count_;
            if (ring_[slot].kind == TokKind::End) {
                end_loaded_ = true;
                end_slot_ = slot;
            }
        }
    }

    const Token &peek(size_t ahead = 0) {
        ensure(ahead + 1);
        if (ahead < count_) return ring_[(head_ + ahead) % 2];
        // Only reachable after End has been loaded; a two-slot ring cannot
        // provide a token beyond the stable End sentinel.
        return ring_[end_slot_];
    }

    Token take() {
        const Token &token = peek();
        if (token.kind == TokKind::End) {
            // Preserve an immutable End sentinel for repeated peek/error use;
            // never move it and never advance past it.
            return Token{TokKind::End, SqlText(), token.position};
        }
        Token result = std::move(ring_[head_]);
        head_ = (head_ + 1) % 2;
        --count_;
        return result;
    }

    bool peek_kw(std::string_view keyword, size_t ahead = 0) {
        const Token &token = peek(ahead);
        return token.kind == TokKind::Identifier &&
               iequals(token.text.view(), keyword);
    }

    bool accept_kw(std::string_view keyword) {
        if (!peek_kw(keyword)) return false;
        take();  // one common advancement operation
        return true;
    }

    void expect_kw(std::string_view keyword) {
        if (!accept_kw(keyword)) {
            fail("syntax_error", "expected keyword " + std::string(keyword));
        }
    }

    bool peek_symbol(std::string_view symbol, size_t ahead = 0) {
        const Token &token = peek(ahead);
        return token.kind == TokKind::Symbol && token.text.view() == symbol;
    }

    bool accept_symbol(std::string_view symbol) {
        if (!peek_symbol(symbol)) return false;
        take();  // one common advancement operation
        return true;
    }

    void expect_symbol(std::string_view symbol) {
        if (!accept_symbol(symbol)) {
            fail("syntax_error", "expected '" + std::string(symbol) + "'");
        }
    }

    bool at_end() { return peek().kind == TokKind::End; }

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
        return token.text.into_string();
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
        const std::string_view text = token.text.view();
        uint64_t value = 0;
        auto result = std::from_chars(text.data(), text.data() + text.size(),
                                      value);
        if (result.ec != std::errc() ||
            result.ptr != text.data() + text.size()) {
            fail("invalid_value", std::string("invalid integer for ") + what);
        }
        return value;
    }

    Literal parse_literal() {
        if (peek().kind == TokKind::String) {
            Literal lit;
            lit.kind = Literal::Kind::String;
            Token token = take();
            lit.text = std::move(token.text);
            return lit;
        }
        bool negative = false;
        if (peek_symbol("+") || peek_symbol("-")) {
            negative = take().text.view() == "-";
        }
        if (peek().kind != TokKind::Number) {
            if (peek_kw("NULL")) {
                fail("unsupported_sql", "NULL is not supported");
            }
            fail("syntax_error", "expected SQL literal");
        }
        Token token = take();
        const std::string_view digits = token.text.view();
        uint64_t magnitude = 0;
        auto result = std::from_chars(digits.data(),
                                      digits.data() + digits.size(), magnitude);
        if (result.ec == std::errc::result_out_of_range) {
            fail("bigint_out_of_range", "BIGINT literal out of 64-bit range");
        }
        if (result.ec != std::errc() ||
            result.ptr != digits.data() + digits.size()) {
            fail("invalid_value", "invalid BIGINT literal");
        }
        const uint64_t min_magnitude =
            static_cast<uint64_t>(std::numeric_limits<int64_t>::max()) + 1u;
        int64_t value = 0;
        if (negative) {
            if (magnitude > min_magnitude) {
                fail("bigint_out_of_range", "BIGINT literal out of 64-bit range");
            }
            if (magnitude == min_magnitude) {
                value = std::numeric_limits<int64_t>::min();
            } else {
                value = -static_cast<int64_t>(magnitude);
            }
        } else {
            if (magnitude >
                static_cast<uint64_t>(std::numeric_limits<int64_t>::max())) {
                fail("bigint_out_of_range", "BIGINT literal out of 64-bit range");
            }
            value = static_cast<int64_t>(magnitude);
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
        for (const char *word : words) {
            if (iequals(text, word)) return true;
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
            Token token = take();
            item.alias = std::move(token.text).into_string();
            item.has_alias = true;
            return true;
        }
        if (peek().kind == TokKind::Identifier &&
            !clause_keyword(peek().text.view())) {
            Token token = take();
            item.alias = std::move(token.text).into_string();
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
                take();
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
                std::string type_name = lower_ascii(type.text.view());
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
                    fail("unsupported_type",
                         "unsupported column type: " +
                             std::string(type.text.view()));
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
            const size_t value_reserve =
                !stmt.columns.empty()
                    ? stmt.columns.size()
                    : (stmt.rows.empty() ? 0 : stmt.rows[0].size());
            if (value_reserve > 0) {
                row.reserve(std::min<size_t>(value_reserve, 64));
            }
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
            } else {
                Token name = take();
                if (name.kind != TokKind::Identifier &&
                    name.kind != TokKind::QuotedIdentifier) {
                    fail("unsupported_sql", "unsupported SELECT expression");
                }
                if (accept_symbol("(")) {
                    if (!iequals(name.text.view(), "L2_DISTANCE")) {
                        fail("unsupported_sql",
                             "unsupported function in SELECT: " +
                                 std::string(name.text.view()));
                    }
                    item.kind = SelectItem::Kind::Distance;
                    auto parse_arg = [&](bool &is_column, std::string &column,
                                         SqlText &literal) {
                        if (peek().kind == TokKind::String) {
                            is_column = false;
                            Token token = take();
                            literal = std::move(token.text);
                        } else {
                            is_column = true;
                            column = parse_column_name();
                        }
                    };
                    bool first_col = false;
                    bool second_col = false;
                    std::string first_col_name;
                    std::string second_col_name;
                    SqlText first_lit;
                    SqlText second_lit;
                    parse_arg(first_col, first_col_name, first_lit);
                    expect_symbol(",");
                    parse_arg(second_col, second_col_name, second_lit);
                    expect_symbol(")");
                    if (first_col == second_col) {
                        fail("unsupported_sql",
                             "L2_DISTANCE requires one column and one vector literal");
                    }
                    if (first_col) {
                        item.name = std::move(first_col_name);
                        item.vector_text = std::move(second_lit);
                    } else {
                        item.name = std::move(second_col_name);
                        item.vector_text = std::move(first_lit);
                    }
                } else {
                    item.kind = SelectItem::Kind::Column;
                    if (peek_symbol(".")) {
                        // Only an unquoted identifier has the historical
                        // distinct qualified-star error.  A quoted qualifier
                        // keeps the qualified-column error below.
                        if (name.kind == TokKind::Identifier &&
                            peek_symbol("*", 1)) {
                            fail("unsupported_sql",
                                 "qualified '*' is not supported");
                        }
                        fail("unsupported_sql",
                             "qualified column names are not supported");
                    }
                    item.name = std::move(name.text).into_string();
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
        if (op.text.view() == "=") {
            leaf.op = CompareOp::Eq;
        } else if (op.text.view() == "<") {
            leaf.op = CompareOp::Lt;
        } else if (op.text.view() == "<=") {
            leaf.op = CompareOp::Le;
        } else if (op.text.view() == ">") {
            leaf.op = CompareOp::Gt;
        } else if (op.text.view() == ">=") {
            leaf.op = CompareOp::Ge;
        } else if (op.text.view() == "!=" || op.text.view() == "<>") {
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
    Parser parser(lexer);
    try {
        return parser.parse();
    } catch (const DbError &) {
        // A failure already reported by the lexer is the first lexical error;
        // never drain past it or let a later error replace it.
        if (lexer.failed()) throw;
        // The old eager lexer validated the whole input before the parser saw
        // it.  Reproduce that precedence without materializing a token vector:
        // drain the remaining stream and let any lexical error supersede the
        // parser error.  If the drain is clean, rethrow the original error.
        while (lexer.next().kind != TokKind::End) {
        }
        throw;
    }
}

}  // namespace mvdb
