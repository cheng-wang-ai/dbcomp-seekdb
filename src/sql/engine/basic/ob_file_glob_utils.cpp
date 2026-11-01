#include "sql/engine/basic/ob_file_glob_utils.h"

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <glob.h>
#include <limits.h>
#include <sys/stat.h>
#include <unistd.h>
#include <unordered_set>

namespace oceanbase
{
namespace sql
{
namespace file_glob_detail
{

typedef CsvFileReader::Status Status;

void set_errno_error(const char *operation, const std::string &path, std::string &error)
{
  error.assign(operation).append(" '").append(path).append("': ").append(std::strerror(errno));
}

bool contains_nul(const std::string &value)
{
  return std::string::npos != value.find('\0');
}

std::string trim_root(const std::string &root)
{
  size_t length = root.size();
  while (length > 1 && '/' == root[length - 1]) {
    --length;
  }
  return root.substr(0, length);
}

bool is_within_root(const std::string &path, const std::string &root)
{
  if (root.empty() || "/" == root) {
    return !path.empty() && '/' == path[0];
  }
  return path == root
      || (path.size() > root.size() && 0 == path.compare(0, root.size(), root)
          && '/' == path[root.size()]);
}

Status canonicalize_existing(const std::string &path, std::string &canonical, std::string &error)
{
  char resolved[PATH_MAX] = { 0 };
  errno = 0;
  if (NULL == realpath(path.c_str(), resolved)) {
    set_errno_error("realpath failed for", path, error);
    return CsvFileReader::IO_ERROR;
  }
  canonical.assign(resolved);
  if (canonical.size() >= PATH_MAX) {
    error = "canonical path exceeds PATH_MAX";
    return CsvFileReader::LIMIT_EXCEEDED;
  }
  return CsvFileReader::OK;
}

Status literal_parent(const std::string &pattern, std::string &parent, std::string &error)
{
  std::string literal;
  for (size_t i = 0; i < pattern.size(); ++i) {
    const char c = pattern[i];
    if ('\\' == c) {
      if (i + 1 >= pattern.size()) {
        error = "glob pattern ends with an incomplete escape";
        return CsvFileReader::INVALID_ARGUMENT;
      }
      literal.push_back(pattern[++i]);
    } else if ('*' == c || '?' == c || '[' == c) {
      break;
    } else {
      literal.push_back(c);
    }
  }

  const size_t slash = literal.rfind('/');
  if (std::string::npos == slash) {
    error = "glob pattern must be an absolute path";
    return CsvFileReader::INVALID_ARGUMENT;
  } else if (0 == slash) {
    parent = "/";
  } else {
    parent.assign(literal, 0, slash);
  }

  return CsvFileReader::OK;
}

Status validate_argument(const std::string &pattern,
                         const std::string &root,
                         int64_t max_matches,
                         std::string &error)
{
  if (pattern.empty() || '/' != pattern[0] || contains_nul(pattern)) {
    error = "glob pattern must be a non-empty absolute path without NUL bytes";
    return CsvFileReader::INVALID_ARGUMENT;
  } else if (pattern.size() >= PATH_MAX) {
    error = "glob pattern exceeds PATH_MAX";
    return CsvFileReader::LIMIT_EXCEEDED;
  } else if (max_matches <= 0) {
    error = "max_matches must be positive";
    return CsvFileReader::INVALID_ARGUMENT;
  } else if (!root.empty()
             && ('/' != root[0] || contains_nul(root) || root.size() >= PATH_MAX)) {
    error = "secure root must be an absolute canonical path without NUL bytes";
    return CsvFileReader::INVALID_ARGUMENT;
  }
  return CsvFileReader::OK;
}

} // namespace file_glob_detail

CsvFileReader::Status discover_glob_files(const std::string &pattern,
                                          const std::string &canonical_secure_root,
                                          int64_t max_matches,
                                          std::vector<std::string> &matches,
                                          std::string &error)
{
  error.clear();
  file_glob_detail::Status status =
      file_glob_detail::validate_argument(pattern, canonical_secure_root, max_matches, error);
  const std::string root = file_glob_detail::trim_root(canonical_secure_root);

  std::string parent;
  std::string canonical_parent;
  if (CsvFileReader::OK == status) {
    status = file_glob_detail::literal_parent(pattern, parent, error);
  }
  if (CsvFileReader::OK == status) {
    status = file_glob_detail::canonicalize_existing(parent, canonical_parent, error);
  }
  if (CsvFileReader::OK == status
      && !file_glob_detail::is_within_root(canonical_parent, root)) {
    error = "glob literal parent is outside secure_file_priv";
    status = CsvFileReader::INVALID_ARGUMENT;
  }

  glob_t expanded;
  std::memset(&expanded, 0, sizeof(expanded));
  bool have_glob = false;
  if (CsvFileReader::OK == status) {
    const int result = glob(pattern.c_str(), 0, NULL, &expanded);
    have_glob = true;
    if (GLOB_NOMATCH == result) {
      status = CsvFileReader::OK;
    } else if (GLOB_NOSPACE == result) {
      error = "glob expansion exhausted memory";
      status = CsvFileReader::LIMIT_EXCEEDED;
    } else if (0 != result) {
      error = "glob expansion failed";
      status = CsvFileReader::IO_ERROR;
    }
  }

  std::vector<std::string> discovered;
  std::unordered_set<std::string> unique_paths;
  for (size_t i = 0; CsvFileReader::OK == status && i < expanded.gl_pathc; ++i) {
    const std::string candidate(expanded.gl_pathv[i]);
    if (candidate.size() >= PATH_MAX || file_glob_detail::contains_nul(candidate)) {
      error = "glob result exceeds path limits";
      status = CsvFileReader::LIMIT_EXCEEDED;
      break;
    }
    std::string canonical;
    status = file_glob_detail::canonicalize_existing(candidate, canonical, error);
    if (CsvFileReader::OK != status) {
      break;
    } else if (!file_glob_detail::is_within_root(canonical, root)) {
      error = "glob result escapes secure_file_priv: '" + candidate + "'";
      status = CsvFileReader::INVALID_ARGUMENT;
      break;
    }

    struct stat before;
    if (0 != stat(canonical.c_str(), &before)) {
      file_glob_detail::set_errno_error("stat failed for", canonical, error);
      status = CsvFileReader::IO_ERROR;
      break;
    } else if (!S_ISREG(before.st_mode)) {
      continue;
    }

    const int fd = open_file_readonly_no_symlinks(canonical, error);
    if (fd < 0) {
      status = CsvFileReader::IO_ERROR;
      break;
    }
    struct stat opened;
    if (0 != fstat(fd, &opened)) {
      file_glob_detail::set_errno_error("fstat failed for", canonical, error);
      status = CsvFileReader::IO_ERROR;
    } else if (!S_ISREG(opened.st_mode)
               || opened.st_dev != before.st_dev || opened.st_ino != before.st_ino) {
      error = "glob result changed while it was being validated: '" + canonical + "'";
      status = CsvFileReader::FILE_CHANGED;
    }
    if (0 != close(fd) && CsvFileReader::OK == status) {
      file_glob_detail::set_errno_error("close failed for", canonical, error);
      status = CsvFileReader::IO_ERROR;
    }
    if (CsvFileReader::OK == status && unique_paths.insert(canonical).second) {
      discovered.push_back(canonical);
      if (static_cast<int64_t>(discovered.size()) > max_matches) {
        error = "glob result exceeds max_matches";
        status = CsvFileReader::LIMIT_EXCEEDED;
      }
    }
  }
  if (have_glob) {
    globfree(&expanded);
  }

  if (CsvFileReader::OK == status) {
    std::sort(discovered.begin(), discovered.end());
    matches.swap(discovered);
  }
  return status;
}

} // namespace sql
} // namespace oceanbase
