/* Copyright (c) 2026 OceanBase. Licensed under the Apache License, Version 2.0. */
#include "sql/engine/cmd/ob_ai_column_retry_utils.h"

namespace oceanbase
{
namespace sql
{
namespace ai_retry_detail
{
bool identifier_char(unsigned char ch)
{
  return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z')
      || (ch >= '0' && ch <= '9') || ch == '_' || ch == '$' || ch >= 128;
}

bool whitespace(unsigned char ch)
{
  return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' || ch == '\f' || ch == '\v';
}

bool is_status(const std::string &input, size_t begin, size_t end)
{
  static const char word[] = "status";
  bool matches = end - begin == sizeof(word) - 1;
  for (size_t i = 0; matches && i < sizeof(word) - 1; ++i) {
    unsigned char ch = static_cast<unsigned char>(input[begin + i]);
    if (ch >= 'A' && ch <= 'Z') {
      ch = static_cast<unsigned char>(ch - 'A' + 'a');
    }
    matches = ch == static_cast<unsigned char>(word[i]);
  }
  return matches;
}

size_t next_token(const std::string &input, size_t pos)
{
  while (pos < input.size()) {
    if (whitespace(static_cast<unsigned char>(input[pos]))) {
      ++pos;
    } else if (input[pos] == '/' && pos + 1 < input.size() && input[pos + 1] == '*') {
      const size_t end = input.find("*/", pos + 2);
      pos = end == std::string::npos ? input.size() : end + 2;
    } else if (input[pos] == '#' || (input[pos] == '-' && pos + 2 < input.size()
                                   && input[pos + 1] == '-' && whitespace(input[pos + 2]))) {
      const size_t end = input.find('\n', pos);
      pos = end == std::string::npos ? input.size() : end + 1;
    } else {
      break;
    }
  }
  return pos;
}
}

bool rewrite_ai_retry_status(const std::string &predicate,
                             const std::string &state_column,
                             bool no_backslash_escapes,
                             std::string &rewritten)
{
  if (predicate.find('\0') != std::string::npos || state_column.empty()
      || state_column.find('\0') != std::string::npos) {
    return false;
  }
  std::string quoted_column("`");
  for (char ch : state_column) {
    quoted_column += ch;
    if (ch == '`') {
      quoted_column += '`';
    }
  }
  quoted_column += '`';
  std::string result;
  result.reserve(predicate.size());
  size_t pos = 0;
  char previous_token = '\0';
  while (pos < predicate.size()) {
    const size_t begin = pos;
    const char ch = predicate[pos];
    if (ch == '\'' || ch == '"' || ch == '`') {
      const char quote = ch;
      bool closed = false;
      ++pos;
      while (pos < predicate.size() && !closed) {
        if (predicate[pos] == '\\' && quote != '`' && !no_backslash_escapes) {
          if (pos + 1 >= predicate.size()) {
            return false;
          }
          pos += 2;
        } else if (predicate[pos] == quote) {
          ++pos;
          if (pos < predicate.size() && predicate[pos] == quote) {
            ++pos;
          } else {
            closed = true;
          }
        } else {
          ++pos;
        }
      }
      if (!closed) {
        return false;
      }
      result.append(predicate, begin, pos - begin);
      previous_token = quote;
    } else if (ch == '#' || (ch == '-' && pos + 2 < predicate.size()
                            && predicate[pos + 1] == '-'
                            && ai_retry_detail::whitespace(predicate[pos + 2]))) {
      while (pos < predicate.size() && predicate[pos] != '\n') {
        ++pos;
      }
      result.append(predicate, begin, pos - begin);
    } else if (ch == '/' && pos + 1 < predicate.size() && predicate[pos + 1] == '*') {
      const size_t end = predicate.find("*/", pos + 2);
      // Executable comments can contain SQL tokens: a plain rewrite must not
      // reinterpret these as inert text or let an untracked status through.
      if (end == std::string::npos
          || (pos + 2 < predicate.size() && predicate[pos + 2] == '!')) {
        return false;
      }
      pos = end + 2;
      result.append(predicate, begin, pos - begin);
    } else if (ai_retry_detail::identifier_char(static_cast<unsigned char>(ch))) {
      do {
        ++pos;
      } while (pos < predicate.size()
               && ai_retry_detail::identifier_char(static_cast<unsigned char>(predicate[pos])));
      const size_t next = ai_retry_detail::next_token(predicate, pos);
      if (previous_token != '.' && previous_token != '@'
          && (next == predicate.size() || predicate[next] != '.')
          && ai_retry_detail::is_status(predicate, begin, pos)) {
        result += quoted_column;
      } else {
        result.append(predicate, begin, pos - begin);
      }
      previous_token = 'i';
    } else {
      result += ch;
      if (!ai_retry_detail::whitespace(static_cast<unsigned char>(ch))) {
        previous_token = ch;
      }
      ++pos;
    }
  }
  rewritten.swap(result);
  return true;
}
}
}
