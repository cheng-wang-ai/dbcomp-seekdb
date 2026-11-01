/* Copyright (c) 2026 OceanBase. Licensed under the Apache License, Version 2.0. */
#include "lib/file/ob_file.h"

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cassert>
#include <cstdlib>
#include <string>

using oceanbase::common::OB_ALLOCATE_MEMORY_FAILED;
using oceanbase::common::ObString;
using oceanbase::common::FileComponent::BufferFileAppender;

namespace
{

class FailingBufferFileAppender : public BufferFileAppender
{
private:
  int prepare_buffer_() override { return OB_ALLOCATE_MEMORY_FAILED; }
};

bool exists(const std::string &path)
{
  struct stat st;
  return 0 == stat(path.c_str(), &st);
}

void cleanup_if_owned(const std::string &path, const bool owned)
{
  if (owned) {
    assert(0 == unlink(path.c_str()));
  }
}

} // namespace

int main()
{
  char dir_template[] = "/tmp/seekdb-appender-created-XXXXXX";
  char *dir = mkdtemp(dir_template);
  assert(nullptr != dir);
  const std::string created_path = std::string(dir) + "/created.csv";
  const std::string existing_path = std::string(dir) + "/existing.csv";

  bool created = false;
  FailingBufferFileAppender failing_appender;
  assert(OB_ALLOCATE_MEMORY_FAILED
         == failing_appender.create(ObString(created_path.c_str()), &created));
  assert(created);
  assert(exists(created_path));
  cleanup_if_owned(created_path, created);
  assert(!exists(created_path));

  const int existing_fd = open(existing_path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0600);
  assert(existing_fd >= 0);
  assert(0 == close(existing_fd));
  created = true;
  FailingBufferFileAppender existing_appender;
  assert(0 != existing_appender.create(ObString(existing_path.c_str()), &created));
  assert(!created);
  cleanup_if_owned(existing_path, created);
  assert(exists(existing_path));
  assert(0 == unlink(existing_path.c_str()));
  assert(0 == rmdir(dir));
  return 0;
}
