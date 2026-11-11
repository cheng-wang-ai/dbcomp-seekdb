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

#ifndef OB_FTS_STRUCT_H_
#define OB_FTS_STRUCT_H_

#include "lib/charset/ob_charset.h"
#include "lib/hash/ob_hashmap.h"
#include "object/ob_object.h"
#include "share/datum/ob_datum_funcs.h"

namespace oceanbase
{
namespace storage
{

class ObFTWord final
{
public:
  ObFTWord() : word_(), meta_() {}
  ObFTWord(const int64_t length, const char *ptr, const ObObjMeta &meta) : meta_(meta)
  {
    word_.set_string(ptr, length);
  }
  ~ObFTWord() = default;

  OB_INLINE const ObDatum &get_word() const { return word_; }
  OB_INLINE ObCollationType get_collation_type() const { return meta_.get_collation_type(); }
  OB_INLINE bool empty() const { return word_.get_string().empty(); }
  int hash(uint64_t &hash_val) const;
  bool operator==(const ObFTWord &other) const;
  OB_INLINE bool operator !=(const ObFTWord &other) const { return !(other == *this); }

  TO_STRING_KV(K_(meta), K_(word));

private:
  ObDatum word_;
  ObObjMeta meta_;
};

// All current owners are call-local; never share this map across threads.
namespace fts_token_map {
template <class T>
class NodeAllocator
{
public:
  NodeAllocator() : external_(nullptr), attr_(common::ObMemAttr("FTWordMap"))
  {
    default_.set_attr(attr_);
  }
  void set_allocator(common::ObIAllocator *a) { external_ = a; }
  void set_attr(const common::ObMemAttr &a) { attr_ = a; default_.set_attr(a); }
  void set_label(const lib::ObLabel &l) { attr_.label_ = l; default_.set_label(l); }
  template <class... A>
  T *alloc(A&... a)
  {
    if (nullptr == external_) {
      return default_.alloc(a...);
    }
    void *p = external_->alloc(static_cast<int64_t>(sizeof(T)), attr_);
    return nullptr == p ? nullptr : new (p) T(a...);
  }
  void free(T *p)
  {
    if (nullptr == external_) {
      default_.free(p);
    } else if (nullptr != p) {
      p->~T();
    }
  }
  int reserve(const int64_t n) { return nullptr == external_ ? default_.reserve(n) : OB_SUCCESS; }
  void set_leak_check(const bool c) { default_.set_leak_check(c); }
private:
  common::hash::SimpleAllocer<T> default_;
  common::ObIAllocator *external_;
  common::ObMemAttr attr_;
};

class BucketAllocator
{
public:
  BucketAllocator() : BucketAllocator("FTWordMap") {}
  explicit BucketAllocator(const lib::ObLabel &label)
    : default_(label), external_(nullptr), attr_(common::ObMemAttr(label)) {}
  void set_allocator(common::ObIAllocator *a) { external_ = a; }
  void set_attr(const common::ObMemAttr &a) { attr_ = a; default_.set_attr(a); }
  void set_label(const lib::ObLabel &l) { attr_.label_ = l; default_.set_label(l); }
  void *alloc(const int64_t n)
  {
    return nullptr == external_ ? default_.alloc(n) : external_->alloc(n, attr_);
  }
  void *alloc(const int64_t n, const common::ObMemAttr &a)
  {
    return nullptr == external_ ? default_.alloc(n) : external_->alloc(n, a);
  }
  void free(void *p) { if (nullptr == external_) { default_.free(p); } }
private:
  common::ObMalloc default_;
  common::ObIAllocator *external_;
  common::ObMemAttr attr_;
};
} // namespace fts_token_map

typedef common::hash::HashMapTypes<ObFTWord, int64_t>::AllocType ObFTWordMapAllocType;
typedef fts_token_map::NodeAllocator<ObFTWordMapAllocType> ObFTWordMapNodeAllocator;
typedef fts_token_map::BucketAllocator ObFTWordMapBucketAllocator;
typedef common::hash::ObHashMap<
    ObFTWord, int64_t,
    common::hash::NoPthreadDefendMode,
    common::hash::hash_func<ObFTWord>,
    common::hash::equal_to<ObFTWord>,
    ObFTWordMapNodeAllocator,
    common::hash::NormalPointer,
    ObFTWordMapBucketAllocator>
  ObFTWordMap;

class ObAddWordFlag final
{
private:
  static const uint64_t AWF_NONE         = 0;
  static const uint64_t AWF_MIN_MAX_WORD = 1 << 0; // filter words that are less than a minimum or greater
                                                   // than a maximum word length.
  static const uint64_t AWF_STOPWORD     = 1 << 1; // filter by sotp word table.
  static const uint64_t AWF_CASEDOWN     = 1 << 2; // convert characters from uppercase to lowercase.
  static const uint64_t AWF_GROUPBY_WORD = 1 << 3; // distinct and word aggregation
public:
  ObAddWordFlag() : flag_(AWF_NONE) {}
  ~ObAddWordFlag() = default;
public:
  void set_flag(const uint64_t flag) { flag_ |= flag; }
private:
  void clear_flag(const uint64_t flag) { flag_ &= ~flag; }
  bool has_flag(const uint64 flag) const { return (flag_ & flag) == flag; }
public:
  void set_min_max_word() { set_flag(AWF_MIN_MAX_WORD); }
  void set_stop_word() { set_flag(AWF_STOPWORD); }
  void set_casedown() { set_flag(AWF_CASEDOWN); }
  void set_groupby_word() { set_flag(AWF_GROUPBY_WORD); }
  void clear() { flag_ = AWF_NONE; }
  void clear_min_max_word() { clear_flag(AWF_MIN_MAX_WORD); }
  void clear_stop_word() { clear_flag(AWF_STOPWORD); }
  void clear_casedown() { clear_flag(AWF_CASEDOWN); }
  void clear_groupby_word() { clear_flag(AWF_GROUPBY_WORD); }
  bool min_max_word() const { return has_flag(AWF_MIN_MAX_WORD); }
  bool stopword() const { return has_flag(AWF_STOPWORD); }
  bool casedown() const { return has_flag(AWF_CASEDOWN); }
  bool groupby_word() const { return has_flag(AWF_GROUPBY_WORD); }
  TO_STRING_KV(K_(flag));
private:
  uint64_t flag_;
};

} // end namespace storage
} // end namespace oceanbase

#endif// OB_FTS_STRUCT_H_
