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

#include "storage/fts/ob_beng_ft_parser.h"
#include "data_plane/fts/ob_fts_struct.h"
#include "lib/charset/ob_charset.h"

using namespace oceanbase::common;

namespace oceanbase
{
namespace storage
{

namespace
{

// The gate is deliberately pointer-exact: no collation name, id range, or
// properties are accepted. Only these canonical charset objects may enter the
// ASCII path. All other pointers keep the original analyzer fallback.
bool is_ascii_candidate(const ObCharsetInfo *cs, const ObDatum &doc)
{
  const ObCharsetInfo *const general_ci =
      ObCharset::get_charset(CS_TYPE_UTF8MB4_GENERAL_CI);
  const ObCharsetInfo *const bin =
      ObCharset::get_charset(CS_TYPE_UTF8MB4_BIN);
  bool candidate = nullptr != cs
      && (cs == general_ci || cs == bin)
      && nullptr != doc.ptr_
      && 0 < doc.len_;
  for (int64_t i = 0; candidate && i < doc.len_; ++i) {
    candidate = static_cast<unsigned char>(doc.ptr_[i]) < 0x80;
  }
  return candidate;
}

// Byte-for-byte counterpart of ObTextWhitespaceTokenizer::found_delimiter().
bool is_delimiter(const ObCharsetInfo *cs, const char c)
{
  return ob_isspace(cs, c) || ob_iscntrl(cs, c) || ob_ispunct(cs, c);
}

} // anonymous namespace

int ObBEngFTParser::get_next_token(
    const char *&word,
    int64_t &word_len,
    int64_t &char_len,
    int64_t &word_freq)
{
  int ret = OB_SUCCESS;
  ObDatum token;
  int64_t token_freq = 0;
  word = nullptr;
  word_len = 0;
  char_len = 0;
  word_freq = 0;
  if (OB_UNLIKELY(!is_inited_)) {
    ret = OB_NOT_INIT;
  } else if (OB_UNLIKELY(ascii_mode_)) {
    ret = get_next_ascii_token(word, word_len, char_len, word_freq);
  } else if (OB_ISNULL(token_stream_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(token_stream_->get_next(token, token_freq))) {
    if (OB_ITER_END != ret) {
    }
  } else if (OB_ISNULL(token.ptr_) || OB_UNLIKELY(0 >= token.len_ || 0 >= token_freq)) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    word = token.ptr_;
    word_len = token.len_;
    char_len = token.len_;
    word_freq = token_freq;
    LOG_DEBUG("succeed to add word", K(ObString(word_len, word)), K(word_freq));
  }
  return ret;
}

// Source-equivalent fusion of the only two pipeline stages that are live for
// this parser: ObTextWhitespaceTokenizer (delimiter scan) and
// ObBasicEnglishNormalizer (alnum trim/skip and tolower into allocator_).
// filter_stopword_ and need_grouping_ are false, so no other stage can run.
int ObBEngFTParser::get_next_ascii_token(
    const char *&word,
    int64_t &word_len,
    int64_t &char_len,
    int64_t &word_freq)
{
  int ret = OB_SUCCESS;
  const char *const doc = doc_.ptr_;
  const ObCharsetInfo *const cs = analysis_ctx_.cs_;
  const uint32_t doc_len = static_cast<uint32_t>(doc_.len_);
  bool found_alnum = false;
  uint32_t norm_token_begin = 0;
  uint32_t norm_token_len = 0;
  if (OB_ISNULL(doc) || OB_ISNULL(cs)) {
    ret = OB_ERR_UNEXPECTED;
  }
  while (OB_SUCC(ret) && !found_alnum) {
    // ObTextWhitespaceTokenizer: move past delimiters.
    while (ascii_pos_ < doc_len && is_delimiter(cs, doc[ascii_pos_])) {
      ++ascii_pos_;
    }
    if (ascii_pos_ >= doc_len) {
      ret = OB_ITER_END;
    } else {
      // ObTextWhitespaceTokenizer: consume one raw non-delimiter token.
      const uint32_t raw_token_begin = ascii_pos_;
      while (ascii_pos_ < doc_len && !is_delimiter(cs, doc[ascii_pos_])) {
        ++ascii_pos_;
      }
      const uint32_t raw_token_len = ascii_pos_ - raw_token_begin;
      uint32_t first_alnum_pos = 0;
      uint32_t last_alnum_pos = 0 == raw_token_len ? 0 : raw_token_len - 1;
      // Mirror ObBasicEnglishNormalizer exactly, including its two scans and
      // the skip of a raw token that contains no alnum byte.
      for (uint32_t i = 0; i < raw_token_len; ++i) {
        if (ob_isalnum(cs, doc[raw_token_begin + i])) {
          first_alnum_pos = i;
          found_alnum = true;
          break;
        }
      }
      for (int32_t i = raw_token_len - 1;
           0 <= i && i < raw_token_len && i >= first_alnum_pos;
           --i) {
        if (ob_isalnum(cs, doc[raw_token_begin + i])) {
          last_alnum_pos = static_cast<uint32_t>(i);
          found_alnum = true;
          break;
        }
      }
      if (!found_alnum) {
        // The normalizer silently advances to the next whitespace token.
      } else if (OB_UNLIKELY(last_alnum_pos < first_alnum_pos)) {
        ret = OB_ERR_UNEXPECTED;
      } else {
        norm_token_begin = raw_token_begin + first_alnum_pos;
        norm_token_len = last_alnum_pos - first_alnum_pos + 1;
      }
    }
  }

  if (OB_SUCC(ret)) {
    if (OB_UNLIKELY(!found_alnum)) {
      ret = OB_ERR_UNEXPECTED;
    } else {
      char *lower_buf = static_cast<char *>(allocator_.alloc(norm_token_len));
      if (OB_ISNULL(lower_buf)) {
        ret = OB_ALLOCATE_MEMORY_FAILED;
      } else {
        for (uint32_t i = 0; i < norm_token_len; ++i) {
          const char c = doc[norm_token_begin + i];
          lower_buf[i] = ('A' <= c && c <= 'Z')
              ? static_cast<char>(c - 'A' + 'a') : c;
        }
        word = lower_buf;
        word_len = static_cast<int64_t>(norm_token_len);
        char_len = static_cast<int64_t>(norm_token_len);
        word_freq = 1;
        LOG_DEBUG("succeed to add ascii word", K(ObString(word_len, word)), K(word_freq));
      }
    }
  }
  return ret;
}

int ObBEngFTParser::init(ObFTParserParam *param)
{
  int ret = OB_SUCCESS;
  if (OB_UNLIKELY(is_inited_)) {
    ret = OB_INIT_TWICE;
  } else if (OB_ISNULL(param) || OB_UNLIKELY(!param->is_valid())) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_UNLIKELY(UINT32_MAX < param->ft_length_)) {
    ret = OB_NOT_SUPPORTED;
  } else {
    doc_.set_string(param->fulltext_, param->ft_length_);
    analysis_ctx_.cs_ = param->cs_;
    analysis_ctx_.filter_stopword_ = false;
    analysis_ctx_.need_grouping_ = false;
    analysis_ctx_.normalizer_output_allocator_ = &allocator_;
    if (is_ascii_candidate(param->cs_, doc_)) {
      ascii_mode_ = true;
      ascii_pos_ = 0;
      is_inited_ = true;
    } else if (OB_FAIL(english_analyzer_.init(analysis_ctx_, *param->allocator_))) {
    } else if (OB_FAIL(segment(doc_, token_stream_))) {
    } else if (OB_ISNULL(token_stream_)) {
      ret = OB_ERR_UNEXPECTED;
    } else {
      is_inited_ = true;
    }
  }
  if (OB_FAIL(ret) && OB_UNLIKELY(!is_inited_)) {
    reset();
  }
  return ret;
}

int ObBEngFTParser::segment(
    const common::ObDatum &doc,
    share::ObITokenStream *&token_stream)
{
  int ret = OB_SUCCESS;
  if (OB_ISNULL(doc.ptr_) || OB_UNLIKELY(0 >= doc.len_)) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_UNLIKELY(UINT32_MAX < doc.len_)) {
    ret = OB_NOT_SUPPORTED;
  } else if (OB_FAIL(english_analyzer_.analyze(doc, token_stream))) {
  }
  return ret;
}

void ObBEngFTParser::reset()
{
  analysis_ctx_.reset();
  english_analyzer_.reset();
  doc_.reset();
  token_stream_ = nullptr;
  ascii_mode_ = false;
  ascii_pos_ = 0;
  is_inited_ = false;
}

ObBasicEnglishFTParserDesc::ObBasicEnglishFTParserDesc() {}

int ObBasicEnglishFTParserDesc::segment(
    ObFTParserParam *param,
    ObITokenIterator *&iter) const
{
  int ret = OB_SUCCESS;
  ObBEngFTParser *parser = nullptr;
  if (OB_ISNULL(param) || OB_ISNULL(param->fulltext_) || OB_UNLIKELY(!param->is_valid())) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_ISNULL(parser = OB_NEWx(ObBEngFTParser, param->allocator_, *(param->allocator_)))) {
    ret = OB_ALLOCATE_MEMORY_FAILED;
  } else if (OB_FAIL(parser->init(param))) {
  } else {
    iter = parser;
  }

  if (OB_FAIL(ret)) {
    OB_DELETEx(ObBEngFTParser, param->allocator_, parser);
  }

  return ret;
}

void ObBasicEnglishFTParserDesc::free_token_iter(
    ObFTParserParam *param,
    ObITokenIterator *&iter) const
{
  if (OB_NOT_NULL(iter)) {
    abort_unless(nullptr != param);
    abort_unless(nullptr != param->allocator_);
    iter->~ObITokenIterator();
    param->allocator_->free(iter);
  }
}

int ObBasicEnglishFTParserDesc::get_add_word_flag(ObAddWordFlag &flag) const
{
  int ret = OB_SUCCESS;
  flag.set_min_max_word();
  flag.set_stop_word();
  flag.set_groupby_word();
  return ret;
}

} // end namespace storage
} // end namespace oceanbase
