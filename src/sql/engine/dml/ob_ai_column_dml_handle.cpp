/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#include <cstdio>

#define USING_LOG_PREFIX SQL_ENG
#include "sql/engine/dml/ob_ai_column_dml_handle.h"

#include "lib/hash/ob_hashutils.h"
#include "lib/time/ob_time_utility.h"
#include "lib/trace/ob_trace.h"
#include "lib/utility/utility.h"
#include "share/ai_service/ob_ai_column_proxy.h"
#include "sql/engine/dml/ob_dml_ctx_define.h"
#include "sql/engine/dml/ob_dml_service.h"
#include "sql/engine/dml/ob_table_modify_op.h"
#include "sql/session/ob_sql_session_info.h"

namespace oceanbase
{
namespace sql
{
using namespace common;

namespace
{

void print_flush_diag(const char *stage, const int ret, const int64_t delete_count,
    const int64_t task_count, const int64_t task_index = -1)
{
  std::fprintf(stderr, "DBCOMP_AI_DIAG stage=%s ret=%d delete_count=%lld task_count=%lld task_index=%lld logger_level=%d share_level=%d sql_eng_level=%d thread_level=%d has_thread_map=%d need_share_warn=%d\n",
      stage, ret, static_cast<long long>(delete_count), static_cast<long long>(task_count),
      static_cast<long long>(task_index), static_cast<int>(OB_LOGGER.get_log_level()),
      static_cast<int>(OB_LOGGER.get_log_level(OB_LOG_ROOT::M_SHARE)),
      static_cast<int>(OB_LOGGER.get_log_level(OB_LOG_ROOT::M_SQL, OB_LOG_SQL::M_ENG)),
      static_cast<int>(ObThreadLogLevelUtils::get_level()),
      static_cast<int>(nullptr != ObThreadLogLevelUtils::get()),
      static_cast<int>(OB_LOGGER.need_to_print(OB_LOG_ROOT::M_SHARE, OB_LOG_LEVEL_WARN)));
  std::fflush(stderr);
}

class BorrowedInnerConnectionClient : public ObISQLClient
{
public:
  explicit BorrowedInnerConnectionClient(sqlclient::ObISQLConnection &connection)
    : connection_(connection)
  {}
  int escape(const char *from, const int64_t from_size, char *to,
             const int64_t to_size, int64_t &out_size) override
  {
    int ret = OB_SUCCESS;
    if (from_size < 0 || to_size < 0) {
      ret = OB_INVALID_ARGUMENT;
    } else if (0 == from_size) {
      out_size = 0;
    } else if (OB_ISNULL(from) || OB_ISNULL(to)) {
      ret = OB_INVALID_ARGUMENT;
    } else if (from_size > to_size / 2) {
      ret = OB_BUF_NOT_ENOUGH;
    } else {
      MEMCPY(to, from, from_size);
      out_size = from_size;
    }
    return ret;
  }
  int read(ReadResult &result, const char *sql, const int32_t group_id) override
  {
    UNUSED(group_id);
    result.reset();
    return OB_ISNULL(sql) ? OB_INVALID_ARGUMENT
                          : connection_.execute_read(ObString::make_string(sql), result);
  }
  int write(const char *sql, const int32_t group_id, int64_t &affected_rows) override
  {
    UNUSED(group_id);
    return OB_ISNULL(sql) ? OB_INVALID_ARGUMENT
                          : connection_.execute_write(ObString::make_string(sql), affected_rows);
  }
  sqlclient::ObISQLConnection *get_connection() override { return &connection_; }
private:
  sqlclient::ObISQLConnection &connection_;
  DISALLOW_COPY_AND_ASSIGN(BorrowedInnerConnectionClient);
};

int find_column_idx(const ObDMLBaseCtDef &ctdef, const uint64_t column_id, int64_t &idx)
{
  int ret = OB_ENTRY_NOT_EXIST;
  idx = -1;
  for (int64_t i = 0; i < ctdef.column_ids_.count(); ++i) {
    if (ctdef.column_ids_.at(i) == column_id) {
      idx = i;
      ret = OB_SUCCESS;
      break;
    }
  }
  return ret;
}

int eval_column(const ObDMLBaseCtDef &ctdef, const bool use_new_row, const uint64_t column_id,
                ObEvalCtx &eval_ctx, const ObExpr *&expr, ObDatum *&datum)
{
  int ret = OB_SUCCESS;
  int64_t idx = -1;
  const ExprFixedArray &row = use_new_row ? ctdef.new_row_ : ctdef.old_row_;
  if (OB_FAIL(find_column_idx(ctdef, column_id, idx))) {
    LOG_WARN("ai dml column is absent from row", K(ret), K(column_id));
  } else if (OB_UNLIKELY(idx >= row.count()) || OB_ISNULL(expr = row.at(idx))) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(expr->eval(eval_ctx, datum))) {
    LOG_WARN("evaluate ai dml column failed", K(ret), K(column_id));
  }
  return ret;
}

int write_column(const ObDMLBaseCtDef &ctdef, const uint64_t column_id, ObEvalCtx &eval_ctx,
                 const ObString *string_value, const int64_t *int_value, const bool set_null)
{
  int ret = OB_SUCCESS;
  int64_t idx = -1;
  ObExpr *expr = nullptr;
  if (OB_FAIL(find_column_idx(ctdef, column_id, idx))) {
    LOG_WARN("ai output column is absent from new row", K(ret), K(column_id));
  } else if (OB_UNLIKELY(idx >= ctdef.new_row_.count()) || OB_ISNULL(expr = ctdef.new_row_.at(idx))) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    ObDatum &datum = expr->locate_datum_for_write(eval_ctx);
    if (set_null) {
      datum.set_null();
    } else if (OB_NOT_NULL(string_value)) {
      datum.set_string(*string_value);
    } else if (OB_NOT_NULL(int_value)) {
      datum.set_int(*int_value);
    } else {
      ret = OB_INVALID_ARGUMENT;
    }
    if (OB_SUCC(ret)) {
      expr->get_eval_info(eval_ctx).evaluated_ = true;
    }
  }
  return ret;
}

int append_escaped_identifier(const ObString &name, ObSqlString &sql)
{
  int ret = sql.append("`");
  for (int64_t i = 0; OB_SUCC(ret) && i < name.length(); ++i) {
    if ('`' == name.ptr()[i] && OB_FAIL(sql.append("``"))) {
    } else if ('`' != name.ptr()[i] && OB_FAIL(sql.append(name.ptr() + i, 1))) {
    }
  }
  if (OB_SUCC(ret)) {
    ret = sql.append("`");
  }
  return ret;
}

int datum_to_plain_string(const ObExpr &expr, const ObDatum &datum, ObTableModifyOp &op,
                          ObArenaAllocator &allocator, ObString &plain)
{
  int ret = OB_SUCCESS;
  ObObj obj;
  if (OB_FAIL(datum.to_obj(obj, expr.obj_meta_))) {
  } else if (obj.is_string_type() || obj.is_binary()) {
    plain = obj.get_string();
  } else {
    const int64_t buf_len = 512;
    char *buf = static_cast<char *>(allocator.alloc(buf_len));
    int64_t pos = 0;
    if (OB_ISNULL(buf)) {
      ret = OB_ALLOCATE_MEMORY_FAILED;
    } else if (OB_FAIL(obj.print_plain_str_literal(buf, buf_len, pos, op.get_obj_print_params()))) {
    } else {
      plain.assign_ptr(buf, static_cast<int32_t>(pos));
    }
  }
  return ret;
}

const char *get_rowkey_cast_type(const ObAiColumnRowkeyCtDef &key)
{
  const ObObjType type = key.column_type_;
  const char *cast_type = ob_obj_type_str(type);
  if (ob_is_integer_type(type)) {
    cast_type = ob_is_unsigned_type(type) ? "UNSIGNED" : "SIGNED";
  } else if (ob_is_numeric_type(type)) {
    cast_type = "DECIMAL";
  } else if (ObTimestampType == type) {
    cast_type = "DATETIME";
  } else if (ob_is_string_or_enumset_type(type)) {
    cast_type = ob_is_binary(type, key.column_collation_) ? "BINARY" : "CHAR";
  }
  return cast_type;
}

int build_rowkey(const ObDMLBaseCtDef &ctdef, const bool use_new_row, ObTableModifyOp &op,
                 ObString &predicate, uint64_t &hash)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  ObArenaAllocator &allocator = op.ai_column_allocator_;
  if (ctdef.ai_rowkey_columns_.empty()) {
    ret = OB_ERR_UNEXPECTED;
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < ctdef.ai_rowkey_columns_.count(); ++i) {
    const ObAiColumnRowkeyCtDef &key = ctdef.ai_rowkey_columns_.at(i);
    const ObExpr *expr = nullptr;
    ObDatum *datum = nullptr;
    if (i > 0 && OB_FAIL(sql.append(" AND "))) {
    } else if (OB_FAIL(eval_column(ctdef, use_new_row, key.column_id_, op.get_eval_ctx(), expr, datum))) {
    } else if (datum->is_null()) {
      if (OB_FAIL(append_escaped_identifier(key.column_name_, sql))) {
      } else {
        ret = sql.append(" IS NULL");
      }
    } else if (ob_is_integer_type(key.column_type_)) {
      // Integer datums already serialize as safe decimal SQL literals. Keep
      // their canonical predicate text without a redundant hex-string cast.
      ObString plain;
      if (OB_FAIL(append_escaped_identifier(key.column_name_, sql))) {
      } else if (OB_FAIL(datum_to_plain_string(*expr, *datum, op, allocator, plain))) {
      } else if (OB_FAIL(sql.append(" = "))) {
      } else {
        ret = sql.append(plain);
      }
    } else if (ObTimestampType == key.column_type_) {
      char timestamp_buf[32];
      int64_t pos = 0;
      if (OB_FAIL(sql.append("ROUND(UNIX_TIMESTAMP("))) {
      } else if (OB_FAIL(append_escaped_identifier(key.column_name_, sql))) {
      } else if (OB_FAIL(sql.append(") * 1000000) = CAST("))) {
      } else if (OB_FAIL(databuff_printf(timestamp_buf, sizeof(timestamp_buf), pos,
                                         "%ld", datum->get_timestamp()))) {
      } else if (OB_FAIL(sql_append_hex_escape_str(
          ObString(static_cast<int32_t>(pos), timestamp_buf), sql))) {
      } else {
        ret = sql.append(" AS SIGNED)");
      }
    } else {
      ObString plain;
      if (OB_FAIL(append_escaped_identifier(key.column_name_, sql))) {
      } else if (OB_FAIL(datum_to_plain_string(*expr, *datum, op, allocator, plain))) {
      } else if (OB_FAIL(sql.append(" = CAST("))) {
      } else if (OB_FAIL(sql_append_hex_escape_str(plain, sql))) {
      } else if (OB_FAIL(sql.append_fmt(" AS %s)", get_rowkey_cast_type(key)))) {
      }
    }
  }
  if (OB_SUCC(ret)) {
    if (OB_FAIL(ob_write_string(allocator, sql.string(), predicate))) {
    } else {
      hash = murmurhash(predicate.ptr(), static_cast<int32_t>(predicate.length()), 0);
    }
  }
  return ret;
}

int generate_request_id(ObTableModifyOp &op, ObString &request_id)
{
  int ret = OB_SUCCESS;
  char buf[40];
  int64_t pos = 0;
  const trace::UUID uuid = trace::UUID::gen();
  if (OB_FAIL(uuid.tostring(buf, sizeof(buf), pos))) {
  } else if (OB_UNLIKELY(pos <= 0)) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    ret = ob_write_string(op.ai_column_allocator_,
                          ObString(static_cast<int32_t>(pos), buf), request_id);
  }
  return ret;
}

bool column_changed(const ObDMLBaseCtDef &ctdef, const uint64_t column_id, ObTableModifyOp &op, int &ret)
{
  const ObExpr *old_expr = nullptr;
  const ObExpr *new_expr = nullptr;
  ObDatum *old_datum = nullptr;
  ObDatum *new_datum = nullptr;
  bool changed = false;
  int64_t idx = -1;
  if (OB_ENTRY_NOT_EXIST == (ret = find_column_idx(ctdef, column_id, idx))) {
    // Unassigned non-rowkey columns may be absent from an UPDATE row. Their
    // absence means this statement cannot have changed that dependency.
    ret = OB_SUCCESS;
  } else if (OB_FAIL(ret)) {
  } else if (OB_FAIL(eval_column(ctdef, false, column_id, op.get_eval_ctx(), old_expr, old_datum))) {
  } else if (OB_FAIL(eval_column(ctdef, true, column_id, op.get_eval_ctx(), new_expr, new_datum))) {
  } else if (old_expr->obj_meta_.is_lob() || new_expr->obj_meta_.is_lob()) {
    int64_t cmp = 0;
    if (OB_FAIL(ObDMLService::check_lob_column_changed(
            op.get_eval_ctx(), *old_expr, *old_datum, *new_expr, *new_datum, cmp))) {
    } else {
      changed = 0 != cmp;
    }
  } else {
    changed = !ObDatum::binary_equal(*old_datum, *new_datum);
  }
  return changed;
}

int queue_row_delete(ObTableModifyOp &op, const uint64_t table_id, const ObString &predicate,
                     const uint64_t hash)
{
  int ret = OB_SUCCESS;
  ObAiColumnPendingDelete item;
  item.table_id_ = table_id;
  item.rowkey_hash_ = hash;
  item.delete_row_ = true;
  if (OB_FAIL(ob_write_string(op.ai_column_allocator_, predicate, item.rowkey_predicate_))) {
  } else if (OB_FAIL(op.ai_column_deletes_.push_back(item))) {
  }
  return ret;
}

int queue_column_task_delete(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef,
                             const ObAiColumnDmlCtDef &ai_column)
{
  int ret = OB_SUCCESS;
  const ObExpr *request_expr = nullptr;
  ObDatum *request_datum = nullptr;
  if (OB_FAIL(eval_column(ctdef, false, ai_column.request_column_id_,
                          op.get_eval_ctx(), request_expr, request_datum))) {
  } else if (request_datum->is_null() || request_datum->get_string().empty()) {
    // No prior task was associated with this AI result.
  } else {
    ObAiColumnPendingDelete item;
    item.column_id_ = ai_column.result_column_id_;
    if (OB_FAIL(ob_write_string(op.ai_column_allocator_, request_datum->get_string(),
                                item.request_id_))) {
    } else if (OB_FAIL(op.ai_column_deletes_.push_back(item))) {
    }
  }
  return ret;
}

int queue_task(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef,
               const ObAiColumnDmlCtDef &ai_column, const ObString &request_id,
               const ObString &predicate, const uint64_t hash)
{
  int ret = OB_SUCCESS;
  share::ObAiColumnTask task;
  task.table_id_ = ctdef.das_base_ctdef_.index_tid_;
  task.column_id_ = ai_column.result_column_id_;
  task.rowkey_hash_ = hash;
  task.definition_version_ = ai_column.definition_version_;
  task.state_ = share::AI_COLUMN_TASK_PENDING;
  task.retry_count_ = 0;
  task.max_retries_ = ai_column.max_retries_;
  task.eligible_ts_ = ObTimeUtility::current_time();
  if (OB_FAIL(ob_write_string(op.ai_column_allocator_, request_id, task.request_id_))) {
  } else if (OB_FAIL(ob_write_string(op.ai_column_allocator_, predicate, task.rowkey_predicate_))) {
  } else if (OB_FAIL(op.ai_column_tasks_.push_back(task))) {
  }
  return ret;
}

int invalidate_column(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef,
                      const ObAiColumnDmlCtDef &ai_column, const ObString &request_id,
                      const ObString &predicate, const uint64_t hash)
{
  int ret = OB_SUCCESS;
  const ObString pending("PENDING");
  if (OB_FAIL(write_column(ctdef, ai_column.result_column_id_, op.get_eval_ctx(), nullptr, nullptr, true))) {
  } else if (OB_FAIL(write_column(ctdef, ai_column.state_column_id_, op.get_eval_ctx(), &pending, nullptr, false))) {
  } else if (OB_FAIL(write_column(ctdef, ai_column.request_column_id_, op.get_eval_ctx(), &request_id, nullptr, false))) {
  } else if (OB_FAIL(write_column(ctdef, ai_column.result_spec_column_id_, op.get_eval_ctx(),
                                  nullptr, &ai_column.definition_version_, false))) {
  } else if (OB_FAIL(queue_task(op, ctdef, ai_column, request_id, predicate, hash))) {
  }
  return ret;
}

} // namespace

int ObAiColumnDmlHandle::process_insert(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef)
{
  int ret = OB_SUCCESS;
  if (ctdef.ai_columns_.empty()) {
  } else {
    ObString request_id;
    ObString predicate;
    uint64_t hash = 0;
    if (OB_FAIL(generate_request_id(op, request_id))) {
    } else if (OB_FAIL(build_rowkey(ctdef, true, op, predicate, hash))) {
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < ctdef.ai_columns_.count(); ++i) {
      if (OB_FAIL(invalidate_column(op, ctdef, ctdef.ai_columns_.at(i), request_id, predicate, hash))) {
      }
    }
  }
  return ret;
}

int ObAiColumnDmlHandle::process_update(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef)
{
  int ret = OB_SUCCESS;
  if (ctdef.ai_columns_.empty()) {
  } else {
    bool rowkey_changed = false;
    for (int64_t i = 0; OB_SUCC(ret) && !rowkey_changed && i < ctdef.ai_rowkey_columns_.count(); ++i) {
      rowkey_changed = column_changed(ctdef, ctdef.ai_rowkey_columns_.at(i).column_id_, op, ret);
    }
    ObSEArray<int64_t, 4> invalidated;
    const uint64_t retry_column_id = ctdef.ai_retry_column_id_;
    for (int64_t i = 0; OB_SUCC(ret) && i < ctdef.ai_columns_.count(); ++i) {
      const ObAiColumnDmlCtDef &ai_column = ctdef.ai_columns_.at(i);
      bool changed = rowkey_changed || retry_column_id == ai_column.result_column_id_;
      for (int64_t j = 0; OB_SUCC(ret) && !changed && j < ai_column.dependency_column_ids_.count(); ++j) {
        changed = column_changed(ctdef, ai_column.dependency_column_ids_.at(j), op, ret);
      }
      if (OB_SUCC(ret) && changed && OB_FAIL(invalidated.push_back(i))) {
      }
    }
    if (OB_SUCC(ret) && !invalidated.empty()) {
      ObString old_predicate;
      ObString new_predicate;
      ObString request_id;
      uint64_t old_hash = 0;
      uint64_t new_hash = 0;
      if (OB_FAIL(build_rowkey(ctdef, false, op, old_predicate, old_hash))) {
      } else if (OB_FAIL(build_rowkey(ctdef, true, op, new_predicate, new_hash))) {
      } else if (OB_FAIL(generate_request_id(op, request_id))) {
      } else if (rowkey_changed
                 && OB_FAIL(queue_row_delete(op, ctdef.das_base_ctdef_.index_tid_,
                                             old_predicate, old_hash))) {
      }
      for (int64_t i = 0; OB_SUCC(ret) && i < invalidated.count(); ++i) {
        const ObAiColumnDmlCtDef &ai_column = ctdef.ai_columns_.at(invalidated.at(i));
        if (!rowkey_changed && OB_FAIL(queue_column_task_delete(op, ctdef, ai_column))) {
        } else if (OB_FAIL(invalidate_column(op, ctdef, ai_column,
                                      request_id, new_predicate, new_hash))) {
        }
      }
    }
  }
  return ret;
}

int ObAiColumnDmlHandle::process_delete(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef)
{
  int ret = OB_SUCCESS;
  if (ctdef.ai_columns_.empty()) {
  } else {
    ObString predicate;
    uint64_t hash = 0;
    if (OB_FAIL(build_rowkey(ctdef, false, op, predicate, hash))) {
    } else if (OB_FAIL(queue_row_delete(op, ctdef.das_base_ctdef_.index_tid_, predicate, hash))) {
    }
  }
  return ret;
}

int ObAiColumnDmlHandle::rebind_insert_rowkey(ObTableModifyOp &op,
                                               const ObDMLBaseCtDef &ctdef,
                                               const int64_t first_task)
{
  int ret = OB_SUCCESS;
  if (!ctdef.is_primary_index_ || !ctdef.is_table_without_pk_
      || first_task == op.ai_column_tasks_.count()) {
  } else if (OB_UNLIKELY(first_task < 0 || first_task > op.ai_column_tasks_.count())) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    ObString predicate;
    uint64_t hash = 0;
    if (OB_FAIL(build_rowkey(ctdef, true, op, predicate, hash))) {
    }
    for (int64_t i = first_task; OB_SUCC(ret) && i < op.ai_column_tasks_.count(); ++i) {
      share::ObAiColumnTask &task = op.ai_column_tasks_.at(i);
      ObString rebound_predicate;
      if (OB_UNLIKELY(task.table_id_ != ctdef.das_base_ctdef_.index_tid_)) {
        ret = OB_ERR_UNEXPECTED;
      } else if (OB_FAIL(ob_write_string(op.ai_column_allocator_, predicate,
                                         rebound_predicate))) {
      } else {
        task.rowkey_predicate_ = rebound_predicate;
        task.rowkey_hash_ = hash;
      }
    }
  }
  return ret;
}

int ObAiColumnDmlHandle::finalize_update_rowkey(ObTableModifyOp &op,
                                                 const ObDMLBaseCtDef &ctdef,
                                                 const int64_t first_task,
                                                 const int64_t first_delete)
{
  int ret = OB_SUCCESS;
  bool rowkey_changed = false;
  if (!ctdef.is_primary_index_ || !ctdef.is_table_without_pk_ || ctdef.ai_columns_.empty()) {
  } else if (OB_UNLIKELY(first_task < 0 || first_task > op.ai_column_tasks_.count()
                         || first_delete < 0 || first_delete > op.ai_column_deletes_.count())) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    for (int64_t i = 0; OB_SUCC(ret) && !rowkey_changed
         && i < ctdef.ai_rowkey_columns_.count(); ++i) {
      rowkey_changed = column_changed(
          ctdef, ctdef.ai_rowkey_columns_.at(i).column_id_, op, ret);
    }
    if (OB_SUCC(ret) && rowkey_changed) {
      rollback_to(op, first_task, first_delete);
      ret = process_update(op, ctdef);
    }
  }
  return ret;
}

int ObAiColumnDmlHandle::bind_insert_row(ObTableModifyOp &op,
                                          ObIDASTaskOp *das_task,
                                          const int64_t row_ordinal,
                                          const int64_t task_begin,
                                          const int64_t task_end)
{
  int ret = OB_SUCCESS;
  if (task_begin == task_end) {
  } else if (OB_ISNULL(das_task)
             || OB_UNLIKELY(DAS_OP_TABLE_INSERT != das_task->get_type())
             || OB_UNLIKELY(row_ordinal < 0 || task_begin < 0
                            || task_begin > task_end
                            || task_end > op.ai_column_tasks_.count())) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(op.ai_column_insert_spans_.push_back(
      ObAiColumnInsertTaskSpan(das_task, row_ordinal, task_begin, task_end)))) {
  }
  return ret;
}

int ObAiColumnDmlHandle::drop_ignored_insert_tasks(ObTableModifyOp &op)
{
  int ret = OB_SUCCESS;
  ObSEArray<bool, 8> drop_tasks;
  if (op.ai_column_insert_spans_.empty()) {
    return ret;
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < op.ai_column_tasks_.count(); ++i) {
    if (OB_FAIL(drop_tasks.push_back(false))) {
    }
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < op.ai_column_insert_spans_.count(); ++i) {
    const ObAiColumnInsertTaskSpan &span = op.ai_column_insert_spans_.at(i);
    if (OB_ISNULL(span.das_task_)
        || OB_UNLIKELY(DAS_OP_TABLE_INSERT != span.das_task_->get_type())
        || OB_UNLIKELY(span.row_ordinal_ < 0 || span.task_begin_ < 0
                       || span.task_begin_ > span.task_end_
                       || span.task_end_ > drop_tasks.count())) {
      ret = OB_ERR_UNEXPECTED;
    } else if (ObDMLService::is_insert_row_ignored(span.das_task_, span.row_ordinal_)) {
      for (int64_t j = span.task_begin_; j < span.task_end_; ++j) {
        drop_tasks.at(j) = true;
      }
    }
  }
  int64_t write_idx = 0;
  for (int64_t read_idx = 0; OB_SUCC(ret) && read_idx < op.ai_column_tasks_.count(); ++read_idx) {
    if (!drop_tasks.at(read_idx)) {
      if (write_idx != read_idx) {
        op.ai_column_tasks_.at(write_idx) = op.ai_column_tasks_.at(read_idx);
      }
      ++write_idx;
    }
  }
  if (OB_SUCC(ret)) {
    while (op.ai_column_tasks_.count() > write_idx) {
      op.ai_column_tasks_.pop_back();
    }
    op.ai_column_insert_spans_.reset();
  }
  return ret;
}

void ObAiColumnDmlHandle::rollback_to(ObTableModifyOp &op,
                                      const int64_t task_count,
                                      const int64_t delete_count)
{
  while (op.ai_column_tasks_.count() > task_count) {
    op.ai_column_tasks_.pop_back();
  }
  while (op.ai_column_deletes_.count() > delete_count) {
    op.ai_column_deletes_.pop_back();
  }
  int64_t write_idx = 0;
  for (int64_t read_idx = 0; read_idx < op.ai_column_insert_spans_.count(); ++read_idx) {
    ObAiColumnInsertTaskSpan span = op.ai_column_insert_spans_.at(read_idx);
    if (span.task_begin_ < task_count) {
      span.task_end_ = span.task_end_ < task_count ? span.task_end_ : task_count;
      if (span.task_begin_ < span.task_end_) {
        op.ai_column_insert_spans_.at(write_idx++) = span;
      }
    }
  }
  while (op.ai_column_insert_spans_.count() > write_idx) {
    op.ai_column_insert_spans_.pop_back();
  }
}

int ObAiColumnDmlHandle::flush(ObTableModifyOp &op)
{
  int ret = OB_SUCCESS;
  bool nested_session_started = false;
  const int64_t delete_count = op.ai_column_deletes_.count();
  const int64_t task_count = op.ai_column_tasks_.count();
  if (delete_count > 0 || task_count > 0) {
    print_flush_diag("flush_enter", ret, delete_count, task_count);
  }
  if (op.ai_column_deletes_.empty() && op.ai_column_tasks_.empty()) {
  } else if (OB_FAIL(op.open_inner_conn())) {
    print_flush_diag("flush_open", ret, delete_count, task_count);
    LOG_WARN("open inner connection for ai column flush failed", KR(ret),
        "delete_count", op.ai_column_deletes_.count(),
        "task_count", op.ai_column_tasks_.count());
  } else if (OB_FAIL(op.begin_nested_session(false))) {
    print_flush_diag("flush_begin", ret, delete_count, task_count);
    LOG_WARN("begin nested session for ai column flush failed", KR(ret),
        "delete_count", op.ai_column_deletes_.count(),
        "task_count", op.ai_column_tasks_.count());
  } else {
    nested_session_started = true;
    BorrowedInnerConnectionClient client(*op.inner_conn_);
    for (int64_t i = 0; OB_SUCC(ret) && i < op.ai_column_deletes_.count(); ++i) {
      const ObAiColumnPendingDelete &item = op.ai_column_deletes_.at(i);
      if (item.delete_row_
          && OB_FAIL(share::ObAiColumnProxy::delete_row_tasks(
              client, item.table_id_, item.rowkey_hash_, item.rowkey_predicate_))) {
      } else if (!item.delete_row_
                 && OB_FAIL(share::ObAiColumnProxy::delete_task(
                     client, item.request_id_, item.column_id_))) {
      }
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < op.ai_column_tasks_.count(); ++i) {
      if (OB_FAIL(share::ObAiColumnProxy::insert_task(client, op.ai_column_tasks_.at(i)))) {
        print_flush_diag("flush_insert", ret, delete_count, task_count, i);
        LOG_WARN("insert task during ai column flush failed", KR(ret),
            "task_index", i, "task_count", op.ai_column_tasks_.count());
      }
    }
  }
  if (nested_session_started) {
    const int tmp_ret = op.end_nested_session();
    if (OB_SUCCESS != tmp_ret) {
      print_flush_diag("flush_end", tmp_ret, delete_count, task_count);
      LOG_WARN("end nested session for ai column flush failed", KR(tmp_ret),
          "flush_ret", ret);
    }
    if (OB_SUCCESS == ret && OB_SUCCESS != tmp_ret) {
      ret = tmp_ret;
    }
  }
  if (OB_SUCC(ret)) {
    op.ai_column_deletes_.reset();
    op.ai_column_tasks_.reset();
    op.ai_column_allocator_.reuse();
  }
  return ret;
}

} // namespace sql
} // namespace oceanbase
