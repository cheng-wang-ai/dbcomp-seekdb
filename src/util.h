#ifndef MINIVECTORD_B_UTIL_H
#define MINIVECTORD_B_UTIL_H

#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace mvdb {

struct DbError : public std::runtime_error {
    std::string code;
    DbError(std::string code_in, std::string message)
        : std::runtime_error(message), code(std::move(code_in)) {}
};

[[noreturn]] inline void fail(const char *code, const std::string &message) {
    throw DbError(code, message);
}

std::string lower_ascii(std::string_view text);
bool iequals(std::string_view a, std::string_view b);

// Parse a vector literal such as "[1.0, -2e3]".  The parser is deliberately
// strict: NaN, Infinity, JSON-invalid numbers and float32 overflow are
// rejected.  The optional dimension hint only reserves bounded capacity and
// never skips validation.  Dimension checking is left to the caller.
bool parse_vector_literal(std::string_view text, std::vector<float> &out,
                          std::string &error, size_t dimension_hint = 0);

bool utf8_validate(std::string_view text);
bool utf8_validate_and_count(std::string_view text, size_t &codepoints);
bool utf8_decode(std::string_view text, std::vector<char32_t> &out);
size_t utf8_char_count(std::string_view text);
int compare_utf8(std::string_view a, std::string_view b);

uint32_t crc32(const void *data, size_t size);

void append_u8(std::string &out, uint8_t value);
void append_u16(std::string &out, uint16_t value);
void append_u32(std::string &out, uint32_t value);
void append_u64(std::string &out, uint64_t value);
void append_i64(std::string &out, int64_t value);

uint8_t read_u8(const std::string &in, size_t &pos);
uint16_t read_u16(const std::string &in, size_t &pos);
uint32_t read_u32(const std::string &in, size_t &pos);
uint64_t read_u64(const std::string &in, size_t &pos);
int64_t read_i64(const std::string &in, size_t &pos);
std::string read_bytes(const std::string &in, size_t &pos, size_t length);

std::string format_int(int64_t value);
std::string format_double(double value);
std::string format_float(float value);

// Append the identical textual form directly to an existing buffer.  These
// use the same std::to_chars overloads, finite checks and error messages as
// the format_* helpers above.
void append_int(std::string &out, int64_t value);
void append_double(std::string &out, double value);
void append_float(std::string &out, float value);

std::string errno_message(const char *what);

}  // namespace mvdb

#endif
