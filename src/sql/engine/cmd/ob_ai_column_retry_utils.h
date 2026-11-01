/* Copyright (c) 2026 OceanBase. Licensed under the Apache License, Version 2.0. */
#pragma once

#include <string>

namespace oceanbase
{
namespace sql
{
// The input must already be a parsed WHERE expression. Quoted identifiers,
// literals and comments retain their original SQL spelling and SQL mode.
bool rewrite_ai_retry_status(const std::string &predicate,
                             const std::string &state_column,
                             bool no_backslash_escapes,
                             std::string &rewritten);
}
}
