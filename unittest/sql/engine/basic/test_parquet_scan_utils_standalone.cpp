#include "sql/engine/basic/ob_parquet_scan_utils.h"

#include <cassert>
#include <iostream>

using oceanbase::sql::CsvFileReader;
using oceanbase::sql::FILE_COLUMN_BIGINT;
using oceanbase::sql::FileColumnSchema;
using oceanbase::sql::FileFingerprint;
using oceanbase::sql::ParquetFileOptions;
using oceanbase::sql::ParquetFileReader;

int main(int argc, char **argv)
{
  assert(argc == 2 || argc == 3);
  ParquetFileOptions options;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  assert(CsvFileReader::OK == ParquetFileReader::infer(argv[1], options, schema, fingerprint, error));
  const bool generated = argc == 3;
  assert(schema.size() == (generated ? 2U : 1U));
  assert(schema[0].name_ == "c1");
  assert(schema[0].type_ == FILE_COLUMN_BIGINT);
  assert(schema[0].nullable_);

  ParquetFileOptions limited_options;
  limited_options.max_footer_bytes_ = 1;
  std::vector<FileColumnSchema> limited_schema;
  FileFingerprint limited_fingerprint;
  assert(CsvFileReader::LIMIT_EXCEEDED ==
         ParquetFileReader::infer(argv[1], limited_options, limited_schema, limited_fingerprint, error));
  error.clear();
  limited_options = ParquetFileOptions();
  limited_options.max_row_group_bytes_ = 1;
  assert(CsvFileReader::LIMIT_EXCEEDED ==
         ParquetFileReader::infer(argv[1], limited_options, limited_schema, limited_fingerprint, error));
  error.clear();

  if (generated) {
    assert(schema[1].name_ == "s");
    assert(schema[1].nullable_);
  }
  ParquetFileReader reader;
  assert(CsvFileReader::OK == reader.open(argv[1], options, schema, &fingerprint, error));
  int64_t sum = 0;
  int64_t rows = 0;
  int64_t null_count = 0;
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  while (CsvFileReader::OK == reader.next(fields, nulls, error)) {
    assert(fields.size() == schema.size() && nulls.size() == schema.size());
    if (nulls[0]) {
      ++null_count;
    } else {
      sum += std::stoll(fields[0]);
    }
    ++rows;
  }
  assert(error.empty());
  assert(rows == (generated ? 6 : 7));
  assert(sum == (generated ? 26 : 21));
  assert(null_count == (generated ? 2 : 0));
  assert(CsvFileReader::OK == reader.rescan(error));
  assert(CsvFileReader::OK == reader.next(fields, nulls, error));
  assert(fields[0] == (generated ? "10" : "0"));
  assert(CsvFileReader::OK == reader.close(error));

  if (generated) {
    options.projected_columns_.push_back("s");
    assert(CsvFileReader::OK == reader.open(argv[1], options, schema, &fingerprint, error));
    assert(CsvFileReader::OK == reader.next(fields, nulls, error));
    assert(fields.size() == 1 && fields[0] == "a" && !nulls[0]);
    assert(CsvFileReader::OK == reader.close(error));
  }
  std::cout << "decoded " << rows << " rows, sum=" << sum << '\n';
  return 0;
}
