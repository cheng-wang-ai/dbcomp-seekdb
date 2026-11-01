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
struct ObDMLBaseCtDef;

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
  static void rollback_to(ObTableModifyOp &op, int64_t task_count, int64_t delete_count);
  static int flush(ObTableModifyOp &op);
};

} // namespace sql
} // namespace oceanbase
