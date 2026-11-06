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

#define USING_LOG_PREFIX SQL_DAS

#include "sql/das/iter/ob_das_func_data_iter.h"
#include "sql/das/iter/ob_das_iter_define.h"
#include "sql/das/ob_das_scan_op.h"
#include "sql/engine/ob_exec_context.h"
#include "sql/das/iter/sparse_retrieval/ob_das_tr_merge_iter.h"

using namespace oceanbase::common;

namespace oceanbase
{
namespace sql
{

ObDASFuncDataIterParam::ObDASFuncDataIterParam()
  : ObDASIterParam(ObDASIterType::DAS_ITER_FUNC_DATA),
    tr_merge_iters_(nullptr),
    iter_count_(0),
    main_lookup_ctdef_(nullptr),
    main_lookup_rtdef_(nullptr),
    main_lookup_iter_(nullptr),
    doc_id_expr_(nullptr),
    func_domain_id_exprs_(nullptr),
    trans_desc_(nullptr),
    snapshot_(nullptr)
{}

ObDASFuncDataIterParam::~ObDASFuncDataIterParam()
{
}

ObDASFuncDataIter::ObDASFuncDataIter()
   :ObDASIter(),
    domain_id_exprs_(),
    cmp_funcs_(),
    child_doc_ids_(),
    tr_merge_iters_(nullptr),
    iter_count_(0),
    main_lookup_ctdef_(nullptr),
    main_lookup_rtdef_(nullptr),
    main_lookup_iter_(nullptr),
    main_lookup_tablet_id_(0),
    main_lookup_param_(),
    merge_memctx_(),
    read_count_(0),
    start_table_scan_(false)
  {}

ObDASFuncDataIter::~ObDASFuncDataIter()
{
}

int ObDASFuncDataIter::do_table_scan()
{
  int ret = OB_SUCCESS;
  start_table_scan_ = true;
  if (OB_ISNULL(tr_merge_iters_) || OB_UNLIKELY(iter_count_ <= 0)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(build_tr_merge_iters_rangekey())) {
  } else {
    if (nullptr != main_lookup_iter_) {
      if (OB_UNLIKELY(!main_lookup_tablet_id_.is_valid())) {
        ret = OB_ERR_UNEXPECTED;
      } else {
        main_lookup_param_.tablet_id_ = main_lookup_tablet_id_;
        if (OB_FAIL(main_lookup_iter_->do_table_scan())) {
        }
      }
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
      if (OB_FAIL(tr_merge_iters_[i]->do_table_scan())) {
      }
    }
  }
  return ret;
}

int ObDASFuncDataIter::rescan()
{
  int ret = OB_SUCCESS;
  if (OB_ISNULL(tr_merge_iters_) || OB_UNLIKELY(iter_count_ <= 0)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(build_tr_merge_iters_rangekey())) {
  } else if (!start_table_scan_) {
    ret = OB_ERR_UNEXPECTED;
  } else if (nullptr != main_lookup_iter_ && OB_FAIL(main_lookup_iter_->rescan())) {
  } else {
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
      if (OB_FAIL(tr_merge_iters_[i]->rescan())) {
      }
    }
  }
  return ret;
}

void ObDASFuncDataIter::clear_evaluated_flag()
{
  if (OB_NOT_NULL(main_lookup_iter_)) {
    main_lookup_iter_->clear_evaluated_flag();
  }
  for (int64_t i = 0; i < iter_count_; i++) {
    if (OB_NOT_NULL(tr_merge_iters_[i])) {
      tr_merge_iters_[i]->clear_evaluated_flag();
    }
  }
}

int ObDASFuncDataIter::set_scan_rowkey(ObEvalCtx *eval_ctx,
                                       const ObIArray<ObExpr *> &rowkey_exprs,
                                       const ObDASScanCtDef *lookup_ctdef,
                                       ObIAllocator *alloc,
                                       int64_t group_id)
{
  int ret = OB_SUCCESS;
  ObSEArray<ObDocIdExt, 4> row_doc_ids;
  if (OB_ISNULL(eval_ctx) || OB_UNLIKELY(1 != rowkey_exprs.count())
      || OB_UNLIKELY(domain_id_exprs_.count() != iter_count_)
      || OB_UNLIKELY(child_doc_ids_.count() != iter_count_)) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; ++i) {
      ObDocIdExt doc_id;
      ObDatum &col_datum = domain_id_exprs_.at(i)->locate_expr_datum(*eval_ctx);
      if (OB_FAIL(doc_id.from_datum(col_datum))) {
      } else if (OB_FAIL(row_doc_ids.push_back(doc_id))) {
      }
    }
    if (OB_SUCC(ret) && OB_FAIL(append_doc_ids(row_doc_ids))) {
    }
  }
  if (OB_SUCC(ret) && has_main_lookup_iter() && nullptr != lookup_ctdef
      && OB_FAIL(main_lookup_iter_->set_scan_rowkey(eval_ctx, rowkey_exprs, lookup_ctdef, alloc, group_id))) {
  }
  return ret;
}

int ObDASFuncDataIter::set_native_scan_rowkey(const ObRowkey &rowkey)
{
  int ret = OB_SUCCESS;
  ObSEArray<ObDocIdExt, 4> row_doc_ids;
  ObDocIdExt doc_id;
  if (OB_UNLIKELY(1 != rowkey.get_obj_cnt()) || OB_ISNULL(rowkey.ptr())
      || OB_UNLIKELY(has_main_lookup_iter()) || OB_UNLIKELY(iter_count_ <= 0)
      || OB_UNLIKELY(domain_id_exprs_.count() != iter_count_)) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    const ObObj &key = *rowkey.ptr();
    if (OB_UNLIKELY(ObIntType != key.get_type() && ObUInt64Type != key.get_type())) {
      ret = OB_INVALID_ARGUMENT;
    } else if (OB_FAIL(doc_id.from_obj(key))) {
    }
    // Sequence or mixed children must use the mapping lookup iterator, which
    // evaluates each child's domain expression through set_scan_rowkey().
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; ++i) {
      if (OB_ISNULL(domain_id_exprs_.at(i))
          || OB_UNLIKELY(domain_id_exprs_.at(i)->datum_meta_.type_ != key.get_type())) {
        ret = OB_INVALID_ARGUMENT;
      } else if (OB_FAIL(row_doc_ids.push_back(doc_id))) {
      }
    }
    if (OB_SUCC(ret) && OB_FAIL(append_doc_ids(row_doc_ids))) {
    }
  }
  return ret;
}

int ObDASFuncDataIter::append_doc_ids(const ObIArray<ObDocIdExt> &row_doc_ids)
{
  int ret = OB_SUCCESS;
  const int64_t ordinal = get_doc_id_count();
  int64_t appended_count = 0;
  if (OB_UNLIKELY(iter_count_ <= 0 || row_doc_ids.count() != iter_count_
      || child_doc_ids_.count() != iter_count_)) {
    ret = OB_INVALID_ARGUMENT;
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; ++i) {
    if (OB_UNLIKELY(child_doc_ids_.at(i).count() != ordinal)) {
      ret = OB_ERR_UNEXPECTED;
    } else if (OB_FAIL(child_doc_ids_.at(i).push_back(
                   std::make_pair(row_doc_ids.at(i), ordinal)))) {
    } else {
      ++appended_count;
    }
  }
  if (OB_FAIL(ret)) {
    for (int64_t i = 0; i < appended_count; ++i) {
      child_doc_ids_.at(i).pop_back();
    }
  }
  return ret;
}

int ObDASFuncDataIter::inner_init(ObDASIterParam &param)
{
  int ret = OB_SUCCESS;
  if (OB_UNLIKELY(ObDASIterType::DAS_ITER_FUNC_DATA != param.type_)) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    ObDASFuncDataIterParam &merge_param = static_cast<ObDASFuncDataIterParam &>(param);
    lib::ContextParam param;
    param.set_mem_attr("FTSMerge", ObCtxIds::DEFAULT_CTX_ID).set_properties(lib::USE_TL_PAGE_OPTIONAL);
    if (OB_FAIL(CURRENT_CONTEXT->CREATE_CONTEXT(merge_memctx_, param))) {
    } else {
      tr_merge_iters_ = merge_param.tr_merge_iters_;
      iter_count_ = merge_param.iter_count_;
      main_lookup_ctdef_ = merge_param.main_lookup_ctdef_;
      main_lookup_rtdef_ = merge_param.main_lookup_rtdef_;
      main_lookup_iter_ = merge_param.main_lookup_iter_;
      read_count_ = 0;
      const bool use_legacy_expr = OB_ISNULL(merge_param.func_domain_id_exprs_)
          || merge_param.func_domain_id_exprs_->empty();
      if ((!use_legacy_expr && merge_param.func_domain_id_exprs_->count() != iter_count_)
          || (use_legacy_expr && OB_ISNULL(merge_param.doc_id_expr_))) {
        ret = OB_ERR_UNEXPECTED;
      }
      for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; ++i) {
        ObExpr *expr = use_legacy_expr
            ? merge_param.doc_id_expr_ : merge_param.func_domain_id_exprs_->at(i);
        common::ObDatumBasicFuncs *basic_funcs = nullptr;
        ObSEArray<std::pair<ObDocIdExt, int>, 4> doc_ids;
        if (OB_ISNULL(expr) || OB_UNLIKELY(!is_valid_doc_id_meta(expr->datum_meta_))) {
          ret = OB_ERR_UNEXPECTED;
        } else if (OB_ISNULL(basic_funcs = ObDatumFuncs::get_basic_func(
                       expr->datum_meta_.type_, expr->datum_meta_.cs_type_))
                   || OB_ISNULL(basic_funcs->null_first_cmp_)) {
          ret = OB_ERR_UNEXPECTED;
        } else if (OB_FAIL(domain_id_exprs_.push_back(expr))) {
        } else if (OB_FAIL(cmp_funcs_.push_back(basic_funcs->null_first_cmp_))) {
        } else if (OB_FAIL(child_doc_ids_.push_back(doc_ids))) {
        }
      }
      if (OB_SUCC(ret) && main_lookup_iter_
          && OB_FAIL(init_main_lookup_scan_param(main_lookup_param_,
                                                 main_lookup_ctdef_,
                                                 main_lookup_rtdef_,
                                                 merge_param.trans_desc_,
                                                 merge_param.snapshot_))) {
      }
    }
  }
  return ret;
}

int ObDASFuncDataIter::inner_reuse()
{
  int ret = OB_SUCCESS;
  for (int64_t i = 0; i < child_doc_ids_.count(); ++i) {
    child_doc_ids_.at(i).reuse();
  }
  read_count_ = 0;
  if (!start_table_scan_) {
  } else if (OB_NOT_NULL(main_lookup_iter_)) {
    ObDASScanIter *main_lookup_iter = static_cast<ObDASScanIter *>(main_lookup_iter_);
    storage::ObTableScanParam &main_lookup_scan_param = main_lookup_iter->get_scan_param();
    if (OB_UNLIKELY(&main_lookup_param_ != &main_lookup_iter->get_scan_param())) {
      ret = OB_ERR_UNEXPECTED;
    } else {
      const ObTabletID &old_tablet_id = main_lookup_param_.tablet_id_;
      main_lookup_param_.need_switch_param_ = main_lookup_param_.need_switch_param_ ||
          ((old_tablet_id.is_valid() && old_tablet_id != main_lookup_tablet_id_) ? true : false);
      main_lookup_param_.tablet_id_ = main_lookup_tablet_id_;
      if (!main_lookup_param_.key_ranges_.empty()) {
        main_lookup_param_.key_ranges_.reuse();
      }
      if (OB_FAIL(main_lookup_iter_->reuse())) {
      }
    }
  }

  if (!start_table_scan_) {
  } else if (OB_FAIL(ret)) {
  } else if (OB_ISNULL(merge_memctx_)) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
      if (OB_NOT_NULL(tr_merge_iters_[i])) {
        tr_merge_iters_[i]->reuse();
      } else {
        ret = OB_ERR_UNEXPECTED;
      }
    }
    merge_memctx_->reset_remain_one_page();
  }
  return ret;
}

int ObDASFuncDataIter::inner_release()
{
  int ret = OB_SUCCESS;
  if (OB_NOT_NULL(merge_memctx_)) {
    DESTROY_CONTEXT(merge_memctx_);
    merge_memctx_ = nullptr;
  }
  if (OB_NOT_NULL(main_lookup_iter_)) {
    main_lookup_iter_ = nullptr;
  }
  for (int64_t i = 0; i < iter_count_; i++) {
    if (OB_NOT_NULL(tr_merge_iters_[i])) {
      tr_merge_iters_[i] = nullptr;
    }
  }
  domain_id_exprs_.reset();
  cmp_funcs_.reset();
  for (int64_t i = 0; i < child_doc_ids_.count(); ++i) {
    child_doc_ids_.at(i).reset();
  }
  child_doc_ids_.reset();
  main_lookup_param_.destroy_schema_guard();
  main_lookup_param_.snapshot_.reset();
  main_lookup_param_.destroy();
  read_count_ = 0;
  start_table_scan_ = false;
  return ret;
}

int ObDASFuncDataIter::inner_get_next_row()
{
  int ret = OB_SUCCESS;
  int64_t default_size = get_doc_id_count();
  bool iter_end = false;
  if (OB_ISNULL(tr_merge_iters_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_UNLIKELY(1 != default_size)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (main_lookup_iter_ && OB_FAIL(main_lookup_iter_->get_next_row())) {
    if (OB_ITER_END != ret) {
    } else {
      ret = OB_SUCCESS;
    }
  }

  for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
    if (OB_FAIL(tr_merge_iters_[i]->get_next_row())) {
      if (OB_ITER_END != ret) {
      } else {
        ret = OB_SUCCESS;
        iter_end = true;
      }
    }
  }
  if (OB_SUCC(ret) && iter_end) {
    ret = OB_ITER_END;
  }
  return ret;
}

int ObDASFuncDataIter::inner_get_next_rows(int64_t &count, int64_t capacity)
{
  int ret = OB_SUCCESS;
  int64_t main_lookup_count = 0;
  int64_t tr_merge_count = 0;
  int64_t default_size = get_doc_id_count();

  if (OB_ISNULL(tr_merge_iters_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_NOT_NULL(main_lookup_iter_)) {
    while (OB_SUCC(ret) && main_lookup_count == 0) {
      if (OB_FAIL(main_lookup_iter_->get_next_rows(main_lookup_count, capacity))) {
        if (OB_ITER_END != ret) {
        }
      }
    }
    if (OB_ITER_END == ret) {
      ret = OB_SUCCESS;
    }
  }
  if (OB_SUCC(ret) && OB_UNLIKELY(main_lookup_iter_ && default_size < main_lookup_count + read_count_)) {
    ret = OB_ERR_UNEXPECTED;
  }

  int tmp_count = 0;
  int tr_merge_capacity = main_lookup_count != 0 ? OB_MIN(capacity, main_lookup_count) : capacity;
  for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
    tr_merge_count = 0;
    if (OB_FAIL(tr_merge_iters_[i]->get_next_rows(tr_merge_count, tr_merge_capacity))) {
      if (OB_ITER_END != ret) {
      } else {
        ret = OB_SUCCESS;
      }
    }
    if (OB_FAIL(ret)) {
    } else if (OB_UNLIKELY(tmp_count != 0 && tmp_count != tr_merge_count)) {
      ret = OB_ERR_UNEXPECTED;
    } else if (OB_UNLIKELY(0 != tr_merge_count &&
                           tr_merge_count != tr_merge_capacity &&
                           tr_merge_count + read_count_ != default_size)) {
      ret = OB_ERR_UNEXPECTED;
    } else {
      tmp_count = tr_merge_count;
    }
  }
  if (OB_SUCC(ret) && main_lookup_iter_ && tr_merge_count != main_lookup_count) {
    ret = OB_ERR_UNEXPECTED;
  }
  if (OB_SUCC(ret)) {
    count = tr_merge_count;
    if (0 == tr_merge_count) {
      ret = OB_ITER_END;
    } else {
      read_count_ = read_count_ + count;
    }
  }
  return ret;
}

int ObDASFuncDataIter::build_tr_merge_iters_rangekey()
{
  int ret = OB_SUCCESS;
  const common::ObDatumAccessContext *datum_access_ctx = nullptr;
  if (OB_ISNULL(tr_merge_iters_)
      || OB_UNLIKELY(child_doc_ids_.count() != iter_count_)
      || OB_UNLIKELY(cmp_funcs_.count() != iter_count_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_ISNULL(eval_ctx_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(eval_ctx_->get_datum_access_ctx(datum_access_ctx))) {
  } else {
    const int64_t expected_count = get_doc_id_count();
    for (int64_t i = 0; OB_SUCC(ret) && i < iter_count_; i++) {
      ObSEArray<std::pair<ObDocIdExt, int>, 4> &doc_ids = child_doc_ids_.at(i);
      ObDASTRMergeIter *tr_merge_iter = static_cast<ObDASTRMergeIter *>(tr_merge_iters_[i]);
      if (OB_UNLIKELY(doc_ids.count() != expected_count)) {
        ret = OB_ERR_UNEXPECTED;
      } else if (OB_FAIL(sort_doc_ids(doc_ids, cmp_funcs_.at(i), datum_access_ctx))) {
      } else if (OB_ISNULL(tr_merge_iter)) {
        ret = OB_ERR_UNEXPECTED;
      } else if (OB_FAIL(tr_merge_iter->set_children_iter_rangekey(doc_ids, doc_ids.count()))) {
      }
    }
  }
  return ret;
}

bool ObDASFuncDataIter::is_valid_doc_id_meta(const ObDatumMeta &meta)
{
  return ObIntType == meta.type_
      || ObUInt64Type == meta.type_
      || (ObVarcharType == meta.type_ && CS_TYPE_BINARY == meta.cs_type_);
}

int ObDASFuncDataIter::sort_doc_ids(
    ObSEArray<std::pair<ObDocIdExt, int>, 4> &doc_ids,
    common::ObDatumCmpFuncType cmp_func,
    const common::ObDatumAccessContext *datum_access_ctx)
{
  int ret = OB_SUCCESS;
  if (OB_ISNULL(cmp_func) || OB_ISNULL(datum_access_ctx)) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    lib::ob_sort(doc_ids.begin(), doc_ids.end(),
                 FtsDocIdCmp(cmp_func, datum_access_ctx, &ret));
  }
  return ret;
}

int ObDASFuncDataIter::init_main_lookup_scan_param(
    storage::ObTableScanParam &param,
    const ObDASScanCtDef *ctdef,
    ObDASScanRtDef *rtdef,
    transaction::ObTxDesc *trans_desc,
    transaction::ObTxReadSnapshot *snapshot)
{
  int ret = OB_SUCCESS;
  
  
  param.key_ranges_.set_attr(ObMemAttr("SParamKR"));
  if (OB_ISNULL(ctdef) || OB_ISNULL(rtdef)) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    param.scan_allocator_ = &get_arena_allocator();
    param.allocator_ = &rtdef->stmt_allocator_;
    param.tx_lock_timeout_ = rtdef->tx_lock_timeout_;
    param.index_id_ = ctdef->ref_table_id_;
    param.is_get_ = ctdef->is_get_;
    param.is_for_foreign_check_ = rtdef->is_for_foreign_check_;
    param.timeout_ = rtdef->timeout_ts_;
    param.scan_flag_ = rtdef->scan_flag_;
    param.reserved_cell_count_ = ctdef->access_column_ids_.count();
    param.sql_mode_ = rtdef->sql_mode_;
    param.frozen_version_ = rtdef->frozen_version_;
    param.output_exprs_ = &(ctdef->pd_expr_spec_.access_exprs_);
    param.aggregate_exprs_ = &(ctdef->pd_expr_spec_.pd_storage_aggregate_output_);
    param.calc_exprs_ = &(ctdef->pd_expr_spec_.calc_exprs_);
    param.table_param_ = &(ctdef->table_param_);
    param.op_ = rtdef->p_pd_expr_op_;
    param.row2exprs_projector_ = rtdef->p_row2exprs_projector_;
    param.schema_version_ = ctdef->schema_version_;
    param.runtime_schema_version_ = rtdef->runtime_schema_version_;
    param.limit_param_ = rtdef->limit_param_;
    param.need_scn_ = rtdef->need_scn_;
    param.pd_storage_flag_ = ctdef->pd_expr_spec_.pd_storage_flag_.pd_flag_;
    param.fb_snapshot_ = rtdef->fb_snapshot_;
    if (rtdef->is_for_foreign_check_) {
      param.trans_desc_ = trans_desc;
    }
    if (OB_NOT_NULL(snapshot)) {
      if (OB_FAIL(param.snapshot_.assign(*snapshot))) {
      }
    } else {
      ret = OB_ERR_UNEXPECTED;
    }
    if (OB_NOT_NULL(trans_desc)) {
      param.tx_id_ = data_plane::tx_desc_id(trans_desc);
    } else {
      param.tx_id_.reset();
    }
    if (!ctdef->pd_expr_spec_.pushdown_filters_.empty()) {
      param.op_filters_ = &ctdef->pd_expr_spec_.pushdown_filters_;
    }
    param.pd_storage_filters_ = rtdef->p_pd_expr_op_->pd_storage_filters_;
    if (OB_FAIL(param.column_ids_.assign(ctdef->access_column_ids_))) {
    }
    if (rtdef->sample_info_ != nullptr) {
      param.sample_info_ = *rtdef->sample_info_;
    }
  }

  return ret;
}

} // end namespace sql
} // end namespace oceanbase
