#include "util.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cfenv>
#include <charconv>
#include <clocale>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>

namespace mvdb {

std::string lower_ascii(std::string_view text) {
    std::string out;
    out.reserve(text.size());
    for (unsigned char c : text) {
        if (c >= 'A' && c <= 'Z') {
            out.push_back(static_cast<char>(c - 'A' + 'a'));
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

bool iequals(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        unsigned char ca = static_cast<unsigned char>(a[i]);
        unsigned char cb = static_cast<unsigned char>(b[i]);
        if (ca >= 'A' && ca <= 'Z') ca = static_cast<unsigned char>(ca - 'A' + 'a');
        if (cb >= 'A' && cb <= 'Z') cb = static_cast<unsigned char>(cb - 'A' + 'a');
        if (ca != cb) return false;
    }
    return true;
}

namespace {

bool is_space(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' ||
           c == '\v';
}

bool validate_number_token(std::string_view token) {
    size_t i = 0;
    if (i < token.size() && (token[i] == '+' || token[i] == '-')) ++i;
    size_t digits = 0;
    while (i < token.size() && token[i] >= '0' && token[i] <= '9') {
        ++i;
        ++digits;
    }
    if (i < token.size() && token[i] == '.') {
        ++i;
        while (i < token.size() && token[i] >= '0' && token[i] <= '9') {
            ++i;
            ++digits;
        }
    }
    if (digits == 0) return false;
    if (i < token.size() && (token[i] == 'e' || token[i] == 'E')) {
        ++i;
        if (i < token.size() && (token[i] == '+' || token[i] == '-')) ++i;
        size_t exp_digits = 0;
        while (i < token.size() && token[i] >= '0' && token[i] <= '9') {
            ++i;
            ++exp_digits;
        }
        if (exp_digits == 0) return false;
    }
    return i == token.size();
}

bool is_nonfinite_vector_token(std::string_view token) {
    if (token.size() < 3 || token.size() > 9) return false;
    const std::string_view body =
        (token[0] == '+' || token[0] == '-') ? token.substr(1) : token;
    if (body.size() < 3) return false;
    const char c0 = body[0];
    if (c0 != 'n' && c0 != 'N' && c0 != 'i' && c0 != 'I') return false;
    return iequals(body, "nan") || iequals(body, "inf") ||
           iequals(body, "infinity");
}

enum class CompatibleDoubleResult { Ok, Invalid, OutOfRange };

// The process starts in the C locale and never calls setlocale(); cache the
// first-call dot-decimal observation rather than consulting localeconv() for
// every vector component.
bool dot_decimal_environment() {
    static const bool dot_decimal = []() {
        const std::lconv *locale = std::localeconv();
        return locale == nullptr || locale->decimal_point == nullptr ||
               std::string_view(locale->decimal_point) == ".";
    }();
    return dot_decimal;
}

// Only a validated, unsigned, no-exponent mantissa made exclusively of '0'
// and '.' with at least one '0' may take this path.  It preserves the exact
// +0.0 bits and leaves signed zero, exponent zero, and nonzero underflow on
// the historical strtod lane.
bool positive_literal_zero(std::string_view token) {
    bool saw_zero = false;
    for (char c : token) {
        if (c == '0') {
            saw_zero = true;
        } else if (c != '.') {
            return false;
        }
    }
    return saw_zero;
}

constexpr double kExactPow10[23] = {
    1e0,  1e1,  1e2,  1e3,  1e4,  1e5,  1e6,  1e7,  1e8,  1e9,  1e10, 1e11,
    1e12, 1e13, 1e14, 1e15, 1e16, 1e17, 1e18, 1e19, 1e20, 1e21, 1e22,
};

// Consume a complete eight-byte digit block only.  Each reduction lane is
// wider than its maximum decimal value (99, then 9999), so multiplication
// cannot carry into the adjacent lane.  memcpy permits unaligned input.
bool decimal_eight_digits(const char *p, const char *end,
                          uint32_t &value) noexcept {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    if (end - p < 8) return false;
    uint64_t bytes;
    std::memcpy(&bytes, p, sizeof(bytes));
    constexpr uint64_t high = 0xf0f0f0f0f0f0f0f0ULL;
    constexpr uint64_t zero = 0x3030303030303030ULL;
    if ((bytes & high) != zero ||
        ((bytes + 0x0606060606060606ULL) & high) != zero) return false;
    const uint64_t digits = bytes - zero;
    constexpr uint64_t pairs_mask = 0x00ff00ff00ff00ffULL;
    const uint64_t pairs = (digits & pairs_mask) * 10 +
                           ((digits >> 8) & pairs_mask);
    constexpr uint64_t quads_mask = 0x0000ffff0000ffffULL;
    const uint64_t quads = (pairs & quads_mask) * 100 +
                           ((pairs >> 16) & quads_mask);
    value = static_cast<uint32_t>(quads) * 10000 +
            static_cast<uint32_t>(quads >> 32);
    return true;
#else
    (void)p;
    (void)end;
    (void)value;
    return false;
#endif
}

// Exact Clinger binary64 fast path for the common delimited decimal form when
// the caller already verified C-dot decimal semantics and FE_TONEAREST.  All
// operands (mantissa < 10^15 < 2^53 and powers 10^k for k <= 22) are exact in
// binary64, so a single IEEE multiply or divide yields the exact rounded
// double bit pattern as std::strtod.  Every edge case falls through unchanged.
bool clinger_delimited_double(std::string_view text, size_t &position,
                              double &value) noexcept {
    const char *const begin = text.data() + position;
    const char *const end = text.data() + text.size();
    const char *p = begin;
    if (p >= end) return false;
    bool neg = false;
    if (*p == '-') {
        neg = true;
        ++p;
    }
    if (p >= end) return false;
    uint64_t mantissa = 0;
    int sig_digits = 0;
    int exp10 = 0;
    size_t digits = 0;
    bool fast_ok = true;

    while (p < end && *p >= '0' && *p <= '9') {
        const unsigned d = static_cast<unsigned>(*p - '0');
        ++digits;
        if (mantissa == 0) {
            if (d != 0) {
                mantissa = d;
                sig_digits = 1;
            }
        } else if (sig_digits < 15) {
            mantissa = mantissa * 10ULL + d;
            ++sig_digits;
        } else if (d == 0 && exp10 < 10000) {
            ++exp10;
        } else {
            fast_ok = false;
            break;
        }
        ++p;
    }
    if (fast_ok && p < end && *p == '.') {
        ++p;
        // A nonzero existing mantissa, or a nonzero first fractional digit,
        // makes all eight digits significant.  Preserve the original leading
        // zero and >15-significant-digit logic in every other case.
        uint32_t chunk;
        if (sig_digits <= 7 && p < end && (mantissa != 0 || *p != '0') &&
            decimal_eight_digits(p, end, chunk)) {
            mantissa = mantissa * 100000000ULL + chunk;
            sig_digits += 8;
            digits += 8;
            exp10 -= 8;
            p += 8;
        }
        while (p < end && *p >= '0' && *p <= '9') {
            const unsigned d = static_cast<unsigned>(*p - '0');
            ++digits;
            if (mantissa == 0) {
                if (d == 0) {
                    if (exp10 > -10000) {
                        --exp10;
                    } else {
                        fast_ok = false;
                        break;
                    }
                } else {
                    mantissa = d;
                    sig_digits = 1;
                    --exp10;
                }
            } else if (sig_digits < 15) {
                mantissa = mantissa * 10ULL + d;
                ++sig_digits;
                --exp10;
            } else if (d != 0) {
                fast_ok = false;
                break;
            }
            ++p;
        }
    }
    if (!fast_ok || digits == 0) return false;
    bool has_exp = false;
    if (p < end && (*p == 'e' || *p == 'E')) {
        has_exp = true;
        ++p;
        bool exp_neg = false;
        if (p < end && (*p == '+' || *p == '-')) {
            exp_neg = (*p == '-');
            ++p;
        }
        int exp_part = 0;
        size_t exp_digits = 0;
        while (p < end && *p >= '0' && *p <= '9') {
            if (exp_part >= 100000) return false;
            exp_part = exp_part * 10 + static_cast<int>(*p - '0');
            ++exp_digits;
            ++p;
        }
        if (exp_digits == 0) return false;
        exp10 += exp_neg ? -exp_part : exp_part;
    }
    if (p >= end || (*p != ',' && *p != ']')) return false;
    if (mantissa == 0) {
        if (neg || has_exp) return false;
        value = 0.0;
        position = static_cast<size_t>(p - text.data());
        return true;
    }
    if (exp10 < -22 || exp10 > 22) return false;
    double d = static_cast<double>(mantissa);
    d = (exp10 >= 0) ? (d * kExactPow10[exp10]) : (d / kExactPow10[-exp10]);
    value = neg ? -d : d;
    position = static_cast<size_t>(p - text.data());
    return true;
}

// For the common no-whitespace component, Clinger/from_chars identify its
// endpoint and check decimal syntax. Admit only the same finite normal-double
// or unsigned literal-zero lane as parse_compatible_double, and require an
// immediate vector delimiter.
// Every other spelling keeps the original grammar, diagnostics and strtod
// compatibility path. In particular, neither a partial exponent nor a hex
// prefix can be accepted just because from_chars consumed a numeric prefix.
bool parse_delimited_normal(std::string_view text, size_t &position,
                            double &value, bool dot_decimal,
                            bool round_nearest) {
    if (!dot_decimal || position >= text.size()) return false;
    const char first = text[position];
    if (first != '-' && (first < '0' || first > '9')) return false;
    if (round_nearest && clinger_delimited_double(text, position, value)) {
        return true;
    }
    if (first == '0' && position + 1 < text.size() &&
        (text[position + 1] == ',' || text[position + 1] == ']')) {
        ++position;
        value = 0.0;
        return true;
    }
    const char *begin = text.data() + position;
    const char *end = text.data() + text.size();
    double parsed = 0.0;
    const auto result = std::from_chars(begin, end, parsed,
                                        std::chars_format::general);
    if (result.ec != std::errc() || result.ptr == end ||
        (*result.ptr != ',' && *result.ptr != ']') ||
        !std::isfinite(parsed) || parsed == 0.0 ||
        std::fabs(parsed) < std::numeric_limits<double>::min() ||
        std::string_view(begin, result.ptr - begin).find('+') !=
            std::string_view::npos) return false;
    position = static_cast<size_t>(result.ptr - text.data());
    value = parsed;
    return true;
}

// The v5 grammar converts a decimal token to double first and only then to
// float32.  The fast path also targets a double (never strtof), and it is used
// only for finite normal doubles without a plus sign.  Zero, subnormal and
// out-of-range results fall back to strtod so the historical ERANGE/underflow
// rejection and signed-zero behavior are preserved exactly.
CompatibleDoubleResult parse_compatible_double(std::string_view token,
                                               double &value,
                                               bool dot_decimal) {
    if (dot_decimal && !token.empty() &&
        (token[0] == '0' || token[0] == '.') &&
        positive_literal_zero(token)) {
        value = 0.0;
        return CompatibleDoubleResult::Ok;
    }
    if (dot_decimal && !token.empty() &&
        (token[0] == '-' || (token[0] >= '0' && token[0] <= '9')) &&
        token.find('+') == std::string_view::npos) {
        double parsed = 0.0;
        const auto result =
            std::from_chars(token.data(), token.data() + token.size(), parsed,
                            std::chars_format::general);
        if (result.ec == std::errc() &&
            result.ptr == token.data() + token.size() &&
            std::isfinite(parsed) && parsed != 0.0 &&
            std::fabs(parsed) >= std::numeric_limits<double>::min()) {
            value = parsed;
            return CompatibleDoubleResult::Ok;
        }
    }
    char stack_buf[64];
    std::string heap_copy;
    const char *cstr = nullptr;
    if (token.size() < sizeof(stack_buf)) {
        if (!token.empty()) {
            std::memcpy(stack_buf, token.data(), token.size());
        }
        stack_buf[token.size()] = '\0';
        cstr = stack_buf;
    } else {
        heap_copy.assign(token);
        cstr = heap_copy.c_str();
    }
    errno = 0;
    char *end_ptr = nullptr;
    const double parsed = std::strtod(cstr, &end_ptr);
    if (end_ptr == nullptr ||
        static_cast<size_t>(end_ptr - cstr) != token.size()) {
        return CompatibleDoubleResult::Invalid;
    }
    value = parsed;
    if (errno == ERANGE || !std::isfinite(parsed)) {
        return CompatibleDoubleResult::OutOfRange;
    }
    return CompatibleDoubleResult::Ok;
}

}  // namespace

bool parse_vector_literal(std::string_view text, std::vector<float> &out,
                          std::string &error, size_t dimension_hint) {
    out.clear();
    error.clear();
    const bool dot_decimal = dot_decimal_environment();
    const bool round_nearest = (std::fegetround() == FE_TONEAREST);
    // A component needs at least one non-delimiter character, so this bound
    // cannot reserve more slots than the textual vector can possibly hold.
    const size_t possible_components = text.size() / 2 + 1;
    const size_t reserve_hint =
        std::min(dimension_hint, possible_components);
    if (reserve_hint > 0) out.reserve(reserve_hint);
    size_t i = 0;
    auto skip_ws = [&]() {
        while (i < text.size() &&
               is_space(static_cast<unsigned char>(text[i]))) {
            ++i;
        }
    };
    skip_ws();
    if (i >= text.size() || text[i] != '[') {
        error = "vector literal must start with '['";
        return false;
    }
    ++i;
    skip_ws();
    if (i < text.size() && text[i] == ']') {
        error = "empty vector";
        return false;
    }
    while (true) {
        if (i < text.size() && is_space(static_cast<unsigned char>(text[i]))) {
            skip_ws();
        }
        double value = 0.0;
        CompatibleDoubleResult parsed = CompatibleDoubleResult::Ok;
        if (!parse_delimited_normal(text, i, value, dot_decimal,
                                    round_nearest)) {
            size_t start = i;
            while (i < text.size() && text[i] != ',' && text[i] != ']') ++i;
            size_t end = i;
            while (end > start &&
                   is_space(static_cast<unsigned char>(text[end - 1]))) {
                --end;
            }
            std::string_view token = text.substr(start, end - start);
            if (token.empty()) {
                error = "empty vector component";
                return false;
            }
            if (is_nonfinite_vector_token(token)) {
                error = "non-finite vector component";
                return false;
            }
            if (!validate_number_token(token)) {
                error = "invalid vector component";
                return false;
            }
            parsed = parse_compatible_double(token, value, dot_decimal);
            if (parsed == CompatibleDoubleResult::Invalid) {
                error = "invalid vector component";
                return false;
            }
        }
        if (parsed == CompatibleDoubleResult::OutOfRange ||
            std::fabs(value) >
                static_cast<double>(std::numeric_limits<float>::max())) {
            error = "vector component out of float32 range";
            return false;
        }
        float converted = static_cast<float>(value);
        if (!std::isfinite(converted)) {
            error = "vector component out of float32 range";
            return false;
        }
        out.push_back(converted);
        if (i < text.size() && text[i] == ',') {
            ++i;
            if (i < text.size() && text[i] == ' ') ++i;
            continue;
        }
        if (i < text.size() && text[i] == ']') {
            ++i;
            break;
        }
        skip_ws();
        if (i >= text.size()) {
            error = "vector literal must end with ']'";
            return false;
        }
        if (text[i] == ',') {
            ++i;
            continue;
        }
        if (text[i] == ']') {
            ++i;
            break;
        }
        error = "unexpected character in vector literal";
        return false;
    }
    skip_ws();
    if (i != text.size()) {
        error = "unexpected characters after vector literal";
        return false;
    }
    if (out.empty()) {
        error = "empty vector";
        return false;
    }
    return true;
}

namespace {

bool utf8_next_codepoint(std::string_view text, size_t &i, char32_t &cp) {
    const unsigned char c = static_cast<unsigned char>(text[i]);
    if (c <= 0x7F) {
        cp = c;
        ++i;
        return true;
    }
    size_t extra = 0;
    if ((c & 0xE0) == 0xC0) {
        cp = c & 0x1F;
        extra = 1;
    } else if ((c & 0xF0) == 0xE0) {
        cp = c & 0x0F;
        extra = 2;
    } else if ((c & 0xF8) == 0xF0) {
        cp = c & 0x07;
        extra = 3;
    } else {
        return false;
    }
    if (i + extra >= text.size()) return false;
    for (size_t k = 1; k <= extra; ++k) {
        const unsigned char cc = static_cast<unsigned char>(text[i + k]);
        if ((cc & 0xC0) != 0x80) return false;
        cp = (cp << 6) | (cc & 0x3F);
    }
    if (extra == 1 && cp < 0x80) return false;
    if (extra == 2 && cp < 0x800) return false;
    if (extra == 3 && cp < 0x10000) return false;
    if (cp >= 0xD800 && cp <= 0xDFFF) return false;
    if (cp > 0x10FFFF) return false;
    i += extra + 1;
    return true;
}

}  // namespace

bool utf8_decode(std::string_view text, std::vector<char32_t> &out) {
    out.clear();
    out.reserve(text.size());
    size_t i = 0;
    while (i < text.size()) {
        char32_t cp = 0;
        if (!utf8_next_codepoint(text, i, cp)) return false;
        out.push_back(cp);
    }
    return true;
}

bool utf8_validate_and_count(std::string_view text, size_t &codepoints) {
    codepoints = 0;
    size_t i = 0;
    const size_t n = text.size();
    while (i < n) {
        while (i < n && static_cast<unsigned char>(text[i]) <= 0x7F) {
            ++i;
            ++codepoints;
        }
        if (i >= n) break;
        char32_t cp = 0;
        if (!utf8_next_codepoint(text, i, cp)) return false;
        ++codepoints;
    }
    return true;
}

bool utf8_validate(std::string_view text) {
    size_t codepoints = 0;
    return utf8_validate_and_count(text, codepoints);
}

size_t utf8_char_count(std::string_view text) {
    size_t codepoints = 0;
    if (!utf8_validate_and_count(text, codepoints)) {
        return std::numeric_limits<size_t>::max();
    }
    return codepoints;
}

int compare_utf8(std::string_view a, std::string_view b) {
    // Canonical UTF-8 preserves scalar-value order in unsigned byte order:
    // length classes have increasing leading bytes, and within a class the
    // payload bits are most-significant first. Equal prefixes also retain
    // their order. char_traits<char>::compare uses unsigned byte semantics,
    // including embedded NULs. Invalid UTF-8 already used this same bytewise
    // fallback; input validation remains at the existing ingestion boundary.
    const int cmp = a.compare(b);
    return cmp < 0 ? -1 : (cmp > 0 ? 1 : 0);
}

uint32_t crc32(const void *data, size_t size) {
    struct Crc32Tables {
        uint32_t t[8][256];
    };
    static const Crc32Tables tables = []() {
        Crc32Tables out{};
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) {
                c = (c & 1U) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
            }
            out.t[0][i] = c;
        }
        for (size_t s = 1; s < 8; ++s) {
            for (uint32_t i = 0; i < 256; ++i) {
                const uint32_t prev = out.t[s - 1][i];
                out.t[s][i] = (prev >> 8) ^ out.t[0][prev & 0xFFU];
            }
        }
        return out;
    }();
    uint32_t crc = 0xFFFFFFFFU;
    const unsigned char *p = static_cast<const unsigned char *>(data);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    while (size >= 8) {
        uint32_t lo = 0;
        uint32_t hi = 0;
        std::memcpy(&lo, p, 4);
        std::memcpy(&hi, p + 4, 4);
        crc ^= lo;
        crc = tables.t[7][crc & 0xFFU] ^
              tables.t[6][(crc >> 8) & 0xFFU] ^
              tables.t[5][(crc >> 16) & 0xFFU] ^
              tables.t[4][(crc >> 24) & 0xFFU] ^
              tables.t[3][hi & 0xFFU] ^
              tables.t[2][(hi >> 8) & 0xFFU] ^
              tables.t[1][(hi >> 16) & 0xFFU] ^
              tables.t[0][(hi >> 24) & 0xFFU];
        p += 8;
        size -= 8;
    }
#endif
    for (size_t i = 0; i < size; ++i) {
        crc = tables.t[0][(crc ^ p[i]) & 0xFFU] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFU;
}

void append_u8(std::string &out, uint8_t value) {
    out.push_back(static_cast<char>(value));
}

void append_u16(std::string &out, uint16_t value) {
    append_u8(out, static_cast<uint8_t>(value & 0xFFU));
    append_u8(out, static_cast<uint8_t>((value >> 8) & 0xFFU));
}

void append_u32(std::string &out, uint32_t value) {
    for (int i = 0; i < 4; ++i) {
        append_u8(out, static_cast<uint8_t>((value >> (8 * i)) & 0xFFU));
    }
}

void append_u64(std::string &out, uint64_t value) {
    for (int i = 0; i < 8; ++i) {
        append_u8(out, static_cast<uint8_t>((value >> (8 * i)) & 0xFFU));
    }
}

void append_i64(std::string &out, int64_t value) {
    append_u64(out, static_cast<uint64_t>(value));
}

namespace {
void require_available(const std::string &in, size_t pos, size_t length) {
    if (pos > in.size() || length > in.size() - pos) {
        fail("storage_error", "truncated internal record");
    }
}
}  // namespace

uint8_t read_u8(const std::string &in, size_t &pos) {
    require_available(in, pos, 1);
    return static_cast<uint8_t>(in[pos++]);
}

uint16_t read_u16(const std::string &in, size_t &pos) {
    require_available(in, pos, 2);
    uint16_t value = 0;
    for (int i = 0; i < 2; ++i) {
        value |= static_cast<uint16_t>(static_cast<unsigned char>(in[pos++]))
                 << (8 * i);
    }
    return value;
}

uint32_t read_u32(const std::string &in, size_t &pos) {
    require_available(in, pos, 4);
    uint32_t value = 0;
    for (int i = 0; i < 4; ++i) {
        value |= static_cast<uint32_t>(static_cast<unsigned char>(in[pos++]))
                 << (8 * i);
    }
    return value;
}

uint64_t read_u64(const std::string &in, size_t &pos) {
    require_available(in, pos, 8);
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i) {
        value |= static_cast<uint64_t>(static_cast<unsigned char>(in[pos++]))
                 << (8 * i);
    }
    return value;
}

int64_t read_i64(const std::string &in, size_t &pos) {
    return static_cast<int64_t>(read_u64(in, pos));
}

std::string read_bytes(const std::string &in, size_t &pos, size_t length) {
    require_available(in, pos, length);
    std::string out = in.substr(pos, length);
    pos += length;
    return out;
}

void append_int(std::string &out, int64_t value) {
    char buffer[32];
    auto result = std::to_chars(buffer, buffer + sizeof(buffer), value);
    if (result.ec != std::errc()) {
        fail("serialization_error", "cannot format integer");
    }
    out.append(buffer, static_cast<size_t>(result.ptr - buffer));
}

void append_double(std::string &out, double value) {
    if (!std::isfinite(value)) {
        fail("serialization_error", "cannot encode non-finite number");
    }
    char buffer[64];
    auto result = std::to_chars(buffer, buffer + sizeof(buffer), value,
                                std::chars_format::general);
    if (result.ec != std::errc()) {
        fail("serialization_error", "cannot format floating point number");
    }
    out.append(buffer, static_cast<size_t>(result.ptr - buffer));
}

void append_float(std::string &out, float value) {
    if (!std::isfinite(value)) {
        fail("serialization_error", "cannot encode non-finite number");
    }
    char buffer[64];
    auto result = std::to_chars(buffer, buffer + sizeof(buffer), value,
                                std::chars_format::general);
    if (result.ec != std::errc()) {
        fail("serialization_error", "cannot format floating point number");
    }
    out.append(buffer, static_cast<size_t>(result.ptr - buffer));
}

std::string format_int(int64_t value) {
    std::string out;
    append_int(out, value);
    return out;
}

std::string format_double(double value) {
    std::string out;
    append_double(out, value);
    return out;
}

std::string format_float(float value) {
    std::string out;
    append_float(out, value);
    return out;
}

std::string errno_message(const char *what) {
    std::string message = what;
    message += ": ";
    message += std::strerror(errno);
    return message;
}

}  // namespace mvdb
