#include "sql/engine/basic/ob_file_scan_utils.h"

#include <cerrno>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <strings.h>
#include <unordered_map>
#include <unordered_set>

namespace oceanbase
{
namespace sql
{
namespace file_scan_detail
{

void set_errno_error(const char *operation, const std::string &path, std::string &error)
{
  error.assign(operation).append(" '").append(path).append("': ").append(std::strerror(errno));
}

CsvFileReader::Status fingerprint_fd(int fd, FileFingerprint &fingerprint, std::string &error)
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

bool parse_int64(const std::string &value)
{
  if (value.empty()) {
    return false;
  }
  char *end = NULL;
  errno = 0;
  (void)std::strtoll(value.c_str(), &end, 10);
  return 0 == errno && end == value.c_str() + value.size();
}

bool looks_integer(const std::string &value)
{
  if (value.empty()) {
    return false;
  }
  size_t pos = ('+' == value[0] || '-' == value[0]) ? 1 : 0;
  if (pos == value.size()) {
    return false;
  }
  for (; pos < value.size(); ++pos) {
    if (value[pos] < '0' || value[pos] > '9') {
      return false;
    }
  }
  return true;
}

bool parse_double(const std::string &value)
{
  if (value.empty()) {
    return false;
  }
  char *end = NULL;
  errno = 0;
  const double parsed = std::strtod(value.c_str(), &end);
  return 0 == errno && end == value.c_str() + value.size() && std::isfinite(parsed);
}

bool is_boolean(const std::string &value)
{
  return 0 == strcasecmp(value.c_str(), "true") || 0 == strcasecmp(value.c_str(), "false");
}

bool is_leap_year(int year)
{
  return (0 == year % 4 && 0 != year % 100) || 0 == year % 400;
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
      || year < 1 || month < 1 || month > 12) {
    return false;
  }
  static const int days[] = { 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31 };
  const int max_day = 2 == month && is_leap_year(year) ? 29 : days[month - 1];
  return day >= 1 && day <= max_day;
}

bool is_datetime(const std::string &value)
{
  int hour = 0;
  int minute = 0;
  int second = 0;
  return 19 == value.size()
      && is_date(value.substr(0, 10))
      && (' ' == value[10] || 'T' == value[10])
      && ':' == value[13] && ':' == value[16]
      && parse_digits(value, 11, 2, hour)
      && parse_digits(value, 14, 2, minute)
      && parse_digits(value, 17, 2, second)
      && hour <= 23 && minute <= 59 && second <= 59;
}

FileColumnType classify(const std::string &value)
{
  if (looks_integer(value)) {
    return parse_int64(value) ? FILE_COLUMN_BIGINT : FILE_COLUMN_VARCHAR;
  } else if (parse_double(value)) {
    return FILE_COLUMN_DOUBLE;
  } else if (is_boolean(value)) {
    return FILE_COLUMN_BOOLEAN;
  } else if (is_date(value)) {
    return FILE_COLUMN_DATE;
  } else if (is_datetime(value)) {
    return FILE_COLUMN_DATETIME;
  } else {
    return FILE_COLUMN_VARCHAR;
  }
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

std::string lower_ascii(const std::string &value)
{
  std::string result(value);
  for (size_t i = 0; i < result.size(); ++i) {
    if (result[i] >= 'A' && result[i] <= 'Z') {
      result[i] = static_cast<char>(result[i] - 'A' + 'a');
    }
  }
  return result;
}

void normalize_headers(std::vector<std::string> &headers)
{
  std::unordered_map<std::string, int64_t> suffixes;
  std::unordered_set<std::string> used;
  for (size_t i = 0; i < headers.size(); ++i) {
    if (headers[i].empty()) {
      headers[i] = "column" + std::to_string(i + 1);
    }
    const std::string base = headers[i];
    const std::string key = lower_ascii(base);
    int64_t &suffix = suffixes[key];
    if (0 == suffix) {
      suffix = 2;
    }
    std::string candidate = base;
    while (used.end() != used.find(lower_ascii(candidate))) {
      candidate = base + "__" + std::to_string(suffix++);
    }
    headers[i] = candidate;
    used.insert(lower_ascii(candidate));
  }
}

} // namespace file_scan_detail

int open_file_readonly_no_symlinks(const std::string &path, std::string &error)
{
  int result_fd = -1;
  int dir_fd = -1;
  error.clear();
  if (path.size() <= 1 || '/' != path[0] || std::string::npos != path.find('\0')) {
    errno = EINVAL;
    file_scan_detail::set_errno_error("invalid canonical path", path, error);
  } else if (-1 == (dir_fd = ::open("/", O_RDONLY | O_CLOEXEC | O_DIRECTORY))) {
    file_scan_detail::set_errno_error("open root failed for", path, error);
  } else {
    size_t begin = 1;
    while (-1 == result_fd && begin < path.size()) {
      const size_t slash = path.find('/', begin);
      const bool is_last = std::string::npos == slash;
      const size_t end = is_last ? path.size() : slash;
      const std::string component = path.substr(begin, end - begin);
      if (component.empty() || "." == component || ".." == component) {
        errno = EINVAL;
        file_scan_detail::set_errno_error("invalid path component in", path, error);
        break;
      }
      const int flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | (is_last ? 0 : O_DIRECTORY);
      const int next_fd = openat(dir_fd, component.c_str(), flags);
      if (-1 == next_fd) {
        file_scan_detail::set_errno_error("secure open failed for", path, error);
        break;
      } else if (is_last) {
        result_fd = next_fd;
      } else {
        (void)::close(dir_fd);
        dir_fd = next_fd;
        begin = slash + 1;
      }
    }
  }
  if (dir_fd >= 0) {
    (void)::close(dir_fd);
  }
  return result_fd;
}

FileFingerprint::FileFingerprint()
  : device_(0), inode_(0), size_(0), mtime_sec_(0), mtime_nsec_(0), ctime_sec_(0), ctime_nsec_(0)
{
}

bool FileFingerprint::operator==(const FileFingerprint &other) const
{
  return device_ == other.device_ && inode_ == other.inode_ && size_ == other.size_
      && mtime_sec_ == other.mtime_sec_ && mtime_nsec_ == other.mtime_nsec_
      && ctime_sec_ == other.ctime_sec_ && ctime_nsec_ == other.ctime_nsec_;
}

FileColumnSchema::FileColumnSchema()
  : name_(), type_(FILE_COLUMN_NULL), nullable_(false), max_length_(0)
{
}

CsvFileOptions::CsvFileOptions()
  : header_(true), delimiter_(','), quote_('"'), escape_('"'), null_string_(), max_columns_(4096),
    max_field_bytes_(16L * 1024L * 1024L), max_row_bytes_(64L * 1024L * 1024L), buffer_bytes_(64L * 1024L)
{
}

CsvFileReader::CsvFileReader()
  : fd_(-1), file_(NULL), path_(), options_(), fingerprint_(), buffer_(), buffer_pos_(0), buffer_size_(0),
    record_number_(0), header_consumed_(false)
{
}

CsvFileReader::~CsvFileReader()
{
  std::string ignored;
  (void)close(ignored);
}

void CsvFileReader::reset_stream()
{
  buffer_pos_ = 0;
  buffer_size_ = 0;
  record_number_ = 0;
  header_consumed_ = false;
}

CsvFileReader::Status CsvFileReader::open(const std::string &path,
                                          const CsvFileOptions &options,
                                          const FileFingerprint *expected,
                                          std::string &error)
{
  Status status = OK;
  std::string ignored;
  std::string canonical_path;
  (void)close(ignored);
  error.clear();
  canonical_path = path;
  if (path.empty() || options.buffer_bytes_ <= 0 || options.max_columns_ <= 0
      || options.max_field_bytes_ <= 0 || options.max_row_bytes_ <= 0
      || '\0' == options.delimiter_ || '\n' == options.delimiter_ || '\r' == options.delimiter_) {
    error = "invalid CSV file options";
    status = INVALID_ARGUMENT;
  } else if (options.delimiter_ == options.quote_
             || static_cast<int64_t>(options.null_string_.size()) > options.max_field_bytes_) {
    error = "conflicting or oversized CSV file options";
    status = INVALID_ARGUMENT;
  } else if (-1 == (fd_ = open_file_readonly_no_symlinks(canonical_path, error))) {
    status = IO_ERROR;
  } else if (OK != (status = file_scan_detail::fingerprint_fd(fd_, fingerprint_, error))) {
  } else if (NULL != expected && fingerprint_ != *expected) {
    error = "file changed since schema inference";
    status = FILE_CHANGED;
  } else if (NULL == (file_ = fdopen(fd_, "rb"))) {
    file_scan_detail::set_errno_error("fdopen failed for", path, error);
    status = IO_ERROR;
  } else {
    fd_ = fileno(file_);
    path_ = canonical_path;
    options_ = options;
    buffer_.resize(static_cast<size_t>(options.buffer_bytes_));
    reset_stream();
  }
  if (OK != status) {
    if (NULL != file_) {
      (void)fclose(file_);
      file_ = NULL;
      fd_ = -1;
    } else if (fd_ >= 0) {
      (void)::close(fd_);
      fd_ = -1;
    }
  }
  return status;
}

CsvFileReader::Status CsvFileReader::read_byte(char &c, bool &eof, std::string &error)
{
  eof = false;
  if (NULL == file_) {
    error = "CSV reader is not open";
    return INVALID_ARGUMENT;
  }
  if (buffer_pos_ >= buffer_size_) {
    const Status unchanged = check_unchanged(error);
    if (OK != unchanged) {
      return unchanged;
    }
    const size_t count = fread(buffer_.data(), 1, buffer_.size(), file_);
    if (0 == count) {
      if (ferror(file_)) {
        file_scan_detail::set_errno_error("read failed for", path_, error);
        return IO_ERROR;
      }
      eof = true;
      return OK;
    }
    buffer_pos_ = 0;
    buffer_size_ = static_cast<int64_t>(count);
  }
  c = buffer_[static_cast<size_t>(buffer_pos_++)];
  return OK;
}

CsvFileReader::Status CsvFileReader::read_record(std::vector<std::string> &fields, std::string &error)
{
  fields.clear();
  std::string field;
  bool quoted = false;
  bool after_quote = false;
  bool have_data = false;
  int64_t row_bytes = 0;
  for (;;) {
    char c = '\0';
    bool eof = false;
    Status status = read_byte(c, eof, error);
    if (OK != status) {
      return status;
    } else if (eof) {
      if (quoted) {
        error = "unterminated quoted field at CSV record " + std::to_string(record_number_ + 1);
        return BAD_RECORD;
      } else if (!have_data && field.empty() && fields.empty()) {
        status = check_unchanged(error);
        return OK == status ? END : status;
      }
      fields.push_back(field);
      ++record_number_;
      return check_unchanged(error);
    }
    have_data = true;
    if (++row_bytes > options_.max_row_bytes_) {
      error = "CSV record exceeds max_row_bytes at record " + std::to_string(record_number_ + 1);
      return LIMIT_EXCEEDED;
    }
    if (quoted) {
      if (c == options_.escape_ && options_.escape_ != options_.quote_) {
        char escaped = '\0';
        bool escaped_eof = false;
        status = read_byte(escaped, escaped_eof, error);
        if (OK != status) {
          return status;
        } else if (escaped_eof) {
          error = "unterminated escape at CSV record " + std::to_string(record_number_ + 1);
          return BAD_RECORD;
        }
        field.push_back(escaped);
        ++row_bytes;
      } else if (c == options_.quote_) {
        char next = '\0';
        bool next_eof = false;
        status = read_byte(next, next_eof, error);
        if (OK != status) {
          return status;
        } else if (!next_eof && next == options_.escape_ && options_.escape_ == options_.quote_) {
          field.push_back(options_.quote_);
          ++row_bytes;
        } else {
          quoted = false;
          after_quote = true;
          if (!next_eof) {
            --buffer_pos_;
          }
        }
      } else {
        field.push_back(c);
      }
    } else if (after_quote) {
      if (c == options_.delimiter_) {
        fields.push_back(field);
        field.clear();
        after_quote = false;
      } else if ('\n' == c || '\r' == c) {
        if ('\r' == c) {
          char next = '\0';
          bool next_eof = false;
          status = read_byte(next, next_eof, error);
          if (OK != status) {
            return status;
          } else if (!next_eof && '\n' != next) {
            --buffer_pos_;
          }
        }
        fields.push_back(field);
        ++record_number_;
        return OK;
      } else {
        error = "unexpected character after closing quote at CSV record " + std::to_string(record_number_ + 1);
        return BAD_RECORD;
      }
    } else if (c == options_.delimiter_) {
      fields.push_back(field);
      field.clear();
    } else if ('\n' == c || '\r' == c) {
      if ('\r' == c) {
        char next = '\0';
        bool next_eof = false;
        status = read_byte(next, next_eof, error);
        if (OK != status) {
          return status;
        } else if (!next_eof && '\n' != next) {
          --buffer_pos_;
        }
      }
      fields.push_back(field);
      ++record_number_;
      return OK;
    } else if (c == options_.quote_ && field.empty()) {
      quoted = true;
    } else {
      field.push_back(c);
    }
    if (static_cast<int64_t>(field.size()) > options_.max_field_bytes_) {
      error = "CSV field exceeds max_field_bytes at record " + std::to_string(record_number_ + 1);
      return LIMIT_EXCEEDED;
    } else if (static_cast<int64_t>(fields.size()) >= options_.max_columns_) {
      error = "CSV record exceeds max_columns at record " + std::to_string(record_number_ + 1);
      return LIMIT_EXCEEDED;
    }
  }
}

CsvFileReader::Status CsvFileReader::next(std::vector<std::string> &fields,
                                          std::vector<bool> &is_null,
                                          std::string &error)
{
  Status status = OK;
  std::vector<std::string> parsed_fields;
  std::vector<bool> parsed_nulls;
  if (options_.header_ && !header_consumed_) {
    std::vector<std::string> ignored;
    status = read_record(ignored, error);
    header_consumed_ = true;
  }
  if (OK == status) {
    status = read_record(parsed_fields, error);
  }
  if (OK == status) {
    parsed_nulls.assign(parsed_fields.size(), false);
    for (size_t i = 0; i < parsed_fields.size(); ++i) {
      parsed_nulls[i] = parsed_fields[i] == options_.null_string_;
    }
    fields.swap(parsed_fields);
    is_null.swap(parsed_nulls);
  }
  return status;
}

CsvFileReader::Status CsvFileReader::check_unchanged(std::string &error) const
{
  FileFingerprint current;
  const Status status = file_scan_detail::fingerprint_fd(fd_, current, error);
  if (OK == status && current != fingerprint_) {
    error = "file changed while it was being scanned";
    return FILE_CHANGED;
  }
  struct stat path_stat;
  if (OK == status && 0 != stat(path_.c_str(), &path_stat)) {
    file_scan_detail::set_errno_error("stat failed for", path_, error);
    return IO_ERROR;
  } else if (OK == status
             && (static_cast<uint64_t>(path_stat.st_dev) != fingerprint_.device_
                 || static_cast<uint64_t>(path_stat.st_ino) != fingerprint_.inode_)) {
    error = "file path changed while it was being scanned";
    return FILE_CHANGED;
  }
  return status;
}

CsvFileReader::Status CsvFileReader::rescan(std::string &error)
{
  Status status = check_unchanged(error);
  if (OK == status && 0 != fseek(file_, 0, SEEK_SET)) {
    file_scan_detail::set_errno_error("seek failed for", path_, error);
    status = IO_ERROR;
  }
  if (OK == status) {
    clearerr(file_);
    reset_stream();
  }
  return status;
}

CsvFileReader::Status CsvFileReader::close(std::string &error)
{
  Status status = OK;
  error.clear();
  if (NULL != file_) {
    if (0 != fclose(file_)) {
      file_scan_detail::set_errno_error("close failed for", path_, error);
      status = IO_ERROR;
    }
    file_ = NULL;
    fd_ = -1;
  } else if (fd_ >= 0) {
    if (0 != ::close(fd_)) {
      file_scan_detail::set_errno_error("close failed for", path_, error);
      status = IO_ERROR;
    }
    fd_ = -1;
  }
  buffer_.clear();
  reset_stream();
  return status;
}

CsvFileReader::Status CsvFileReader::infer(const std::string &path,
                                           const CsvFileOptions &options,
                                           std::vector<FileColumnSchema> &schema,
                                           FileFingerprint &fingerprint,
                                           std::string &error)
{
  CsvFileReader reader;
  Status status = reader.open(path, options, NULL, error);
  std::vector<std::string> headers;
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  if (OK == status && options.header_) {
    status = reader.read_record(headers, error);
    reader.header_consumed_ = true;
    if (END == status) {
      error = "CSV file is empty";
      status = BAD_RECORD;
    } else if (OK == status) {
      file_scan_detail::normalize_headers(headers);
    }
  }
  while (OK == status) {
    status = reader.next(fields, nulls, error);
    if (END == status) {
      status = OK;
      break;
    } else if (OK != status) {
      break;
    } else if (schema.empty()) {
      const size_t count = fields.size();
      if (!headers.empty() && headers.size() != count) {
        error = "CSV header and record column counts differ";
        status = BAD_RECORD;
      } else {
        schema.resize(count);
        for (size_t i = 0; i < count; ++i) {
          schema[i].name_ = headers.empty() ? "column" + std::to_string(i + 1) : headers[i];
        }
      }
    } else if (fields.size() != schema.size()) {
      error = "inconsistent CSV column count at record " + std::to_string(reader.record_number());
      status = BAD_RECORD;
    }
    for (size_t i = 0; OK == status && i < fields.size(); ++i) {
      if (nulls[i]) {
        schema[i].nullable_ = true;
      } else {
        schema[i].type_ = file_scan_detail::widen(schema[i].type_,
                                                  file_scan_detail::classify(fields[i]));
        if (static_cast<int64_t>(fields[i].size()) > schema[i].max_length_) {
          schema[i].max_length_ = static_cast<int64_t>(fields[i].size());
        }
      }
    }
  }
  if (OK == status && schema.empty() && !headers.empty()) {
    schema.resize(headers.size());
    for (size_t i = 0; i < headers.size(); ++i) {
      schema[i].name_ = headers[i];
      schema[i].nullable_ = true;
      schema[i].type_ = FILE_COLUMN_VARCHAR;
    }
  }
  if (OK == status) {
    for (size_t i = 0; i < schema.size(); ++i) {
      if (FILE_COLUMN_NULL == schema[i].type_) {
        schema[i].type_ = FILE_COLUMN_VARCHAR;
        schema[i].nullable_ = true;
      }
    }
    fingerprint = reader.fingerprint();
  }
  std::string close_error;
  const Status close_status = reader.close(close_error);
  if (OK == status && OK != close_status) {
    status = close_status;
    error = close_error;
  }
  return status;
}

const char *file_column_type_name(FileColumnType type)
{
  switch (type) {
    case FILE_COLUMN_NULL: return "NULL";
    case FILE_COLUMN_BIGINT: return "BIGINT";
    case FILE_COLUMN_DOUBLE: return "DOUBLE";
    case FILE_COLUMN_BOOLEAN: return "BOOLEAN";
    case FILE_COLUMN_VARCHAR: return "VARCHAR";
    case FILE_COLUMN_DATE: return "DATE";
    case FILE_COLUMN_DATETIME: return "DATETIME";
    default: return "UNKNOWN";
  }
}

} // namespace sql
} // namespace oceanbase
