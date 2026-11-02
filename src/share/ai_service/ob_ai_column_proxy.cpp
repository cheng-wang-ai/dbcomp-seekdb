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

#include <cstdio>

#include "share/ai_service/ob_ai_column_proxy.h"
#include "common/mysqlclient/ob_mysql_proxy.h"
#include "common/object/ob_object.h"
#include "lib/string/ob_sql_string.h"
#include "lib/utility/utility.h"
#include "share/ob_dml_sql_splicer.h"

#define USING_LOG_PREFIX SHARE

using namespace oceanbase::common;
using namespace oceanbase::share;
using namespace oceanbase::sqlclient;

namespace oceanbase
{
namespace share
{
namespace
{
const char *const AI_COLUMN_CURRENT_TNAME = "oceanbase.__all_ai_column";
const char *const AI_COLUMN_HISTORY_TNAME = "oceanbase.__all_ai_column_history";
const char *const AI_COLUMN_TASK_TNAME = "oceanbase.__all_ai_column_task";

void print_write_diag(const char *kind, const int ret, const int64_t affected_rows,
    const bool allow_zero)
{
  std::fprintf(stderr, "DBCOMP_AI_DIAG stage=proxy_write kind=%s ret=%d affected_rows=%lld allow_zero=%d logger_level=%d share_level=%d sql_eng_level=%d thread_level=%d has_thread_map=%d need_share_warn=%d\n",
      kind, ret, static_cast<long long>(affected_rows), static_cast<int>(allow_zero),
      static_cast<int>(OB_LOGGER.get_log_level()),
      static_cast<int>(OB_LOGGER.get_log_level(OB_LOG_ROOT::M_SHARE)),
      static_cast<int>(OB_LOGGER.get_log_level(OB_LOG_ROOT::M_SQL, OB_LOG_SQL::M_ENG)),
      static_cast<int>(ObThreadLogLevelUtils::get_level()),
      static_cast<int>(nullptr != ObThreadLogLevelUtils::get()),
      static_cast<int>(OB_LOGGER.need_to_print(OB_LOG_ROOT::M_SHARE, OB_LOG_LEVEL_WARN)));
  std::fflush(stderr);
}

int encode_dependency_ids(const ObIArray<uint64_t> &ids, ObSqlString &encoded)
{
  int ret = OB_SUCCESS;
  for (int64_t i = 0; OB_SUCC(ret) && i < ids.count(); ++i) {
    if (i > 0 && OB_FAIL(encoded.append(","))) {
    } else if (OB_FAIL(encoded.append_fmt("%lu", ids.at(i)))) {
    }
  }
  return ret;
}

int decode_dependency_ids(const ObString &encoded, ObIArray<uint64_t> &ids)
{
  int ret = OB_SUCCESS;
  int64_t begin = 0;
  while (OB_SUCC(ret) && begin < encoded.length()) {
    int64_t end = begin;
    uint64_t value = 0;
    if (encoded.ptr()[begin] < '0' || encoded.ptr()[begin] > '9') {
      ret = OB_INVALID_DATA;
    }
    while (OB_SUCC(ret) && end < encoded.length() && encoded.ptr()[end] != ',') {
      const char c = encoded.ptr()[end++];
      if (c < '0' || c > '9' || value > (UINT64_MAX - static_cast<uint64_t>(c - '0')) / 10) {
        ret = OB_INVALID_DATA;
      } else {
        value = value * 10 + static_cast<uint64_t>(c - '0');
      }
    }
    if (OB_SUCC(ret) && OB_FAIL(ids.push_back(value))) {
    }
    begin = end + 1;
  }
  return ret;
}

int add_meta_columns(ObDMLSqlSplicer &dml, const ObAiColumnMeta &meta, const bool history)
{
  int ret = OB_SUCCESS;
  ObSqlString dependency_ids;
  if (OB_FAIL(encode_dependency_ids(meta.dependency_column_ids_, dependency_ids))) {
  } else if (OB_FAIL(dml.add_pk_column("table_id", ObRealUInt64(meta.table_id_)))) {
  } else if (OB_FAIL(dml.add_pk_column("column_id", ObRealUInt64(meta.column_id_)))) {
  } else if (OB_FAIL(dml.add_column("column_name", ObHexEscapeSqlStr(meta.column_name_)))) {
  } else if (OB_FAIL(dml.add_column("normalized_expr", ObHexEscapeSqlStr(meta.normalized_expr_)))) {
  } else if (OB_FAIL(dml.add_column("dependency_column_ids", ObHexEscapeSqlStr(dependency_ids.string())))) {
  } else if (OB_FAIL(dml.add_column("sync_mode", ObHexEscapeSqlStr(meta.sync_mode_)))) {
  } else if (OB_FAIL(dml.add_column("max_retries", meta.max_retries_))) {
  } else if (OB_FAIL(dml.add_column("state_column_id", ObRealUInt64(meta.state_column_id_)))) {
  } else if (OB_FAIL(dml.add_column("request_column_id", ObRealUInt64(meta.request_column_id_)))) {
  } else if (OB_FAIL(dml.add_column("result_spec_column_id", ObRealUInt64(meta.result_spec_column_id_)))) {
  } else if (OB_FAIL(dml.add_column("definition_version", meta.definition_version_))) {
  } else if (OB_FAIL(dml.add_column("result_type", static_cast<int64_t>(meta.result_type_)))) {
  } else if (OB_FAIL(dml.add_column("vector_dim", meta.vector_dim_))) {
  } else if (OB_FAIL(dml.add_column("schema_version", meta.schema_version_))) {
  } else if (history && OB_FAIL(dml.add_column("is_deleted", meta.is_deleted_))) {
  }
  return ret;
}

int add_task_columns(ObDMLSqlSplicer &dml, const ObAiColumnTask &task)
{
  int ret = OB_SUCCESS;
  if (OB_FAIL(dml.add_pk_column("request_id", ObHexEscapeSqlStr(task.request_id_)))) {
  } else if (OB_FAIL(dml.add_pk_column("column_id", ObRealUInt64(task.column_id_)))) {
  } else if (OB_FAIL(dml.add_column("table_id", ObRealUInt64(task.table_id_)))) {
  } else if (OB_FAIL(dml.add_column("rowkey_hash", ObRealUInt64(task.rowkey_hash_)))) {
  } else if (OB_FAIL(dml.add_column("rowkey_predicate", ObHexEscapeSqlStr(task.rowkey_predicate_)))) {
  } else if (OB_FAIL(dml.add_column("definition_version", task.definition_version_))) {
  } else if (OB_FAIL(dml.add_column("state", task.state_))) {
  } else if (OB_FAIL(dml.add_column("retry_count", task.retry_count_))) {
  } else if (OB_FAIL(dml.add_column("max_retries", task.max_retries_))) {
  } else if (OB_FAIL(dml.add_time_column("eligible_ts", task.eligible_ts_))) {
  } else if (OB_FAIL(dml.add_column("lease_owner", ObHexEscapeSqlStr(task.lease_owner_)))) {
  } else if (task.lease_expire_ts_ <= 0
      && OB_FAIL(dml.add_column(true, "lease_expire_ts"))) {
  } else if (task.lease_expire_ts_ > 0
      && OB_FAIL(dml.add_time_column("lease_expire_ts", task.lease_expire_ts_))) {
  } else if (OB_FAIL(dml.add_column("staged_result", ObHexEscapeSqlStr(task.staged_result_)))) {
  } else if (OB_FAIL(dml.add_column("staged_is_null", task.staged_is_null_))) {
  } else if (OB_FAIL(dml.add_column("last_error", ObHexEscapeSqlStr(task.last_error_)))) {
  }
  return ret;
}

int execute_write(ObISQLClient &client, const ObSqlString &sql, const bool allow_zero,
    bool *changed = nullptr)
{
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  if (nullptr != changed) { *changed = false; }
  if (OB_FAIL(client.write(sql.ptr(), affected_rows))) {
    print_write_diag("client_write", ret, affected_rows, allow_zero);
    LOG_WARN("execute ai column metadata write failed", KR(ret), K(allow_zero));
  } else if (affected_rows > 1 || (!allow_zero && affected_rows != 1)) {
    ret = OB_ERR_UNEXPECTED;
    print_write_diag("unexpected_affected_rows", ret, affected_rows, allow_zero);
    LOG_WARN("unexpected affected rows from ai column metadata write",
        KR(ret), K(affected_rows), K(allow_zero));
  } else if (nullptr != changed) {
    *changed = (1 == affected_rows);
  }
  return ret;
}

} // namespace

int ObAiColumnProxy::insert_current(ObISQLClient &client, const ObAiColumnMeta &meta)
{
  int ret = OB_SUCCESS;
  ObDMLSqlSplicer dml;
  ObSqlString sql;
  if (!meta.is_valid()) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(add_meta_columns(dml, meta, false))) {}
  else if (OB_FAIL(dml.splice_insert_sql(AI_COLUMN_CURRENT_TNAME, sql))) {}
  else { ret = execute_write(client, sql, false); }
  return ret;
}

int ObAiColumnProxy::upsert_current(ObISQLClient &client, const ObAiColumnMeta &meta)
{
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  ObDMLSqlSplicer dml;
  ObSqlString sql;
  if (!meta.is_valid()) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(add_meta_columns(dml, meta, false))) {}
  else if (OB_FAIL(dml.splice_insert_update_sql(AI_COLUMN_CURRENT_TNAME, sql))) {}
  else if (OB_FAIL(client.write(sql.ptr(), affected_rows))) {}
  else if (affected_rows < 0 || affected_rows > 2) { ret = OB_ERR_UNEXPECTED; }
  return ret;
}

int ObAiColumnProxy::insert_history(ObISQLClient &client, const ObAiColumnMeta &meta)
{
  int ret = OB_SUCCESS;
  ObDMLSqlSplicer dml;
  ObSqlString sql;
  if (!meta.is_valid()) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(add_meta_columns(dml, meta, true))) {}
  else if (OB_FAIL(dml.splice_insert_sql(AI_COLUMN_HISTORY_TNAME, sql))) {}
  else { ret = execute_write(client, sql, false); }
  return ret;
}

int ObAiColumnProxy::delete_current(ObISQLClient &client, uint64_t table_id, uint64_t column_id)
{
  ObSqlString sql;
  int ret = sql.assign_fmt("DELETE FROM %s WHERE table_id=%lu AND column_id=%lu",
      AI_COLUMN_CURRENT_TNAME, table_id, column_id);
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true); }
  return ret;
}

int ObAiColumnProxy::build_meta_(ObIAllocator &allocator, ObMySQLResult &result,
    bool has_is_deleted, ObAiColumnMeta &meta)
{
  int ret = OB_SUCCESS;
  ObString column_name, normalized_expr, dependency_ids, sync_mode;
  int64_t result_type = 0;
  meta.reset();
  EXTRACT_INT_FIELD_MYSQL(result, "table_id", meta.table_id_, uint64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "column_id", meta.column_id_, uint64_t);
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "column_name", column_name);
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "normalized_expr", normalized_expr);
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "dependency_column_ids", dependency_ids);
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "sync_mode", sync_mode);
  EXTRACT_INT_FIELD_MYSQL(result, "max_retries", meta.max_retries_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "state_column_id", meta.state_column_id_, uint64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "request_column_id", meta.request_column_id_, uint64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "result_spec_column_id", meta.result_spec_column_id_, uint64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "definition_version", meta.definition_version_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "result_type", result_type, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "vector_dim", meta.vector_dim_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "schema_version", meta.schema_version_, int64_t);
  if (OB_SUCC(ret) && has_is_deleted) { EXTRACT_BOOL_FIELD_MYSQL(result, "is_deleted", meta.is_deleted_); }
  if (OB_FAIL(ret)) {}
  else if (result_type < ObNullType || result_type >= ObMaxType) { ret = OB_INVALID_DATA; }
  else if (OB_FAIL(ob_write_string(allocator, column_name, meta.column_name_))) {}
  else if (OB_FAIL(ob_write_string(allocator, normalized_expr, meta.normalized_expr_))) {}
  else if (OB_FAIL(decode_dependency_ids(dependency_ids, meta.dependency_column_ids_))) {}
  else if (OB_FAIL(ob_write_string(allocator, sync_mode, meta.sync_mode_))) {}
  else { meta.result_type_ = static_cast<ObObjType>(result_type); }
  return ret;
}

int ObAiColumnProxy::get_current(ObIAllocator &allocator, ObISQLClient &client, uint64_t table_id,
    uint64_t column_id, ObAiColumnMeta &meta, bool for_update)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (OB_SUCC(ret) && OB_FAIL(sql.assign_fmt("SELECT * FROM %s WHERE table_id=%lu AND column_id=%lu%s",
      AI_COLUMN_CURRENT_TNAME, table_id, column_id, for_update ? " FOR UPDATE" : ""))) {}
  else if (OB_SUCC(ret)) {
    SMART_VAR(ObMySQLProxy::MySQLResult, res) {
      ObMySQLResult *result = nullptr;
      if (OB_FAIL(client.read(res, sql.ptr()))) {}
      else if (OB_ISNULL(result = res.get_result())) { ret = OB_ERR_UNEXPECTED; }
      else if (OB_FAIL(result->next())) { if (OB_ITER_END == ret) { ret = OB_ENTRY_NOT_EXIST; } }
      else if (OB_FAIL(build_meta_(allocator, *result, false, meta))) {}
      else if (OB_ITER_END != result->next()) { ret = OB_ERR_UNEXPECTED; }
    }
  }
  return ret;
}

int ObAiColumnProxy::read_meta_list_(ObIAllocator &allocator, ObISQLClient &client, const ObSqlString &sql,
    bool history, ObIArray<ObAiColumnMeta> &metas)
{
  int ret = OB_SUCCESS;
  SMART_VAR(ObMySQLProxy::MySQLResult, res) {
    ObMySQLResult *result = nullptr;
    if (OB_FAIL(client.read(res, sql.ptr()))) {}
    else if (OB_ISNULL(result = res.get_result())) { ret = OB_ERR_UNEXPECTED; }
    else {
      while (OB_SUCC(ret)) {
        ObAiColumnMeta meta;
        if (OB_FAIL(result->next())) {
          if (OB_ITER_END == ret) {
            ret = OB_SUCCESS;
            break;
          }
        }
        else if (OB_FAIL(build_meta_(allocator, *result, history, meta))) {}
        else if (OB_FAIL(metas.push_back(meta))) {}
      }
    }
  }
  return ret;
}

int ObAiColumnProxy::list_current_by_table(ObIAllocator &allocator, ObISQLClient &client,
    uint64_t table_id, ObIArray<ObAiColumnMeta> &metas)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (OB_SUCC(ret)) { ret = sql.assign_fmt("SELECT * FROM %s WHERE table_id=%lu ORDER BY column_id",
      AI_COLUMN_CURRENT_TNAME, table_id); }
  if (OB_SUCC(ret)) { ret = read_meta_list_(allocator, client, sql, false, metas); }
  return ret;
}

int ObAiColumnProxy::list_history_by_table(ObIAllocator &allocator, ObISQLClient &client,
    uint64_t table_id, ObIArray<ObAiColumnMeta> &metas)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (OB_SUCC(ret)) { ret = sql.assign_fmt("SELECT * FROM %s WHERE table_id=%lu ORDER BY schema_version,column_id",
      AI_COLUMN_HISTORY_TNAME, table_id); }
  if (OB_SUCC(ret)) { ret = read_meta_list_(allocator, client, sql, true, metas); }
  return ret;
}

int ObAiColumnProxy::insert_task(ObISQLClient &client, const ObAiColumnTask &task)
{
  int ret = OB_SUCCESS;
  ObDMLSqlSplicer dml;
  ObSqlString sql;
  if (!task.is_valid()) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(add_task_columns(dml, task))) {}
  else if (OB_FAIL(dml.splice_insert_sql(AI_COLUMN_TASK_TNAME, sql))) {}
  else { ret = execute_write(client, sql, false); }
  return ret;
}

int ObAiColumnProxy::build_task_(ObIAllocator &allocator, ObMySQLResult &result, ObAiColumnTask &task)
{
  int ret = OB_SUCCESS;
  ObString request_id, predicate, owner, staged_result, last_error;
  task.reset();
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "request_id", request_id);
  EXTRACT_INT_FIELD_MYSQL(result, "column_id", task.column_id_, uint64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "table_id", task.table_id_, uint64_t);
  EXTRACT_UINT_FIELD_MYSQL(result, "rowkey_hash", task.rowkey_hash_, uint64_t);
  EXTRACT_VARCHAR_FIELD_MYSQL(result, "rowkey_predicate", predicate);
  EXTRACT_INT_FIELD_MYSQL(result, "definition_version", task.definition_version_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "state", task.state_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "retry_count", task.retry_count_, int64_t);
  EXTRACT_INT_FIELD_MYSQL(result, "max_retries", task.max_retries_, int64_t);
  if (OB_SUCC(ret)) { ret = result.get_timestamp("eligible_ts", nullptr, task.eligible_ts_); }
  EXTRACT_VARCHAR_FIELD_MYSQL_WITH_DEFAULT_VALUE(result, "lease_owner", owner, true, false, "");
  if (OB_SUCC(ret)) {
    ret = result.get_timestamp("lease_expire_ts", nullptr, task.lease_expire_ts_);
    if (OB_ERR_NULL_VALUE == ret) {
      ret = OB_SUCCESS;
      task.lease_expire_ts_ = 0;
    }
  }
  EXTRACT_VARCHAR_FIELD_MYSQL_WITH_DEFAULT_VALUE(result, "staged_result", staged_result, true, false, "");
  EXTRACT_BOOL_FIELD_MYSQL(result, "staged_is_null", task.staged_is_null_);
  EXTRACT_VARCHAR_FIELD_MYSQL_WITH_DEFAULT_VALUE(result, "last_error", last_error, true, false, "");
  if (OB_FAIL(ret)) {}
  else if (OB_FAIL(ob_write_string(allocator, request_id, task.request_id_))) {}
  else if (OB_FAIL(ob_write_string(allocator, predicate, task.rowkey_predicate_))) {}
  else if (OB_FAIL(ob_write_string(allocator, owner, task.lease_owner_))) {}
  else if (OB_FAIL(ob_write_string(allocator, staged_result, task.staged_result_))) {}
  else if (OB_FAIL(ob_write_string(allocator, last_error, task.last_error_))) {}
  return ret;
}

int ObAiColumnProxy::read_task_list_(ObIAllocator &allocator, ObISQLClient &client, const ObSqlString &sql,
    ObIArray<ObAiColumnTask> &tasks)
{
  int ret = OB_SUCCESS;
  SMART_VAR(ObMySQLProxy::MySQLResult, res) {
    ObMySQLResult *result = nullptr;
    if (OB_FAIL(client.read(res, sql.ptr()))) {}
    else if (OB_ISNULL(result = res.get_result())) { ret = OB_ERR_UNEXPECTED; }
    else {
      while (OB_SUCC(ret)) {
        ObAiColumnTask task;
        if (OB_FAIL(result->next())) {
          if (OB_ITER_END == ret) {
            ret = OB_SUCCESS;
            break;
          }
        }
        else if (OB_FAIL(build_task_(allocator, *result, task))) {}
        else if (OB_FAIL(tasks.push_back(task))) {}
      }
    }
  }
  return ret;
}

int ObAiColumnProxy::get_task(ObIAllocator &allocator, ObISQLClient &client,
    const ObString &request_id, uint64_t column_id, ObAiColumnTask &task, bool for_update)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (request_id.empty() || OB_INVALID_ID == column_id) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(sql.assign_fmt("SELECT * FROM %s WHERE request_id=", AI_COLUMN_TASK_TNAME))) {}
  else if (OB_SUCC(ret) && OB_FAIL(sql_append_hex_escape_str(request_id, sql))) {}
  else if (OB_SUCC(ret) && OB_FAIL(sql.append_fmt(" AND column_id=%lu%s", column_id,
      for_update ? " FOR UPDATE" : ""))) {}
  else if (OB_SUCC(ret)) {
    ObSEArray<ObAiColumnTask, 1> tasks;
    if (OB_FAIL(read_task_list_(allocator, client, sql, tasks))) {}
    else if (tasks.empty()) { ret = OB_ENTRY_NOT_EXIST; }
    else if (tasks.count() != 1) { ret = OB_ERR_UNEXPECTED; }
    else { task = tasks.at(0); }
  }
  return ret;
}

int ObAiColumnProxy::list_eligible(ObIAllocator &allocator, ObISQLClient &client,
    int64_t now_ts, int64_t limit, ObIArray<ObAiColumnTask> &tasks)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (limit <= 0 || limit > 1024) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_SUCC(ret)) {
    ret = sql.assign_fmt("SELECT * FROM %s WHERE ((state IN (%ld,%ld) AND eligible_ts<=usec_to_time(%ld)) "
        "OR (state=%ld AND lease_expire_ts<=usec_to_time(%ld))) ORDER BY eligible_ts LIMIT %ld",
        AI_COLUMN_TASK_TNAME, static_cast<int64_t>(AI_COLUMN_TASK_PENDING),
        static_cast<int64_t>(AI_COLUMN_TASK_RETRY_WAIT), now_ts,
        static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED), now_ts, limit);
  }
  if (OB_SUCC(ret)) { ret = read_task_list_(allocator, client, sql, tasks); }
  return ret;
}

int ObAiColumnProxy::list_publishable_groups(ObIAllocator &allocator,
    ObISQLClient &client, int64_t now_ts, int64_t limit,
    ObIArray<ObAiColumnTask> &tasks)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (limit <= 0 || limit > 1024 || now_ts < 0) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt(
      "SELECT t.* FROM %s t WHERE t.state IN (%ld,%ld) "
      "AND t.eligible_ts<=usec_to_time(%ld) AND NOT EXISTS (SELECT 1 FROM %s g "
      "WHERE g.table_id=t.table_id AND g.rowkey_hash=t.rowkey_hash "
      "AND g.request_id=t.request_id AND g.state NOT IN (%ld,%ld)) "
      "AND t.column_id=(SELECT MIN(m.column_id) FROM %s m WHERE m.table_id=t.table_id "
      "AND m.rowkey_hash=t.rowkey_hash AND m.request_id=t.request_id) "
      "ORDER BY t.eligible_ts LIMIT %ld",
      AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_OK),
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_FAILED), now_ts,
      AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_OK),
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_FAILED),
      AI_COLUMN_TASK_TNAME, limit))) {
  } else if (OB_FAIL(read_task_list_(allocator, client, sql, tasks))) {
  }
  return ret;
}

int ObAiColumnProxy::list_group(ObIAllocator &allocator, ObISQLClient &client, uint64_t table_id,
    uint64_t rowkey_hash, const ObString &request_id, ObIArray<ObAiColumnTask> &tasks, bool for_update)
{
  int ret = OB_SUCCESS;
  ObSqlString sql;
  if (request_id.empty() || OB_INVALID_ID == table_id) { ret = OB_INVALID_ARGUMENT; }
  else if (OB_FAIL(sql.assign_fmt("SELECT * FROM %s WHERE table_id=%lu AND rowkey_hash=%lu AND request_id=",
      AI_COLUMN_TASK_TNAME, table_id, rowkey_hash))) {}
  else if (OB_SUCC(ret) && OB_FAIL(sql_append_hex_escape_str(request_id, sql))) {}
  else if (OB_SUCC(ret) && for_update && OB_FAIL(sql.append(" FOR UPDATE"))) {}
  if (OB_SUCC(ret)) { ret = read_task_list_(allocator, client, sql, tasks); }
  return ret;
}

int ObAiColumnProxy::delete_task(ObISQLClient &client, const ObString &request_id, uint64_t column_id)
{
  ObSqlString sql;
  int ret = sql.assign_fmt("DELETE FROM %s WHERE request_id=", AI_COLUMN_TASK_TNAME);
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(request_id, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(" AND column_id=%lu", column_id); }
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true); }
  return ret;
}

int ObAiColumnProxy::delete_table_tasks(ObISQLClient &client, uint64_t table_id)
{
  ObSqlString sql;
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  if (OB_INVALID_ID == table_id) {
    ret = OB_INVALID_ARGUMENT;
  } else {
    ret = sql.assign_fmt("DELETE FROM %s WHERE table_id=%lu", AI_COLUMN_TASK_TNAME, table_id);
  }
  if (OB_SUCC(ret)) { ret = client.write(sql.ptr(), affected_rows); }
  return ret;
}

int ObAiColumnProxy::delete_row_tasks(ObISQLClient &client, uint64_t table_id,
    uint64_t rowkey_hash, const ObString &rowkey_predicate)
{
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  ObSqlString sql;
  if (OB_INVALID_ID == table_id || rowkey_predicate.empty()) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt(
      "DELETE FROM %s WHERE table_id=%lu AND rowkey_hash=%lu AND BINARY rowkey_predicate=",
      AI_COLUMN_TASK_TNAME, table_id, rowkey_hash))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(rowkey_predicate, sql))) {
  } else if (OB_FAIL(client.write(sql.ptr(), affected_rows))) {
  }
  return ret;
}

int ObAiColumnProxy::claim_task(ObISQLClient &client, const ObString &request_id,
    uint64_t column_id, const ObString &lease_owner, int64_t now_ts, int64_t lease_expire_ts, bool &claimed)
{
  ObSqlString sql;
  int ret = OB_SUCCESS;
  claimed = false;
  if (request_id.empty() || lease_owner.empty() || OB_INVALID_ID == column_id
      || now_ts < 0 || lease_expire_ts <= now_ts) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt("UPDATE %s SET state=%ld,lease_owner=", AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED)))) {}
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(lease_owner, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(",lease_expire_ts=usec_to_time(%ld) WHERE request_id=", lease_expire_ts); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(request_id, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(" AND column_id=%lu AND (((state=%ld OR state=%ld) AND eligible_ts<=usec_to_time(%ld)) "
      "OR (state=%ld AND lease_expire_ts<=usec_to_time(%ld)))", column_id,
      static_cast<int64_t>(AI_COLUMN_TASK_PENDING), static_cast<int64_t>(AI_COLUMN_TASK_RETRY_WAIT),
      now_ts, static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED), now_ts); }
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true, &claimed); }
  return ret;
}

int ObAiColumnProxy::stage_task_success(ObISQLClient &client, const ObString &request_id,
    uint64_t column_id, const ObString &lease_owner, const ObString &staged_result,
    bool &staged, bool is_null)
{
  ObSqlString sql;
  int ret = OB_SUCCESS;
  staged = false;
  if (request_id.empty() || lease_owner.empty() || OB_INVALID_ID == column_id) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt("UPDATE %s SET state=%ld,staged_result=", AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_OK)))) {}
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(staged_result, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(",staged_is_null=%d,last_error='',lease_owner='',lease_expire_ts=NULL WHERE request_id=", is_null); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(request_id, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(" AND column_id=%lu AND state=%ld AND lease_owner=", column_id,
      static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED)); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(lease_owner, sql); }
  if (OB_SUCC(ret)) { ret = sql.append(" AND lease_expire_ts>now(6)"); }
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true, &staged); }
  return ret;
}

int ObAiColumnProxy::schedule_retry(ObISQLClient &client, const ObString &request_id,
    uint64_t column_id, const ObString &lease_owner, int64_t eligible_ts,
    const ObString &last_error, bool &scheduled)
{
  ObSqlString sql;
  int ret = OB_SUCCESS;
  scheduled = false;
  if (request_id.empty() || lease_owner.empty() || OB_INVALID_ID == column_id || eligible_ts < 0) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt("UPDATE %s SET state=%ld,retry_count=retry_count+1,eligible_ts=usec_to_time(%ld),last_error=",
      AI_COLUMN_TASK_TNAME, static_cast<int64_t>(AI_COLUMN_TASK_RETRY_WAIT), eligible_ts))) {}
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(last_error, sql); }
  if (OB_SUCC(ret)) { ret = sql.append(",lease_owner='',lease_expire_ts=NULL WHERE request_id="); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(request_id, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(" AND column_id=%lu AND state=%ld AND retry_count<max_retries AND lease_owner=",
      column_id, static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED)); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(lease_owner, sql); }
  if (OB_SUCC(ret)) { ret = sql.append(" AND lease_expire_ts>now(6)"); }
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true, &scheduled); }
  return ret;
}

int ObAiColumnProxy::stage_task_failure(ObISQLClient &client, const ObString &request_id,
    uint64_t column_id, const ObString &lease_owner, const ObString &last_error, bool &staged)
{
  ObSqlString sql;
  int ret = OB_SUCCESS;
  staged = false;
  if (request_id.empty() || lease_owner.empty() || OB_INVALID_ID == column_id) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt("UPDATE %s SET state=%ld,last_error=", AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_FAILED)))) {}
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(last_error, sql); }
  if (OB_SUCC(ret)) { ret = sql.append(",lease_owner='',lease_expire_ts=NULL WHERE request_id="); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(request_id, sql); }
  if (OB_SUCC(ret)) { ret = sql.append_fmt(" AND column_id=%lu AND state=%ld AND lease_owner=", column_id,
      static_cast<int64_t>(AI_COLUMN_TASK_CLAIMED)); }
  if (OB_SUCC(ret)) { ret = sql_append_hex_escape_str(lease_owner, sql); }
  if (OB_SUCC(ret)) { ret = sql.append(" AND lease_expire_ts>now(6)"); }
  if (OB_SUCC(ret)) { ret = execute_write(client, sql, true, &staged); }
  return ret;
}

int ObAiColumnProxy::schedule_publish_retry(ObISQLClient &client,
    uint64_t table_id, uint64_t rowkey_hash, const ObString &request_id,
    int64_t eligible_ts, const ObString &last_error)
{
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  ObSqlString sql;
  if (OB_INVALID_ID == table_id || request_id.empty() || eligible_ts < 0) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt(
      "UPDATE %s SET eligible_ts=usec_to_time(%ld),retry_count=LEAST(retry_count+1,63),last_error=",
      AI_COLUMN_TASK_TNAME, eligible_ts))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(last_error, sql))) {
  } else if (OB_FAIL(sql.append_fmt(
      " WHERE table_id=%lu AND rowkey_hash=%lu AND request_id=",
      table_id, rowkey_hash))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(request_id, sql))) {
  } else if (OB_FAIL(sql.append_fmt(" AND state IN (%ld,%ld)",
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_OK),
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_FAILED)))) {
  } else if (OB_FAIL(client.write(sql.ptr(), affected_rows))) {
  }
  return ret;
}

int ObAiColumnProxy::fail_staged_task(ObISQLClient &client,
    const ObString &request_id, uint64_t column_id, const ObString &last_error)
{
  int ret = OB_SUCCESS;
  int64_t affected_rows = 0;
  ObSqlString sql;
  if (request_id.empty() || OB_INVALID_ID == column_id) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_FAIL(sql.assign_fmt("UPDATE %s SET state=%ld,last_error=",
      AI_COLUMN_TASK_TNAME,
      static_cast<int64_t>(AI_COLUMN_TASK_STAGED_FAILED)))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(last_error, sql))) {
  } else if (OB_FAIL(sql.append(" WHERE request_id="))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(request_id, sql))) {
  } else if (OB_FAIL(sql.append_fmt(" AND column_id=%lu AND state=%ld",
      column_id, static_cast<int64_t>(AI_COLUMN_TASK_STAGED_OK)))) {
  } else if (OB_FAIL(client.write(sql.ptr(), affected_rows))) {
  } else if (1 != affected_rows) {
    ret = OB_STATE_NOT_MATCH;
  }
  return ret;
}

} // namespace share
} // namespace oceanbase
