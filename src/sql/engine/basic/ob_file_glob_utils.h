#pragma once

#include "sql/engine/basic/ob_file_scan_utils.h"

#include <string>
#include <vector>

namespace oceanbase
{
namespace sql
{

// Discovers regular files matching an absolute POSIX glob pattern. Both the
// pattern and a non-empty secure root must already be canonical absolute paths
// from the caller's secure_file_priv validation. An empty secure root means
// that the caller explicitly authorized unrestricted local-file discovery.
CsvFileReader::Status discover_glob_files(const std::string &pattern,
                                          const std::string &canonical_secure_root,
                                          int64_t max_matches,
                                          std::vector<std::string> &matches,
                                          std::string &error);

} // namespace sql
} // namespace oceanbase
