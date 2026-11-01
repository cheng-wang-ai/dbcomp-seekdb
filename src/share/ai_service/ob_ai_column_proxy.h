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

#include "share/ai_service/ob_ai_column_struct.h"

namespace oceanbase
{
namespace common
{
class ObISQLClient;
class ObSqlString;
namespace sqlclient { class ObMySQLResult; }
}
namespace share
{

class ObAiColumnProxy
{
public:
  static int insert_current(common::ObISQLClient &client, const ObAiColumnMeta &meta);
  static int upsert_current(common::ObISQLClient &client, const ObAiColumnMeta &meta);
  static int get_current(common::ObIAllocator &allocator, common::ObISQLClient &client,
      uint64_t table_id, uint64_t column_id, ObAiColumnMeta &meta, bool for_update = false);
  static int list_current_by_table(common::ObIAllocator &allocator, common::ObISQLClient &client,
      uint64_t table_id, common::ObIArray<ObAiColumnMeta> &metas);
  static int delete_current(common::ObISQLClient &client, uint64_t table_id, uint64_t column_id);
  static int insert_history(common::ObISQLClient &client, const ObAiColumnMeta &meta);
  static int list_history_by_table(common::ObIAllocator &allocator, common::ObISQLClient &client,
      uint64_t table_id, common::ObIArray<ObAiColumnMeta> &metas);

  static int insert_task(common::ObISQLClient &client, const ObAiColumnTask &task);
  static int get_task(common::ObIAllocator &allocator, common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id, ObAiColumnTask &task,
      bool for_update = false);
  static int list_eligible(common::ObIAllocator &allocator, common::ObISQLClient &client,
      int64_t now_ts, int64_t limit, common::ObIArray<ObAiColumnTask> &tasks);
  static int list_publishable_groups(common::ObIAllocator &allocator,
      common::ObISQLClient &client, int64_t now_ts, int64_t limit,
      common::ObIArray<ObAiColumnTask> &tasks);
  static int list_group(common::ObIAllocator &allocator, common::ObISQLClient &client,
      uint64_t table_id, uint64_t rowkey_hash, const common::ObString &request_id,
      common::ObIArray<ObAiColumnTask> &tasks, bool for_update = false);
  static int delete_task(common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id);
  static int delete_table_tasks(common::ObISQLClient &client, uint64_t table_id);
  static int delete_row_tasks(common::ObISQLClient &client, uint64_t table_id,
      uint64_t rowkey_hash, const common::ObString &rowkey_predicate);
  static int claim_task(common::ObISQLClient &client, const common::ObString &request_id,
      uint64_t column_id, const common::ObString &lease_owner, int64_t now_ts,
      int64_t lease_expire_ts, bool &claimed);
  static int stage_task_success(common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id, const common::ObString &lease_owner,
      const common::ObString &staged_result, bool &staged, bool is_null = false);
  static int schedule_retry(common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id, const common::ObString &lease_owner,
      int64_t eligible_ts, const common::ObString &last_error, bool &scheduled);
  static int stage_task_failure(common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id, const common::ObString &lease_owner,
      const common::ObString &last_error, bool &staged);
  static int schedule_publish_retry(common::ObISQLClient &client,
      uint64_t table_id, uint64_t rowkey_hash, const common::ObString &request_id,
      int64_t eligible_ts, const common::ObString &last_error);
  static int fail_staged_task(common::ObISQLClient &client,
      const common::ObString &request_id, uint64_t column_id,
      const common::ObString &last_error);

private:
  static int build_meta_(common::ObIAllocator &allocator,
      common::sqlclient::ObMySQLResult &result, bool has_is_deleted, ObAiColumnMeta &meta);
  static int read_meta_list_(common::ObIAllocator &allocator, common::ObISQLClient &client,
      const common::ObSqlString &sql, bool history, common::ObIArray<ObAiColumnMeta> &metas);
  static int build_task_(common::ObIAllocator &allocator,
      common::sqlclient::ObMySQLResult &result, ObAiColumnTask &task);
  static int read_task_list_(common::ObIAllocator &allocator, common::ObISQLClient &client,
      const common::ObSqlString &sql, common::ObIArray<ObAiColumnTask> &tasks);
};

} // namespace share
} // namespace oceanbase
