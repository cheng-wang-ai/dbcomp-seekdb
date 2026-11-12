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

#ifndef _OCEANBASE_STORAGE_FTS_DICT_OB_FT_DICT_H_
#define _OCEANBASE_STORAGE_FTS_DICT_OB_FT_DICT_H_

#include "lib/ob_errno.h"
#include "lib/string/ob_string.h"
#include "storage/fts/dict/ob_ft_dict_def.h"

namespace oceanbase
{
namespace storage
{
struct ObFTDAT;

// Optional per-document memo of immutable DAT character-code resolutions.
// It owns only packed character bytes plus DAT identity; it never retains a
// source-text pointer.  Unset valid-mask bits mean the slot is unreadable, so
// constructing/resetting the memo does not clear the 768-byte slot array.
class FTCharCodeMemo final
{
public:
  static constexpr int32_t SLOT_COUNT = 32;

  FTCharCodeMemo() : valid_mask_(0) {}
  ~FTCharCodeMemo() = default;

  bool find(const ObFTDAT *identity,
            const uint64_t key,
            int &lookup_ret,
            ObFTWordCode &code) const
  {
    bool found = false;
    if (nullptr != identity && 0 != key) {
      const int32_t slot_idx = slot_index(key, identity);
      if (0 != (valid_mask_ & (1U << slot_idx))) {
        const Slot &slot = slots_[slot_idx];
        found = slot.key_ == key && slot.identity_ == identity;
        if (found) {
          lookup_ret = slot.lookup_ret_;
          code = slot.code_;
        }
      }
    }
    return found;
  }

  void cache(const ObFTDAT *identity,
             const uint64_t key,
             const int lookup_ret,
             const ObFTWordCode code)
  {
    if (nullptr != identity
        && (OB_SUCCESS == lookup_ret || OB_ENTRY_NOT_EXIST == lookup_ret)
        && 0 != key) {
      const int32_t slot_idx = slot_index(key, identity);
      Slot &slot = slots_[slot_idx];
      slot.key_ = key;
      slot.identity_ = identity;
      slot.lookup_ret_ = lookup_ret;
      slot.code_ = code;
      valid_mask_ |= (1U << slot_idx);
    }
  }

  void reset() { valid_mask_ = 0; }

  static uint64_t packed_key(const ObString &word)
  {
    uint64_t key = 0;
    (void)make_key(word, key);
    return key;
  }

private:
  struct Slot
  {
    uint64_t key_;
    const ObFTDAT *identity_;
    int32_t lookup_ret_;
    ObFTWordCode code_;
  };

  static bool make_key(const ObString &word, uint64_t &key)
  {
    bool ok = nullptr != word.ptr() && word.length() > 0 && word.length() <= 4;
    if (ok) {
      uint32_t packed = 0;
      for (int32_t i = 0; i < word.length(); ++i) {
        packed |= static_cast<uint32_t>(static_cast<uint8_t>(word.ptr()[i])) << (8 * i);
      }
      key = (static_cast<uint64_t>(word.length()) << 32) | packed;
    }
    return ok;
  }

  static int32_t slot_index(const uint64_t key, const ObFTDAT *identity)
  {
    uint64_t hash = key
        ^ (static_cast<uint64_t>(reinterpret_cast<uintptr_t>(identity)) >> 3);
    hash ^= hash >> 33;
    hash *= 0xff51afd7ed558ccdULL;
    hash ^= hash >> 33;
    return static_cast<int32_t>(hash & (SLOT_COUNT - 1));
  }

  Slot slots_[SLOT_COUNT];
  uint32_t valid_mask_;

  FTCharCodeMemo(const FTCharCodeMemo &) = delete;
  FTCharCodeMemo &operator=(const FTCharCodeMemo &) = delete;
};

class FTSingleWordQuery final
{
public:
  static constexpr int32_t RESOLUTION_CACHE_CAPACITY = 4;

  explicit FTSingleWordQuery(const ObString &word, FTCharCodeMemo *memo = nullptr)
      : word_(word), memo_(memo),
        memo_key_(nullptr == memo ? 0 : FTCharCodeMemo::packed_key(word)),
        hash_(0), hash_ready_(false), resolution_count_(0)
  {
  }

  const ObString &word() const { return word_; }

  uint64_t hash(const ObString &normalized_word) const
  {
    if (!hash_ready_) {
      hash_ = normalized_word.hash();
      hash_ready_ = true;
    }
    return hash_;
  }

  bool find_resolution(const ObFTDAT *identity, int &lookup_ret, ObFTWordCode &code) const
  {
    bool found = find_local_resolution(identity, lookup_ret, code);
    if (!found && nullptr != memo_) {
      int memo_ret = OB_SUCCESS;
      ObFTWordCode memo_code = 0;
      if (memo_->find(identity, memo_key_, memo_ret, memo_code)) {
        // Seed the hot per-query cache so active prefixes stay fast, but do not
        // reinsert into the memo on a hit.
        cache_local_resolution(identity, memo_ret, memo_code);
        lookup_ret = memo_ret;
        code = memo_code;
        found = true;
      }
    }
    return found;
  }

  void cache_resolution(const ObFTDAT *identity,
                        const int lookup_ret,
                        const ObFTWordCode code) const
  {
    cache_local_resolution(identity, lookup_ret, code);
    if (nullptr != memo_
        && (OB_SUCCESS == lookup_ret || OB_ENTRY_NOT_EXIST == lookup_ret)) {
      memo_->cache(identity, memo_key_, lookup_ret, code);
    }
  }

private:
  bool find_local_resolution(const ObFTDAT *identity,
                             int &lookup_ret,
                             ObFTWordCode &code) const
  {
    bool found = false;
    for (int32_t i = 0; !found && i < resolution_count_; ++i) {
      if (resolutions_[i].identity_ == identity) {
        lookup_ret = resolutions_[i].lookup_ret_;
        code = resolutions_[i].code_;
        found = true;
      }
    }
    return found;
  }

  void cache_local_resolution(const ObFTDAT *identity,
                              const int lookup_ret,
                              const ObFTWordCode code) const
  {
    if (resolution_count_ < RESOLUTION_CACHE_CAPACITY
        && (OB_SUCCESS == lookup_ret || OB_ENTRY_NOT_EXIST == lookup_ret)) {
      resolutions_[resolution_count_].identity_ = identity;
      resolutions_[resolution_count_].lookup_ret_ = lookup_ret;
      resolutions_[resolution_count_].code_ = code;
      ++resolution_count_;
    }
  }

  struct Resolution final
  {
    const ObFTDAT *identity_;
    int lookup_ret_;
    ObFTWordCode code_;
  };

  ObString word_;
  FTCharCodeMemo *memo_;
  uint64_t memo_key_;
  mutable uint64_t hash_;
  mutable bool hash_ready_;
  mutable int32_t resolution_count_;
  mutable Resolution resolutions_[RESOLUTION_CACHE_CAPACITY];
};

/**
 * @class ObDATrieHit
 * @brief Record the matching path in a Double-Array-Trie and some info.
 *
 * @desc:
 * - It goes word by word;
 * - Word means a single character in a language;
 */
class ObIFTDict;
class ObDATrieHit final
{
public:
  ObDATrieHit(const ObIFTDict *dict, const int64_t start_pos)
      : dict_(dict), char_cnt_(0), start_pos_(start_pos), end_pos_(start_pos_), base_idx_(0),
        current_check_(0), is_match_(false), is_prefix_(false)
  {
  }

  bool is_match() const { return is_match_; }

  bool is_prefix() const { return is_prefix_; }

  bool is_unmatch() const
  {
    bool unmatch = (!is_match_) && (!is_prefix_);
    return unmatch;
  }

  void set_unmatch()
  {
    is_match_ = false;
    is_prefix_ = false;
  }

  void set_match() { is_match_ = true; }

  void set_prefix() { is_prefix_ = true; }

  ObDATrieHit &operator=(const ObDATrieHit &other)
  {
    char_cnt_ = other.char_cnt_;
    start_pos_ = other.start_pos_;
    end_pos_ = other.end_pos_;
    base_idx_ = other.base_idx_;
    current_check_ = other.current_check_;
    is_match_ = other.is_match_;
    is_prefix_ = other.is_prefix_;
    return *this;
  }

  bool operator==(const ObDATrieHit &other) const
  {
    return start_pos_ == other.start_pos_ && end_pos_ == other.end_pos_
           && base_idx_ == other.base_idx_ && current_check_ == other.current_check_;
  }

public:
  const ObIFTDict *dict_;
  // Character count already matched.
  int64_t char_cnt_;

  // The start position in original text.
  int64_t start_pos_;

  // The end position in original text already matched.
  int64_t end_pos_;

  // The base index in Double-Array-Trie.
  uint32_t base_idx_;

  // The current check index in Double-Array-Trie.
  uint32_t current_check_;

  // Status of matching.
  bool is_match_;  // full match
  bool is_prefix_; // prefix match
};

/**
 * @class ObIFTDict
 * @brief Dict interface
 */
class ObIFTDict
{
public:
  ObIFTDict() = default;
  virtual ~ObIFTDict() = default;

  virtual int init() = 0;

  // Match words in dict.
  virtual int match(const ObString &words, bool &is_match) const = 0;

  // Match single word.
  virtual int match(const ObString &single_word, ObDATrieHit &hit) const = 0;

  virtual int match(const FTSingleWordQuery &query, ObDATrieHit &hit) const
  {
    return match(query.word(), hit);
  }

  // Match single word with hit.
  virtual int match_with_hit(const ObString &single_word,
                             const ObDATrieHit &last_hit,
                             ObDATrieHit &hit) const = 0;

  virtual int match_with_hit(const FTSingleWordQuery &query,
                             const ObDATrieHit &last_hit,
                             ObDATrieHit &hit) const
  {
    return match_with_hit(query.word(), last_hit, hit);
  }
};

} // namespace storage
} // namespace oceanbase

#endif // _OCEANBASE_STORAGE_FTS_DICT_OB_FT_DICT_H_
