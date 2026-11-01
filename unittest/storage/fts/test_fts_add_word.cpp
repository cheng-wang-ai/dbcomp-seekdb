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

#include "lib/allocator/page_arena.h"
#include "lib/ob_errno.h"
#include "object/ob_object.h"
#include "storage/fts/ob_fts_parser_property.h"
#include "storage/fts/ob_fts_stop_word.h"

#include <cassert>

using namespace oceanbase::common;
using namespace oceanbase::storage;

int main()
{
  ObArenaAllocator allocator(ObModIds::TEST);
  ObFTWordMap word_map;
  assert(OB_SUCCESS == word_map.create(17, "TestFTSGroup"));

  ObObjMeta meta;
  meta.set_varchar();
  meta.set_collation_type(CS_TYPE_UTF8MB4_BIN);

  ObFTParserProperty property;
  ObAddWordFlag flag;
  flag.set_groupby_word();
  ObAddWord add_word(property, meta, flag, allocator, word_map);

  assert(OB_SUCCESS == add_word.process_word("alpha", 5, 5, 7));
  int64_t count = 0;
  assert(OB_SUCCESS == word_map.get_refactored(ObFTWord(5, "alpha", meta), count));
  assert(1 == count);

  assert(OB_SUCCESS == add_word.process_word("alpha", 5, 5, 3));
  assert(OB_SUCCESS == word_map.get_refactored(ObFTWord(5, "alpha", meta), count));
  assert(4 == count);

  assert(OB_SUCCESS == add_word.process_word("beta", 4, 4, 5));
  assert(OB_SUCCESS == word_map.get_refactored(ObFTWord(4, "beta", meta), count));
  assert(1 == count);
  assert(15 == add_word.get_add_word_count());

  assert(OB_INVALID_ARGUMENT == add_word.process_word("beta", 4, 4, 0));
  assert(15 == add_word.get_add_word_count());

  // Collation-equivalent input keeps the latest spelling, even without casedown.
  ObFTWordMap ci_word_map;
  assert(OB_SUCCESS == ci_word_map.create(17, "TestFTSGroupCI"));
  meta.set_collation_type(CS_TYPE_UTF8MB4_GENERAL_CI);
  ObAddWord ci_add_word(property, meta, flag, allocator, ci_word_map);
  assert(OB_SUCCESS == ci_add_word.process_word("Alpha", 5, 5, 2));
  assert(OB_SUCCESS == ci_add_word.process_word("aLPHa", 5, 5, 3));
  assert(1 == ci_word_map.size());
  const auto latest = ci_word_map.begin();
  assert(ObString("aLPHa") == latest->first.get_word().get_string());
  assert(4 == latest->second);
  assert(5 == ci_add_word.get_add_word_count());

  // Casedown parser paths must detach accepted key bytes from parser input.
  ObFTWordMap normalized_word_map;
  assert(OB_SUCCESS == normalized_word_map.create(17, "TestFTSCasedown"));
  ObAddWordFlag normalized_flag;
  normalized_flag.set_casedown();
  normalized_flag.set_groupby_word();
  ObAddWord normalized_add_word(property, meta, normalized_flag, allocator, normalized_word_map);
  char parser_input[] = "MiXeD";
  assert(OB_SUCCESS == normalized_add_word.process_word(parser_input, 5, 5, 1));
  parser_input[0] = 'X';
  const auto normalized = normalized_word_map.begin();
  assert(normalized->first.get_word().get_string().ptr() != parser_input);
  assert(ObString("mixed") == normalized->first.get_word().get_string());
  return 0;
}
