#include "json.h"

#include <cstdint>
#include <set>
#include <string>
#include <vector>

#if defined(__SSE2__) && !defined(MVDB_JSON_TEST_NO_SIMD)
#include <emmintrin.h>
#endif

namespace mvdb {
namespace {

size_t string_run_end(std::string_view input, size_t position) {
#if defined(__SSE2__) && !defined(MVDB_JSON_TEST_NO_SIMD)
    // Inspect only complete in-bounds blocks. High UTF-8 bytes are ordinary
    // string bytes here; only ASCII controls, quote and backslash stop a run.
    // Escape decoding and all error handling remain in the scalar parser.
    while (input.size() - position >= 16) {
        const __m128i bytes = _mm_loadu_si128(
            reinterpret_cast<const __m128i *>(input.data() + position));
        const __m128i controls = _mm_cmpeq_epi8(
            _mm_and_si128(bytes, _mm_set1_epi8(static_cast<char>(0xe0))),
            _mm_setzero_si128());
        const __m128i special = _mm_or_si128(controls, _mm_or_si128(
            _mm_cmpeq_epi8(bytes, _mm_set1_epi8('"')),
            _mm_cmpeq_epi8(bytes, _mm_set1_epi8('\\'))));
        const unsigned mask = static_cast<unsigned>(_mm_movemask_epi8(special));
        if (mask != 0) return position + static_cast<size_t>(__builtin_ctz(mask));
        position += 16;
    }
#endif
    while (position < input.size()) {
        const unsigned char byte = static_cast<unsigned char>(input[position]);
        if (byte < 0x20 || byte == '"' || byte == '\\') break;
        ++position;
    }
    return position;
}

class JsonParser {
public:
    explicit JsonParser(std::string_view input) : input_(input) {}

    bool parse_request(JsonRequest &request, std::string &error) {
        skip_ws();
        if (!consume('{')) {
            error = "request must be a JSON object";
            return false;
        }
        uint8_t known_mask = 0;
        std::vector<std::string> unknown_keys;
        std::set<std::string> unknown_set;
        bool unknown_set_active = false;
        auto mark_key = [&](const std::string &key) -> bool {
            uint8_t bit = 0;
            if (key == "id") {
                bit = 1;
            } else if (key == "op") {
                bit = 2;
            } else if (key == "sql") {
                bit = 4;
            } else if (key == "search_mode") {
                bit = 8;
            }
            if (bit != 0) {
                if ((known_mask & bit) != 0) {
                    error = "duplicate JSON key";
                    return false;
                }
                known_mask = static_cast<uint8_t>(known_mask | bit);
                return true;
            }
            if (!unknown_set_active) {
                for (const std::string &seen : unknown_keys) {
                    if (seen == key) {
                        error = "duplicate JSON key";
                        return false;
                    }
                }
                if (unknown_keys.size() >= 16) {
                    unknown_set.insert(unknown_keys.begin(),
                                       unknown_keys.end());
                    unknown_keys.clear();
                    unknown_set_active = true;
                    if (!unknown_set.insert(key).second) {
                        error = "duplicate JSON key";
                        return false;
                    }
                    return true;
                }
                unknown_keys.push_back(key);
                return true;
            }
            if (!unknown_set.insert(key).second) {
                error = "duplicate JSON key";
                return false;
            }
            return true;
        };
        skip_ws();
        if (peek() == '}') {
            ++pos_;
            error = "request object is empty";
            return false;
        }
        while (true) {
            skip_ws();
            std::string key;
            if (!parse_string(key, error)) return false;
            if (!mark_key(key)) return false;
            skip_ws();
            if (!consume(':')) {
                error = "expected ':' after JSON key";
                return false;
            }
            skip_ws();
            if (key == "id") {
                size_t start = pos_;
                if (!skip_value(0, error)) return false;
                request.has_id = true;
                request.id_raw.assign(input_.substr(start, pos_ - start));
            } else if (key == "op") {
                if (peek() != '"') {
                    if (!skip_value(0, error)) return false;
                    error = "field 'op' must be a string";
                    return false;
                }
                if (!parse_string(request.op, error)) return false;
                request.has_op = true;
            } else if (key == "sql") {
                if (peek() != '"') {
                    if (!skip_value(0, error)) return false;
                    error = "field 'sql' must be a string";
                    return false;
                }
                if (!parse_string(request.sql, error)) return false;
                request.has_sql = true;
            } else if (key == "search_mode") {
                if (peek() != '"') {
                    if (!skip_value(0, error)) return false;
                    error = "field 'search_mode' must be a string";
                    return false;
                }
                if (!parse_string(request.search_mode, error)) return false;
                request.has_mode = true;
            } else {
                if (!skip_value(0, error)) return false;
            }
            skip_ws();
            if (consume(',')) continue;
            if (consume('}')) break;
            error = "expected ',' or '}' in JSON object";
            return false;
        }
        skip_ws();
        if (pos_ != input_.size()) {
            error = "trailing characters after JSON request";
            return false;
        }
        if (!request.has_op) {
            error = "missing field 'op'";
            return false;
        }
        return true;
    }

private:
    std::string_view input_;
    size_t pos_ = 0;

    char peek() const {
        return pos_ < input_.size() ? input_[pos_] : '\0';
    }

    void skip_ws() {
        while (pos_ < input_.size()) {
            char c = input_[pos_];
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
                ++pos_;
            } else {
                break;
            }
        }
    }

    bool consume(char expected) {
        if (peek() != expected) return false;
        ++pos_;
        return true;
    }

    bool parse_hex4(uint32_t &value, std::string &error) {
        if (pos_ + 4 > input_.size()) {
            error = "truncated \\u escape";
            return false;
        }
        value = 0;
        for (int i = 0; i < 4; ++i) {
            char c = input_[pos_ + static_cast<size_t>(i)];
            uint32_t digit = 0;
            if (c >= '0' && c <= '9') {
                digit = static_cast<uint32_t>(c - '0');
            } else if (c >= 'a' && c <= 'f') {
                digit = static_cast<uint32_t>(c - 'a' + 10);
            } else if (c >= 'A' && c <= 'F') {
                digit = static_cast<uint32_t>(c - 'A' + 10);
            } else {
                error = "invalid hex digit in \\u escape";
                return false;
            }
            value = (value << 4) | digit;
        }
        pos_ += 4;
        return true;
    }

    static void append_utf8(std::string &out, uint32_t cp) {
        if (cp <= 0x7F) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0xFFFF) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    bool parse_string(std::string &out, std::string &error) {
        if (!consume('"')) {
            error = "expected JSON string";
            return false;
        }
        out.clear();
        while (pos_ < input_.size()) {
            const size_t start = pos_;
            pos_ = string_run_end(input_, pos_);
            if (pos_ > start) {
                out.append(input_.data() + start, pos_ - start);
            }
            if (pos_ >= input_.size()) break;
            const unsigned char c =
                static_cast<unsigned char>(input_[pos_++]);
            if (c == '"') return true;
            if (c < 0x20) {
                error = "unescaped control character in JSON string";
                return false;
            }
            // c == '\\'
            if (pos_ >= input_.size()) {
                error = "truncated JSON escape";
                return false;
            }
            char esc = input_[pos_++];
            switch (esc) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    uint32_t cp = 0;
                    if (!parse_hex4(cp, error)) return false;
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        if (pos_ + 2 > input_.size() || input_[pos_] != '\\' ||
                            input_[pos_ + 1] != 'u') {
                            error = "high surrogate without low surrogate";
                            return false;
                        }
                        pos_ += 2;
                        uint32_t low = 0;
                        if (!parse_hex4(low, error)) return false;
                        if (low < 0xDC00 || low > 0xDFFF) {
                            error = "invalid low surrogate";
                            return false;
                        }
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                    } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                        error = "lone low surrogate";
                        return false;
                    }
                    append_utf8(out, cp);
                    break;
                }
                default:
                    error = "invalid JSON escape";
                    return false;
            }
        }
        error = "unterminated JSON string";
        return false;
    }

    bool skip_number(std::string &error) {
        size_t start = pos_;
        if (peek() == '-') ++pos_;
        if (pos_ >= input_.size()) {
            error = "invalid JSON number";
            return false;
        }
        if (input_[pos_] == '0') {
            ++pos_;
            if (pos_ < input_.size() && input_[pos_] >= '0' && input_[pos_] <= '9') {
                error = "leading zero in JSON number";
                return false;
            }
        } else if (input_[pos_] >= '1' && input_[pos_] <= '9') {
            while (pos_ < input_.size() && input_[pos_] >= '0' &&
                   input_[pos_] <= '9') {
                ++pos_;
            }
        } else {
            error = "invalid JSON number";
            return false;
        }
        if (pos_ < input_.size() && input_[pos_] == '.') {
            ++pos_;
            size_t digits = 0;
            while (pos_ < input_.size() && input_[pos_] >= '0' &&
                   input_[pos_] <= '9') {
                ++pos_;
                ++digits;
            }
            if (digits == 0) {
                error = "invalid JSON fraction";
                return false;
            }
        }
        if (pos_ < input_.size() &&
            (input_[pos_] == 'e' || input_[pos_] == 'E')) {
            ++pos_;
            if (pos_ < input_.size() &&
                (input_[pos_] == '+' || input_[pos_] == '-')) {
                ++pos_;
            }
            size_t digits = 0;
            while (pos_ < input_.size() && input_[pos_] >= '0' &&
                   input_[pos_] <= '9') {
                ++pos_;
                ++digits;
            }
            if (digits == 0) {
                error = "invalid JSON exponent";
                return false;
            }
        }
        if (pos_ == start) {
            error = "invalid JSON number";
            return false;
        }
        return true;
    }

    bool skip_literal(std::string_view literal) {
        if (input_.substr(pos_, literal.size()) != literal) return false;
        pos_ += literal.size();
        return true;
    }

    bool skip_value(int depth, std::string &error) {
        if (depth > 64) {
            error = "JSON nesting too deep";
            return false;
        }
        if (pos_ >= input_.size()) {
            error = "missing JSON value";
            return false;
        }
        char c = input_[pos_];
        if (c == '"') {
            std::string ignored;
            return parse_string(ignored, error);
        }
        if (c == '{') {
            ++pos_;
            skip_ws();
            if (consume('}')) return true;
            while (true) {
                skip_ws();
                std::string key;
                if (!parse_string(key, error)) return false;
                skip_ws();
                if (!consume(':')) {
                    error = "expected ':' in JSON object value";
                    return false;
                }
                skip_ws();
                if (!skip_value(depth + 1, error)) return false;
                skip_ws();
                if (consume(',')) continue;
                if (consume('}')) return true;
                error = "expected ',' or '}' in JSON value";
                return false;
            }
        }
        if (c == '[') {
            ++pos_;
            skip_ws();
            if (consume(']')) return true;
            while (true) {
                skip_ws();
                if (!skip_value(depth + 1, error)) return false;
                skip_ws();
                if (consume(',')) continue;
                if (consume(']')) return true;
                error = "expected ',' or ']' in JSON array";
                return false;
            }
        }
        if (c == 't' && skip_literal("true")) return true;
        if (c == 'f' && skip_literal("false")) return true;
        if (c == 'n' && skip_literal("null")) return true;
        if (c == '-' || (c >= '0' && c <= '9')) return skip_number(error);
        error = "invalid JSON value";
        return false;
    }
};

}  // namespace

bool parse_json_request(std::string_view line, JsonRequest &request,
                        std::string &error) {
    request.has_id = false;
    request.id_raw.clear();
    request.has_op = false;
    request.op.clear();
    request.has_sql = false;
    request.sql.clear();
    request.has_mode = false;
    request.search_mode.clear();
    error.clear();
    JsonParser parser(line);
    return parser.parse_request(request, error);
}

static void append_escaped(std::string &out, std::string_view text) {
    static const char hex[] = "0123456789abcdef";
    for (unsigned char c : text) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    out += "\\u00";
                    out.push_back(hex[(c >> 4) & 0xF]);
                    out.push_back(hex[c & 0xF]);
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
}

std::string json_quote(std::string_view text) {
    std::string out;
    out.reserve(text.size() + 2);
    out.push_back('"');
    append_escaped(out, text);
    out.push_back('"');
    return out;
}

void append_json_string(std::string &out, std::string_view text) {
    out.push_back('"');
    append_escaped(out, text);
    out.push_back('"');
}

void append_json_key(std::string &out, std::string_view text) {
    append_json_string(out, text);
    out.push_back(':');
}

}  // namespace mvdb
