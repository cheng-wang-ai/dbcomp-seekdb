/* Copyright (c) 2026 OceanBase. Licensed under the Apache License, Version 2.0. */
#include "sql/engine/cmd/ob_ai_column_retry_utils.h"
#include <cassert>
#include <string>

int main()
{
  using oceanbase::sql::rewrite_ai_retry_status;
  std::string output;
  assert(rewrite_ai_retry_status("STATUS = 'FAILED' and id in (1, 3)", "__ai_state_18", false, output));
  assert(output == "`__ai_state_18` = 'FAILED' and id in (1, 3)");
  assert(rewrite_ai_retry_status("`status` = 'business' and note = 'status'", "hidden", false, output));
  assert(output == "`status` = 'business' and note = 'status'");
  assert(rewrite_ai_retry_status("t.status = 'business' or status = 'FAILED'", "hidden", false, output));
  assert(output == "t.status = 'business' or `hidden` = 'FAILED'");
  assert(rewrite_ai_retry_status("status /* qualifier */ . c = 1 or @status=2", "hidden", false, output));
  assert(output == "status /* qualifier */ . c = 1 or @status=2");
  assert(rewrite_ai_retry_status("status_code=1 /* status */ and status='READY'", "a`b", false, output));
  assert(output == "status_code=1 /* status */ and `a``b`='READY'");
  assert(rewrite_ai_retry_status("status='it\\'s status' -- status\n and id=1", "hidden", false, output));
  assert(output == "`hidden`='it\\'s status' -- status\n and id=1");
  assert(rewrite_ai_retry_status("status='it''s status' # status\n", "hidden", true, output));
  assert(output == "`hidden`='it''s status' # status\n");
  assert(rewrite_ai_retry_status("\"status\"='x' and `a``status`='y'", "hidden", false, output));
  assert(output == "\"status\"='x' and `a``status`='y'");
  output = "unchanged";
  assert(!rewrite_ai_retry_status("status='unterminated", "hidden", false, output));
  assert(output == "unchanged");
  assert(!rewrite_ai_retry_status("status=1 /* unclosed", "hidden", false, output));
  assert(!rewrite_ai_retry_status("/*! status=1 */", "hidden", false, output));
  assert(!rewrite_ai_retry_status(std::string("status\0=1", 9), "hidden", false, output));
  assert(output == "unchanged");
}
