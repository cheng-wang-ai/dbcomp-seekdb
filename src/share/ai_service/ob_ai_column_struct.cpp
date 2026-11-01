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

#include "share/ai_service/ob_ai_column_struct.h"

using namespace oceanbase::common;

namespace oceanbase
{
namespace share
{

static_assert(AI_COLUMN_TASK_PENDING == 0, "persisted AI column task state changed");
static_assert(AI_COLUMN_TASK_CLAIMED == 1, "persisted AI column task state changed");
static_assert(AI_COLUMN_TASK_STAGED_OK == 2, "persisted AI column task state changed");
static_assert(AI_COLUMN_TASK_RETRY_WAIT == 3, "persisted AI column task state changed");
static_assert(AI_COLUMN_TASK_STAGED_FAILED == 4, "persisted AI column task state changed");

const char *get_ai_column_hidden_state_name(const ObAiColumnHiddenState state)
{
  const char *name = "INVALID";
  switch (state) {
    case AI_COLUMN_HIDDEN_PENDING: name = "PENDING"; break;
    case AI_COLUMN_HIDDEN_READY: name = "READY"; break;
    case AI_COLUMN_HIDDEN_FAILED: name = "FAILED"; break;
    default: break;
  }
  return name;
}

void ObAiColumnDDLArg::reset()
{
  table_id_ = OB_INVALID_ID;
  column_id_ = OB_INVALID_ID;
  column_name_.reset();
  normalized_expr_.reset();
  dependency_column_ids_.reset();
  sync_mode_.reset();
  max_retries_ = 0;
  state_column_id_ = OB_INVALID_ID;
  request_column_id_ = OB_INVALID_ID;
  result_spec_column_id_ = OB_INVALID_ID;
  definition_version_ = 0;
  result_type_ = ObNullType;
  vector_dim_ = 0;
  schema_version_ = 0;
}

bool ObAiColumnDDLArg::is_valid() const
{
  return !column_name_.empty() && !normalized_expr_.empty() && !sync_mode_.empty()
      && max_retries_ >= 0 && definition_version_ >= 0 && vector_dim_ >= 0
      && result_type_ > ObNullType && result_type_ < ObMaxType;
}

int ObAiColumnDDLArg::assign(ObIAllocator &allocator, const ObAiColumnDDLArg &other)
{
  int ret = OB_SUCCESS;
  reset();
  table_id_ = other.table_id_;
  column_id_ = other.column_id_;
  max_retries_ = other.max_retries_;
  state_column_id_ = other.state_column_id_;
  request_column_id_ = other.request_column_id_;
  result_spec_column_id_ = other.result_spec_column_id_;
  definition_version_ = other.definition_version_;
  result_type_ = other.result_type_;
  vector_dim_ = other.vector_dim_;
  schema_version_ = other.schema_version_;
  if (OB_FAIL(ob_write_string(allocator, other.column_name_, column_name_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.normalized_expr_, normalized_expr_))) {
  } else if (OB_FAIL(dependency_column_ids_.assign(other.dependency_column_ids_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.sync_mode_, sync_mode_))) {
  }
  return ret;
}

int ObAiColumnMeta::assign(ObIAllocator &allocator, const ObAiColumnMeta &other)
{
  int ret = ObAiColumnDDLArg::assign(allocator, other);
  if (OB_SUCC(ret)) {
    is_deleted_ = other.is_deleted_;
  }
  return ret;
}

int ObAiColumnMeta::assign(ObIAllocator &allocator, const ObAiColumnDDLArg &other)
{
  const int ret = ObAiColumnDDLArg::assign(allocator, other);
  if (OB_SUCCESS == ret) {
    is_deleted_ = false;
  }
  return ret;
}

bool ObAiColumnMeta::is_valid() const
{
  return ObAiColumnDDLArg::is_valid()
      && OB_INVALID_ID != table_id_ && OB_INVALID_ID != column_id_
      && OB_INVALID_ID != state_column_id_ && OB_INVALID_ID != request_column_id_
      && OB_INVALID_ID != result_spec_column_id_;
}

void ObAiColumnTask::reset()
{
  request_id_.reset();
  column_id_ = OB_INVALID_ID;
  table_id_ = OB_INVALID_ID;
  rowkey_hash_ = 0;
  rowkey_predicate_.reset();
  definition_version_ = 0;
  state_ = AI_COLUMN_TASK_PENDING;
  retry_count_ = 0;
  max_retries_ = 0;
  eligible_ts_ = 0;
  lease_owner_.reset();
  lease_expire_ts_ = 0;
  staged_result_.reset();
  staged_is_null_ = false;
  last_error_.reset();
}

bool ObAiColumnTask::is_valid() const
{
  return !request_id_.empty() && OB_INVALID_ID != column_id_ && OB_INVALID_ID != table_id_
      && state_ >= AI_COLUMN_TASK_PENDING && state_ < AI_COLUMN_TASK_STATE_MAX
      && retry_count_ >= 0 && max_retries_ >= retry_count_;
}

int ObAiColumnTask::assign(ObIAllocator &allocator, const ObAiColumnTask &other)
{
  int ret = OB_SUCCESS;
  reset();
  column_id_ = other.column_id_;
  table_id_ = other.table_id_;
  rowkey_hash_ = other.rowkey_hash_;
  definition_version_ = other.definition_version_;
  state_ = other.state_;
  retry_count_ = other.retry_count_;
  max_retries_ = other.max_retries_;
  eligible_ts_ = other.eligible_ts_;
  lease_expire_ts_ = other.lease_expire_ts_;
  staged_is_null_ = other.staged_is_null_;
  if (OB_FAIL(ob_write_string(allocator, other.request_id_, request_id_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.rowkey_predicate_, rowkey_predicate_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.lease_owner_, lease_owner_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.staged_result_, staged_result_))) {
  } else if (OB_FAIL(ob_write_string(allocator, other.last_error_, last_error_))) {
  }
  return ret;
}

OB_SERIALIZE_MEMBER(ObAiColumnDDLArg, table_id_, column_id_, column_name_, normalized_expr_,
    dependency_column_ids_, sync_mode_, max_retries_, state_column_id_, request_column_id_,
    result_spec_column_id_, definition_version_, result_type_, vector_dim_, schema_version_);
OB_SERIALIZE_MEMBER((ObAiColumnMeta, ObAiColumnDDLArg), is_deleted_);
OB_SERIALIZE_MEMBER(ObAiColumnTask, request_id_, column_id_, table_id_, rowkey_hash_,
    rowkey_predicate_, definition_version_, state_, retry_count_, max_retries_, eligible_ts_,
    lease_owner_, lease_expire_ts_, staged_result_, staged_is_null_, last_error_);

} // namespace share
} // namespace oceanbase
