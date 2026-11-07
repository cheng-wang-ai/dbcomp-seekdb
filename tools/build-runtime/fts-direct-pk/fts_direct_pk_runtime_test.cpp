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

#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "lib/allocator/page_arena.h"
#include "share/ob_i_lob_read_service.h"
#include "share/ob_lob_access_utils.h"
#include "share/schema/ob_column_schema.h"
#include "share/schema/ob_table_schema.h"
#include "sql/das/ob_das_ir_define.h"
#include "sql/das/iter/ob_das_func_data_iter.h"
#include "sql/das/iter/ob_das_iter_utils.h"
#include "sql/das/iter/ob_das_scan_iter.h"
#include "sql/das/iter/sparse_retrieval/ob_das_match_iter.h"
#include "sql/das/iter/sparse_retrieval/ob_das_text_retrieval_engine.h"
#include "sql/das/iter/ob_das_text_retrieval_merge_iter.h"
#include "storage/fts/ob_fts_doc_word_iterator.h"
#include "storage/retrieval/ob_sparse_daat_iter.h"

namespace oceanbase
{
namespace sql
{

class ObDASFuncDataIterTestPeer
{
public:
  static int prepare_domain_exprs(
      ObDASFuncDataIter &iter, ObExpr *first_expr, ObExpr *second_expr,
      ObDASIter **sources)
  {
    int ret = OB_SUCCESS;
    ObSEArray<std::pair<ObDocIdExt, int>, 4> first_keys;
    ObSEArray<std::pair<ObDocIdExt, int>, 4> second_keys;
    iter.iter_count_ = 2;
    iter.tr_merge_iters_ = sources;
    if (OB_FAIL(iter.domain_id_exprs_.push_back(first_expr))) {
    } else if (OB_FAIL(iter.domain_id_exprs_.push_back(second_expr))) {
    } else if (OB_FAIL(iter.child_doc_ids_.push_back(first_keys))) {
    } else if (OB_FAIL(iter.child_doc_ids_.push_back(second_keys))) {
    }
    return ret;
  }

  static const common::ObIArray<std::pair<ObDocIdExt, int>> &get_child_keys(
      const ObDASFuncDataIter &iter, const int64_t child_idx)
  {
    return iter.child_doc_ids_.at(child_idx);
  }

  static void pop_child_key(ObDASFuncDataIter &iter, const int64_t child_idx)
  {
    iter.child_doc_ids_.at(child_idx).pop_back();
  }

  static bool is_valid_doc_id_meta(const ObDatumMeta &meta)
  {
    return ObDASFuncDataIter::is_valid_doc_id_meta(meta);
  }

  static int sort_doc_ids(
      common::ObSEArray<std::pair<ObDocIdExt, int>, 4> &doc_ids,
      common::ObDatumCmpFuncType cmp_func,
      const common::ObDatumAccessContext *datum_access_ctx)
  {
    return ObDASFuncDataIter::sort_doc_ids(doc_ids, cmp_func, datum_access_ctx);
  }
};

class ObDASIterUtilsTestPeer
{
public:
  static int validate_ir_scan_function_lookup(
      const ObDASIRScanCtDef &ir_scan_ctdef,
      const ObDASFuncLookupCtDef &func_lookup_ctdef)
  {
    const ObDASScanCtDef *docid_lookup_ctdef = static_cast<const ObDASScanCtDef *>(
        func_lookup_ctdef.get_doc_id_lookup_scan_ctdef());
    const ObDASScanCtDef *main_lookup_ctdef = func_lookup_ctdef.has_main_table_lookup()
        ? static_cast<const ObDASScanCtDef *>(func_lookup_ctdef.get_main_lookup_scan_ctdef())
        : nullptr;
    return ObDASIterUtils::validate_function_lookup_rowkey_exprs(
        nullptr,
        ir_scan_ctdef.inv_scan_domain_id_col_,
        docid_lookup_ctdef->rowkey_exprs_,
        OB_ISNULL(main_lookup_ctdef) ? nullptr : &main_lookup_ctdef->rowkey_exprs_);
  }

  static int resolve_match_child(
      const ObDASBaseCtDef *child_ctdef,
      ObDASBaseRtDef *child_rtdef,
      const ObDASIRScanCtDef *&ir_scan_ctdef,
      const ObDASIRAuxLookupCtDef *&aux_lookup_ctdef,
      const ObDASSortCtDef *&sort_ctdef)
  {
    ObDASIRScanRtDef *ir_scan_rtdef = nullptr;
    ObDASIRAuxLookupRtDef *aux_lookup_rtdef = nullptr;
    ObDASSortRtDef *sort_rtdef = nullptr;
    return ObDASIterUtils::resolve_match_child_shape(
        child_ctdef, child_rtdef, ir_scan_ctdef, ir_scan_rtdef,
        aux_lookup_ctdef, aux_lookup_rtdef, sort_ctdef, sort_rtdef);
  }

  static int validate_match_exprs(
      const ObDASBaseCtDef *child_ctdef,
      const ObExpr *domain_id_expr,
      const ObExpr *relevance_expr,
      const ObExpr *canonical_domain_id_expr,
      const ObExpr *canonical_relevance_expr)
  {
    return ObDASIterUtils::validate_match_child_exprs(
        child_ctdef, domain_id_expr, relevance_expr,
        canonical_domain_id_expr, canonical_relevance_expr);
  }

  static int validate_match_expr_arrays(const ObDASIREsMatchCtDef &match_ctdef)
  {
    return ObDASIterUtils::validate_match_child_expr_arrays(&match_ctdef);
  }

  static int validate_match_score_exprs(const ObDASIREsScoreCtDef &match_score_ctdef)
  {
    return ObDASIterUtils::validate_match_score_exprs(&match_score_ctdef);
  }
};

class ObDASMatchIterTestPeer
{
public:
  static int init(ObDASMatchIter &iter, ObDASMatchIterParam &param)
  {
    return iter.init(param);
  }

  static int cache_one(
      ObDASMatchIter &iter,
      int64_t &count,
      const ObDatum &datum,
      const double relevance)
  {
    return iter.cache_result(count, datum, relevance);
  }

  static int project(ObDASMatchIter &iter, const int64_t count)
  {
    return iter.project_results(count);
  }

  static const ObDatum &buffered_id(const ObDASMatchIter &iter, const int64_t idx)
  {
    return iter.buffered_domain_ids_.at(idx).get_datum();
  }

  static int set_sources(ObDASMatchIter &iter,
                         ObDASTRMergeIter *first,
                         ObDASTRMergeIter *second)
  {
    int ret = OB_SUCCESS;
    iter.max_score_sources_.set_allocator(&iter.myself_allocator_);
    if (OB_FAIL(iter.max_score_sources_.init(2))) {
    } else if (OB_FAIL(iter.max_score_sources_.prepare_allocate(2))) {
    } else {
      iter.max_score_sources_[0] = first;
      iter.max_score_sources_[1] = second;
    }
    return ret;
  }

  static ObDASTRMergeIter *get_source(const ObDASMatchIter &iter, const int64_t idx)
  {
    return iter.get_max_score_source(idx);
  }
};

} // namespace sql
} // namespace oceanbase

namespace oceanbase
{
namespace storage
{

class ObSRDaaTIterTestPeer : public ObSRDaaTIterImpl
{
public:
  ~ObSRDaaTIterTestPeer() { reset(); }

  int cache_one(int64_t &count, const ObDatum &datum)
  {
    return cache_result(count, datum, 1.0);
  }

  int project(const int64_t count)
  {
    return project_results(count);
  }

  const ObDatum &buffered_id(const int64_t idx) const
  {
    return buffered_domain_ids_[idx].get_datum();
  }
};

} // namespace storage
} // namespace oceanbase

namespace oceanbase
{
namespace
{

using namespace common;
using namespace share;
using namespace share::schema;

void require(const bool condition, const char *message)
{
  if (!condition) {
    std::fprintf(stderr, "FAIL: %s\n", message);
    std::abort();
  }
}

// DAS iterators use arena allocation and explicit release, as create_das_iter
// does. Their base destructor calls a virtual release hook after derived
// destruction, so ordinary stack destruction is not their lifetime contract.
template <typename Iter>
class ScopedDASIter
{
public:
  ScopedDASIter() : allocator_("DASIterFixture"), iter_(OB_NEWx(Iter, &allocator_))
  {
    require(nullptr != iter_, "allocate DAS iterator fixture");
  }
  ~ScopedDASIter()
  {
    require(OB_SUCCESS == iter_->release(), "release DAS iterator fixture");
    allocator_.free(iter_);
  }
  Iter &get() { return *iter_; }
  ScopedDASIter(const ScopedDASIter &) = delete;
  ScopedDASIter &operator=(const ScopedDASIter &) = delete;
private:
  ObArenaAllocator allocator_;
  Iter *iter_;
};

class AbortLobReadService final : public ObILobReadService
{
public:
  int get_outrow_lob_full_data(
      ObLobTextIterCtx &, ObCollationType, bool, bool, ObIAllocator *) override
  {
    std::abort();
  }
  int get_delta_lob_full_data(
      ObLobTextIterCtx &, ObObjType, ObCollationType, ObLobLocatorV2 &,
      ObIAllocator *, ObString &) override
  {
    std::abort();
  }
  int get_outrow_prefix_data(
      ObLobTextIterCtx &, ObCollationType, bool, bool, ObIAllocator *, uint32_t) override
  {
    std::abort();
  }
  int get_first_block(
      ObLobTextIterCtx &, ObCollationType, bool, bool, ObIAllocator *, ObString &,
      ObTextStringIterState &) override
  {
    std::abort();
  }
  int get_next_block_inner(
      ObLobTextIterCtx &, ObCollationType, bool, bool, ObString &,
      ObTextStringIterState &) override
  {
    std::abort();
  }
  int get_outrow_char_len(
      ObLobTextIterCtx &, ObCollationType, ObIAllocator *, int64_t &) override
  {
    std::abort();
  }
  void free_lob_query_iter(ObLobTextIterCtx &) override
  {
    std::abort();
  }
};

class DummySparseDaaTDimIter final : public storage::ObISRDaaTDimIter
{
public:
  int get_next_row() override { return OB_ITER_END; }
  int get_curr_score(double &score) const override
  {
    score = 0;
    return OB_SUCCESS;
  }
  int get_curr_id(const ObDatum *&datum) const override
  {
    datum = nullptr;
    return OB_SUCCESS;
  }
};

class MergeIterTestPeer : public sql::ObDASTextRetrievalMergeIter
{
public:
  static int init_adapter(
      const ObDatumMeta &meta,
      sql::ObDocIdExt &default_doc_id,
      void (*&setter)(ObDatum &, const sql::ObDocIdExt &))
  {
    return init_doc_id_adapter(meta, default_doc_id, setter);
  }
};

ObDatumMeta make_meta(const ObObjType type, const ObCollationType collation)
{
  ObDatumMeta meta;
  meta.type_ = type;
  meta.cs_type_ = collation;
  return meta;
}

int set_int_doc_id(sql::ObDocIdExt &doc_id, int64_t &value)
{
  ObDatum datum(reinterpret_cast<const char *>(&value), 0, false);
  datum.set_int(value);
  return doc_id.from_datum(datum);
}

int set_uint_doc_id(sql::ObDocIdExt &doc_id, uint64_t &value)
{
  ObDatum datum(reinterpret_cast<const char *>(&value), 0, false);
  datum.set_uint(value);
  return doc_id.from_datum(datum);
}

int set_string_doc_id(sql::ObDocIdExt &doc_id, const ObString &value)
{
  ObDatum datum;
  datum.set_string(value);
  return doc_id.from_datum(datum);
}

void test_doc_id_ownership()
{
  sql::ObDocIdExt signed_id;
  int64_t signed_value = INT64_MIN;
  require(OB_SUCCESS == set_int_doc_id(signed_id, signed_value), "own signed datum");
  signed_value = 7;
  require(INT64_MIN == signed_id.get_datum().get_int(), "signed datum survives source mutation");
  require(OB_SUCCESS == signed_id.from_datum(signed_id.get_datum()), "self alias deep copy");
  require(INT64_MIN == signed_id.get_datum().get_int(), "self alias preserves value");

  ObObj signed_obj;
  signed_obj.set_int(-1);
  require(OB_SUCCESS == signed_id.from_obj(signed_obj), "own signed ObObj");
  signed_obj.set_int(99);
  require(-1 == signed_id.get_datum().get_int(), "signed ObObj conversion owns bytes");

  char source_string[] = "0123456789abcdef";
  ObObj string_obj;
  string_obj.set_varbinary(ObString(sizeof(source_string) - 1, source_string));
  sql::ObDocIdExt string_id;
  require(OB_SUCCESS == string_id.from_obj(string_obj), "own string ObObj");
  source_string[0] = 'x';
  require('0' == string_id.get_datum().ptr_[0], "string ObObj conversion owns bytes");

  sql::ObDocIdExt assigned;
  {
    sql::ObDocIdExt source;
    uint64_t value = UINT64_MAX;
    require(OB_SUCCESS == set_uint_doc_id(source, value), "own assignment source");
    assigned = source;
  }
  require(UINT64_MAX == assigned.get_datum().get_uint64(), "assignment survives source lifetime");

  sql::ObDocIdExt preserved = assigned;
  char oversized[41] = {0};
  ObDatum oversized_datum(oversized, sizeof(oversized), false);
  require(OB_SUCCESS != assigned.from_datum(oversized_datum), "reject oversized datum");
  require(assigned == preserved, "oversized failure preserves old value");
  ObDatum malformed(nullptr, sizeof(uint64_t), false);
  require(OB_INVALID_ARGUMENT == assigned.from_datum(malformed), "reject null pointer with nonzero length");
  require(assigned == preserved, "malformed failure preserves old value");

  char oversized_obj_buf[41] = {0};
  ObObj oversized_obj;
  oversized_obj.set_varbinary(ObString(sizeof(oversized_obj_buf), oversized_obj_buf));
  require(OB_SUCCESS != assigned.from_obj(oversized_obj), "reject oversized ObObj");
  require(assigned == preserved, "ObObj failure preserves old value");

  alignas(8) char decimal_int_512[64] = {0};
  ObObj oversized_decimal;
  oversized_decimal.set_decimal_int(
      sizeof(decimal_int_512), 0,
      reinterpret_cast<ObDecimalInt *>(decimal_int_512));
  require(OB_BUF_NOT_ENOUGH == assigned.from_obj(oversized_decimal),
          "reject 64-byte decimal int before conversion");
  require(assigned == preserved, "decimal int overflow preserves old value");

  ObObj malformed_decimal;
  malformed_decimal.set_decimal_int(
      -1, 0, reinterpret_cast<ObDecimalInt *>(decimal_int_512));
  require(OB_INVALID_ARGUMENT == assigned.from_obj(malformed_decimal),
          "reject malformed decimal int length before conversion");
  require(assigned == preserved, "malformed decimal int preserves old value");

  int64_t minus_one = -1;
  uint64_t uint_max = UINT64_MAX;
  sql::ObDocIdExt raw_signed;
  sql::ObDocIdExt raw_unsigned;
  require(OB_SUCCESS == set_int_doc_id(raw_signed, minus_one), "own raw signed value");
  require(OB_SUCCESS == set_uint_doc_id(raw_unsigned, uint_max), "own raw unsigned value");
  require(raw_signed == raw_unsigned, "untyped raw identity permits equal signed and unsigned bytes");
  uint64_t signed_hash = 0;
  uint64_t unsigned_hash = 0;
  require(OB_SUCCESS == raw_signed.hash(signed_hash), "hash raw signed value");
  require(OB_SUCCESS == raw_unsigned.hash(unsigned_hash), "hash raw unsigned value");
  require(signed_hash == unsigned_hash, "equal raw values have equal hash");
}

void test_merge_adapter()
{
  sql::ObDocIdExt default_id;
  void (*setter)(ObDatum &, const sql::ObDocIdExt &) = nullptr;

  require(OB_SUCCESS == MergeIterTestPeer::init_adapter(
              make_meta(ObIntType, CS_TYPE_BINARY), default_id, setter),
          "initialize signed merge adapter");
  require(nullptr != setter && 0 == default_id.get_datum().get_int(), "signed zero default");
  int64_t signed_value = -1;
  sql::ObDocIdExt signed_id;
  require(OB_SUCCESS == set_int_doc_id(signed_id, signed_value), "prepare signed projection");
  int64_t projected_signed = 0;
  ObDatum signed_output(reinterpret_cast<const char *>(&projected_signed), 0, false);
  setter(signed_output, signed_id);
  require(-1 == signed_output.get_int(), "project signed scalar datum");

  require(OB_SUCCESS == MergeIterTestPeer::init_adapter(
              make_meta(ObUInt64Type, CS_TYPE_BINARY), default_id, setter),
          "initialize unsigned merge adapter");
  require(nullptr != setter && 0 == default_id.get_datum().get_uint64(), "unsigned zero default");
  uint64_t unsigned_value = UINT64_MAX;
  sql::ObDocIdExt unsigned_id;
  require(OB_SUCCESS == set_uint_doc_id(unsigned_id, unsigned_value), "prepare unsigned projection");
  uint64_t projected_unsigned = 0;
  ObDatum unsigned_output(reinterpret_cast<const char *>(&projected_unsigned), 0, false);
  setter(unsigned_output, unsigned_id);
  require(UINT64_MAX == unsigned_output.get_uint64(), "project unsigned scalar datum");

  char sequence_bytes[OB_DOC_ID_COLUMN_BYTE_LENGTH] = {0};
  sequence_bytes[0] = 3;
  sql::ObDocIdExt sequence_id;
  require(OB_SUCCESS == set_string_doc_id(
              sequence_id, ObString(sizeof(sequence_bytes), sequence_bytes)),
          "prepare sequence projection");
  require(OB_SUCCESS == MergeIterTestPeer::init_adapter(
              make_meta(ObVarcharType, CS_TYPE_BINARY), default_id, setter),
          "initialize sequence merge adapter");
  require(nullptr != setter
          && OB_DOC_ID_COLUMN_BYTE_LENGTH == default_id.get_datum().len_,
          "sequence sixteen-byte zero default");
  ObDatum sequence_output;
  setter(sequence_output, sequence_id);
  require(ObDatum::binary_equal(sequence_output, sequence_id.get_datum()),
          "project sequence scalar datum");

  require(OB_SUCCESS != MergeIterTestPeer::init_adapter(
              make_meta(ObDoubleType, CS_TYPE_BINARY), default_id, setter),
          "reject double merge metadata");
  require(nullptr == setter, "unsupported metadata clears setter");
  require(OB_SUCCESS != MergeIterTestPeer::init_adapter(
              make_meta(ObVarcharType, CS_TYPE_UTF8MB4_BIN), default_id, setter),
          "reject nonbinary sequence metadata");
}

void configure_sparse_projection_expr(
    sql::ObExpr &expr,
    const ObDatumMeta &meta,
    const int64_t datum_bytes,
    const int64_t slot_size,
    const int64_t eval_info_offset,
    const int64_t flags_offset)
{
  expr.datum_meta_ = meta;
  expr.frame_idx_ = 0;
  expr.datum_off_ = 0;
  expr.res_buf_off_ = datum_bytes;
  expr.res_buf_len_ = slot_size;
  expr.eval_info_off_ = eval_info_offset;
  expr.eval_flags_off_ = flags_offset;
  expr.batch_idx_mask_ = UINT64_MAX;
  expr.batch_result_ = true;
}

void configure_batch_projection_expr(
    sql::ObExpr &expr,
    const ObDatumMeta &meta,
    const int64_t datum_offset,
    const int64_t result_offset,
    const int64_t slot_size,
    const int64_t eval_info_offset,
    const int64_t flags_offset)
{
  expr.datum_meta_ = meta;
  expr.frame_idx_ = 0;
  expr.datum_off_ = datum_offset;
  expr.res_buf_off_ = result_offset;
  expr.res_buf_len_ = slot_size;
  expr.eval_info_off_ = eval_info_offset;
  expr.eval_flags_off_ = flags_offset;
  expr.batch_idx_mask_ = UINT64_MAX;
  expr.batch_result_ = true;
}

int64_t align_to_uint64(const int64_t offset)
{
  return (offset + sizeof(uint64_t) - 1) & ~(sizeof(uint64_t) - 1);
}

// Posting rows/statistics are fixture inputs. Merge, weighted upper-bound
// computation, the typed DAS getter and Match MINMAX normalization are production
// code. This does not exercise SQL factory binding through SORT/AUX wrappers.
class MinMaxPostingDim final : public storage::ObISRDaaTDimIter
{
public:
  MinMaxPostingDim() : max_score_calls_(0), row_(-1), upper_bound_(0) {}
  void init(const bool is_unsigned, const double first_score,
            const double second_score, const double upper_bound)
  {
    values_[0] = is_unsigned ? 0 : static_cast<uint64_t>(INT64_MIN);
    values_[1] = is_unsigned ? UINT64_MAX : static_cast<uint64_t>(INT64_MAX);
    for (int64_t i = 0; i < 2; ++i) {
      ids_[i] = ObDatum(reinterpret_cast<const char *>(&values_[i]), sizeof(uint64_t), false);
    }
    scores_[0] = first_score;
    scores_[1] = second_score;
    upper_bound_ = upper_bound;
  }
  int get_next_row() override { return ++row_ < 2 ? OB_SUCCESS : OB_ITER_END; }
  int get_curr_score(double &score) const override
  {
    if (row_ < 0 || row_ >= 2) { return OB_ERR_UNEXPECTED; }
    score = scores_[row_];
    return OB_SUCCESS;
  }
  int get_curr_id(const ObDatum *&datum) const override
  {
    if (row_ < 0 || row_ >= 2) { return OB_ERR_UNEXPECTED; }
    datum = &ids_[row_];
    return OB_SUCCESS;
  }
  int get_dim_max_score(double &score) override
  {
    ++max_score_calls_;
    score = upper_bound_;
    return OB_SUCCESS;
  }
  int64_t max_score_calls_;
private:
  int64_t row_;
  uint64_t values_[2];
  ObDatum ids_[2];
  double scores_[2];
  double upper_bound_;
};

class MinMaxDaaTIter final : public storage::ObSRDaaTIterImpl
{
public:
  ~MinMaxDaaTIter() override { reset(); }
protected:
  // The fixture already supplies posting scores and their upper bounds, so no
  // storage BM25-statistics scan is needed before the production merge loop.
  int pre_process() override { return OB_SUCCESS; }
};

struct MinMaxSource
{
  explicit MinMaxSource(ObIAllocator &allocator) : ctdef_(allocator), getter_calls_(0) {}
  sql::ObDASIRScanCtDef ctdef_;
  sql::ObDASIRScanRtDef rtdef_;
  ObLimitParam limit_;
  ObSEArray<double, 2> weights_;
  MinMaxPostingDim dimensions_[2];
  ObSEArray<storage::ObISRDaaTDimIter *, 2> dimension_ptrs_;
  storage::ObSparseRetrievalMergeParam param_;
  storage::ObSRDaaTInnerProductRelevanceCollector collector_;
  MinMaxDaaTIter iter_;
  int64_t getter_calls_;
};

MinMaxSource *minmax_sources[2] = {nullptr, nullptr};

class MinMaxEngine final : public sql::ObIDASTextRetrievalEngine
{
public:
  MinMaxEngine() : source_(nullptr) {}
  int init(sql::ObDASTRMergeIterParam &param) override
  {
    for (int64_t i = 0; i < 2; ++i) {
      if (nullptr != minmax_sources[i] && &minmax_sources[i]->ctdef_ == param.ir_ctdef_) {
        source_ = minmax_sources[i];
      }
    }
    return nullptr != source_ ? OB_SUCCESS : OB_ERR_UNEXPECTED;
  }
  int bind_source_tree(sql::ObDASIter **, const uint32_t count) override
  { return count == 0 ? OB_SUCCESS : OB_ERR_UNEXPECTED; }
  int set_related_tablet_ids(const sql::ObDASFTSTabletID &) override { return OB_NOT_SUPPORTED; }
  int do_table_scan() override { return nullptr != source_ ? OB_SUCCESS : OB_NOT_INIT; }
  int reuse() override { return OB_NOT_SUPPORTED; }
  int rescan() override { return OB_NOT_SUPPORTED; }
  int get_next_row() override { return source_->iter_.get_next_row(); }
  int get_next_rows(int64_t &count, const int64_t capacity) override
  { return source_->iter_.get_next_rows(capacity, count); }
  int set_lookup_keys(const ObIArray<std::pair<sql::ObDocIdExt, int>> &, const int64_t) override
  { return OB_NOT_SUPPORTED; }
  bool is_taat_mode() const override { return false; }
  int get_query_max_score(double &score) override
  {
    ++source_->getter_calls_;
    return source_->iter_.get_query_max_score(score);
  }
  void destroy() override { this->~MinMaxEngine(); }
private:
  MinMaxSource *source_;
};

int create_minmax_engine(ObIAllocator &allocator, sql::ObIDASTextRetrievalEngine *&engine)
{
  engine = OB_NEWx(MinMaxEngine, &allocator);
  return nullptr != engine ? OB_SUCCESS : OB_ALLOCATE_MEMORY_FAILED;
}

int reject_minmax_query_builder(const sql::ObDASIRScanCtDef *, sql::ObDASIRScanRtDef *,
    ObIAllocator &, ObArray<ObString> &, ObArray<double> &, sql::ObFtsEvalNode *&, bool &)
{
  // Factory/query construction is intentionally outside this kernel fixture.
  return OB_NOT_SUPPORTED;
}

struct MinMaxProviderRegistration
{
  MinMaxProviderRegistration()
    : ret_(sql::install_das_text_retrieval_engine_factory(
          create_minmax_engine, reject_minmax_query_builder))
  {}
  int ret_;
};

// The executable owns its test composition. Install it before the linked
// observer's default registration; the provider intentionally cannot be replaced.
MinMaxProviderRegistration minmax_registration __attribute__((init_priority(101)));

void test_match_minmax_getter(const bool is_unsigned, const bool batch, const int64_t child_count)
{
  const int64_t slots = 2;
  const int64_t datum_bytes = sizeof(ObDatum) * slots;
  const int64_t eval_offset = datum_bytes + sizeof(uint64_t) * slots;
  const int64_t flags_offset = align_to_uint64(eval_offset + sizeof(sql::ObEvalInfo));
  const int64_t expr_bytes = align_to_uint64(flags_offset + sql::ObBitVector::memory_size(slots));
  ObArenaAllocator allocator("MatchMinMax");
  char *frame = static_cast<char *>(allocator.alloc(expr_bytes * 6));
  require(nullptr != frame, "allocate MINMAX expression frames");
  std::memset(frame, 0, expr_bytes * 6);
  sql::ObExpr exprs[6];
  for (int64_t i = 0; i < 6; ++i) {
    const int64_t offset = i * expr_bytes;
    configure_batch_projection_expr(exprs[i],
        make_meta(i % 2 == 0 ? (is_unsigned ? ObUInt64Type : ObIntType) : ObDoubleType,
                  CS_TYPE_BINARY),
        offset, offset + datum_bytes, sizeof(uint64_t),
        offset + eval_offset, offset + flags_offset);
    exprs[i].batch_result_ = batch;
    exprs[i].batch_idx_mask_ = batch ? UINT64_MAX : 0;
    for (int64_t j = 0; j < slots; ++j) {
      new (frame + offset + j * sizeof(ObDatum)) ObDatum(
          frame + offset + datum_bytes + j * sizeof(uint64_t), 0, false);
    }
    new (frame + offset + eval_offset) sql::ObEvalInfo();
    sql::to_bit_vector(frame + offset + flags_offset)->init(slots);
  }
  char *frames[] = {frame};
  AbortLobReadService lob_service;
  sql::ObExecContext exec_ctx(allocator);
  exec_ctx.set_lob_read_service(&lob_service);
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);
  eval_ctx.set_max_batch_size(batch ? slots : 0);
  sql::ObEvalCtx::BatchInfoScopeGuard batch_info(eval_ctx);
  batch_info.set_batch_size(batch ? slots : 1);

  MinMaxSource first(allocator);
  MinMaxSource second(allocator);
  MinMaxSource *sources[] = {&first, &second};
  ScopedDASIter<sql::ObDASTRMergeIter> first_owner;
  ScopedDASIter<sql::ObDASTRMergeIter> second_owner;
  sql::ObDASTRMergeIter *typed_sources[] = {&first_owner.get(), &second_owner.get()};
  for (int64_t i = 0; i < child_count; ++i) {
    MinMaxSource &source = *sources[i];
    source.dimensions_[0].init(is_unsigned, 1.0, i == 0 ? 2.0 : 0.5, i == 0 ? 4.0 : 5.0);
    source.dimensions_[1].init(is_unsigned, i == 0 ? 2.0 : 1.0, i == 0 ? 1.0 : 2.0,
                               i == 0 ? 8.0 : 7.0);
    require(OB_SUCCESS == source.weights_.push_back(i == 0 ? 2.0 : 1.0)
                && OB_SUCCESS == source.weights_.push_back(i == 0 ? 3.0 : 2.0)
                && OB_SUCCESS == source.dimension_ptrs_.push_back(&source.dimensions_[0])
                && OB_SUCCESS == source.dimension_ptrs_.push_back(&source.dimensions_[1])
                && OB_SUCCESS == source.collector_.init(),
            "initialize MINMAX posting dimensions and weights");
    source.param_.dim_weights_ = &source.weights_;
    source.param_.limit_param_ = &source.limit_;
    source.param_.eval_ctx_ = &eval_ctx;
    source.param_.id_proj_expr_ = &exprs[2 * i];
    source.param_.relevance_proj_expr_ = &exprs[2 * i + 1];
    source.param_.field_boost_ = i == 0 ? 2.0 : 3.0;
    source.param_.max_batch_size_ = batch ? slots : 1;
    require(OB_SUCCESS == source.iter_.init(source.param_, source.dimension_ptrs_,
                                           allocator, source.collector_),
            "initialize production MINMAX DAAT merge");
    minmax_sources[i] = &source;
    sql::ObDASTRMergeIterParam source_param;
    source_param.eval_ctx_ = &eval_ctx;
    source_param.exec_ctx_ = &exec_ctx;
    source_param.max_size_ = batch ? slots : 1;
    source_param.max_batch_size_ = batch ? slots : 1;
    source_param.ir_ctdef_ = &source.ctdef_;
    source_param.ir_rtdef_ = &source.rtdef_;
    require(OB_SUCCESS == typed_sources[i]->init(source_param), "initialize typed MINMAX source");
    double upper_bound = 0;
    require(OB_SUCCESS == typed_sources[i]->get_query_max_score(upper_bound)
                && upper_bound == (i == 0 ? 64.0 : 57.0)
                && source.getter_calls_ == 1
                && source.dimensions_[0].max_score_calls_ == 1
                && source.dimensions_[1].max_score_calls_ == 1,
            "typed getter uses weighted posting upper bounds, not observed maximum score");
  }

  sql::ObExpr &output_id = exprs[child_count == 1 ? 0 : 4];
  sql::ObExpr &output_score = exprs[child_count == 1 ? 1 : 5];
  sql::ObDASIREsMatchCtDef match_ctdef(allocator);
  sql::ObDASIREsMatchRtDef match_rtdef;
  match_ctdef.inv_scan_domain_id_col_ = &output_id;
  match_ctdef.relevance_proj_col_ = &output_score;
  match_rtdef.match_boost_ = 1.0;
  match_rtdef.match_fields_type_ = sql::ObMatchFiledsType::MATCH_BEST_FIELDS;
  match_rtdef.score_norm_function_ = sql::ObMatchScoreNorm::SCORE_NORM_MIN_MAX;
  sql::ObDASMatchIterParam match_param;
  match_param.eval_ctx_ = &eval_ctx;
  match_param.exec_ctx_ = &exec_ctx;
  match_param.max_size_ = batch ? slots : 1;
  match_param.domain_id_expr_ = &output_id;
  match_param.ir_match_part_score_ctdef_ = &match_ctdef;
  match_param.ir_match_part_score_rtdef_ = &match_rtdef;
  sql::ObDASIter *children[] = {typed_sources[0], typed_sources[1]};
  for (int64_t i = 0; i < child_count; ++i) {
    require(OB_SUCCESS == match_param.children_domain_id_exprs_.push_back(&exprs[2 * i])
                && OB_SUCCESS == match_param.children_relevance_exprs_.push_back(&exprs[2 * i + 1])
                && OB_SUCCESS == match_param.max_score_sources_.push_back(typed_sources[i]),
            "bind real typed MINMAX getters to Match children");
  }
  ScopedDASIter<sql::ObDASMatchIter> match_owner;
  sql::ObDASMatchIter &match = match_owner.get();
  require(OB_SUCCESS == match.init(match_param), "initialize production MINMAX Match");
  match.get_children() = children;
  match.set_children_cnt(child_count);
  require(OB_SUCCESS == match.do_table_scan(), "open typed MINMAX sources");

  // A scores are 16,14; B scores are 9,13.5. BEST_FIELDS selects A on both
  // rows, but the multi-field denominator must still include B's bound: 121.
  const double denominator = child_count == 1 ? 64.0 : 121.0;
  int64_t seen = 0;
  while (seen < slots) {
    int64_t count = 1;
    const int ret = batch ? match.get_next_rows(count, slots) : match.get_next_row();
    require((OB_SUCCESS == ret || (batch && OB_ITER_END == ret))
                && count > 0 && seen + count <= slots && (!batch || count == slots),
            "execute production MINMAX scalar or batch merge");
    for (int64_t j = 0; j < count; ++j) {
      const ObDatum &id = output_id.locate_batch_datums(eval_ctx)[j];
      const ObDatum &score = output_score.locate_batch_datums(eval_ctx)[j];
      const int64_t row = seen + j;
      require(!id.is_null() && id.len_ == sizeof(uint64_t)
                  && (is_unsigned ? id.get_uint() == (row == 0 ? 0 : UINT64_MAX)
                                  : id.get_int() == (row == 0 ? INT64_MIN : INT64_MAX)),
              "MINMAX preserves signed or unsigned boundary ID order");
      require(!score.is_null() && score.len_ == sizeof(double)
                  && std::isfinite(score.get_double())
                  && std::abs(score.get_double() - (row == 0 ? 16.0 : 14.0) / denominator) < 1e-12,
              "MINMAX score uses the known weighted getter denominator for each PK");
    }
    seen += count;
  }
  const int64_t expected_getter_calls = 1 + (child_count == 1 && !batch ? slots : 1);
  for (int64_t i = 0; i < child_count; ++i) {
    require(sources[i]->getter_calls_ == expected_getter_calls
                && sources[i]->dimensions_[0].max_score_calls_ == expected_getter_calls
                && sources[i]->dimensions_[1].max_score_calls_ == expected_getter_calls,
            "Match actually invokes each production upper-bound getter");
  }
  int64_t count = 0;
  require(OB_ITER_END == (batch ? match.get_next_rows(count, slots) : match.get_next_row())
              && count == 0,
          "MINMAX source exhausts without extra IDs");
  // Each typed source has its own owner; Match only borrows the children array.
  match.set_children_cnt(0);
  match.get_children() = nullptr;
  minmax_sources[0] = nullptr;
  minmax_sources[1] = nullptr;
}

void test_match_minmax_getter_matrix()
{
  // This fixture cannot stand in for production query building or AUX lookup.
  require(OB_SUCCESS == minmax_registration.ret_
              && OB_SUCCESS == sql::install_das_text_retrieval_engine_factory(
              create_minmax_engine, reject_minmax_query_builder),
          "install explicit MINMAX kernel provider");
  for (int64_t type = 0; type < 2; ++type) {
    for (int64_t batch = 0; batch < 2; ++batch) {
      for (int64_t children = 1; children <= 2; ++children) {
        test_match_minmax_getter(type != 0, batch != 0, children);
      }
    }
  }
}

void test_sparse_daat_native_projection(const bool is_unsigned, const int64_t count)
{
  static const int64_t MAX_BATCH_SIZE = 16;
  static const int64_t SLOT_SIZE = OB_DOC_ID_COLUMN_BYTE_LENGTH;
  require(count == 2 || count == MAX_BATCH_SIZE, "supported sparse DAAT fixture size");
  const int64_t datum_bytes = sizeof(ObDatum) * MAX_BATCH_SIZE;
  const int64_t result_bytes = SLOT_SIZE * MAX_BATCH_SIZE;
  const int64_t eval_info_offset = datum_bytes + result_bytes;
  const int64_t flags_offset = (eval_info_offset + sizeof(sql::ObEvalInfo)
                                + sizeof(uint64_t) - 1) & ~(sizeof(uint64_t) - 1);
  const int64_t frame_bytes = flags_offset
                              + sql::ObBitVector::memory_size(MAX_BATCH_SIZE);
  ObArenaAllocator allocator("SparseDaaT");
  char *frame = static_cast<char *>(allocator.alloc(frame_bytes));
  require(nullptr != frame, "allocate sparse DAAT projection frame");
  std::memset(frame, 0, frame_bytes);
  int64_t aliased_output = -1;
  ObDatum *outputs = reinterpret_cast<ObDatum *>(frame);
  for (int64_t i = 0; i < MAX_BATCH_SIZE; ++i) {
    new (&outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_output), 0, false);
  }
  new (frame + eval_info_offset) sql::ObEvalInfo();
  sql::ObBitVector &flags = *sql::to_bit_vector(frame + flags_offset);
  flags.init(MAX_BATCH_SIZE);
  char *frames[] = {frame};
  sql::ObExecContext exec_ctx(allocator);
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);
  eval_ctx.set_max_batch_size(MAX_BATCH_SIZE);
  sql::ObExpr id_expr;
  configure_sparse_projection_expr(
      id_expr,
      make_meta(is_unsigned ? ObUInt64Type : ObIntType, CS_TYPE_BINARY),
      datum_bytes, SLOT_SIZE, eval_info_offset, flags_offset);
  ObLimitParam limit_param;
  storage::ObSparseRetrievalMergeParam param;
  param.limit_param_ = &limit_param;
  param.eval_ctx_ = &eval_ctx;
  param.id_proj_expr_ = &id_expr;
  param.max_batch_size_ = MAX_BATCH_SIZE;
  DummySparseDaaTDimIter dummy_dim;
  ObSEArray<storage::ObISRDaaTDimIter *, 1> dim_iters;
  require(OB_SUCCESS == dim_iters.push_back(&dummy_dim),
          "prepare sparse DAAT dimension fixture");
  storage::ObSRDaaTInnerProductRelevanceCollector collector;
  require(OB_SUCCESS == collector.init(), "initialize sparse DAAT relevance collector");
  storage::ObSRDaaTIterTestPeer iter;
  require(OB_SUCCESS == iter.init(param, dim_iters, allocator, collector),
          "initialize production sparse DAAT iterator");
  require(OB_SUCCESS == iter.project(0)
              && !id_expr.get_eval_info(eval_ctx).projected_
              && flags.is_all_false(MAX_BATCH_SIZE),
          "zero-count sparse DAAT projection is a no-op");

  int64_t signed_values[MAX_BATCH_SIZE];
  int64_t signed_expected[MAX_BATCH_SIZE];
  uint64_t unsigned_values[MAX_BATCH_SIZE];
  uint64_t unsigned_expected[MAX_BATCH_SIZE];
  ObDatum inputs[MAX_BATCH_SIZE];
  int64_t cached = 0;
  for (int64_t i = 0; i < count; ++i) {
    if (is_unsigned) {
      unsigned_values[i] = (i + 1 == count) ? UINT64_MAX : static_cast<uint64_t>(i);
      unsigned_expected[i] = unsigned_values[i];
      inputs[i] = ObDatum(
          reinterpret_cast<const char *>(&unsigned_values[i]), 0, false);
      inputs[i].set_uint(unsigned_values[i]);
    } else {
      signed_values[i] = (i + 1 == count) ? INT64_MAX : INT64_MIN + i;
      signed_expected[i] = signed_values[i];
      inputs[i] = ObDatum(
          reinterpret_cast<const char *>(&signed_values[i]), 0, false);
      inputs[i].set_int(signed_values[i]);
    }
    require(OB_SUCCESS == iter.cache_one(cached, inputs[i]),
            "cache native sparse DAAT result through production path");
  }
  require(cached == count, "cache every native sparse DAAT result");
  for (int64_t i = 0; i < count; ++i) {
    if (is_unsigned) {
      unsigned_values[i] = 7;
    } else {
      signed_values[i] = 7;
    }
  }
  require(OB_SUCCESS == iter.project(count),
          "project native sparse DAAT batch through production path");
  for (int64_t i = 0; i < count; ++i) {
    require(outputs[i].ptr_ == frame + datum_bytes + SLOT_SIZE * i,
            "native sparse DAAT output stays in its reserved slot");
    require((is_unsigned && outputs[i].get_uint64() == unsigned_expected[i])
                || (!is_unsigned && outputs[i].get_int() == signed_expected[i]),
            "native sparse DAAT projection preserves exact ID bits");
    require(flags.at(i), "native sparse DAAT projection marks each slot evaluated");
  }
  require(id_expr.get_eval_info(eval_ctx).projected_,
          "native sparse DAAT projection marks the expression projected");
  require(-1 == aliased_output,
          "native sparse DAAT projection does not write through stale aliases");

  int64_t reused = 0;
  int64_t signed_replacement = 11;
  uint64_t unsigned_replacement = 11;
  ObDatum replacement;
  if (is_unsigned) {
    replacement = ObDatum(
        reinterpret_cast<const char *>(&unsigned_replacement), 0, false);
    replacement.set_uint(unsigned_replacement);
  } else {
    replacement = ObDatum(
        reinterpret_cast<const char *>(&signed_replacement), 0, false);
    replacement.set_int(signed_replacement);
  }
  require(OB_SUCCESS == iter.cache_one(reused, replacement) && reused == 1,
          "reuse native sparse DAAT cache slot through production path");
  require((is_unsigned && outputs[0].get_uint64() == unsigned_expected[0])
              || (!is_unsigned && outputs[0].get_int() == signed_expected[0]),
          "native sparse DAAT output survives cache-slot reuse");
}

void test_sparse_daat_legacy_projection()
{
  static const int64_t BATCH_SIZE = 2;
  static const int64_t SLOT_SIZE = OB_DOC_ID_COLUMN_BYTE_LENGTH;
  const int64_t datum_bytes = sizeof(ObDatum) * BATCH_SIZE;
  const int64_t result_bytes = SLOT_SIZE * BATCH_SIZE;
  const int64_t eval_info_offset = datum_bytes + result_bytes;
  const int64_t flags_offset = (eval_info_offset + sizeof(sql::ObEvalInfo)
                                + sizeof(uint64_t) - 1) & ~(sizeof(uint64_t) - 1);
  const int64_t frame_bytes = flags_offset + sql::ObBitVector::memory_size(BATCH_SIZE);
  ObArenaAllocator allocator("SparseLegacy");
  char *frame = static_cast<char *>(allocator.alloc(frame_bytes));
  require(nullptr != frame, "allocate legacy sparse DAAT projection frame");
  std::memset(frame, 0, frame_bytes);
  int64_t aliased_output = -1;
  ObDatum *outputs = reinterpret_cast<ObDatum *>(frame);
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    new (&outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_output), 0, false);
  }
  new (frame + eval_info_offset) sql::ObEvalInfo();
  sql::ObBitVector &flags = *sql::to_bit_vector(frame + flags_offset);
  flags.init(BATCH_SIZE);
  char *frames[] = {frame};
  sql::ObExecContext exec_ctx(allocator);
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);
  eval_ctx.set_max_batch_size(BATCH_SIZE);
  sql::ObExpr id_expr;
  configure_sparse_projection_expr(
      id_expr, make_meta(ObVarcharType, CS_TYPE_BINARY),
      datum_bytes, SLOT_SIZE, eval_info_offset, flags_offset);
  ObLimitParam limit_param;
  storage::ObSparseRetrievalMergeParam param;
  param.limit_param_ = &limit_param;
  param.eval_ctx_ = &eval_ctx;
  param.id_proj_expr_ = &id_expr;
  param.max_batch_size_ = BATCH_SIZE;
  DummySparseDaaTDimIter dummy_dim;
  ObSEArray<storage::ObISRDaaTDimIter *, 1> dim_iters;
  require(OB_SUCCESS == dim_iters.push_back(&dummy_dim),
          "prepare legacy sparse DAAT dimension fixture");
  storage::ObSRDaaTInnerProductRelevanceCollector collector;
  require(OB_SUCCESS == collector.init(), "initialize legacy sparse DAAT collector");
  storage::ObSRDaaTIterTestPeer iter;
  require(OB_SUCCESS == iter.init(param, dim_iters, allocator, collector),
          "initialize production legacy sparse DAAT iterator");
  ObDocId sequences[] = {ObDocId(1, 9), ObDocId(2, 1)};
  ObDatum inputs[BATCH_SIZE];
  int64_t cached = 0;
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    inputs[i].set_string(sequences[i].get_string());
    require(OB_SUCCESS == iter.cache_one(cached, inputs[i]),
            "cache legacy sparse DAAT result through production path");
  }
  inputs[0].set_null();
  inputs[1].set_null();
  require(cached == BATCH_SIZE && OB_SUCCESS == iter.project(BATCH_SIZE),
          "project legacy sparse DAAT batch through production path");
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    ObDatum expected;
    expected.set_string(sequences[i].get_string());
    require(ObDatum::binary_equal(outputs[i], expected),
            "legacy sparse DAAT projection preserves sequence ID");
    require(outputs[i].ptr_ == iter.buffered_id(i).ptr_,
            "legacy sparse DAAT projection retains shallow ownership semantics");
    require(flags.at(i), "legacy sparse DAAT projection marks each slot evaluated");
  }
}

void test_match_native_projection(const bool is_unsigned, const int64_t count)
{
  static const int64_t MAX_BATCH_SIZE = 16;
  static const int64_t ID_SLOT_SIZE = OB_DOC_ID_COLUMN_BYTE_LENGTH;
  static const int64_t RELEVANCE_SLOT_SIZE = sizeof(double);
  require(count == 2 || count == MAX_BATCH_SIZE, "supported match projection fixture size");

  const int64_t datum_bytes = sizeof(ObDatum) * MAX_BATCH_SIZE;
  const int64_t id_datum_offset = 0;
  const int64_t relevance_datum_offset = id_datum_offset + datum_bytes;
  const int64_t id_result_offset = relevance_datum_offset + datum_bytes;
  const int64_t relevance_result_offset = id_result_offset + ID_SLOT_SIZE * MAX_BATCH_SIZE;
  const int64_t id_eval_info_offset = relevance_result_offset
                                      + RELEVANCE_SLOT_SIZE * MAX_BATCH_SIZE;
  const int64_t relevance_eval_info_offset = id_eval_info_offset + sizeof(sql::ObEvalInfo);
  const int64_t id_flags_offset = align_to_uint64(
      relevance_eval_info_offset + sizeof(sql::ObEvalInfo));
  const int64_t relevance_flags_offset = id_flags_offset
      + sql::ObBitVector::memory_size(MAX_BATCH_SIZE);
  const int64_t frame_bytes = relevance_flags_offset
      + sql::ObBitVector::memory_size(MAX_BATCH_SIZE);

  ObArenaAllocator allocator("MatchNative");
  char *frame = static_cast<char *>(allocator.alloc(frame_bytes));
  require(nullptr != frame, "allocate native match projection frame");
  std::memset(frame, 0, frame_bytes);
  int64_t aliased_id_output = -1;
  double aliased_relevance_output = -1.0;
  ObDatum *id_outputs = reinterpret_cast<ObDatum *>(frame + id_datum_offset);
  ObDatum *relevance_outputs = reinterpret_cast<ObDatum *>(frame + relevance_datum_offset);
  for (int64_t i = 0; i < MAX_BATCH_SIZE; ++i) {
    new (&id_outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_id_output), 0, false);
    new (&relevance_outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_relevance_output), 0, false);
  }
  new (frame + id_eval_info_offset) sql::ObEvalInfo();
  new (frame + relevance_eval_info_offset) sql::ObEvalInfo();
  sql::ObBitVector &id_flags = *sql::to_bit_vector(frame + id_flags_offset);
  sql::ObBitVector &relevance_flags = *sql::to_bit_vector(frame + relevance_flags_offset);
  id_flags.init(MAX_BATCH_SIZE);
  relevance_flags.init(MAX_BATCH_SIZE);

  char *frames[] = {frame};
  AbortLobReadService abort_lob_service;
  sql::ObExecContext exec_ctx(allocator);
  exec_ctx.set_lob_read_service(&abort_lob_service);
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);
  eval_ctx.set_max_batch_size(MAX_BATCH_SIZE);

  const ObDatumMeta id_meta = make_meta(
      is_unsigned ? ObUInt64Type : ObIntType, CS_TYPE_BINARY);
  sql::ObExpr id_expr;
  sql::ObExpr relevance_expr;
  sql::ObExpr child_id_expr;
  configure_batch_projection_expr(
      id_expr, id_meta, id_datum_offset, id_result_offset, ID_SLOT_SIZE,
      id_eval_info_offset, id_flags_offset);
  configure_batch_projection_expr(
      relevance_expr, make_meta(ObDoubleType, CS_TYPE_BINARY),
      relevance_datum_offset, relevance_result_offset, RELEVANCE_SLOT_SIZE,
      relevance_eval_info_offset, relevance_flags_offset);
  child_id_expr.datum_meta_ = id_meta;

  sql::ObDASMatchIterParam param;
  param.eval_ctx_ = &eval_ctx;
  param.exec_ctx_ = &exec_ctx;
  param.domain_id_expr_ = &id_expr;
  require(OB_SUCCESS == param.children_domain_id_exprs_.push_back(&child_id_expr)
              && OB_SUCCESS == param.children_relevance_exprs_.push_back(&relevance_expr),
          "build native match projection expressions");

  ScopedDASIter<sql::ObDASMatchIter> match_iter_owner;
  sql::ObDASMatchIter &match_iter = match_iter_owner.get();
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::init(match_iter, param),
          "initialize production match iterator");

  int64_t signed_values[MAX_BATCH_SIZE];
  int64_t signed_expected[MAX_BATCH_SIZE];
  uint64_t unsigned_values[MAX_BATCH_SIZE];
  uint64_t unsigned_expected[MAX_BATCH_SIZE];
  double expected_relevances[MAX_BATCH_SIZE];
  ObDatum inputs[MAX_BATCH_SIZE];
  int64_t cached = 0;
  for (int64_t i = 0; i < count; ++i) {
    if (is_unsigned) {
      unsigned_values[i] = (i + 1 == count) ? UINT64_MAX : static_cast<uint64_t>(i);
      unsigned_expected[i] = unsigned_values[i];
      inputs[i] = ObDatum(
          reinterpret_cast<const char *>(&unsigned_values[i]), 0, false);
      inputs[i].set_uint(unsigned_values[i]);
    } else {
      signed_values[i] = (i + 1 == count) ? INT64_MAX : INT64_MIN + i;
      signed_expected[i] = signed_values[i];
      inputs[i] = ObDatum(
          reinterpret_cast<const char *>(&signed_values[i]), 0, false);
      inputs[i].set_int(signed_values[i]);
    }
    expected_relevances[i] = 10.0 + static_cast<double>(i);
    require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::cache_one(
                match_iter, cached, inputs[i], expected_relevances[i]),
            "cache native match result through production path");
  }
  require(cached == count, "cache every native match result");
  for (int64_t i = 0; i < count; ++i) {
    if (is_unsigned) {
      unsigned_values[i] = 7;
    } else {
      signed_values[i] = 7;
    }
  }

  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::project(match_iter, count),
          "project native match batch through production path");
  for (int64_t i = 0; i < count; ++i) {
    require(id_outputs[i].ptr_ == frame + id_result_offset + ID_SLOT_SIZE * i,
            "native match output stays in its reserved slot");
    require((is_unsigned && id_outputs[i].get_uint64() == unsigned_expected[i])
                || (!is_unsigned && id_outputs[i].get_int() == signed_expected[i]),
            "native match projection preserves exact ID bits");
    require(relevance_outputs[i].ptr_
                == frame + relevance_result_offset + RELEVANCE_SLOT_SIZE * i
                && relevance_outputs[i].get_double() == expected_relevances[i],
            "native match projection preserves relevance in its reserved slot");
    require(id_flags.at(i) && relevance_flags.at(i),
            "native match projection marks both output slots evaluated");
  }
  require(id_expr.get_eval_info(eval_ctx).projected_
              && relevance_expr.get_eval_info(eval_ctx).projected_,
          "native match projection marks expressions projected");
  require(-1 == aliased_id_output && -1.0 == aliased_relevance_output,
          "native match projection does not write through stale aliases");

  int64_t replacement_count = 0;
  int64_t signed_replacement = 11;
  uint64_t unsigned_replacement = 11;
  ObDatum replacement(
      reinterpret_cast<const char *>(is_unsigned
          ? static_cast<const void *>(&unsigned_replacement)
          : static_cast<const void *>(&signed_replacement)),
      0, false);
  if (is_unsigned) {
    replacement.set_uint(unsigned_replacement);
  } else {
    replacement.set_int(signed_replacement);
  }
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::cache_one(
              match_iter, replacement_count, replacement, 99.0)
              && replacement_count == 1,
          "reuse native match cache slot zero");
  for (int64_t i = 0; i < count; ++i) {
    require((is_unsigned && id_outputs[i].get_uint64() == unsigned_expected[i])
                || (!is_unsigned && id_outputs[i].get_int() == signed_expected[i]),
            "projected native match IDs survive cache-slot reuse");
  }
  if (is_unsigned) {
    unsigned_replacement = 13;
  } else {
    signed_replacement = 13;
  }
  require((is_unsigned
               && sql::ObDASMatchIterTestPeer::buffered_id(match_iter, 0).get_uint64() == 11)
              || (!is_unsigned
                  && sql::ObDASMatchIterTestPeer::buffered_id(match_iter, 0).get_int() == 11),
          "native match cache owns next-round source data");
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::project(match_iter, replacement_count),
          "project next native match round");
  require(id_outputs[0].ptr_ == frame + id_result_offset
              && ((is_unsigned && id_outputs[0].get_uint64() == 11)
                  || (!is_unsigned && id_outputs[0].get_int() == 11))
              && relevance_outputs[0].get_double() == 99.0,
          "next native match round preserves cached ID and relevance");

  eval_ctx.set_max_batch_size(0);
  id_expr.batch_idx_mask_ = 0;
  id_expr.batch_result_ = false;
  relevance_expr.batch_idx_mask_ = 0;
  relevance_expr.batch_result_ = false;
  if (is_unsigned) {
    replacement.set_uint(UINT64_MAX);
  } else {
    replacement.set_int(INT64_MIN);
  }
  replacement_count = 0;
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::cache_one(
              match_iter, replacement_count, replacement, 123.5)
              && replacement_count == 1,
          "cache scalar native match boundary ID and relevance");
  id_outputs[0].ptr_ = reinterpret_cast<const char *>(&aliased_id_output);
  relevance_outputs[0].ptr_ = reinterpret_cast<const char *>(&aliased_relevance_output);
  require(!eval_ctx.is_vectorized()
              && OB_SUCCESS == sql::ObDASMatchIterTestPeer::project(match_iter, 1),
          "project native match through the scalar branch");
  require(id_outputs[0].ptr_ == frame + id_result_offset
              && relevance_outputs[0].ptr_ == frame + relevance_result_offset
              && ((is_unsigned && id_outputs[0].get_uint64() == UINT64_MAX)
                  || (!is_unsigned && id_outputs[0].get_int() == INT64_MIN))
              && relevance_outputs[0].get_double() == 123.5
              && -1 == aliased_id_output && -1.0 == aliased_relevance_output,
          "scalar native match owns reserved output slots and exact boundary values");
  if (is_unsigned) {
    replacement.set_uint(17);
  } else {
    replacement.set_int(17);
  }
  replacement_count = 0;
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::cache_one(
              match_iter, replacement_count, replacement, 456.5)
              && replacement_count == 1,
          "overwrite scalar native match source cache");
  require(((is_unsigned && id_outputs[0].get_uint64() == UINT64_MAX)
               || (!is_unsigned && id_outputs[0].get_int() == INT64_MIN))
              && relevance_outputs[0].get_double() == 123.5,
          "scalar native match output survives source and cache rewrites");
}

void test_match_legacy_projection()
{
  static const int64_t BATCH_SIZE = 2;
  static const int64_t ID_SLOT_SIZE = OB_DOC_ID_COLUMN_BYTE_LENGTH;
  static const int64_t RELEVANCE_SLOT_SIZE = sizeof(double);
  const int64_t datum_bytes = sizeof(ObDatum) * BATCH_SIZE;
  const int64_t id_datum_offset = 0;
  const int64_t relevance_datum_offset = id_datum_offset + datum_bytes;
  const int64_t id_result_offset = relevance_datum_offset + datum_bytes;
  const int64_t relevance_result_offset = id_result_offset + ID_SLOT_SIZE * BATCH_SIZE;
  const int64_t id_eval_info_offset = relevance_result_offset
                                      + RELEVANCE_SLOT_SIZE * BATCH_SIZE;
  const int64_t relevance_eval_info_offset = id_eval_info_offset + sizeof(sql::ObEvalInfo);
  const int64_t id_flags_offset = align_to_uint64(
      relevance_eval_info_offset + sizeof(sql::ObEvalInfo));
  const int64_t relevance_flags_offset = id_flags_offset
      + sql::ObBitVector::memory_size(BATCH_SIZE);
  const int64_t frame_bytes = relevance_flags_offset
      + sql::ObBitVector::memory_size(BATCH_SIZE);

  ObArenaAllocator allocator("MatchLegacy");
  char *frame = static_cast<char *>(allocator.alloc(frame_bytes));
  require(nullptr != frame, "allocate legacy match projection frame");
  std::memset(frame, 0, frame_bytes);
  int64_t aliased_id_output = -1;
  double aliased_relevance_output = -1.0;
  ObDatum *id_outputs = reinterpret_cast<ObDatum *>(frame + id_datum_offset);
  ObDatum *relevance_outputs = reinterpret_cast<ObDatum *>(frame + relevance_datum_offset);
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    new (&id_outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_id_output), 0, false);
    new (&relevance_outputs[i]) ObDatum(
        reinterpret_cast<const char *>(&aliased_relevance_output), 0, false);
  }
  new (frame + id_eval_info_offset) sql::ObEvalInfo();
  new (frame + relevance_eval_info_offset) sql::ObEvalInfo();
  sql::ObBitVector &id_flags = *sql::to_bit_vector(frame + id_flags_offset);
  sql::ObBitVector &relevance_flags = *sql::to_bit_vector(frame + relevance_flags_offset);
  id_flags.init(BATCH_SIZE);
  relevance_flags.init(BATCH_SIZE);

  char *frames[] = {frame};
  AbortLobReadService abort_lob_service;
  sql::ObExecContext exec_ctx(allocator);
  exec_ctx.set_lob_read_service(&abort_lob_service);
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);
  eval_ctx.set_max_batch_size(BATCH_SIZE);

  sql::ObExpr id_expr;
  sql::ObExpr relevance_expr;
  sql::ObExpr child_id_expr;
  const ObDatumMeta id_meta = make_meta(ObVarcharType, CS_TYPE_BINARY);
  configure_batch_projection_expr(
      id_expr, id_meta, id_datum_offset, id_result_offset, ID_SLOT_SIZE,
      id_eval_info_offset, id_flags_offset);
  configure_batch_projection_expr(
      relevance_expr, make_meta(ObDoubleType, CS_TYPE_BINARY),
      relevance_datum_offset, relevance_result_offset, RELEVANCE_SLOT_SIZE,
      relevance_eval_info_offset, relevance_flags_offset);
  child_id_expr.datum_meta_ = id_meta;

  sql::ObDASMatchIterParam param;
  param.eval_ctx_ = &eval_ctx;
  param.exec_ctx_ = &exec_ctx;
  param.domain_id_expr_ = &id_expr;
  require(OB_SUCCESS == param.children_domain_id_exprs_.push_back(&child_id_expr)
              && OB_SUCCESS == param.children_relevance_exprs_.push_back(&relevance_expr),
          "build legacy match projection expressions");

  ScopedDASIter<sql::ObDASMatchIter> match_iter_owner;
  sql::ObDASMatchIter &match_iter = match_iter_owner.get();
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::init(match_iter, param),
          "initialize production legacy match iterator");

  ObDocId sequences[] = {ObDocId(1, 9), ObDocId(2, 1)};
  ObDatum inputs[BATCH_SIZE];
  int64_t cached = 0;
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    inputs[i].set_string(sequences[i].get_string());
    require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::cache_one(
                match_iter, cached, inputs[i], 20.0 + static_cast<double>(i)),
            "cache legacy match result through production path");
  }
  inputs[0].set_null();
  inputs[1].set_null();
  require(cached == BATCH_SIZE
              && OB_SUCCESS == sql::ObDASMatchIterTestPeer::project(match_iter, cached),
          "project legacy match batch through production path");
  for (int64_t i = 0; i < BATCH_SIZE; ++i) {
    ObDatum expected;
    expected.set_string(sequences[i].get_string());
    require(ObDatum::binary_equal(id_outputs[i], expected),
            "legacy match projection preserves sixteen-byte sequence ID");
    require(id_outputs[i].ptr_
                == sql::ObDASMatchIterTestPeer::buffered_id(match_iter, i).ptr_,
            "legacy match projection retains shallow ownership semantics");
    require(relevance_outputs[i].get_double() == 20.0 + static_cast<double>(i),
            "legacy match projection preserves relevance");
    require(id_flags.at(i) && relevance_flags.at(i),
            "legacy match projection marks both output slots evaluated");
  }
}

void compare_with_kernel(
    const ObDatumMeta &meta,
    const sql::ObDocIdExt &left,
    const sql::ObDocIdExt &right,
    const int expected_sign,
    const ObDatumAccessContext &access_ctx)
{
  ObArray<sql::ObDocIdExt> ids;
  require(OB_SUCCESS == ids.push_back(left) && OB_SUCCESS == ids.push_back(right),
          "build comparator inputs");
  sql::ObIRIterLoserTreeCmp comparator;
  require(OB_SUCCESS == comparator.init(meta, &ids, &access_ctx), "initialize real comparator");
  sql::ObIRIterLoserTreeItem left_item;
  sql::ObIRIterLoserTreeItem right_item;
  left_item.iter_idx_ = 0;
  right_item.iter_idx_ = 1;
  int64_t cmp_ret = 0;
  require(OB_SUCCESS == comparator.cmp(left_item, right_item, cmp_ret), "compare real doc IDs");
  require((expected_sign < 0 && cmp_ret < 0)
          || (0 == expected_sign && 0 == cmp_ret)
          || (expected_sign > 0 && cmp_ret > 0),
          "metadata comparator ordering");
}

void test_kernel_comparator()
{
  AbortLobReadService abort_lob_service;
  ObLobReadOptions read_options(abort_lob_service);
  ObDatumAccessContext access_ctx(read_options);

  int64_t signed_values[] = {INT64_MIN, -1, 0, INT64_MAX};
  for (int64_t i = 0; i + 1 < ARRAYSIZEOF(signed_values); ++i) {
    sql::ObDocIdExt left;
    sql::ObDocIdExt right;
    require(OB_SUCCESS == set_int_doc_id(left, signed_values[i]), "build signed comparator left");
    require(OB_SUCCESS == set_int_doc_id(right, signed_values[i + 1]), "build signed comparator right");
    compare_with_kernel(make_meta(ObIntType, CS_TYPE_BINARY), left, right, -1, access_ctx);
  }

  uint64_t unsigned_values[] = {0, static_cast<uint64_t>(INT64_MAX) + 1, UINT64_MAX};
  for (int64_t i = 0; i + 1 < ARRAYSIZEOF(unsigned_values); ++i) {
    sql::ObDocIdExt left;
    sql::ObDocIdExt right;
    require(OB_SUCCESS == set_uint_doc_id(left, unsigned_values[i]), "build unsigned comparator left");
    require(OB_SUCCESS == set_uint_doc_id(right, unsigned_values[i + 1]), "build unsigned comparator right");
    compare_with_kernel(make_meta(ObUInt64Type, CS_TYPE_BINARY), left, right, -1, access_ctx);
  }

  ObDocId first_sequence(1, 9);
  ObDocId second_sequence(2, 1);
  sql::ObDocIdExt first;
  sql::ObDocIdExt second;
  require(OB_SUCCESS == set_string_doc_id(first, first_sequence.get_string()), "build first sequence ID");
  require(OB_SUCCESS == set_string_doc_id(second, second_sequence.get_string()), "build second sequence ID");
  ObDatumBasicFuncs *binary_funcs = ObDatumFuncs::get_basic_func(ObVarcharType, CS_TYPE_BINARY);
  require(nullptr != binary_funcs && nullptr != binary_funcs->null_first_cmp_,
          "resolve real binary comparator");
  int expected_cmp = 0;
  require(OB_SUCCESS == binary_funcs->null_first_cmp_(
              first.get_datum(), second.get_datum(), expected_cmp, &access_ctx),
          "compare sequence IDs with real binary comparator");
  compare_with_kernel(make_meta(ObVarcharType, CS_TYPE_BINARY),
                      first, second, expected_cmp, access_ctx);

  ObArray<sql::ObDocIdExt> ids;
  require(OB_SUCCESS == ids.push_back(first), "build invalid comparator input");
  sql::ObIRIterLoserTreeCmp comparator;
  require(OB_SUCCESS != comparator.init(
              make_meta(ObDoubleType, CS_TYPE_BINARY), &ids, &access_ctx),
          "reject unsupported comparator metadata");
}

void test_functional_domain_expr_alignment()
{
  ObArenaAllocator allocator("FuncDomainExpr");
  sql::ObDASFuncLookupCtDef ctdef(allocator);
  sql::ObExpr legacy_expr;
  sql::ObExpr signed_expr;
  sql::ObExpr unsigned_expr;
  ctdef.func_lookup_cnt_ = 2;
  ctdef.lookup_domain_id_expr_ = &legacy_expr;
  require(&legacy_expr == ctdef.get_func_domain_id_expr(0)
              && &legacy_expr == ctdef.get_func_domain_id_expr(1),
          "empty per-child array falls back to legacy scalar");
  require(nullptr == ctdef.get_func_domain_id_expr(-1)
              && nullptr == ctdef.get_func_domain_id_expr(2),
          "reject functional expression index outside child range");

  require(OB_SUCCESS == ctdef.func_domain_id_exprs_.init(2),
          "initialize per-child functional domain expressions");
  require(OB_SUCCESS == ctdef.func_domain_id_exprs_.push_back(&signed_expr),
          "append first functional domain expression");
  require(nullptr == ctdef.get_func_domain_id_expr(0)
              && nullptr == ctdef.get_func_domain_id_expr(1),
          "reject partially aligned functional expression array");
  require(OB_SUCCESS == ctdef.func_domain_id_exprs_.push_back(&unsigned_expr),
          "append second functional domain expression");
  require(&signed_expr == ctdef.get_func_domain_id_expr(0)
              && &unsigned_expr == ctdef.get_func_domain_id_expr(1),
          "select each aligned functional domain expression");
}

void test_functional_child_key_sorting()
{
  AbortLobReadService abort_lob_service;
  ObLobReadOptions read_options(abort_lob_service);
  ObDatumAccessContext access_ctx(read_options);
  const ObDatumMeta signed_meta = make_meta(ObIntType, CS_TYPE_BINARY);
  const ObDatumMeta unsigned_meta = make_meta(ObUInt64Type, CS_TYPE_BINARY);
  require(sql::ObDASFuncDataIterTestPeer::is_valid_doc_id_meta(signed_meta)
              && sql::ObDASFuncDataIterTestPeer::is_valid_doc_id_meta(unsigned_meta)
              && sql::ObDASFuncDataIterTestPeer::is_valid_doc_id_meta(
                  make_meta(ObVarcharType, CS_TYPE_BINARY)),
          "accept all persisted FTS doc ID metadata families");
  require(!sql::ObDASFuncDataIterTestPeer::is_valid_doc_id_meta(
              make_meta(ObDoubleType, CS_TYPE_BINARY))
              && !sql::ObDASFuncDataIterTestPeer::is_valid_doc_id_meta(
                  make_meta(ObVarcharType, CS_TYPE_UTF8MB4_BIN)),
          "reject unsupported functional doc ID metadata");

  ObDatumBasicFuncs *signed_funcs = ObDatumFuncs::get_basic_func(
      signed_meta.type_, signed_meta.cs_type_);
  ObDatumBasicFuncs *unsigned_funcs = ObDatumFuncs::get_basic_func(
      unsigned_meta.type_, unsigned_meta.cs_type_);
  ObDatumBasicFuncs *sequence_funcs = ObDatumFuncs::get_basic_func(
      ObVarcharType, CS_TYPE_BINARY);
  require(nullptr != signed_funcs && nullptr != signed_funcs->null_first_cmp_
              && nullptr != unsigned_funcs && nullptr != unsigned_funcs->null_first_cmp_
              && nullptr != sequence_funcs && nullptr != sequence_funcs->null_first_cmp_,
          "resolve per-family functional key comparators");

  int64_t minus_one = -1;
  int64_t zero_signed = 0;
  uint64_t max_unsigned = UINT64_MAX;
  uint64_t zero_unsigned = 0;
  sql::ObDocIdExt signed_minus_one;
  sql::ObDocIdExt signed_zero;
  sql::ObDocIdExt unsigned_max;
  sql::ObDocIdExt unsigned_zero;
  require(OB_SUCCESS == set_int_doc_id(signed_minus_one, minus_one)
              && OB_SUCCESS == set_int_doc_id(signed_zero, zero_signed)
              && OB_SUCCESS == set_uint_doc_id(unsigned_max, max_unsigned)
              && OB_SUCCESS == set_uint_doc_id(unsigned_zero, zero_unsigned),
          "own mixed functional child keys");

  ObSEArray<std::pair<sql::ObDocIdExt, int>, 4> signed_keys;
  ObSEArray<std::pair<sql::ObDocIdExt, int>, 4> unsigned_keys;
  ObSEArray<std::pair<sql::ObDocIdExt, int>, 4> sequence_keys;
  ObDocId sequence_low(1, 9);
  ObDocId sequence_high(2, 1);
  sql::ObDocIdExt sequence_low_ext;
  sql::ObDocIdExt sequence_high_ext;
  require(OB_SUCCESS == set_string_doc_id(sequence_low_ext, sequence_low.get_string())
              && OB_SUCCESS == set_string_doc_id(sequence_high_ext, sequence_high.get_string()),
          "own generated sixteen-byte sequence keys");
  require(OB_SUCCESS == signed_keys.push_back(std::make_pair(signed_zero, 0))
              && OB_SUCCESS == signed_keys.push_back(std::make_pair(signed_minus_one, 1))
              && OB_SUCCESS == signed_keys.push_back(std::make_pair(signed_minus_one, 2))
              && OB_SUCCESS == unsigned_keys.push_back(std::make_pair(unsigned_max, 0))
              && OB_SUCCESS == unsigned_keys.push_back(std::make_pair(unsigned_zero, 1))
              && OB_SUCCESS == sequence_keys.push_back(std::make_pair(sequence_low_ext, 0))
              && OB_SUCCESS == sequence_keys.push_back(std::make_pair(sequence_high_ext, 1))
              && OB_SUCCESS == sequence_keys.push_back(std::make_pair(sequence_low_ext, 2)),
          "build per-child key arrays with original ordinals");
  require(OB_SUCCESS == sql::ObDASFuncDataIterTestPeer::sort_doc_ids(
              signed_keys, signed_funcs->null_first_cmp_, &access_ctx)
              && OB_SUCCESS == sql::ObDASFuncDataIterTestPeer::sort_doc_ids(
                  unsigned_keys, unsigned_funcs->null_first_cmp_, &access_ctx)
              && OB_SUCCESS == sql::ObDASFuncDataIterTestPeer::sort_doc_ids(
                  sequence_keys, sequence_funcs->null_first_cmp_, &access_ctx),
          "sort each functional child with its own production comparator");
  require(3 == signed_keys.count()
              && -1 == signed_keys.at(0).first.get_datum().get_int()
              && -1 == signed_keys.at(1).first.get_datum().get_int()
              && 0 == signed_keys.at(2).first.get_datum().get_int(),
          "signed child retains duplicate keys after sorting");
  require(((1 == signed_keys.at(0).second && 2 == signed_keys.at(1).second)
              || (2 == signed_keys.at(0).second && 1 == signed_keys.at(1).second))
              && 0 == signed_keys.at(2).second,
          "signed child preserves every input ordinal");
  require(2 == unsigned_keys.count()
              && 0 == unsigned_keys.at(0).first.get_datum().get_uint64()
              && UINT64_MAX == unsigned_keys.at(1).first.get_datum().get_uint64()
              && 1 == unsigned_keys.at(0).second
              && 0 == unsigned_keys.at(1).second,
          "unsigned child sorts independently and preserves reverse-hint ordinals");
  require(3 == sequence_keys.count()
              && ObDatum::binary_equal(
                  sequence_keys.at(0).first.get_datum(), sequence_low_ext.get_datum())
              && ObDatum::binary_equal(
                  sequence_keys.at(1).first.get_datum(), sequence_low_ext.get_datum())
              && ObDatum::binary_equal(
                  sequence_keys.at(2).first.get_datum(), sequence_high_ext.get_datum())
              && ((0 == sequence_keys.at(0).second && 2 == sequence_keys.at(1).second)
                  || (2 == sequence_keys.at(0).second && 0 == sequence_keys.at(1).second))
              && 1 == sequence_keys.at(2).second,
          "sequence child retains duplicates and its distinct ordinal permutation");
}

void test_functional_native_rowkey_capture()
{
  for (int64_t unsigned_type = 0; unsigned_type < 2; ++unsigned_type) {
    sql::ObExpr first_expr;
    sql::ObExpr second_expr;
    first_expr.datum_meta_.type_ = unsigned_type ? ObUInt64Type : ObIntType;
    second_expr.datum_meta_ = first_expr.datum_meta_;
    sql::ObDASIter *sources[] = {nullptr, nullptr};
    ScopedDASIter<sql::ObDASFuncDataIter> iter_owner;
    sql::ObDASFuncDataIter &iter = iter_owner.get();
    require(OB_SUCCESS == sql::ObDASFuncDataIterTestPeer::prepare_domain_exprs(
                iter, &first_expr, &second_expr, sources), "prepare native functional children");
    ObObj key;
    ObRowkey rowkey(&key, 1);
    for (int64_t ordinal = 0; ordinal < 2; ++ordinal) {
      if (unsigned_type) {
        key.set_uint64(ordinal == 0 ? UINT64_MAX : 0);
      } else {
        key.set_int(ordinal == 0 ? INT64_MIN : INT64_MAX);
      }
      require(OB_SUCCESS == iter.set_native_scan_rowkey(rowkey),
              "capture actual HNSW base key without an eval frame");
    }
    key.set_null();
    for (int64_t child = 0; child < 2; ++child) {
      const auto &keys = sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, child);
      require(2 == keys.count() && 0 == keys.at(0).second && 1 == keys.at(1).second,
              "all native children retain aligned original ordinals");
      require(unsigned_type
                  ? (UINT64_MAX == keys.at(0).first.get_datum().get_uint()
                     && 0 == keys.at(1).first.get_datum().get_uint())
                  : (INT64_MIN == keys.at(0).first.get_datum().get_int()
                     && INT64_MAX == keys.at(1).first.get_datum().get_int()),
              "native children own exact signed/unsigned boundary key bytes");
    }
    require(OB_INVALID_ARGUMENT == iter.set_native_scan_rowkey(rowkey)
                && 2 == iter.get_doc_id_count(), "reject NULL without appending");
    if (unsigned_type) {
      key.set_uint64(3);
    } else {
      key.set_int(3);
    }
    second_expr.datum_meta_.type_ = ObVarcharType;
    require(OB_INVALID_ARGUMENT == iter.set_native_scan_rowkey(rowkey)
                && 2 == sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, 1).count(),
            "mixed sequence child cannot consume the native base key");
    second_expr.datum_meta_.type_ = unsigned_type ? ObIntType : ObUInt64Type;
    require(OB_INVALID_ARGUMENT == iter.set_native_scan_rowkey(rowkey)
                && 2 == iter.get_doc_id_count(), "reject mismatched native signedness");
    second_expr.datum_meta_ = first_expr.datum_meta_;
    sql::ObDASFuncDataIterTestPeer::pop_child_key(iter, 1);
    require(OB_ERR_UNEXPECTED == iter.set_native_scan_rowkey(rowkey)
                && 2 == sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, 0).count()
                && 1 == sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, 1).count(),
            "rollback earlier child append when a later child ordinal is invalid");
  }
  ScopedDASIter<sql::ObDASFuncDataIter> empty_iter_owner;
  sql::ObDASFuncDataIter &empty_iter = empty_iter_owner.get();
  ObObj keys[2];
  keys[0].set_int(1);
  keys[1].set_int(2);
  ObRowkey single(keys, 1);
  ObRowkey composite(keys, 2);
  require(OB_INVALID_ARGUMENT == empty_iter.set_native_scan_rowkey(single)
              && OB_INVALID_ARGUMENT == empty_iter.set_native_scan_rowkey(composite),
          "reject uninitialized iterator and composite base rowkey");
}

void test_functional_current_row_frame_capture()
{
  ObArenaAllocator allocator("FuncRowFrame");
  sql::ObExecContext exec_ctx(allocator);
  alignas(ObDatum) char frame[sizeof(ObDatum) * 2];
  ObDatum *frame_datums = reinterpret_cast<ObDatum *>(frame);
  int64_t native_value = 0;
  new (&frame_datums[0]) ObDatum(reinterpret_cast<const char *>(&native_value), 0, false);
  new (&frame_datums[1]) ObDatum();
  char *frames[] = {frame};
  exec_ctx.set_frames(frames);
  exec_ctx.set_frame_cnt(1);
  sql::ObEvalCtx eval_ctx(exec_ctx);

  sql::ObExpr native_expr;
  sql::ObExpr sequence_expr;
  native_expr.frame_idx_ = 0;
  native_expr.datum_off_ = 0;
  native_expr.batch_idx_mask_ = 0;
  sequence_expr.frame_idx_ = 0;
  sequence_expr.datum_off_ = sizeof(ObDatum);
  sequence_expr.batch_idx_mask_ = 0;

  sql::ObDASIter *sources[] = {nullptr, nullptr};
  ScopedDASIter<sql::ObDASFuncDataIter> iter_owner;
  sql::ObDASFuncDataIter &iter = iter_owner.get();
  require(OB_SUCCESS == sql::ObDASFuncDataIterTestPeer::prepare_domain_exprs(
              iter, &native_expr, &sequence_expr, sources),
          "prepare production functional iterator child expressions");
  ObSEArray<sql::ObExpr *, 1> trigger_rowkey_exprs;
  require(OB_SUCCESS == trigger_rowkey_exprs.push_back(&sequence_expr),
          "prepare functional lookup trigger expression");

  ObDocId first_sequence(7, 11);
  ObDocId second_sequence(8, 13);
  frame_datums[0].set_int(41);
  frame_datums[1].set_string(first_sequence.get_string());
  require(OB_SUCCESS == iter.set_scan_rowkey(
              &eval_ctx, trigger_rowkey_exprs, nullptr, nullptr, 0),
          "capture first mixed functional row from current eval frame");
  frame_datums[0].set_int(-9);
  frame_datums[1].set_string(second_sequence.get_string());
  require(OB_SUCCESS == iter.set_scan_rowkey(
              &eval_ctx, trigger_rowkey_exprs, nullptr, nullptr, 0),
          "capture second mixed functional row from current eval frame");

  const ObIArray<std::pair<sql::ObDocIdExt, int>> &native_keys =
      sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, 0);
  const ObIArray<std::pair<sql::ObDocIdExt, int>> &sequence_keys =
      sql::ObDASFuncDataIterTestPeer::get_child_keys(iter, 1);
  require(2 == native_keys.count()
              && 41 == native_keys.at(0).first.get_datum().get_int()
              && -9 == native_keys.at(1).first.get_datum().get_int()
              && 0 == native_keys.at(0).second
              && 1 == native_keys.at(1).second,
          "native child captures both current-frame rows with aligned ordinals");
  require(2 == sequence_keys.count()
              && ObDatum::binary_equal(
                  sequence_keys.at(0).first.get_datum(),
                  ObDatum(first_sequence.get_string().ptr(),
                          first_sequence.get_string().length(), false))
              && ObDatum::binary_equal(
                  sequence_keys.at(1).first.get_datum(),
                  ObDatum(second_sequence.get_string().ptr(),
                          second_sequence.get_string().length(), false))
              && 0 == sequence_keys.at(0).second
              && 1 == sequence_keys.at(1).second,
          "sequence child captures both current-frame rows with aligned ordinals");
}

void test_ir_scan_function_lookup_rowkey_validation()
{
  ObArenaAllocator allocator("FuncLookupKeys");
  sql::ObExpr native_pk_expr;
  sql::ObExpr other_expr;
  sql::ObDASIRScanCtDef ir_scan_ctdef(allocator);
  sql::ObDASScanCtDef main_lookup_ctdef(allocator);
  sql::ObDASScanCtDef docid_lookup_ctdef(allocator);
  sql::ObDASIRScanCtDef sequence_func_ctdef(allocator);
  sql::ObDASFuncLookupCtDef func_lookup_ctdef(allocator);
  sql::ObDASBaseCtDef *children[] = {
      &main_lookup_ctdef, &docid_lookup_ctdef, &sequence_func_ctdef};
  ir_scan_ctdef.inv_scan_domain_id_col_ = &native_pk_expr;
  func_lookup_ctdef.main_lookup_cnt_ = 1;
  func_lookup_ctdef.doc_id_lookup_cnt_ = 1;
  func_lookup_ctdef.func_lookup_cnt_ = 1;
  func_lookup_ctdef.children_ = children;
  func_lookup_ctdef.children_cnt_ = ARRAYSIZEOF(children);
  require(OB_SUCCESS == main_lookup_ctdef.rowkey_exprs_.init(1)
              && OB_SUCCESS == docid_lookup_ctdef.rowkey_exprs_.init(1)
              && OB_SUCCESS == main_lookup_ctdef.rowkey_exprs_.push_back(&native_pk_expr)
              && OB_SUCCESS == docid_lookup_ctdef.rowkey_exprs_.push_back(&native_pk_expr),
          "build direct IR plus mapping and main lookup rowkeys");
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::validate_ir_scan_function_lookup(
              ir_scan_ctdef, func_lookup_ctdef),
          "accept singular direct IR output shared by mapping and main lookup");

  docid_lookup_ctdef.rowkey_exprs_.at(0) = &other_expr;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_ir_scan_function_lookup(
              ir_scan_ctdef, func_lookup_ctdef),
          "reject singular direct IR output that mismatches mapping lookup rowkey");
  docid_lookup_ctdef.rowkey_exprs_.at(0) = &native_pk_expr;
  main_lookup_ctdef.rowkey_exprs_.at(0) = &other_expr;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_ir_scan_function_lookup(
              ir_scan_ctdef, func_lookup_ctdef),
          "reject singular direct IR output that mismatches main lookup rowkey");
}

void test_match_child_shapes_and_sources()
{
  ObArenaAllocator allocator("MatchShape");
  sql::ObDASIRScanCtDef ir_ctdef(allocator);
  sql::ObDASIRScanRtDef ir_rtdef;
  sql::ObDASIRAuxLookupCtDef aux_ctdef(allocator);
  sql::ObDASIRAuxLookupRtDef aux_rtdef;
  sql::ObDASSortCtDef sort_ctdef(allocator);
  sql::ObDASSortRtDef sort_rtdef;
  sql::ObDASScanCtDef lookup_ctdef(allocator);
  sql::ObDASScanRtDef lookup_rtdef;
  const sql::ObDASIRScanCtDef *resolved_ir = nullptr;
  const sql::ObDASIRAuxLookupCtDef *resolved_aux = nullptr;
  const sql::ObDASSortCtDef *resolved_sort = nullptr;

  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::resolve_match_child(
              &ir_ctdef, &ir_rtdef, resolved_ir, resolved_aux, resolved_sort)
              && &ir_ctdef == resolved_ir && nullptr == resolved_aux && nullptr == resolved_sort,
          "accept raw IR match child");

  sql::ObDASBaseCtDef *sort_ir_ctdef_children[] = {&ir_ctdef};
  sql::ObDASBaseRtDef *sort_ir_rtdef_children[] = {&ir_rtdef};
  sort_ctdef.children_ = sort_ir_ctdef_children;
  sort_ctdef.children_cnt_ = 1;
  sort_rtdef.children_ = sort_ir_rtdef_children;
  sort_rtdef.children_cnt_ = 1;
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::resolve_match_child(
              &sort_ctdef, &sort_rtdef, resolved_ir, resolved_aux, resolved_sort)
              && &ir_ctdef == resolved_ir && nullptr == resolved_aux && &sort_ctdef == resolved_sort,
          "accept SORT(IR) match child");
  sql::ObExpr child_limit_expr;
  sort_ctdef.limit_expr_ = &child_limit_expr;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::resolve_match_child(
              &sort_ctdef, &sort_rtdef, resolved_ir, resolved_aux, resolved_sort),
          "reject truncated SORT match child");
  sort_ctdef.limit_expr_ = nullptr;

  sql::ObDASBaseCtDef *aux_ctdef_children[] = {&ir_ctdef, &lookup_ctdef};
  sql::ObDASBaseRtDef *aux_rtdef_children[] = {&ir_rtdef, &lookup_rtdef};
  aux_ctdef.children_ = aux_ctdef_children;
  aux_ctdef.children_cnt_ = 2;
  aux_rtdef.children_ = aux_rtdef_children;
  aux_rtdef.children_cnt_ = 2;
  sql::ObDASBaseCtDef *sort_aux_ctdef_children[] = {&aux_ctdef};
  sql::ObDASBaseRtDef *sort_aux_rtdef_children[] = {&aux_rtdef};
  sort_ctdef.children_ = sort_aux_ctdef_children;
  sort_rtdef.children_ = sort_aux_rtdef_children;
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::resolve_match_child(
              &sort_ctdef, &sort_rtdef, resolved_ir, resolved_aux, resolved_sort)
              && &ir_ctdef == resolved_ir && &aux_ctdef == resolved_aux
              && &sort_ctdef == resolved_sort,
          "accept SORT(AUX(IR)) match child");
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::resolve_match_child(
              &aux_ctdef, &aux_rtdef, resolved_ir, resolved_aux, resolved_sort),
          "reject bare AUX match child");

  sql::ObExpr domain_expr;
  sql::ObExpr relevance_expr;
  sql::ObExpr canonical_domain_expr;
  sql::ObExpr canonical_relevance_expr;
  domain_expr.datum_meta_ = make_meta(ObUInt64Type, CS_TYPE_BINARY);
  canonical_domain_expr.datum_meta_ = domain_expr.datum_meta_;
  relevance_expr.datum_meta_ = make_meta(ObDoubleType, CS_TYPE_BINARY);
  canonical_relevance_expr.datum_meta_ = relevance_expr.datum_meta_;
  require(OB_SUCCESS == sort_ctdef.result_output_.init(2)
              && OB_SUCCESS == sort_ctdef.result_output_.push_back(&domain_expr)
              && OB_SUCCESS == sort_ctdef.result_output_.push_back(&relevance_expr),
          "build match child top output");
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject empty match child sort contract");
  sql::ObSortFieldCollation field_collation(
      0, domain_expr.datum_meta_.cs_type_, true, NULL_FIRST);
  sql::ObSortCmpFunc cmp_func;
  cmp_func.cmp_func_ = ObDatumFuncs::get_nullsafe_cmp_func(
      domain_expr.datum_meta_.type_, domain_expr.datum_meta_.type_,
      field_collation.null_pos_, field_collation.cs_type_,
      domain_expr.datum_meta_.scale_, domain_expr.obj_meta_.has_lob_header(),
      domain_expr.datum_meta_.precision_, domain_expr.datum_meta_.precision_);
  require(nullptr != cmp_func.cmp_func_
              && OB_SUCCESS == sort_ctdef.sort_exprs_.init(1)
              && OB_SUCCESS == sort_ctdef.sort_collations_.init(1)
              && OB_SUCCESS == sort_ctdef.sort_cmp_funcs_.init(1)
              && OB_SUCCESS == sort_ctdef.sort_exprs_.push_back(&domain_expr)
              && OB_SUCCESS == sort_ctdef.sort_collations_.push_back(field_collation)
              && OB_SUCCESS == sort_ctdef.sort_cmp_funcs_.push_back(cmp_func),
          "build canonical ascending match child sort contract");
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "accept canonical SORT(AUX(IR)) match child order");
  sort_ctdef.children_ = sort_ir_ctdef_children;
  sort_rtdef.children_ = sort_ir_rtdef_children;
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "accept canonical SORT(IR) match child order");
  sort_ctdef.children_ = sort_aux_ctdef_children;
  sort_rtdef.children_ = sort_aux_rtdef_children;
  sort_ctdef.sort_exprs_.at(0) = &relevance_expr;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject relevance-keyed match child sort");
  sort_ctdef.sort_exprs_.at(0) = &domain_expr;
  sort_ctdef.sort_collations_.at(0).is_ascending_ = false;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject descending match child sort");
  sort_ctdef.sort_collations_.at(0).is_ascending_ = true;
  sort_ctdef.sort_cmp_funcs_.at(0).cmp_func_ = nullptr;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject mismatched match child sort comparator");
  sort_ctdef.sort_cmp_funcs_.at(0) = cmp_func;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, nullptr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject null aligned match expression");
  sql::ObExpr wrong_domain_expr;
  wrong_domain_expr.datum_meta_ = make_meta(ObVarcharType, CS_TYPE_BINARY);
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &wrong_domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject match domain metadata mismatch");
  sql::ObExpr missing_relevance_expr;
  missing_relevance_expr.datum_meta_ = relevance_expr.datum_meta_;
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &missing_relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject match expression missing from top output");

  sql::ObDASIREsMatchCtDef match_ctdef(allocator);
  sql::ObDASBaseCtDef *match_children[] = {&sort_ctdef};
  match_ctdef.children_ = match_children;
  match_ctdef.children_cnt_ = 1;
  match_ctdef.inv_scan_domain_id_col_ = &canonical_domain_expr;
  match_ctdef.relevance_proj_col_ = &canonical_relevance_expr;
  require(OB_SUCCESS == match_ctdef.children_domain_id_exprs_.init(1)
              && OB_SUCCESS == match_ctdef.children_relevance_exprs_.init(1)
              && OB_SUCCESS == match_ctdef.children_domain_id_exprs_.push_back(&domain_expr)
              && OB_SUCCESS == match_ctdef.children_relevance_exprs_.push_back(&relevance_expr),
          "build aligned match expression arrays");
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::validate_match_expr_arrays(match_ctdef),
          "accept aligned match child expression arrays");
  match_ctdef.children_relevance_exprs_.reset();
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_expr_arrays(match_ctdef),
          "reject match child expression count mismatch");
  sort_ctdef.sort_cmp_funcs_.reset();
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_exprs(
              &sort_ctdef, &domain_expr, &relevance_expr,
              &canonical_domain_expr, &canonical_relevance_expr),
          "reject match child sort comparator count mismatch");

  ScopedDASIter<sql::ObDASTRMergeIter> first_source_owner;
  ScopedDASIter<sql::ObDASTRMergeIter> second_source_owner;
  ScopedDASIter<sql::ObDASMatchIter> match_iter_owner;
  sql::ObDASTRMergeIter &first_source = first_source_owner.get();
  sql::ObDASTRMergeIter &second_source = second_source_owner.get();
  sql::ObDASMatchIter &match_iter = match_iter_owner.get();
  require(OB_SUCCESS == sql::ObDASMatchIterTestPeer::set_sources(
              match_iter, &first_source, &second_source),
          "store typed match max-score sources");
  require(&first_source == sql::ObDASMatchIterTestPeer::get_source(match_iter, 0)
              && &second_source == sql::ObDASMatchIterTestPeer::get_source(match_iter, 1),
          "preserve single and multi-child max-score source alignment");
  require(nullptr == sql::ObDASMatchIterTestPeer::get_source(match_iter, -1)
              && nullptr == sql::ObDASMatchIterTestPeer::get_source(match_iter, 2),
          "reject max-score source index outside aligned array");
}

void test_match_score_canonical_domain_projection()
{
  ObArenaAllocator allocator("MatchScoreExpr");
  sql::ObDASIREsMatchCtDef first_part(allocator);
  sql::ObDASIREsMatchCtDef second_part(allocator);
  sql::ObDASIREsScoreCtDef score_ctdef(allocator);
  sql::ObExpr first_domain;
  sql::ObExpr second_domain;
  sql::ObExpr first_relevance;
  sql::ObExpr second_relevance;
  first_domain.datum_meta_ = make_meta(ObVarcharType, CS_TYPE_BINARY);
  second_domain.datum_meta_ = first_domain.datum_meta_;
  first_relevance.datum_meta_ = make_meta(ObDoubleType, CS_TYPE_BINARY);
  second_relevance.datum_meta_ = first_relevance.datum_meta_;
  first_part.inv_scan_domain_id_col_ = &first_domain;
  first_part.relevance_proj_col_ = &first_relevance;
  second_part.inv_scan_domain_id_col_ = &second_domain;
  second_part.relevance_proj_col_ = &second_relevance;
  require(OB_SUCCESS == first_part.result_output_.init(2)
              && OB_SUCCESS == second_part.result_output_.init(2)
              && OB_SUCCESS == first_part.result_output_.push_back(&first_domain)
              && OB_SUCCESS == first_part.result_output_.push_back(&first_relevance)
              && OB_SUCCESS == second_part.result_output_.push_back(&second_domain)
              && OB_SUCCESS == second_part.result_output_.push_back(&second_relevance),
          "build distinct match part outputs");
  sql::ObDASBaseCtDef *score_children[] = {&first_part, &second_part};
  score_ctdef.children_ = score_children;
  score_ctdef.children_cnt_ = 2;
  require(OB_SUCCESS == score_ctdef.result_output_.init(3)
              && OB_SUCCESS == score_ctdef.result_output_.push_back(&first_domain)
              && OB_SUCCESS == score_ctdef.result_output_.push_back(&first_relevance)
              && OB_SUCCESS == score_ctdef.result_output_.push_back(&second_relevance),
          "build aggregate output with one canonical domain");
  require(OB_SUCCESS == sql::ObDASIterUtilsTestPeer::validate_match_score_exprs(score_ctdef),
          "accept distinct equal-meta part domains with one canonical outer projection");
  second_domain.datum_meta_ = make_meta(ObUInt64Type, CS_TYPE_BINARY);
  require(OB_SUCCESS != sql::ObDASIterUtilsTestPeer::validate_match_score_exprs(score_ctdef),
          "reject aggregate match part domain metadata mismatch");
}

void init_doc_word_schema(ObTableSchema &schema, const ObIndexType index_type)
{
  schema.set_table_id(600101);
  schema.set_data_table_id(600001);
  schema.set_database_id(600000);
  schema.set_schema_version(1);
  schema.set_table_type(USER_INDEX);
  schema.set_index_type(index_type);
  schema.set_charset_type(CHARSET_UTF8MB4);
  schema.set_collation_type(CS_TYPE_UTF8MB4_BIN);
  require(OB_SUCCESS == schema.set_table_name(ObString::make_string("__idx_600001_fts_doc_word")),
          "set docword table name");
}

void add_schema_column(
    ObTableSchema &schema,
    ObIAllocator &allocator,
    const uint64_t column_id,
    const ObObjType type,
    const int64_t flags,
    const char *name,
    const int64_t rowkey_position,
    const ObCollationType collation = CS_TYPE_BINARY,
    const int64_t data_length = 0)
{
  ObColumnSchemaV2 column(&allocator);
  column.set_table_id(schema.get_table_id());
  column.set_column_id(column_id);
  column.set_data_type(type);
  column.set_column_flags(flags);
  column.set_nullable(false);
  column.set_rowkey_position(rowkey_position);
  if (ObVarcharType == type) {
    column.set_data_length(data_length);
    column.set_collation_type(collation);
    column.set_charset_type(ObCharset::charset_type_by_coll(collation));
  }
  require(OB_SUCCESS == column.set_column_name(name), "set runtime schema column name");
  require(OB_SUCCESS == schema.add_column(column), "add runtime schema column");
  if (column_id > schema.get_max_used_column_id()) {
    schema.set_max_used_column_id(column_id);
  }
}

uint64_t build_doc_word_schema(
    ObTableSchema &schema,
    ObIAllocator &allocator,
    const ObDocIDType doc_id_type,
    const bool direct_marker = true,
    const bool reverse_rowkeys = false,
    const ObIndexType index_type = INDEX_TYPE_FTS_DOC_WORD_LOCAL)
{
  init_doc_word_schema(schema, index_type);
  uint64_t doc_id_col_id = OB_APP_MIN_COLUMN_ID;
  ObObjType doc_id_obj_type = ObIntType;
  int64_t doc_id_flags = 0;
  ObCollationType doc_id_collation = CS_TYPE_BINARY;
  int64_t doc_id_length = 0;
  if (ObDocIDType::TABLET_SEQUENCE == doc_id_type) {
    doc_id_col_id = OB_APP_MIN_COLUMN_ID + 2;
    doc_id_obj_type = ObVarcharType;
    doc_id_flags = GENERATED_DOC_ID_COLUMN_FLAG;
    doc_id_length = OB_DOC_ID_COLUMN_BYTE_LENGTH;
  } else if (ObDocIDType::HIDDEN_INC_PK == doc_id_type) {
    doc_id_col_id = OB_HIDDEN_PK_INCREMENT_COLUMN_ID;
    doc_id_obj_type = ObUInt64Type;
  } else if (ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK == doc_id_type) {
    doc_id_obj_type = ObUInt64Type;
    doc_id_flags = direct_marker ? FTS_DIRECT_DOC_ID_COLUMN_FLAG : 0;
  } else {
    doc_id_flags = direct_marker ? FTS_DIRECT_DOC_ID_COLUMN_FLAG : 0;
  }
  const uint64_t word_col_id = OB_APP_MIN_COLUMN_ID + 1;
  add_schema_column(schema, allocator, doc_id_col_id, doc_id_obj_type,
                    doc_id_flags, "doc_id", reverse_rowkeys ? 2 : 1,
                    doc_id_collation, doc_id_length);
  add_schema_column(schema, allocator, word_col_id, ObVarcharType,
                    GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word",
                    reverse_rowkeys ? 1 : 2, CS_TYPE_UTF8MB4_BIN, 128);
  add_schema_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 3, ObUInt64Type,
                    GENERATED_FTS_WORD_COUNT_COLUMN_FLAG, "word_count", 0);
  add_schema_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 4, ObUInt64Type,
                    GENERATED_FTS_DOC_LENGTH_COLUMN_FLAG, "doc_length", 0);
  require(schema.is_valid(), "runtime docword schema is valid");
  return doc_id_col_id;
}

void test_doc_word_classifier()
{
  ObArenaAllocator allocator;
  const ObDocIDType types[] = {
      ObDocIDType::TABLET_SEQUENCE,
      ObDocIDType::HIDDEN_INC_PK,
      ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
      ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
  };
  for (const ObDocIDType expected_type : types) {
    ObTableSchema schema(&allocator);
    const uint64_t expected_doc_id = build_doc_word_schema(schema, allocator, expected_type);
    ObDocIDType actual_type = ObDocIDType::INVALID;
    uint64_t doc_id_col_id = OB_INVALID_ID;
    uint64_t word_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, actual_type, doc_id_col_id, word_col_id),
            "classify persisted docword schema");
    require(expected_type == actual_type
            && expected_doc_id == doc_id_col_id
            && OB_APP_MIN_COLUMN_ID + 1 == word_col_id,
            "persisted docword schema identity");
  }

  {
    ObTableSchema schema(&allocator);
    build_doc_word_schema(schema, allocator, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, false);
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, doc_id, word),
            "reject missing direct marker");
  }
  {
    ObTableSchema schema(&allocator);
    build_doc_word_schema(schema, allocator, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, true, true);
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, doc_id, word),
            "reject wrong docword rowkey order");
  }
  {
    ObTableSchema schema(&allocator);
    const uint64_t doc_id = build_doc_word_schema(
        schema, allocator, ObDocIDType::TABLET_SEQUENCE);
    schema.get_column_schema(doc_id)->set_data_length(8);
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t actual_doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, actual_doc_id, word),
            "reject wrong sequence length");
  }
  {
    ObTableSchema schema(&allocator);
    const uint64_t doc_id = build_doc_word_schema(
        schema, allocator, ObDocIDType::TABLET_SEQUENCE);
    schema.get_column_schema(doc_id)->set_collation_type(CS_TYPE_UTF8MB4_BIN);
    schema.get_column_schema(doc_id)->set_charset_type(CHARSET_UTF8MB4);
    require(schema.is_valid(), "nonbinary sequence fixture remains valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t actual_doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, actual_doc_id, word),
            "reject nonbinary sequence collation");
  }
  {
    ObTableSchema schema(&allocator);
    const uint64_t doc_id = build_doc_word_schema(
        schema, allocator, ObDocIDType::HIDDEN_INC_PK);
    schema.get_column_schema(doc_id)->set_data_type(ObIntType);
    require(schema.is_valid(), "signed hidden fixture remains valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t actual_doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, actual_doc_id, word),
            "reject signed hidden doc ID metadata");
  }
  {
    ObTableSchema schema(&allocator);
    build_doc_word_schema(schema, allocator, ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                          true, false, INDEX_TYPE_FTS_INDEX_LOCAL);
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t doc_id = OB_INVALID_ID;
    uint64_t word = OB_INVALID_ID;
    require(OB_SUCCESS != storage::ObFTDocWordScanIterator::classify_doc_word_schema(
                schema, type, doc_id, word),
            "reject non-docword auxiliary schema");
  }
}

void assert_range_value(
    const ObNewRange &range,
    const ObObjType expected_type,
    const int64_t signed_value,
    const uint64_t unsigned_value,
    const ObString *string_value)
{
  const ObObj &start = range.start_key_.get_obj_ptr()[0];
  const ObObj &end = range.end_key_.get_obj_ptr()[0];
  require(expected_type == start.get_type() && expected_type == end.get_type(),
          "range ObObj type");
  if (ObIntType == expected_type) {
    require(signed_value == start.get_int() && signed_value == end.get_int(),
            "signed range value");
  } else if (ObUInt64Type == expected_type) {
    require(unsigned_value == start.get_uint64() && unsigned_value == end.get_uint64(),
            "unsigned range value");
  } else {
    require(nullptr != string_value
            && 0 == start.get_string().compare(*string_value)
            && 0 == end.get_string().compare(*string_value)
            && CS_TYPE_BINARY == start.get_collation_type()
            && CS_TYPE_BINARY == end.get_collation_type(),
            "sequence range value");
  }
  require(range.border_flag_.inclusive_start() && range.border_flag_.inclusive_end(),
          "range bounds are inclusive");
  require(range.start_key_.get_obj_ptr()[1].is_min_value()
          && range.end_key_.get_obj_ptr()[1].is_max_value(),
          "range word bounds are min and max");
}

void test_doc_word_ranges()
{
  ObArenaAllocator allocator;
  ObArray<ObNewRange> ranges;
  const uint64_t table_id = 600101;

  int64_t signed_values[] = {INT64_MIN, -1, 0, INT64_MAX};
  for (const int64_t expected_value : signed_values) {
    int64_t value = expected_value;
    ObDatum datum(reinterpret_cast<const char *>(&value), 0, false);
    datum.set_int(value);
    ranges.reset();
    require(OB_SUCCESS == storage::ObFTDocWordScanIterator::build_doc_word_key_range(
                table_id, ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                datum, allocator, ranges),
            "build signed docword range");
    require(1 == ranges.count(), "one signed docword range");
    assert_range_value(ranges.at(0), ObIntType, value, 0, nullptr);
  }

  uint64_t unsigned_values[] = {0, static_cast<uint64_t>(INT64_MAX) + 1, UINT64_MAX};
  for (const uint64_t expected_value : unsigned_values) {
    uint64_t value = expected_value;
    ObDatum datum(reinterpret_cast<const char *>(&value), 0, false);
    datum.set_uint(value);
    ranges.reset();
    require(OB_SUCCESS == storage::ObFTDocWordScanIterator::build_doc_word_key_range(
                table_id, ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
                datum, allocator, ranges),
            "build unsigned docword range");
    require(1 == ranges.count(), "one unsigned docword range");
    assert_range_value(ranges.at(0), ObUInt64Type, 0, value, nullptr);
  }

  uint64_t hidden_value = UINT64_MAX;
  ObDatum hidden_datum(reinterpret_cast<const char *>(&hidden_value), 0, false);
  hidden_datum.set_uint(hidden_value);
  ranges.reset();
  require(OB_SUCCESS == storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::HIDDEN_INC_PK,
              hidden_datum, allocator, ranges),
          "build hidden docword range");
  assert_range_value(ranges.at(0), ObUInt64Type, 0, hidden_value, nullptr);

  ObDocId sequence_values[] = {ObDocId(1, 9), ObDocId(2, 1)};
  for (const ObDocId &sequence : sequence_values) {
    const ObString sequence_string = sequence.get_string();
    ObDatum datum;
    datum.set_string(sequence_string);
    ranges.reset();
    require(OB_SUCCESS == storage::ObFTDocWordScanIterator::build_doc_word_key_range(
                table_id, ObDocIDType::TABLET_SEQUENCE,
                datum, allocator, ranges),
            "build sequence docword range");
    require(1 == ranges.count(), "one sequence docword range");
    assert_range_value(ranges.at(0), ObVarcharType, 0, 0, &sequence_string);
  }
  char zero_sequence[OB_DOC_ID_COLUMN_BYTE_LENGTH] = {0};
  ObString zero_string(sizeof(zero_sequence), zero_sequence);
  ObDatum zero_datum;
  zero_datum.set_string(zero_string);
  ranges.reset();
  require(OB_SUCCESS == storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::TABLET_SEQUENCE,
              zero_datum, allocator, ranges),
          "build zero sequence docword range");
  assert_range_value(ranges.at(0), ObVarcharType, 0, 0, &zero_string);

  const int64_t initial_count = ranges.count();
  ObDatum null_datum;
  null_datum.set_null();
  require(OB_SUCCESS != storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::TABLET_SEQUENCE,
              null_datum, allocator, ranges),
          "reject null range payload");
  require(initial_count == ranges.count(), "null payload appends no range");
  ObDatum malformed(nullptr, OB_DOC_ID_COLUMN_BYTE_LENGTH, false);
  require(OB_SUCCESS != storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::TABLET_SEQUENCE,
              malformed, allocator, ranges),
          "reject null range pointer");
  require(initial_count == ranges.count(), "malformed payload appends no range");
  char wrong_length[8] = {0};
  ObDatum wrong_length_datum(wrong_length, sizeof(wrong_length), false);
  require(OB_SUCCESS != storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::TABLET_SEQUENCE,
              wrong_length_datum, allocator, ranges),
          "reject wrong sequence length");
  require(initial_count == ranges.count(), "wrong length appends no range");
  char wrong_numeric_length[sizeof(uint32_t)] = {0};
  ObDatum wrong_numeric_datum(
      wrong_numeric_length, sizeof(wrong_numeric_length), false);
  require(OB_SUCCESS != storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
              wrong_numeric_datum, allocator, ranges),
          "reject wrong numeric length");
  require(initial_count == ranges.count(), "wrong numeric length appends no range");
  require(OB_SUCCESS != storage::ObFTDocWordScanIterator::build_doc_word_key_range(
              table_id, ObDocIDType::INVALID,
              zero_datum, allocator, ranges),
          "reject invalid doc ID type");
  require(initial_count == ranges.count(), "invalid type appends no range");
}

} // namespace
} // namespace oceanbase

int main()
{
  oceanbase::test_doc_id_ownership();
  oceanbase::test_merge_adapter();
  oceanbase::test_sparse_daat_native_projection(false, 2);
  oceanbase::test_sparse_daat_native_projection(false, 16);
  oceanbase::test_sparse_daat_native_projection(true, 2);
  oceanbase::test_sparse_daat_native_projection(true, 16);
  oceanbase::test_sparse_daat_legacy_projection();
  oceanbase::test_match_native_projection(false, 2);
  oceanbase::test_match_native_projection(false, 16);
  oceanbase::test_match_native_projection(true, 2);
  oceanbase::test_match_native_projection(true, 16);
  oceanbase::test_match_legacy_projection();
  oceanbase::test_kernel_comparator();
  oceanbase::test_functional_domain_expr_alignment();
  oceanbase::test_functional_child_key_sorting();
  oceanbase::test_functional_current_row_frame_capture();
  oceanbase::test_functional_native_rowkey_capture();
  oceanbase::test_ir_scan_function_lookup_rowkey_validation();
  oceanbase::test_match_child_shapes_and_sources();
  oceanbase::test_match_score_canonical_domain_projection();
  oceanbase::test_doc_word_classifier();
  oceanbase::test_doc_word_ranges();
  oceanbase::test_match_minmax_getter_matrix();
  std::puts("fts_direct_pk_runtime_test: PASS");
  return 0;
}
