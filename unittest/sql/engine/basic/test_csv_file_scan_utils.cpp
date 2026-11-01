#include "sql/engine/basic/ob_file_scan_utils.h"

#include <fcntl.h>
#include <limits.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

using oceanbase::sql::CsvFileOptions;
using oceanbase::sql::CsvFileReader;
using oceanbase::sql::FileColumnSchema;
using oceanbase::sql::FileFingerprint;
using oceanbase::sql::open_file_readonly_no_symlinks;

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
  char pattern[] = "/tmp/seekdb-csv-XXXXXX";
  const int fd = mkstemp(pattern);
  CHECK(fd >= 0);
  if (fd >= 0) {
    CHECK(0 == close(fd));
  }
  return pattern;
}

void write_file(const std::string &path, const std::string &contents, bool append = false)
{
  const int flags = O_WRONLY | O_CREAT | (append ? O_APPEND : O_TRUNC);
  const int fd = open(path.c_str(), flags, 0600);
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

CsvFileReader::Status infer_text(const std::string &contents,
                                 std::vector<FileColumnSchema> &schema,
                                 std::string &error,
                                 const CsvFileOptions *custom_options = NULL)
{
  const std::string path = temp_path();
  write_file(path, contents);
  FileFingerprint fingerprint;
  const CsvFileOptions defaults;
  const CsvFileReader::Status status = CsvFileReader::infer(
      path, NULL == custom_options ? defaults : *custom_options, schema, fingerprint, error);
  CHECK(0 == unlink(path.c_str()));
  return status;
}

void test_public_csv_fixture()
{
  CsvFileOptions options;
  options.buffer_bytes_ = 7;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  char cwd[PATH_MAX] = { 0 };
  CHECK(NULL != getcwd(cwd, sizeof(cwd)));
  const std::string path = std::string(cwd) + "/tools/deploy/mysql_test/test_suite/file_sql/data/basic.csv";
  CHECK(CsvFileReader::OK == CsvFileReader::infer(path, options, schema, fingerprint, error));
  CHECK(8 == schema.size());
  CHECK("id" == schema[0].name_ && oceanbase::sql::FILE_COLUMN_BIGINT == schema[0].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_DOUBLE == schema[2].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_BOOLEAN == schema[3].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_DATE == schema[4].type_ && schema[4].nullable_);
  CHECK(oceanbase::sql::FILE_COLUMN_DATETIME == schema[5].type_ && schema[5].nullable_);
  CHECK("id__2" == schema[7].name_);

  CsvFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("hello,\nworld" == fields[6]);
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK(nulls[4] && nulls[5]);
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("say \"hi\"" == fields[6]);
  CHECK(CsvFileReader::END == reader.next(fields, nulls, error));
  CHECK(CsvFileReader::OK == reader.rescan(error));
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("1" == fields[0]);
  CHECK(CsvFileReader::OK == reader.close(error));
}

void test_options_crlf_and_types()
{
  const std::string path = temp_path();
  write_file(path,
      "ID|id|id__2|text|missing|overflow|bad_date\r\n"
      "1|2|3|'a\\'b\r\nc'|NULL|9223372036854775808|2025-02-29\r\n");
  CsvFileOptions options;
  options.delimiter_ = '|';
  options.quote_ = '\'';
  options.escape_ = '\\';
  options.null_string_ = "NULL";
  options.buffer_bytes_ = 3;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  CHECK(CsvFileReader::OK == CsvFileReader::infer(path, options, schema, fingerprint, error));
  CHECK(7 == schema.size());
  CHECK("ID" == schema[0].name_);
  CHECK("id__2" == schema[1].name_);
  CHECK("id__2__2" == schema[2].name_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[4].type_ && schema[4].nullable_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[5].type_);
  CHECK(oceanbase::sql::FILE_COLUMN_VARCHAR == schema[6].type_);
  CsvFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  CHECK("a'b\r\nc" == fields[3] && nulls[4]);
  CHECK(CsvFileReader::OK == reader.close(error));
  CHECK(0 == unlink(path.c_str()));
}

void test_bad_records_limits_and_atomic_next()
{
  std::vector<FileColumnSchema> schema;
  std::string error;
  CHECK(CsvFileReader::BAD_RECORD == infer_text("a,b\n1,\"unterminated\n", schema, error));
  schema.clear();
  CHECK(CsvFileReader::BAD_RECORD == infer_text("a,b\n1,\"x\"junk\n", schema, error));
  schema.clear();
  CHECK(CsvFileReader::BAD_RECORD == infer_text("a,b\n1,2\n3\n", schema, error));

  CsvFileOptions options;
  options.max_columns_ = 1;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("a,b\n1,2\n", schema, error, &options));
  options = CsvFileOptions();
  options.max_field_bytes_ = 3;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("a\nlong\n", schema, error, &options));
  options = CsvFileOptions();
  options.max_row_bytes_ = 4;
  CHECK(CsvFileReader::LIMIT_EXCEEDED == infer_text("a,b\n12,34\n", schema, error, &options));

  const std::string path = temp_path();
  write_file(path, "a,b\n1,2\n3,\"x\"junk\n");
  CsvFileReader reader;
  options = CsvFileOptions();
  CHECK(CsvFileReader::OK == reader.open(path, options, NULL, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  fields[0] = "sentinel";
  CHECK(CsvFileReader::BAD_RECORD == reader.next(fields, nulls, error));
  CHECK("sentinel" == fields[0]);
  CHECK(CsvFileReader::OK == reader.close(error));
  CHECK(0 == unlink(path.c_str()));
}

void test_change_detection_and_secure_open()
{
  const std::string path = temp_path();
  write_file(path, "id\n1\n2\n");
  CsvFileOptions options;
  options.buffer_bytes_ = 2;
  std::vector<FileColumnSchema> schema;
  FileFingerprint fingerprint;
  std::string error;
  CHECK(CsvFileReader::OK == CsvFileReader::infer(path, options, schema, fingerprint, error));
  CsvFileReader reader;
  CHECK(CsvFileReader::OK == reader.open(path, options, &fingerprint, error));
  std::vector<std::string> fields;
  std::vector<bool> nulls;
  CHECK(CsvFileReader::OK == reader.next(fields, nulls, error));
  write_file(path, "3\n", true);
  CHECK(CsvFileReader::FILE_CHANGED == reader.next(fields, nulls, error));
  CHECK(CsvFileReader::FILE_CHANGED == reader.rescan(error));
  CHECK(CsvFileReader::OK == reader.close(error));
  CHECK(0 == unlink(path.c_str()));

  char dir_pattern[] = "/tmp/seekdb-csv-dir-XXXXXX";
  CHECK(NULL != mkdtemp(dir_pattern));
  const std::string root = dir_pattern;
  const std::string real_dir = root + "/real";
  const std::string link_dir = root + "/link";
  const std::string real_file = real_dir + "/data.csv";
  CHECK(0 == mkdir(real_dir.c_str(), 0700));
  write_file(real_file, "id\n1\n");
  CHECK(0 == symlink(real_dir.c_str(), link_dir.c_str()));
  int fd = open_file_readonly_no_symlinks(real_file, error);
  CHECK(fd >= 0);
  if (fd >= 0) {
    CHECK(0 == close(fd));
  }
  CHECK(open_file_readonly_no_symlinks(link_dir + "/data.csv", error) < 0);
  CHECK(0 == unlink(link_dir.c_str()));
  CHECK(0 == unlink(real_file.c_str()));
  CHECK(0 == rmdir(real_dir.c_str()));
  CHECK(0 == rmdir(root.c_str()));
}

} // namespace

int main()
{
  test_public_csv_fixture();
  test_options_crlf_and_types();
  test_bad_records_limits_and_atomic_next();
  test_change_detection_and_secure_open();
  if (0 != failures) {
    std::cerr << failures << " CSV scanner checks failed" << std::endl;
  }
  return 0 == failures ? EXIT_SUCCESS : EXIT_FAILURE;
}
