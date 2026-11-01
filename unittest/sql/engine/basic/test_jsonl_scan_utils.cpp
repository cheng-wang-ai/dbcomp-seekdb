#include "sql/engine/basic/ob_jsonl_scan_utils.h"

#include <fcntl.h>
#include <unistd.h>

#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

using oceanbase::sql::CsvFileReader;
using oceanbase::sql::FileColumnSchema;
using oceanbase::sql::FileFingerprint;
using oceanbase::sql::JsonlFileOptions;
using oceanbase::sql::JsonlFileReader;

namespace
{

int failures = 0;

#define CHECK(condition) do { \
  if (!(condition)) { \
    std::cerr << __FILE__ << ':' << __LINE__ << ": check failed: " #condition << std::endl; \
    ++failures; \
  } \
} while (false)

std::string temp_path()
{
  char pattern[] = "/tmp/seekdb-jsonl-XXXXXX";
  const int fd = mkstemp(pattern);
  CHECK(fd >= 0);
  if (fd >= 0) {
    CHECK(0 == close(fd));
  }
  return pattern;
}

void write_file(const std::string &path, const std::string &contents, bool append = false)
{
  const int flags = O_WRONLY | (append ? O_APPEND : O_TRUNC);
  const int fd = open(path.c_str(), flags);
  CHECK(fd >= 0);
  size_t offset = 0;
  while (fd >= 0 && offset < contents.size()) {
    const ssize_t count = write(fd, contents.data() + offset, contents.size() - offset);
    CHECK(count > 0);
    if (count <= 0) {
      break;
    }
    offset += static_cast<size_t>(count);
  }
  if (fd >= 0) {
    CHECK(0 == close(fd));
  }
}

JsonlFileReader::Status infer_text(const std::string &contents,
                                   std::vector<FileColumnSchema> &schema,
                                   std::string &error,
                                   const JsonlFileOptions *custom_options = NULL)
{
  const std::string path = temp_path();
  write_file(path, contents);
  FileFingerprint fingerprint;
  const JsonlFileOptions defaults;
  const JsonlFileReader::Status status = JsonlFileReader::infer(
      path, NULL == custom_options ? defaults : *custom_options, schema, fingerprint, error);
  CHECK(0 == unlink(path.c_str()));
  return status;
}

void test_public_fixture_contract()
{
  const std::string path = temp_path();
  write_file(path,
      "{\"id\":1,\"name\":\"Alice\",\"score\":98.5,\"active\":true}\n"
      "{\"id\":2,\"name\":\"Bob\",\"active\":false,\"day\":\"2026-08-02\"}\n"
      "{\"id\":3,\"name\":\"Chen\",\"score\":90,\"active\":true,\"note\":\"ok\"}\n");
  JsonlFileOptions options;
  options.buffer_bytes_ = 3;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  CHECK(CsvFileReader::OK == JsonlFileReader::infer(path, options, schema, fingerprint, error));
  CHECK(6 == schema.size());
  CHECK("id" == schema[0].name_ && oceanbase::sql::FILE_COLUMN_BIGINT == schema[0].type_);
  CHECK("name" == schema[1].name_ && oceanbase::sql::FILE_COLUMN_VARCHAR == schema[1].type_);
  CHECK("score" == schema[2].name_ && oceanbase::sql::FILE_COLUMN_DOUBLE == schema[2].type_ && schema[2].nullable_);
  CHECK("active" == schema[3].name_ && oceanbase::sql::FILE_COLUMN_BOOLEAN == schema[3].type_);
  CHECK("day" == schema[4].name_ && oceanbase::sql::FILE_COLUMN_DATE == schema[4].type_ && schema[4].nullable_);
  CHECK("note" == schema[5].name_ && oceanbase::sql::FILE_COLUMN_VARCHAR == schema[5].type_ && schema[5].nullable_);

  JsonlFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, schema, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("1" == fields[0] && "Alice" == fields[1] && "98.5" == fields[2] && "true" == fields[3]);
  CHECK(nulls[4] && nulls[5]);
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("2" == fields[0] && "false" == fields[3] && "2026-08-02" == fields[4]);
  CHECK(nulls[2] && !nulls[4]);
  CHECK(CsvFileReader::OK == reader.rescan(error));
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("1" == fields[0]);
  CHECK(CsvFileReader::OK == reader.close(error));
  CHECK(0 == unlink(path.c_str()));
}

void test_types_and_unicode()
{
  std::vector<FileColumnSchema> schema;
  std::string error;
  CHECK(CsvFileReader::OK == infer_text(
      "{\"numeric_string\":\"123\",\"min\":-9223372036854775808,"
      "\"max\":9223372036854775807,\"overflow\":9223372036854775808,"
      "\"float\":1e2,\"date\":\"2024-02-29\",\"dt\":\"2024-02-29T23:59:59\","
      "\"nil\":null,\"unicode\":\"\\uD83D\\uDE00-中文\"}\n",
      schema, error));
  CHECK(9 == schema.size());
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[0].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_BIGINT == schema[1].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_BIGINT == schema[2].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[3].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_DOUBLE == schema[4].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_DATE == schema[5].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_DATETIME == schema[6].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[7].type_ && schema[7].nullable_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[8].type_);

  schema.clear();
  CHECK(CsvFileReader::OK == infer_text(
      "{\"x\":1}\n{\"x\":2.5}\n{\"x\":\"ordinary\"}\n", schema, error));
  CHECK(1 == schema.size() && oceanbase::sql::FILE_COLUMN_VARCHAR == schema[0].type_);
}

void test_bad_records_are_rejected()
{
  const char invalid_utf8[] = "{\"x\":\"\xc0\xaf\"}\n";
  const std::vector<std::string> bad = {
    "{\"x\":1,\"x\":2}\n",
    "{\"x\":{}}\n",
    "{\"x\":[]}\n",
    "{\"x\":01}\n",
    "{\"x\":1.}\n",
    "{\"x\":true} trailing\n",
    "{}\n",
    "{\"x\":\"\\uD800\"}\n",
    "{\"x\":\"\\uDC00\"}\n",
    "{\"x\":\"\\q\"}\n",
    "{\"x\":1}\n   \n",
    std::string(invalid_utf8, sizeof(invalid_utf8) - 1)
  };
  for (size_t i = 0; i < bad.size(); ++i) {
    std::vector<FileColumnSchema> schema;
    std::string error;
    CHECK(CsvFileReader::BAD_RECORD == infer_text(bad[i], schema, error));
    CHECK(schema.empty());
    CHECK(!error.empty());
  }
}

void test_limits_and_atomic_next()
{
  JsonlFileOptions options;
  options.max_columns_ = 1;
  std::vector<FileColumnSchema> schema;
  std::string error;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("{\"a\":1,\"b\":2}\n", schema, error, &options));

  options = JsonlFileOptions();
  options.max_field_bytes_ = 3;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("{\"long\":1}\n", schema, error, &options));
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("{\"x\":\"long\"}\n", schema, error, &options));

  options = JsonlFileOptions();
  options.max_row_bytes_ = 7;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("{\"x\":12}\n", schema, error, &options));

  const std::string path = temp_path();
  write_file(path, "{\"x\":1}\n{\"x\":2,\"x\":3}\n");
  options = JsonlFileOptions();
  FileFingerprint fingerprint;
  CHECK(CsvFileReader::BAD_RECORD == JsonlFileReader::infer(path, options, schema, fingerprint, error));
  schema.resize(1);
  schema[0].name_ = "x";
  JsonlFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, schema, NULL, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  fields[0] = "sentinel";
  nulls[0] = false;
  CHECK(CsvFileReader::BAD_RECORD == reader.next(fields, nulls, error));
  CHECK("sentinel" == fields[0] && !nulls[0]);
  CHECK(CsvFileReader::OK == reader.close(error));
  CHECK(0 == unlink(path.c_str()));
}

void test_file_safety_and_change_detection()
{
  const std::string path = temp_path();
  write_file(path, "{\"x\":1}\n{\"x\":2}\n");
  JsonlFileOptions options;
  options.buffer_bytes_ = 2;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  CHECK(CsvFileReader::OK == JsonlFileReader::infer(path, options, schema, fingerprint, error));
  JsonlFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, schema, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  write_file(path, "{\"x\":3}\n", true);
  CHECK(CsvFileReader::FILE_CHANGED == reader.next(fields, nulls, error));
  CHECK(CsvFileReader::FILE_CHANGED == reader.rescan(error));
  CHECK(CsvFileReader::OK == reader.close(error));

  const std::string link_path = path + "-link";
  CHECK(0 == symlink(path.c_str(), link_path.c_str()));
  JsonlFileReader link_reader;
  CHECK(CsvFileReader::OK != link_reader.open(link_path, options, schema, NULL, error));
  CHECK(0 == unlink(link_path.c_str()));
  CHECK(0 == unlink(path.c_str()));
}

void test_external_fixture(const std::string &path)
{
  JsonlFileOptions options;
  options.buffer_bytes_ = 5;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  CHECK(CsvFileReader::OK == JsonlFileReader::infer(path, options, schema, fingerprint, error));
  CHECK(6 == schema.size());
  JsonlFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, schema, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  int rows = 0;
  JsonlFileReader::Status status = CsvFileReader::OK;
  while (CsvFileReader::OK == (status = reader.next(fields, nulls, error))) {
    ++rows;
  }
  CHECK(CsvFileReader::END == status);
  CHECK(3 == rows);
  CHECK(CsvFileReader::OK == reader.close(error));
}

} // namespace

int main(int argc, char **argv)
{
  test_public_fixture_contract();
  test_types_and_unicode();
  test_bad_records_are_rejected();
  test_limits_and_atomic_next();
  test_file_safety_and_change_detection();
  if (argc > 1) {
    test_external_fixture(argv[1]);
  }
  if (0 == failures) {
    std::cout << "all JSONL scan utility tests passed" << std::endl;
  }
  return 0 == failures ? EXIT_SUCCESS : EXIT_FAILURE;
}
