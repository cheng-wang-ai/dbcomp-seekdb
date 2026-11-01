#pragma once

#include "sql/engine/basic/ob_file_scan_utils.h"

#include <string>
#include <vector>

namespace oceanbase
{
namespace sql
{

struct JsonlFileOptions
{
  JsonlFileOptions();

  int64_t max_columns_;
  int64_t max_field_bytes_;
  int64_t max_row_bytes_;
  int64_t buffer_bytes_;
};

// A bounded JSON Lines reader for flat JSON objects. Each call to next()
// parses one complete object before publishing any fields to the caller.
class JsonlFileReader
{
public:
  typedef CsvFileReader::Status Status;

  JsonlFileReader();
  ~JsonlFileReader();

  static Status infer(const std::string &path,
                      const JsonlFileOptions &options,
                      std::vector<FileColumnSchema> &schema,
                      FileFingerprint &fingerprint,
                      std::string &error);

  Status open(const std::string &path,
              const JsonlFileOptions &options,
              const std::vector<FileColumnSchema> &schema,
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
  Status read_line(std::string &line, std::string &error);
  Status check_unchanged(std::string &error) const;
  void reset_stream();

  int fd_;
  std::string path_;
  JsonlFileOptions options_;
  FileFingerprint fingerprint_;
  std::vector<FileColumnSchema> schema_;
  std::vector<char> buffer_;
  int64_t buffer_pos_;
  int64_t buffer_size_;
  int64_t record_number_;
};

} // namespace sql
} // namespace oceanbase
