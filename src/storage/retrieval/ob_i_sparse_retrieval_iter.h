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

#ifndef OB_I_SPARSE_RETRIEVAL_MERGE_ITER_H_
#define OB_I_SPARSE_RETRIEVAL_MERGE_ITER_H_

#include "share/ob_define.h"
#include "query/das/ob_das_id_protocol.h"

namespace oceanbase
{

namespace common
{
  struct ObLimitParam;
  struct ObDatum;
}
namespace sql
{
  class ObEvalCtx;
  class ObExpr;
  struct ObDatumMeta;
}
namespace storage
{
using sql::ObDocIdExt;
using sql::ObDatumMeta;
using sql::ObEvalCtx;
using sql::ObExpr;
class ObMaxScoreTuple;

class ObISparseRetrievalDimIter
{
public:
  ObISparseRetrievalDimIter() {}
  virtual ~ObISparseRetrievalDimIter() {}

  // basic iterator interface
  virtual int get_next_row() = 0;
  virtual int get_next_batch(const int64_t capacity, int64_t &count) = 0;
  // iterface for dynamic pruning
  virtual int advance_to(const ObDatum &id_datum)
  {
    UNUSED(id_datum);
    return OB_NOT_IMPLEMENT;
  }
  TO_STRING_EMPTY();
private:
  DISALLOW_COPY_AND_ASSIGN(ObISparseRetrievalDimIter);
};

class ObISRDaaTDimIter : public ObISparseRetrievalDimIter
{
public:
  ObISRDaaTDimIter() : ObISparseRetrievalDimIter() {}
  virtual ~ObISRDaaTDimIter() {}
  // DaaT dimension iterator does not need explicit vectorized batch interface, but can process
  //  and buffer batched row in inner implementation.
  virtual int get_next_batch(const int64_t capacity, int64_t &count) override
  {
    return OB_NOT_IMPLEMENT;
  }
  // interface for daat processing
  virtual int get_curr_score(double &score) const = 0;
  virtual int get_curr_id(const ObDatum *&datum) const = 0;
  // Consume already buffered rows whose ids are strictly less than exclusive_upper_bound.
  // The default implementation leaves the iterator unchanged.
  virtual int consume_cached_rows_before(
      const ObDatum *exclusive_upper_bound,
      const int64_t max_rows,
      int64_t &consumed)
  {
    UNUSEDx(exclusive_upper_bound, max_rows);
    consumed = 0;
    return OB_SUCCESS;
  }
  // Add already buffered signed integer ids in [base, base + width) to bits.
  // The default implementation leaves both the iterator and bitmap unchanged.
  virtual int consume_cached_native_window(
      const uint64_t base,
      const int64_t width,
      uint64_t *bits,
      const int64_t word_cnt,
      int64_t &consumed)
  {
    UNUSEDx(base, width, bits, word_cnt);
    consumed = 0;
    return OB_SUCCESS;
  }
  // interface for plain dynamic pruning algorithms such as WAND and MaxScore
  virtual int get_dim_max_score(double &score)
  {
    return OB_NOT_SUPPORTED;
  }
  TO_STRING_EMPTY();
private:
  DISALLOW_COPY_AND_ASSIGN(ObISRDaaTDimIter);
};

class ObISRDimBlockMaxIter : public ObISRDaaTDimIter
{
public :
  ObISRDimBlockMaxIter() : ObISRDaaTDimIter() {}
  virtual ~ObISRDimBlockMaxIter() {}

  // interfaces for Block-Max dynamic pruning such as BMW and BMM
  virtual int advance_shallow(const ObDatum &id_datum, const bool inclusive) = 0;
  virtual int get_curr_block_max_info(const ObMaxScoreTuple *&max_score_tuple) = 0;
  virtual bool in_shallow_status() const = 0;
private:
  DISALLOW_COPY_AND_ASSIGN(ObISRDimBlockMaxIter);
};

struct ObSparseRetrievalMergeParam
{
  ObSparseRetrievalMergeParam()
    : dim_weights_(nullptr),
      limit_param_(nullptr),
      eval_ctx_(nullptr),
      id_proj_expr_(nullptr),
      relevance_expr_(nullptr),
      relevance_proj_expr_(nullptr),
      filter_expr_(nullptr),
      topk_limit_(0),
      field_boost_(1.0),
      max_batch_size_(1),
      minimum_should_match_(0),
      cached_run_enabled_(false),
      cardinality_only_(false)
  {}
  ~ObSparseRetrievalMergeParam() {}
  bool need_project_relevance() const { return relevance_proj_expr_ != nullptr; }
  bool need_filter() const { return filter_expr_ != nullptr; }
  bool need_pushdown_topk() const { return topk_limit_ > 0; }
  TO_STRING_KV(KPC_(dim_weights), KPC(limit_param_), KP_(eval_ctx),
      KP_(id_proj_expr), KP_(relevance_expr), KP_(relevance_proj_expr), KP_(filter_expr),
      K_(topk_limit), K_(max_batch_size), K_(minimum_should_match),
      K_(cached_run_enabled), K_(cardinality_only));
  const ObIArray<double> *dim_weights_; // score weight for each dimension
  const common::ObLimitParam *limit_param_;
  sql::ObEvalCtx *eval_ctx_;
  sql::ObExpr *id_proj_expr_;
  sql::ObExpr *relevance_expr_;
  sql::ObExpr *relevance_proj_expr_;
  sql::ObExpr *filter_expr_; // filter expr on score
  int64_t topk_limit_;
  double field_boost_;
  int64_t max_batch_size_;
  int64_t minimum_should_match_;
  bool cached_run_enabled_;
  bool cardinality_only_; // runtime-only; derived from an empty external result_output
};

class ObISparseRetrievalMergeIter
{
public:
  ObISparseRetrievalMergeIter() : input_row_cnt_(0), output_row_cnt_(0), is_inited_(false) {}
  virtual ~ObISparseRetrievalMergeIter() {}

  virtual void reuse(const bool switch_tablet = false) = 0;
  virtual void reset() = 0;
  virtual int get_next_row() = 0;
  virtual int get_next_rows(const int64_t capacity, int64_t &count) = 0;
  virtual int get_query_max_score(double &score) {
    return OB_NOT_SUPPORTED;
  }
  VIRTUAL_TO_STRING_KV(K_(input_row_cnt), K_(output_row_cnt));
public:
  inline static void set_datum_int(ObDatum &datum, const ObDocIdExt &id)
  {
    datum.set_int(id.get_datum().get_int());
  }
  inline static void set_datum_shallow(ObDatum &datum, const ObDocIdExt &id)
  {
    datum.set_datum(id.get_datum());
  }
protected:
  int64_t input_row_cnt_; // iterated row count
  int64_t output_row_cnt_; // projected row count
  bool is_inited_;
  DISALLOW_COPY_AND_ASSIGN(ObISparseRetrievalMergeIter);
};

} // namespace storage
} // namespace oceanbase

#endif
