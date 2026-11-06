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

#ifndef OB_DAS_FUNC_DATA_ITER_H_
#define OB_DAS_FUNC_DATA_ITER_H_

#include "sql/das/iter/ob_das_iter.h"
#include "sql/das/iter/ob_das_scan_iter.h"
#include "sql/das/iter/ob_das_text_retrieval_merge_iter.h"
#include "common/ob_tablet_id.h"
#include "data_plane/access/ob_table_scan_param.h"

namespace oceanbase
{
namespace sql
{

class ObDASScanCtDef;
class ObDASScanRtDef;
class ObDASFuncDataIterTestPeer;
class ObDASFuncDataIterParam final : public ObDASIterParam
{
public:
  ObDASFuncDataIterParam();
  ~ObDASFuncDataIterParam();

  virtual bool is_valid() const override
  {
    return ObDASIterParam::is_valid()
        && iter_count_ >= 1
        && nullptr != tr_merge_iters_
        && ((nullptr == func_domain_id_exprs_ || func_domain_id_exprs_->empty())
            ? nullptr != doc_id_expr_
            : func_domain_id_exprs_->count() == iter_count_);
  }
public:
  ObDASIter **tr_merge_iters_;
  int64_t iter_count_;
  const ObDASScanCtDef *main_lookup_ctdef_;
  ObDASScanRtDef *main_lookup_rtdef_;
  ObDASIter *main_lookup_iter_;
  ObExpr *doc_id_expr_;
  const ExprFixedArray *func_domain_id_exprs_;
  transaction::ObTxDesc *trans_desc_;
  transaction::ObTxReadSnapshot *snapshot_;
};

/**
 * FTS DATA Iter:
 *
 *
 *                  FTS_DATA_Iter                             
 *                /    |     |     \                          
 *             /      |       |       \
 *          /        |         |         \
 *       /          |           |           \                           
 *  TR_ITER1    TR_ITER2    TR_ITER3 ...  MAIN_LOOKUP_ITER(may be null) 
 * 
 **/

class ObDASFuncDataIter final : public ObDASIter
{
public:
  ObDASFuncDataIter();
  ~ObDASFuncDataIter();

  virtual int do_table_scan() override;
  virtual int rescan() override;
  virtual void clear_evaluated_flag() override;
  virtual int set_scan_rowkey(ObEvalCtx *eval_ctx,
                              const ObIArray<ObExpr *> &rowkey_exprs,
                              const ObDASScanCtDef *lookup_ctdef,
                              ObIAllocator *alloc,
                              int64_t group_id) override;
  // HNSW supplies a base rowkey without an evaluated expression frame.
  int set_native_scan_rowkey(const common::ObRowkey &rowkey);
  int64_t get_doc_id_count() const
  {
    return child_doc_ids_.empty() ? 0 : child_doc_ids_.at(0).count();
  }

  void set_tablet_id(const ObTabletID &tablet_id) { main_lookup_tablet_id_ = tablet_id; }
  bool has_main_lookup_iter() const { return nullptr != main_lookup_iter_; }
  storage::ObTableScanParam &get_main_lookup_scan_param() { return main_lookup_param_; }
  const ObDASScanCtDef *get_main_lookup_ctdef() { return main_lookup_ctdef_; }
  INHERIT_TO_STRING_KV("ObDASIter", ObDASIter,
                      K(main_lookup_param_),
                      KPC(main_lookup_iter_));
protected:
  virtual int inner_init(ObDASIterParam &param) override;
  virtual int inner_reuse() override;
  virtual int inner_release() override;
  virtual int inner_get_next_row() override;
  virtual int inner_get_next_rows(int64_t &count, int64_t capacity) override;
private:
  friend class ObDASFuncDataIterTestPeer;
  common::ObArenaAllocator &get_arena_allocator() { return merge_memctx_->get_arena_allocator(); }
  int init_main_lookup_scan_param(
        storage::ObTableScanParam &param,
        const ObDASScanCtDef *ctdef,
        ObDASScanRtDef *rtdef,
        transaction::ObTxDesc *trans_desc,
        transaction::ObTxReadSnapshot *snapshot);
  int build_tr_merge_iters_rangekey();
  int append_doc_ids(const common::ObIArray<ObDocIdExt> &row_doc_ids);
  static bool is_valid_doc_id_meta(const ObDatumMeta &meta);
  static int sort_doc_ids(
      ObSEArray<std::pair<ObDocIdExt, int>, 4> &doc_ids,
      common::ObDatumCmpFuncType cmp_func,
      const common::ObDatumAccessContext *datum_access_ctx);
  struct FtsDocIdCmp
  {
    FtsDocIdCmp(common::ObDatumCmpFuncType cmp_func,
                const common::ObDatumAccessContext *datum_access_ctx,
                int *ret)
    {
      cmp_func_ = cmp_func;
      datum_access_ctx_ = datum_access_ctx;
      err_code_ = ret;
    }

    bool operator()(const std::pair<ObDocIdExt, int> &a, const std::pair<ObDocIdExt, int> &b) const
    {
      int ret = OB_SUCCESS;
      int tmp_ret = 0;
      if (OB_FAIL(cmp_func_(
              a.first.get_datum(), b.first.get_datum(), tmp_ret,
              datum_access_ctx_))) {
      }
      *err_code_ = *err_code_ == OB_SUCCESS ? ret : *err_code_;
      return tmp_ret < 0;
    }
    int *err_code_;
  private:
    common::ObDatumCmpFuncType cmp_func_;
    const common::ObDatumAccessContext *datum_access_ctx_;
  };
private:
  ObSEArray<ObExpr *, 4> domain_id_exprs_;
  ObSEArray<common::ObDatumCmpFuncType, 4> cmp_funcs_;
  ObSEArray<ObSEArray<std::pair<ObDocIdExt, int>, 4>, 4> child_doc_ids_;
  ObDASIter **tr_merge_iters_;
  int64_t iter_count_;
  const ObDASScanCtDef *main_lookup_ctdef_;
  ObDASScanRtDef *main_lookup_rtdef_;
  ObDASIter *main_lookup_iter_;
  ObTabletID main_lookup_tablet_id_;
  storage::ObTableScanParam main_lookup_param_;
  lib::MemoryContext merge_memctx_;
  int64_t read_count_;
  bool start_table_scan_;
};

} // end namespace sql
} // end namespace oceanbase
#endif // OB_DAS_FUNC_DATA_ITER_H_
