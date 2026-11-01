#pragma once

#include <stdint.h>
#include <string>
#include <vector>

#include "sql/engine/basic/ob_file_scan_utils.h"

namespace oceanbase
{
namespace sql
{

struct ParquetFileOptions
{
  ParquetFileOptions();

  int64_t max_footer_bytes_;
  int64_t max_page_bytes_;
  int64_t max_column_chunk_bytes_;
  int64_t max_row_group_bytes_;
  int64_t max_dictionary_entries_;
  int64_t max_row_group_rows_;
  int64_t max_columns_;
  int64_t max_value_bytes_;
  std::vector<std::string> projected_columns_;
};

// A bounded reader for flat Parquet files.  It retains only the selected
// columns of the current row group; nested/repeated schemas are rejected.
class ParquetFileReader
{
public:
  typedef CsvFileReader::Status Status;

  ParquetFileReader();
  ~ParquetFileReader();

  static Status infer(const std::string &path,
                      const ParquetFileOptions &options,
                      std::vector<FileColumnSchema> &schema,
                      FileFingerprint &fingerprint,
                      std::string &error);

  Status open(const std::string &path,
              const ParquetFileOptions &options,
              const std::vector<FileColumnSchema> &schema,
              const FileFingerprint *expected,
              std::string &error);
  Status next(std::vector<std::string> &fields,
              std::vector<bool> &is_null,
              std::string &error);
  Status rescan(std::string &error);
  Status close(std::string &error);

  const FileFingerprint &fingerprint() const;
  int64_t record_number() const;

private:
  ParquetFileReader(const ParquetFileReader &);
  ParquetFileReader &operator=(const ParquetFileReader &);

  struct Impl;
  Impl *impl_;
};

} // namespace sql
} // namespace oceanbase
