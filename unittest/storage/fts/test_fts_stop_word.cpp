/*
 * Copyright (c) 2026 OceanBase.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

#include "lib/ob_errno.h"
#include "object/ob_object.h"
#include "storage/fts/ob_fts_stop_word.h"

#include <cassert>
#include <cstring>

namespace oceanbase
{
namespace storage
{
namespace
{

ObObjMeta varchar_meta(const ObCollationType collation)
{
  ObObjMeta meta;
  meta.set_varchar();
  meta.set_collation_type(collation);
  return meta;
}

void expect_stopword(ObStopWordChecker &checker,
                     const char *text,
                     const ObCollationType collation,
                     const bool expected)
{
  const ObFTWord word(std::strlen(text), text, varchar_meta(collation));
  bool is_stopword = !expected;
  assert(OB_SUCCESS == checker.check_stopword(word, is_stopword));
  assert(expected == is_stopword);
}

void test_same_charset_collations_preserve_semantics()
{
  ObStopWordChecker checker;
  assert(OB_SUCCESS == checker.init());

  expect_stopword(checker, "the", CS_TYPE_UTF8MB4_GENERAL_CI, true);
  expect_stopword(checker, "THE", CS_TYPE_UTF8MB4_BIN, true);
  expect_stopword(checker, "oceanbase", CS_TYPE_UTF8MB4_BIN, false);
  expect_stopword(checker, "\xE6\x95\xB0\xE6\x8D\xAE\xE5\xBA\x93", CS_TYPE_UTF8MB4_BIN, false);
  expect_stopword(checker, "the", CS_TYPE_LATIN1_SWEDISH_CI, true);
}

void test_errors_remain_stable()
{
  ObStopWordChecker checker;
  const ObFTWord word(3, "the", varchar_meta(CS_TYPE_UTF8MB4_BIN));
  const ObFTWord empty;
  bool is_stopword = false;

  assert(OB_NOT_INIT == checker.check_stopword(word, is_stopword));
  assert(OB_SUCCESS == checker.init());
  assert(OB_INVALID_ARGUMENT == checker.check_stopword(empty, is_stopword));
}

} // namespace
} // namespace storage
} // namespace oceanbase

int main()
{
  oceanbase::storage::test_same_charset_collations_preserve_semantics();
  oceanbase::storage::test_errors_remain_stable();
  return 0;
}
