/*
 * Copyright (c) 2025 OceanBase.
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

#define USING_LOG_PREFIX STORAGE_FTS

#include "storage/fts/ik/ob_ik_cjk_processor.h"

#include "lib/ob_errno.h"
#include "lib/oblog/ob_log_module.h"
#include "lib/utility/ob_macro_utils.h"
#include "storage/fts/dict/ob_ft_dict.h"
#include "storage/fts/ik/ob_ik_char_util.h"
#include "storage/fts/ik/ob_ik_token.h"

namespace oceanbase
{
namespace storage
{
int ObIKCJKProcessor::shrink_active_hits(const int64_t keep_count)
{
  int ret = OB_SUCCESS;
  while (OB_SUCC(ret) && hits_.count() > keep_count) {
    ret = hits_.remove(hits_.count() - 1);
  }
  return ret;
}

int ObIKCJKProcessor::do_process(TokenizeContext &ctx,
                                 const char *ch,
                                 const uint8_t char_len,
                                 const ObFTCharUtil::CharType type)
{
  int ret = OB_SUCCESS;

  if (ObFTCharUtil::CharType::USELESS != type) {
    FTSingleWordQuery query({char_len, ch},
                            enable_char_code_memo_ ? &char_code_memo_ : nullptr);
    const int64_t active_count = hits_.count();
    int64_t write_count = 0;
    // handle previous hits_ first and then check from this char
    for (int64_t read = 0; OB_SUCC(ret) && read < active_count; ++read) {
      ObDATrieHit &hit = hits_.at(read).hit_;
      bool keep = true;
      if (OB_FAIL(dict_main_.match_with_hit(query, hit, hit))) {
      } else if (hit.is_match()) {
        if (OB_FAIL(ctx.add_token(ctx.fulltext(),
                                  hit.start_pos_,
                                  hit.end_pos_ - hit.start_pos_,
                                  hit.char_cnt_,
                                  ObIKTokenType::IK_CHINESE_TOKEN))) {
        } else if (hit.is_prefix()) {
          // match will record the start_cursor
        }
      } else if (hit.is_prefix()) {
        // nothing
      } else if (hit.is_unmatch()) {
        keep = false;
      } else {
        ret = OB_UNEXPECT_INTERNAL_ERROR;
      }
      if (OB_SUCC(ret) && keep) {
        if (write_count != read) {
          hits_.at(write_count) = hits_.at(read);
        }
        ++write_count;
      }
    }
    if (OB_SUCC(ret)) {
      if (OB_FAIL(shrink_active_hits(write_count))) {
      }
    }
    if (OB_SUCC(ret)) {
      // Start from this char
      // find range of dict
      ObDATrieHit hit(&dict_main_, ctx.get_cursor());
      if (OB_FAIL(dict_main_.match(query, hit))) {
      } else if (hit.is_match()) {
        // output token
        hits_.push_back(ActiveHit(hit));
        ctx.add_token(ctx.fulltext(),
                      ctx.get_cursor(),
                      char_len,
                      1,
                      ObIKTokenType::IK_CHINESE_TOKEN);
      } else if (hit.is_prefix()) {
        hits_.push_back(ActiveHit(hit));
      } else {
        // ignore mismatch
      }
    }
  } else {
    // stop previous match
    hits_.reuse();
  }

  if (OB_SUCC(ret)) {
    if (ctx.is_last()) {
      hits_.reuse();
    }
  } else {
    hits_.reuse();
  }

  return ret;
}

} //  namespace storage
} //  namespace oceanbase
