#pragma once

#include <stdint.h>
#include <stdio.h>
#include <string>
#include <vector>

namespace oceanbase
{
namespace sql
{

enum FileColumnType
{
  FILE_COLUMN_NULL = 0,
  FILE_COLUMN_BIGINT,
  FILE_COLUMN_DOUBLE,
  FILE_COLUMN_BOOLEAN,
  FILE_COLUMN_VARCHAR,
  FILE_COLUMN_DATE,
  FILE_COLUMN_DATETIME
};

enum FileTableFormat
{
  FILE_TABLE_NONE = 0,
  FILE_TABLE_CSV,
  FILE_TABLE_JSONL,
  FILE_TABLE_PARQUET,
  FILE_TABLE_GLOB
};

struct FileFingerprint
{
  FileFingerprint();
  bool operator==(const FileFingerprint &other) const;
  bool operator!=(const FileFingerprint &other) const { return !(*this == other); }

  uint64_t device_;
  uint64_t inode_;
  int64_t size_;
  int64_t mtime_sec_;
  int64_t mtime_nsec_;
  int64_t ctime_sec_;
  int64_t ctime_nsec_;
};

struct FileColumnSchema
{
  FileColumnSchema();
  std::string name_;
  FileColumnType type_;
  bool nullable_;
  int64_t max_length_;
};

struct CsvFileOptions
{
  CsvFileOptions();
  bool header_;
  char delimiter_;
  char quote_;
  char escape_;
  std::string null_string_;
  int64_t max_columns_;
  int64_t max_field_bytes_;
  int64_t max_row_bytes_;
  int64_t buffer_bytes_;
};

// Opens an already-canonical absolute path without following a symlink in any
// path component. The caller owns the returned descriptor. Returns -1 and
// fills error on failure.
int open_file_readonly_no_symlinks(const std::string &path, std::string &error);

// A bounded, forward-only CSV reader. It never owns more than one record and
// one input buffer, including when a quoted field spans physical lines.
class CsvFileReader
{
public:
  enum Status
  {
    OK = 0,
    END = 1,
    INVALID_ARGUMENT = -1,
    IO_ERROR = -2,
    BAD_RECORD = -3,
    LIMIT_EXCEEDED = -4,
    FILE_CHANGED = -5
  };

  CsvFileReader();
  ~CsvFileReader();

  // path has the same canonical/authorized requirement as open().
  static Status infer(const std::string &path,
                      const CsvFileOptions &options,
                      std::vector<FileColumnSchema> &schema,
                      FileFingerprint &fingerprint,
                      std::string &error);

  // path must be the canonical absolute path already authorized by the
  // resolver's secure_file_priv check.
  Status open(const std::string &path,
              const CsvFileOptions &options,
              const FileFingerprint *expected,
              std::string &error);
  Status next(std::vector<std::string> &fields,
              std::vector<bool> &is_null,
              std::string &error);
  Status rescan(std::string &error);
  Status close(std::string &error);
  int64_t record_number() const { return record_number_; }
  const FileFingerprint &fingerprint() const { return fingerprint_; }

private:
  Status read_byte(char &c, bool &eof, std::string &error);
  Status read_record(std::vector<std::string> &fields, std::string &error);
  Status check_unchanged(std::string &error) const;
  void reset_stream();

  int fd_;
  FILE *file_;
  std::string path_;
  CsvFileOptions options_;
  FileFingerprint fingerprint_;
  std::vector<char> buffer_;
  int64_t buffer_pos_;
  int64_t buffer_size_;
  int64_t record_number_;
  bool header_consumed_;
};

const char *file_column_type_name(FileColumnType type);

} // namespace sql
} // namespace oceanbase
