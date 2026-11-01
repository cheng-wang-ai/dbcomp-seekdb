/*
 * Copyright (c) 2026 OceanBase.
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

#pragma once

#include "lib/allocator/ob_allocator.h"
#include "lib/container/ob_array.h"
#include "lib/container/ob_array_serialization.h"
#include "lib/ob_define.h"
#include "lib/string/ob_string.h"
#include "lib/utility/ob_print_utils.h"
#include "lib/utility/ob_unify_serialize.h"
#include "common/object/ob_obj_type.h"

namespace oceanbase
{
namespace share
{

enum ObAiColumnTaskState : int64_t
{
  AI_COLUMN_TASK_PENDING = 0,
  AI_COLUMN_TASK_CLAIMED = 1,
  AI_COLUMN_TASK_STAGED_OK = 2,
  AI_COLUMN_TASK_RETRY_WAIT = 3,
  AI_COLUMN_TASK_STAGED_FAILED = 4,
  AI_COLUMN_TASK_STATE_MAX
};

enum ObAiColumnHiddenState : int64_t
{
  AI_COLUMN_HIDDEN_PENDING = 0,
  AI_COLUMN_HIDDEN_READY = 1,
  AI_COLUMN_HIDDEN_FAILED = 2,
  AI_COLUMN_HIDDEN_STATE_MAX
};

const char *get_ai_column_hidden_state_name(const ObAiColumnHiddenState state);

struct ObAiColumnDDLArg
{
  OB_UNIS_VERSION(1);
public:
  ObAiColumnDDLArg() { reset(); }
  void reset();
  bool is_valid() const;
  int assign(common::ObIAllocator &allocator, const ObAiColumnDDLArg &other);
  int deep_copy(common::ObIAllocator &allocator, const ObAiColumnDDLArg &other)
  { return assign(allocator, other); }
  TO_STRING_KV(K_(table_id), K_(column_id), K_(column_name), K_(normalized_expr),
      K_(dependency_column_ids), K_(sync_mode), K_(max_retries), K_(state_column_id),
      K_(request_column_id), K_(result_spec_column_id), K_(definition_version),
      K_(result_type), K_(vector_dim), K_(schema_version));

  uint64_t table_id_;
  uint64_t column_id_;
  common::ObString column_name_;
  common::ObString normalized_expr_;
  common::ObSArray<uint64_t> dependency_column_ids_;
  common::ObString sync_mode_;
  int64_t max_retries_;
  uint64_t state_column_id_;
  uint64_t request_column_id_;
  uint64_t result_spec_column_id_;
  int64_t definition_version_;
  common::ObObjType result_type_;
  int64_t vector_dim_;
  int64_t schema_version_;
};

struct ObAiColumnMeta : public ObAiColumnDDLArg
{
  OB_UNIS_VERSION(1);
public:
  ObAiColumnMeta() : ObAiColumnDDLArg(), is_deleted_(false) {}
  void reset() { ObAiColumnDDLArg::reset(); is_deleted_ = false; }
  bool is_valid() const;
  int assign(common::ObIAllocator &allocator, const ObAiColumnDDLArg &other);
  int assign(common::ObIAllocator &allocator, const ObAiColumnMeta &other);
  int deep_copy(common::ObIAllocator &allocator, const ObAiColumnDDLArg &other)
  { return assign(allocator, other); }
  int deep_copy(common::ObIAllocator &allocator, const ObAiColumnMeta &other)
  { return assign(allocator, other); }
  bool is_deleted_;
  TO_STRING_KV(K_(table_id), K_(column_id), K_(column_name), K_(normalized_expr),
      K_(dependency_column_ids), K_(sync_mode), K_(max_retries), K_(state_column_id),
      K_(request_column_id), K_(result_spec_column_id), K_(definition_version),
      K_(result_type), K_(vector_dim), K_(schema_version), K_(is_deleted));
};

struct ObAiColumnTask
{
  OB_UNIS_VERSION(1);
public:
  ObAiColumnTask() { reset(); }
  void reset();
  bool is_valid() const;
  int assign(common::ObIAllocator &allocator, const ObAiColumnTask &other);
  int deep_copy(common::ObIAllocator &allocator, const ObAiColumnTask &other)
  { return assign(allocator, other); }
  TO_STRING_KV(K_(request_id), K_(column_id), K_(table_id), K_(rowkey_hash),
      K_(rowkey_predicate), K_(definition_version), K_(state), K_(retry_count),
      K_(max_retries), K_(eligible_ts), K_(lease_owner), K_(lease_expire_ts),
      K_(staged_result), K_(staged_is_null), K_(last_error));

  common::ObString request_id_;
  uint64_t column_id_;
  uint64_t table_id_;
  uint64_t rowkey_hash_;
  common::ObString rowkey_predicate_;
  int64_t definition_version_;
  int64_t state_;
  int64_t retry_count_;
  int64_t max_retries_;
  int64_t eligible_ts_;
  common::ObString lease_owner_;
  int64_t lease_expire_ts_;
  // Opaque serialized value. It must always be persisted as an escaped string,
  // never interpreted as an SQL fragment.
  common::ObString staged_result_;
  bool staged_is_null_;
  common::ObString last_error_;
};

} // namespace share
} // namespace oceanbase
