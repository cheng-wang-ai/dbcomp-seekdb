/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#pragma once

#include "lib/container/ob_array.h"
#include "lib/string/ob_string.h"
#include "share/ai_service/ob_ai_column_struct.h"

namespace oceanbase
{
namespace sql
{

class ObTableModifyOp;
class ObIDASTaskOp;
struct ObDMLBaseCtDef;

struct ObAiColumnInsertTaskSpan
{
  ObAiColumnInsertTaskSpan()
    : das_task_(nullptr), row_ordinal_(-1), task_begin_(0), task_end_(0) {}
  ObAiColumnInsertTaskSpan(ObIDASTaskOp *das_task, int64_t row_ordinal,
                           int64_t task_begin, int64_t task_end)
    : das_task_(das_task), row_ordinal_(row_ordinal),
      task_begin_(task_begin), task_end_(task_end) {}
  ObIDASTaskOp *das_task_;
  int64_t row_ordinal_;
  int64_t task_begin_;
  int64_t task_end_;
};

struct ObAiColumnPendingDelete
{
  ObAiColumnPendingDelete()
    : table_id_(OB_INVALID_ID), rowkey_hash_(0), rowkey_predicate_(),
      request_id_(), column_id_(OB_INVALID_ID), delete_row_(false) {}
  TO_STRING_KV(K_(table_id), K_(rowkey_hash), K_(rowkey_predicate),
               K_(request_id), K_(column_id), K_(delete_row));
  uint64_t table_id_;
  uint64_t rowkey_hash_;
  common::ObString rowkey_predicate_;
  common::ObString request_id_;
  uint64_t column_id_;
  bool delete_row_;
};

class ObAiColumnDmlHandle
{
public:
  static int process_insert(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef);
  static int process_update(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef);
  static int process_delete(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef);
  static int rebind_insert_rowkey(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef,
                                  int64_t first_task);
  static int finalize_update_rowkey(ObTableModifyOp &op, const ObDMLBaseCtDef &ctdef,
                                    int64_t first_task, int64_t first_delete);
  static int bind_insert_row(ObTableModifyOp &op, ObIDASTaskOp *das_task,
                             int64_t row_ordinal, int64_t task_begin, int64_t task_end);
  static int drop_ignored_insert_tasks(ObTableModifyOp &op);
  static void rollback_to(ObTableModifyOp &op, int64_t task_count, int64_t delete_count);
  static int flush(ObTableModifyOp &op);
};

} // namespace sql
} // namespace oceanbase
