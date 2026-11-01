#include "sql/engine/basic/ob_file_glob_utils.h"

#include <fcntl.h>
#include <limits.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

using oceanbase::sql::CsvFileReader;
using oceanbase::sql::discover_glob_files;

namespace
{

int failures = 0;

#define CHECK(condition) do { \
  if (!(condition)) { \
    std::cerr << __FILE__ << ':' << __LINE__ << ": check failed: " #condition << std::endl; \
    ++failures; \
  } \
} while (false)

std::string make_temp_dir()
{
  char pattern[] = "/tmp/seekdb-glob-XXXXXX";
  char *result = mkdtemp(pattern);
  CHECK(NULL != result);
  return NULL == result ? std::string() : std::string(result);
}

void write_file(const std::string &path)
{
  const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
  CHECK(fd >= 0);
  if (fd >= 0) {
    const char value[] = "test";
    CHECK(static_cast<ssize_t>(sizeof(value)) == write(fd, value, sizeof(value)));
    CHECK(0 == close(fd));
  }
}

void test_discovery_sorting_and_filtering()
{
  const std::string root = make_temp_dir();
  write_file(root + "/z.jsonl");
  write_file(root + "/a.csv");
  write_file(root + "/m.parquet");
  CHECK(0 == symlink((root + "/a.csv").c_str(), (root + "/alias.csv").c_str()));
  CHECK(0 == mkdir((root + "/directory.csv").c_str(), 0700));

  std::vector<std::string> matches;
  std::string error;
  CHECK(CsvFileReader::OK == discover_glob_files(root + "/*", root, 10, matches, error));
  CHECK(3 == matches.size());
  CHECK(root + "/a.csv" == matches[0]);
  CHECK(root + "/m.parquet" == matches[1]);
  CHECK(root + "/z.jsonl" == matches[2]);

  CHECK(CsvFileReader::OK == discover_glob_files(root + "/none-*.txt", root, 10, matches, error));
  CHECK(matches.empty());

  CHECK(0 == rmdir((root + "/directory.csv").c_str()));
  CHECK(0 == unlink((root + "/alias.csv").c_str()));
  CHECK(0 == unlink((root + "/z.jsonl").c_str()));
  CHECK(0 == unlink((root + "/a.csv").c_str()));
  CHECK(0 == unlink((root + "/m.parquet").c_str()));
  CHECK(0 == rmdir(root.c_str()));
}

void test_limits_escaping_and_atomic_failure()
{
  const std::string root = make_temp_dir();
  write_file(root + "/literal*name.csv");
  write_file(root + "/other.csv");
  std::vector<std::string> matches(1, "sentinel");
  std::string error;
  CHECK(CsvFileReader::OK
        == discover_glob_files(root + "/literal\\*name.csv", root, 10, matches, error));
  CHECK(1 == matches.size() && root + "/literal*name.csv" == matches[0]);

  matches.assign(1, "sentinel");
  CHECK(CsvFileReader::LIMIT_EXCEEDED
        == discover_glob_files(root + "/*.csv", root, 1, matches, error));
  CHECK(1 == matches.size() && "sentinel" == matches[0]);

  std::string too_long(PATH_MAX, 'x');
  too_long[0] = '/';
  CHECK(CsvFileReader::LIMIT_EXCEEDED
        == discover_glob_files(too_long, root, 10, matches, error));

  CHECK(0 == unlink((root + "/literal*name.csv").c_str()));
  CHECK(0 == unlink((root + "/other.csv").c_str()));
  CHECK(0 == rmdir(root.c_str()));
}

void test_secure_root_and_symlink_escape()
{
  const std::string root = make_temp_dir();
  const std::string outside = make_temp_dir();
  write_file(root + "/inside.csv");
  write_file(outside + "/secret.csv");
  CHECK(0 == symlink((outside + "/secret.csv").c_str(), (root + "/escape.csv").c_str()));

  std::vector<std::string> matches(1, "sentinel");
  std::string error;
  CHECK(CsvFileReader::INVALID_ARGUMENT
        == discover_glob_files(outside + "/*.csv", root, 10, matches, error));
  CHECK(1 == matches.size() && "sentinel" == matches[0]);

  CHECK(CsvFileReader::INVALID_ARGUMENT
        == discover_glob_files(root + "/*.csv", root, 10, matches, error));
  CHECK(1 == matches.size() && "sentinel" == matches[0]);

  // Empty root is the explicit unrestricted mode selected by the caller.
  CHECK(CsvFileReader::OK
        == discover_glob_files(outside + "/*.csv", "", 10, matches, error));
  CHECK(1 == matches.size() && outside + "/secret.csv" == matches[0]);

  CHECK(0 == unlink((root + "/escape.csv").c_str()));
  CHECK(0 == unlink((root + "/inside.csv").c_str()));
  CHECK(0 == unlink((outside + "/secret.csv").c_str()));
  CHECK(0 == rmdir(root.c_str()));
  CHECK(0 == rmdir(outside.c_str()));
}

void test_invalid_arguments()
{
  std::vector<std::string> matches(1, "sentinel");
  std::string error;
  CHECK(CsvFileReader::INVALID_ARGUMENT
        == discover_glob_files("relative/*.csv", "/tmp", 10, matches, error));
  CHECK(CsvFileReader::INVALID_ARGUMENT
        == discover_glob_files("/tmp/*.csv", "/tmp", 0, matches, error));
  const std::string embedded_nul("/tmp/a\0*.csv", 12);
  CHECK(CsvFileReader::INVALID_ARGUMENT
        == discover_glob_files(embedded_nul, "/tmp", 10, matches, error));
  CHECK(1 == matches.size() && "sentinel" == matches[0]);
}

} // namespace

int main()
{
  test_discovery_sorting_and_filtering();
  test_limits_escaping_and_atomic_failure();
  test_secure_root_and_symlink_escape();
  test_invalid_arguments();
  if (0 == failures) {
    std::cout << "all file glob utility tests passed" << std::endl;
  }
  return 0 == failures ? EXIT_SUCCESS : EXIT_FAILURE;
}
