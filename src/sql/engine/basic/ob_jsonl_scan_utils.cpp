#include "sql/engine/basic/ob_jsonl_scan_utils.h"

#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <sys/stat.h>
#include <unistd.h>
#include <unordered_map>
#include <unordered_set>

namespace oceanbase
{
namespace sql
{
namespace jsonl_scan_detail
{

typedef CsvFileReader::Status Status;

struct JsonValue
{
  JsonValue() : text_(), type_(FILE_COLUMN_NULL), is_null_(true) {}
  std::string text_;
  FileColumnType type_;
  bool is_null_;
};

struct JsonMember
{
  std::string name_;
  JsonValue value_;
};

void set_errno_error(const char *operation, const std::string &path, std::string &error)
{
  error.assign(operation).append(" '").append(path).append("': ").append(std::strerror(errno));
}

Status fingerprint_fd(int fd, FileFingerprint &fingerprint, std::string &error)
{
  struct stat st;
  if (0 != fstat(fd, &st)) {
    set_errno_error("fstat failed for", "file", error);
    return CsvFileReader::IO_ERROR;
  } else if (!S_ISREG(st.st_mode)) {
    error = "file SQL only accepts regular files";
    return CsvFileReader::INVALID_ARGUMENT;
  }
  fingerprint.device_ = static_cast<uint64_t>(st.st_dev);
  fingerprint.inode_ = static_cast<uint64_t>(st.st_ino);
  fingerprint.size_ = static_cast<int64_t>(st.st_size);
#if defined(__APPLE__)
  fingerprint.mtime_sec_ = st.st_mtimespec.tv_sec;
  fingerprint.mtime_nsec_ = st.st_mtimespec.tv_nsec;
  fingerprint.ctime_sec_ = st.st_ctimespec.tv_sec;
  fingerprint.ctime_nsec_ = st.st_ctimespec.tv_nsec;
#else
  fingerprint.mtime_sec_ = st.st_mtim.tv_sec;
  fingerprint.mtime_nsec_ = st.st_mtim.tv_nsec;
  fingerprint.ctime_sec_ = st.st_ctim.tv_sec;
  fingerprint.ctime_nsec_ = st.st_ctim.tv_nsec;
#endif
  return CsvFileReader::OK;
}

bool valid_options(const JsonlFileOptions &options)
{
  return options.max_columns_ > 0 && options.max_field_bytes_ > 0
      && options.max_row_bytes_ > 0 && options.buffer_bytes_ > 0;
}

bool parse_digits(const std::string &value, size_t begin, size_t count, int &result)
{
  result = 0;
  if (begin + count > value.size()) {
    return false;
  }
  for (size_t i = begin; i < begin + count; ++i) {
    if (value[i] < '0' || value[i] > '9') {
      return false;
    }
    result = result * 10 + value[i] - '0';
  }
  return true;
}

bool is_date(const std::string &value)
{
  int year = 0;
  int month = 0;
  int day = 0;
  if (10 != value.size() || '-' != value[4] || '-' != value[7]
      || !parse_digits(value, 0, 4, year)
      || !parse_digits(value, 5, 2, month)
      || !parse_digits(value, 8, 2, day)
      || month < 1 || month > 12) {
    return false;
  }
  static const int DAYS[] = { 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31 };
  const bool leap = (0 == year % 4 && 0 != year % 100) || 0 == year % 400;
  const int max_day = 2 == month && leap ? 29 : DAYS[month - 1];
  return day >= 1 && day <= max_day;
}

bool is_datetime(const std::string &value)
{
  int hour = 0;
  int minute = 0;
  int second = 0;
  return 19 == value.size() && is_date(value.substr(0, 10))
      && (' ' == value[10] || 'T' == value[10])
      && ':' == value[13] && ':' == value[16]
      && parse_digits(value, 11, 2, hour)
      && parse_digits(value, 14, 2, minute)
      && parse_digits(value, 17, 2, second)
      && hour <= 23 && minute <= 59 && second <= 59;
}

FileColumnType classify_string(const std::string &value)
{
  return is_date(value) ? FILE_COLUMN_DATE
      : (is_datetime(value) ? FILE_COLUMN_DATETIME : FILE_COLUMN_VARCHAR);
}

FileColumnType widen(FileColumnType current, FileColumnType next)
{
  if (FILE_COLUMN_NULL == current) {
    return next;
  } else if (current == next) {
    return current;
  } else if ((FILE_COLUMN_BIGINT == current && FILE_COLUMN_DOUBLE == next)
             || (FILE_COLUMN_DOUBLE == current && FILE_COLUMN_BIGINT == next)) {
    return FILE_COLUMN_DOUBLE;
  } else {
    return FILE_COLUMN_VARCHAR;
  }
}

bool append_utf8(uint32_t codepoint, std::string &out)
{
  if (codepoint <= 0x7f) {
    out.push_back(static_cast<char>(codepoint));
  } else if (codepoint <= 0x7ff) {
    out.push_back(static_cast<char>(0xc0 | (codepoint >> 6)));
    out.push_back(static_cast<char>(0x80 | (codepoint & 0x3f)));
  } else if (codepoint <= 0xffff) {
    if (codepoint >= 0xd800 && codepoint <= 0xdfff) {
      return false;
    }
    out.push_back(static_cast<char>(0xe0 | (codepoint >> 12)));
    out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3f)));
    out.push_back(static_cast<char>(0x80 | (codepoint & 0x3f)));
  } else if (codepoint <= 0x10ffff) {
    out.push_back(static_cast<char>(0xf0 | (codepoint >> 18)));
    out.push_back(static_cast<char>(0x80 | ((codepoint >> 12) & 0x3f)));
    out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3f)));
    out.push_back(static_cast<char>(0x80 | (codepoint & 0x3f)));
  } else {
    return false;
  }
  return true;
}

bool decode_utf8(const std::string &input, size_t &pos, std::string &out)
{
  const unsigned char first = static_cast<unsigned char>(input[pos]);
  size_t count = 0;
  uint32_t codepoint = 0;
  uint32_t minimum = 0;
  if (first >= 0xc2 && first <= 0xdf) {
    count = 2;
    codepoint = first & 0x1f;
    minimum = 0x80;
  } else if (first >= 0xe0 && first <= 0xef) {
    count = 3;
    codepoint = first & 0x0f;
    minimum = 0x800;
  } else if (first >= 0xf0 && first <= 0xf4) {
    count = 4;
    codepoint = first & 0x07;
    minimum = 0x10000;
  } else {
    return false;
  }
  if (pos + count > input.size()) {
    return false;
  }
  for (size_t i = 1; i < count; ++i) {
    const unsigned char next = static_cast<unsigned char>(input[pos + i]);
    if ((next & 0xc0) != 0x80) {
      return false;
    }
    codepoint = (codepoint << 6) | (next & 0x3f);
  }
  if (codepoint < minimum || codepoint > 0x10ffff
      || (codepoint >= 0xd800 && codepoint <= 0xdfff)) {
    return false;
  }
  out.append(input, pos, count);
  pos += count;
  return true;
}

class FlatJsonParser
{
public:
  FlatJsonParser(const std::string &input, const JsonlFileOptions &options, int64_t record_number)
    : input_(input), options_(options), record_number_(record_number), pos_(0), error_()
  {
  }

  Status parse(std::vector<JsonMember> &members, std::string &error)
  {
    members.clear();
    skip_space();
    if (!consume('{')) {
      return fail("JSONL record must be a flat object", error);
    }
    skip_space();
    std::unordered_set<std::string> names;
    if (consume('}')) {
      skip_space();
      return pos_ == input_.size() ? CsvFileReader::OK : fail("trailing data after JSON object", error);
    }
    for (;;) {
      JsonMember member;
      if (!parse_string(member.name_)) {
        if ("JSON string exceeds max_field_bytes" == error_) {
          return limit(error_, error);
        }
        return fail(error_.empty() ? "expected JSON object key" : error_, error);
      } else if (static_cast<int64_t>(member.name_.size()) > options_.max_field_bytes_) {
        return limit("JSON object key exceeds max_field_bytes", error);
      } else if (!names.insert(member.name_).second) {
        return fail("duplicate JSON object key '" + member.name_ + "'", error);
      }
      skip_space();
      if (!consume(':')) {
        return fail("expected ':' after JSON object key", error);
      }
      skip_space();
      Status status = parse_value(member.value_, error);
      if (CsvFileReader::OK != status) {
        return status;
      } else if (static_cast<int64_t>(member.value_.text_.size()) > options_.max_field_bytes_) {
        return limit("JSON value exceeds max_field_bytes", error);
      }
      members.push_back(member);
      if (static_cast<int64_t>(members.size()) > options_.max_columns_) {
        return limit("JSON object exceeds max_columns", error);
      }
      skip_space();
      if (consume('}')) {
        skip_space();
        return pos_ == input_.size() ? CsvFileReader::OK : fail("trailing data after JSON object", error);
      } else if (!consume(',')) {
        return fail("expected ',' or '}' in JSON object", error);
      }
      skip_space();
    }
  }

private:
  void skip_space()
  {
    while (pos_ < input_.size()
           && (' ' == input_[pos_] || '\t' == input_[pos_] || '\r' == input_[pos_] || '\n' == input_[pos_])) {
      ++pos_;
    }
  }

  bool consume(char expected)
  {
    if (pos_ < input_.size() && input_[pos_] == expected) {
      ++pos_;
      return true;
    }
    return false;
  }

  bool hex4(uint32_t &value)
  {
    if (pos_ + 4 > input_.size()) {
      return false;
    }
    value = 0;
    for (size_t i = 0; i < 4; ++i) {
      const char c = input_[pos_++];
      value <<= 4;
      if (c >= '0' && c <= '9') {
        value |= static_cast<uint32_t>(c - '0');
      } else if (c >= 'a' && c <= 'f') {
        value |= static_cast<uint32_t>(c - 'a' + 10);
      } else if (c >= 'A' && c <= 'F') {
        value |= static_cast<uint32_t>(c - 'A' + 10);
      } else {
        return false;
      }
    }
    return true;
  }

  bool parse_string(std::string &out)
  {
    out.clear();
    error_.clear();
    if (!consume('"')) {
      return false;
    }
    while (pos_ < input_.size()) {
      const unsigned char c = static_cast<unsigned char>(input_[pos_++]);
      if ('"' == c) {
        return true;
      } else if ('\\' == c) {
        if (pos_ >= input_.size()) {
          error_ = "unterminated JSON escape";
          return false;
        }
        const char escaped = input_[pos_++];
        switch (escaped) {
          case '"': out.push_back('"'); break;
          case '\\': out.push_back('\\'); break;
          case '/': out.push_back('/'); break;
          case 'b': out.push_back('\b'); break;
          case 'f': out.push_back('\f'); break;
          case 'n': out.push_back('\n'); break;
          case 'r': out.push_back('\r'); break;
          case 't': out.push_back('\t'); break;
          case 'u': {
            uint32_t first = 0;
            if (!hex4(first)) {
              error_ = "invalid JSON unicode escape";
              return false;
            }
            uint32_t codepoint = first;
            if (first >= 0xd800 && first <= 0xdbff) {
              if (pos_ + 2 > input_.size() || '\\' != input_[pos_] || 'u' != input_[pos_ + 1]) {
                error_ = "unpaired JSON high surrogate";
                return false;
              }
              pos_ += 2;
              uint32_t second = 0;
              if (!hex4(second) || second < 0xdc00 || second > 0xdfff) {
                error_ = "invalid JSON surrogate pair";
                return false;
              }
              codepoint = 0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00);
            } else if (first >= 0xdc00 && first <= 0xdfff) {
              error_ = "unpaired JSON low surrogate";
              return false;
            }
            if (!append_utf8(codepoint, out)) {
              error_ = "invalid JSON unicode codepoint";
              return false;
            }
            break;
          }
          default:
            error_ = "invalid JSON escape";
            return false;
        }
      } else if (c < 0x20) {
        error_ = "unescaped control character in JSON string";
        return false;
      } else if (c < 0x80) {
        out.push_back(static_cast<char>(c));
      } else {
        --pos_;
        if (!decode_utf8(input_, pos_, out)) {
          error_ = "invalid UTF-8 in JSON string";
          return false;
        }
      }
      if (static_cast<int64_t>(out.size()) > options_.max_field_bytes_) {
        error_ = "JSON string exceeds max_field_bytes";
        return false;
      }
    }
    error_ = "unterminated JSON string";
    return false;
  }

  Status parse_value(JsonValue &value, std::string &error)
  {
    value = JsonValue();
    if (pos_ >= input_.size()) {
      return fail("missing JSON value", error);
    } else if ('"' == input_[pos_]) {
      if (!parse_string(value.text_)) {
        if ("JSON string exceeds max_field_bytes" == error_) {
          return limit(error_, error);
        }
        return fail(error_, error);
      }
      value.type_ = classify_string(value.text_);
      value.is_null_ = false;
      return CsvFileReader::OK;
    } else if ('{' == input_[pos_] || '[' == input_[pos_]) {
      return fail("nested JSON objects and arrays are not supported", error);
    } else if (match_literal("true")) {
      value.text_ = "true";
      value.type_ = FILE_COLUMN_BOOLEAN;
      value.is_null_ = false;
      return CsvFileReader::OK;
    } else if (match_literal("false")) {
      value.text_ = "false";
      value.type_ = FILE_COLUMN_BOOLEAN;
      value.is_null_ = false;
      return CsvFileReader::OK;
    } else if (match_literal("null")) {
      return CsvFileReader::OK;
    }
    return parse_number(value, error);
  }

  bool match_literal(const char *literal)
  {
    const size_t length = std::strlen(literal);
    if (input_.compare(pos_, length, literal) == 0) {
      pos_ += length;
      return true;
    }
    return false;
  }

  Status parse_number(JsonValue &value, std::string &error)
  {
    const size_t begin = pos_;
    if (consume('-') && pos_ == input_.size()) {
      return fail("invalid JSON number", error);
    }
    if (pos_ < input_.size() && '0' == input_[pos_]) {
      ++pos_;
      if (pos_ < input_.size() && input_[pos_] >= '0' && input_[pos_] <= '9') {
        return fail("leading zero in JSON number", error);
      }
    } else {
      const size_t digits = pos_;
      while (pos_ < input_.size() && input_[pos_] >= '0' && input_[pos_] <= '9') {
        ++pos_;
      }
      if (digits == pos_) {
        return fail("invalid JSON value", error);
      }
    }
    bool integral = true;
    if (consume('.')) {
      integral = false;
      const size_t digits = pos_;
      while (pos_ < input_.size() && input_[pos_] >= '0' && input_[pos_] <= '9') {
        ++pos_;
      }
      if (digits == pos_) {
        return fail("invalid JSON number fraction", error);
      }
    }
    if (pos_ < input_.size() && ('e' == input_[pos_] || 'E' == input_[pos_])) {
      integral = false;
      ++pos_;
      if (pos_ < input_.size() && ('+' == input_[pos_] || '-' == input_[pos_])) {
        ++pos_;
      }
      const size_t digits = pos_;
      while (pos_ < input_.size() && input_[pos_] >= '0' && input_[pos_] <= '9') {
        ++pos_;
      }
      if (digits == pos_) {
        return fail("invalid JSON number exponent", error);
      }
    }
    if (static_cast<int64_t>(pos_ - begin) > options_.max_field_bytes_) {
      return limit("JSON number exceeds max_field_bytes", error);
    }
    value.text_ = input_.substr(begin, pos_ - begin);
    value.is_null_ = false;
    char *end = NULL;
    errno = 0;
    if (integral) {
      (void)std::strtoll(value.text_.c_str(), &end, 10);
      value.type_ = 0 == errno && end == value.text_.c_str() + value.text_.size()
          ? FILE_COLUMN_BIGINT : FILE_COLUMN_VARCHAR;
    } else {
      errno = 0;
      const double parsed = std::strtod(value.text_.c_str(), &end);
      value.type_ = 0 == errno && end == value.text_.c_str() + value.text_.size() && std::isfinite(parsed)
          ? FILE_COLUMN_DOUBLE : FILE_COLUMN_VARCHAR;
    }
    return CsvFileReader::OK;
  }

  Status fail(const std::string &message, std::string &error) const
  {
    error = message + " at JSONL record " + std::to_string(record_number_);
    return CsvFileReader::BAD_RECORD;
  }

  Status limit(const std::string &message, std::string &error) const
  {
    error = message + " at JSONL record " + std::to_string(record_number_);
    return CsvFileReader::LIMIT_EXCEEDED;
  }

  const std::string &input_;
  const JsonlFileOptions &options_;
  int64_t record_number_;
  size_t pos_;
  std::string error_;
};

bool blank_line(const std::string &line)
{
  for (size_t i = 0; i < line.size(); ++i) {
    if (' ' != line[i] && '\t' != line[i] && '\r' != line[i]) {
      return false;
    }
  }
  return true;
}

} // namespace jsonl_scan_detail

using namespace jsonl_scan_detail;

JsonlFileOptions::JsonlFileOptions()
  : max_columns_(4096), max_field_bytes_(16L * 1024L * 1024L),
    max_row_bytes_(64L * 1024L * 1024L), buffer_bytes_(64L * 1024L)
{
}

JsonlFileReader::JsonlFileReader()
  : fd_(-1), path_(), options_(), fingerprint_(), schema_(), buffer_(),
    buffer_pos_(0), buffer_size_(0), record_number_(0)
{
}

JsonlFileReader::~JsonlFileReader()
{
  std::string ignored;
  (void)close(ignored);
}

void JsonlFileReader::reset_stream()
{
  buffer_pos_ = 0;
  buffer_size_ = 0;
  record_number_ = 0;
}

JsonlFileReader::Status JsonlFileReader::open(const std::string &path,
                                              const JsonlFileOptions &options,
                                              const std::vector<FileColumnSchema> &schema,
                                              const FileFingerprint *expected,
                                              std::string &error)
{
  std::string ignored;
  (void)close(ignored);
  error.clear();
  Status status = CsvFileReader::OK;
  if (path.empty() || !valid_options(options)
      || static_cast<int64_t>(schema.size()) > options.max_columns_) {
    error = "invalid JSONL file options or schema";
    status = CsvFileReader::INVALID_ARGUMENT;
  } else if (-1 == (fd_ = open_file_readonly_no_symlinks(path, error))) {
    status = CsvFileReader::IO_ERROR;
  } else if (CsvFileReader::OK != (status = fingerprint_fd(fd_, fingerprint_, error))) {
  } else if (NULL != expected && fingerprint_ != *expected) {
    error = "file changed since schema inference";
    status = CsvFileReader::FILE_CHANGED;
  } else {
    std::unordered_set<std::string> names;
    for (size_t i = 0; CsvFileReader::OK == status && i < schema.size(); ++i) {
      if (static_cast<int64_t>(schema[i].name_.size()) > options.max_field_bytes_) {
        error = "JSONL schema column name exceeds max_field_bytes";
        status = CsvFileReader::INVALID_ARGUMENT;
      } else if (!names.insert(schema[i].name_).second) {
        error = "JSONL schema contains a duplicate column name";
        status = CsvFileReader::INVALID_ARGUMENT;
      }
    }
  }
  if (CsvFileReader::OK == status) {
    path_ = path;
    options_ = options;
    schema_ = schema;
    buffer_.resize(static_cast<size_t>(options.buffer_bytes_));
    reset_stream();
  } else if (fd_ >= 0) {
    (void)::close(fd_);
    fd_ = -1;
  }
  return status;
}

JsonlFileReader::Status JsonlFileReader::check_unchanged(std::string &error) const
{
  if (fd_ < 0) {
    error = "JSONL reader is not open";
    return CsvFileReader::INVALID_ARGUMENT;
  }
  FileFingerprint current;
  Status status = fingerprint_fd(fd_, current, error);
  if (CsvFileReader::OK == status && current != fingerprint_) {
    error = "file changed while it was being scanned";
    return CsvFileReader::FILE_CHANGED;
  }
  struct stat path_stat;
  if (CsvFileReader::OK == status && 0 != lstat(path_.c_str(), &path_stat)) {
    set_errno_error("lstat failed for", path_, error);
    return CsvFileReader::IO_ERROR;
  } else if (CsvFileReader::OK == status
             && (!S_ISREG(path_stat.st_mode)
                 || static_cast<uint64_t>(path_stat.st_dev) != fingerprint_.device_
                 || static_cast<uint64_t>(path_stat.st_ino) != fingerprint_.inode_)) {
    error = "file path changed while it was being scanned";
    return CsvFileReader::FILE_CHANGED;
  }
  return status;
}

JsonlFileReader::Status JsonlFileReader::read_byte(char &c, bool &eof, std::string &error)
{
  eof = false;
  if (fd_ < 0) {
    error = "JSONL reader is not open";
    return CsvFileReader::INVALID_ARGUMENT;
  }
  if (buffer_pos_ >= buffer_size_) {
    Status status = check_unchanged(error);
    if (CsvFileReader::OK != status) {
      return status;
    }
    ssize_t count = 0;
    do {
      count = ::read(fd_, buffer_.data(), buffer_.size());
    } while (count < 0 && EINTR == errno);
    if (count < 0) {
      set_errno_error("read failed for", path_, error);
      return CsvFileReader::IO_ERROR;
    } else if (0 == count) {
      status = check_unchanged(error);
      if (CsvFileReader::OK == status) {
        eof = true;
      }
      return status;
    }
    status = check_unchanged(error);
    if (CsvFileReader::OK != status) {
      return status;
    }
    buffer_pos_ = 0;
    buffer_size_ = static_cast<int64_t>(count);
  }
  c = buffer_[static_cast<size_t>(buffer_pos_++)];
  return CsvFileReader::OK;
}

JsonlFileReader::Status JsonlFileReader::read_line(std::string &line, std::string &error)
{
  line.clear();
  for (;;) {
    char c = '\0';
    bool eof = false;
    Status status = read_byte(c, eof, error);
    if (CsvFileReader::OK != status) {
      return status;
    } else if (eof) {
      return line.empty() ? CsvFileReader::END : CsvFileReader::OK;
    } else if ('\n' == c) {
      return CsvFileReader::OK;
    }
    line.push_back(c);
    if (static_cast<int64_t>(line.size()) > options_.max_row_bytes_) {
      error = "JSONL record exceeds max_row_bytes at record " + std::to_string(record_number_ + 1);
      return CsvFileReader::LIMIT_EXCEEDED;
    }
  }
}

JsonlFileReader::Status JsonlFileReader::next(std::vector<std::string> &fields,
                                              std::vector<bool> &is_null,
                                              std::string &error)
{
  if (fd_ < 0) {
    error = "JSONL reader is not open";
    return CsvFileReader::INVALID_ARGUMENT;
  }
  Status status = CsvFileReader::OK;
  std::string line;
  status = read_line(line, error);
  if (CsvFileReader::END == status) {
    return status;
  } else if (CsvFileReader::OK != status) {
    return status;
  }
  ++record_number_;
  if (blank_line(line)) {
    error = "empty or whitespace-only JSONL record at record " + std::to_string(record_number_);
    return CsvFileReader::BAD_RECORD;
  }

  std::vector<JsonMember> members;
  FlatJsonParser parser(line, options_, record_number_);
  status = parser.parse(members, error);
  if (CsvFileReader::OK != status) {
    return status;
  }

  std::unordered_map<std::string, size_t> positions;
  for (size_t i = 0; i < schema_.size(); ++i) {
    positions[schema_[i].name_] = i;
  }
  std::vector<std::string> next_fields(schema_.size());
  std::vector<bool> next_nulls(schema_.size(), true);
  for (size_t i = 0; i < members.size(); ++i) {
    const std::unordered_map<std::string, size_t>::const_iterator found = positions.find(members[i].name_);
    if (found == positions.end()) {
      error = "JSONL record contains column not present in inferred schema: '" + members[i].name_ + "'";
      return CsvFileReader::BAD_RECORD;
    }
    next_fields[found->second] = members[i].value_.text_;
    next_nulls[found->second] = members[i].value_.is_null_;
  }
  fields.swap(next_fields);
  is_null.swap(next_nulls);
  return CsvFileReader::OK;
}

JsonlFileReader::Status JsonlFileReader::rescan(std::string &error)
{
  Status status = check_unchanged(error);
  if (CsvFileReader::OK == status && -1 == lseek(fd_, 0, SEEK_SET)) {
    set_errno_error("seek failed for", path_, error);
    status = CsvFileReader::IO_ERROR;
  }
  if (CsvFileReader::OK == status) {
    reset_stream();
  }
  return status;
}

JsonlFileReader::Status JsonlFileReader::close(std::string &error)
{
  error.clear();
  Status status = CsvFileReader::OK;
  if (fd_ >= 0 && 0 != ::close(fd_)) {
    set_errno_error("close failed for", path_, error);
    status = CsvFileReader::IO_ERROR;
  }
  fd_ = -1;
  path_.clear();
  schema_.clear();
  buffer_.clear();
  reset_stream();
  return status;
}

JsonlFileReader::Status JsonlFileReader::infer(const std::string &path,
                                               const JsonlFileOptions &options,
                                               std::vector<FileColumnSchema> &schema,
                                               FileFingerprint &fingerprint,
                                               std::string &error)
{
  std::vector<FileColumnSchema> inferred;
  std::unordered_map<std::string, size_t> positions;
  std::vector<FileColumnSchema> no_schema;
  JsonlFileReader reader;
  Status status = reader.open(path, options, no_schema, NULL, error);
  int64_t object_count = 0;
  while (CsvFileReader::OK == status) {
    std::string line;
    status = reader.read_line(line, error);
    if (CsvFileReader::END == status) {
      status = CsvFileReader::OK;
      break;
    } else if (CsvFileReader::OK != status) {
      break;
    }
    ++reader.record_number_;
    ++object_count;
    if (blank_line(line)) {
      error = "empty or whitespace-only JSONL record at record " + std::to_string(reader.record_number_);
      status = CsvFileReader::BAD_RECORD;
      break;
    }
    std::vector<JsonMember> members;
    FlatJsonParser parser(line, options, reader.record_number_);
    status = parser.parse(members, error);
    std::vector<bool> present(inferred.size(), false);
    for (size_t i = 0; CsvFileReader::OK == status && i < members.size(); ++i) {
      std::unordered_map<std::string, size_t>::const_iterator found = positions.find(members[i].name_);
      size_t index = 0;
      if (found == positions.end()) {
        if (static_cast<int64_t>(inferred.size()) >= options.max_columns_) {
          error = "JSONL union schema exceeds max_columns at record " + std::to_string(reader.record_number_);
          status = CsvFileReader::LIMIT_EXCEEDED;
          break;
        }
        index = inferred.size();
        FileColumnSchema column;
        column.name_ = members[i].name_;
        column.nullable_ = object_count > 1;
        inferred.push_back(column);
        positions[column.name_] = index;
        present.push_back(false);
      } else {
        index = found->second;
      }
      present[index] = true;
      if (members[i].value_.is_null_) {
        inferred[index].nullable_ = true;
      } else {
        inferred[index].type_ = widen(inferred[index].type_, members[i].value_.type_);
        const int64_t length = static_cast<int64_t>(members[i].value_.text_.size());
        if (length > inferred[index].max_length_) {
          inferred[index].max_length_ = length;
        }
      }
    }
    for (size_t i = 0; CsvFileReader::OK == status && i < inferred.size(); ++i) {
      if (!present[i]) {
        inferred[i].nullable_ = true;
      }
    }
  }
  if (CsvFileReader::OK == status && (0 == object_count || inferred.empty())) {
    error = 0 == object_count ? "JSONL file contains no objects" : "JSONL objects contain no fields";
    status = CsvFileReader::BAD_RECORD;
  }
  if (CsvFileReader::OK == status) {
    for (size_t i = 0; i < inferred.size(); ++i) {
      if (FILE_COLUMN_NULL == inferred[i].type_) {
        inferred[i].type_ = FILE_COLUMN_VARCHAR;
        inferred[i].nullable_ = true;
      }
    }
    schema.swap(inferred);
    fingerprint = reader.fingerprint();
  }
  std::string close_error;
  const Status close_status = reader.close(close_error);
  if (CsvFileReader::OK == status && CsvFileReader::OK != close_status) {
    status = close_status;
    error = close_error;
  }
  return status;
}

} // namespace sql
} // namespace oceanbase
