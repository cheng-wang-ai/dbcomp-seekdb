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
  return 0;
}
