/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#define USING_LOG_PREFIX SERVER
#include "observer/ai_service/ob_ai_column_worker.h"

#include "config_bridge.h"
#include "query/session/ob_inner_sql_connection_access.h"
#include "share/ai_service/ob_ai_column_proxy.h"
#include "observer/ob_inner_sql_connection.h"
#include "share/ob_server_struct.h"
#include "share/rc/ob_server_runtime.h"
#include "share/schema/ob_multi_version_schema_service.h"
#include "share/schema/ob_schema_getter_guard.h"
#include "share/schema/ob_table_schema.h"
#include "sql/resolver/ob_resolver_utils.h"
#include "sql/engine/expr/ob_expr_column_conv.h"
#include "sql/session/ob_sql_session_info.h"
#include "share/object/ob_obj_cast.h"
#include "common/mysqlclient/ob_mysql_proxy.h"
#include "common/mysqlclient/ob_mysql_transaction.h"
#include "lib/allocator/page_arena.h"
#include "lib/atomic/ob_atomic.h"
#include "lib/charset/ob_charset.h"
#include "lib/utility/utility.h"
#include "lib/time/ob_time_utility.h"
#include "lib/thread/ob_thread_name.h"

#include <algorithm>
#include <cstdio>

using namespace oceanbase::common;
using namespace oceanbase::share;
using namespace oceanbase::share::schema;

namespace oceanbase
{
namespace observer
{
namespace
{
constexpr int64_t AI_COLUMN_POLL_INTERVAL_US = 200 * 1000;
constexpr int64_t AI_COLUMN_MIN_LEASE_INTERVAL_US = 60 * 1000 * 1000;
constexpr int64_t AI_COLUMN_MIN_RETRY_US = 1000 * 1000;
constexpr int64_t AI_COLUMN_MAX_RETRY_US = 60 * 1000 * 1000;
constexpr int64_t AI_COLUMN_SCAN_LIMIT = 32;
int64_t ai_column_lease_sequence = 0;

int append_target_type(const ObAiColumnMeta &meta, const ObColumnSchemaV2 &column, ObSqlString &sql)
{
  int ret = OB_SUCCESS;
  const ObObjType type = column.get_data_type();
  const ObAccuracy &accuracy = column.get_accuracy();
  if (type != meta.result_type_) {
    ret = OB_STATE_NOT_MATCH;
  } else if (ob_is_integer_type(type) || ObBitType == type) {
    ret = sql.append(ob_is_unsigned_type(type) ? "UNSIGNED" : "SIGNED");
  } else if (ObFloatType == type || ObUFloatType == type) {
    ret = sql.append("FLOAT");
  } else if (ObDoubleType == type || ObUDoubleType == type) {
    ret = sql.append("DOUBLE");
  } else if (ObNumberType == type || ObUNumberType == type || ObDecimalIntType == type) {
    if (accuracy.get_precision() > 0 && accuracy.get_scale() >= 0) {
      ret = sql.append_fmt("DECIMAL(%d,%d)", accuracy.get_precision(), accuracy.get_scale());
    } else {
      ret = sql.append("DECIMAL");
    }
  } else if (ObDateType == type || ObMySQLDateType == type) {
    ret = sql.append("DATE");
  } else if (ObDateTimeType == type || ObTimestampType == type || ObMySQLDateTimeType == type) {
    ret = accuracy.get_scale() > 0
        ? sql.append_fmt("DATETIME(%d)", accuracy.get_scale())
        : sql.append("DATETIME");
  } else if (ObTimeType == type) {
    ret = accuracy.get_scale() > 0
        ? sql.append_fmt("TIME(%d)", accuracy.get_scale())
        : sql.append("TIME");
  } else if (ObYearType == type) {
    ret = sql.append("YEAR");
  } else if (ObCollectionSQLType == type) {
    // CAST(... AS VECTOR(n)) is not accepted by the MySQL cast grammar. CHAR is a
    // lossless staging representation; assignment to the typed result column performs
    // the final vector conversion without interpreting the staged bytes as SQL.
    ret = sql.append("CHAR");
  } else if (ob_is_string_or_lob_type(type) || ob_is_enumset_tc(type)) {
    ret = sql.append(CS_TYPE_BINARY == column.get_collation_type() ? "BINARY" : "CHAR");
  } else if (ObJsonType == type) {
    ret = sql.append("JSON");
  } else {
    ret = OB_NOT_SUPPORTED;
  }
  return ret;
}

int build_completion_instruction(const ObColumnSchemaV2 &column, ObSqlString &instruction)
{
  int ret = OB_SUCCESS;
  const ObObjType type = column.get_data_type();
  if (ObJsonType == type) {
    ret = instruction.append(
        "Return exactly one valid JSON value with no Markdown or surrounding commentary.");
  } else if (ob_is_integer_type(type) || ObBitType == type || ObYearType == type) {
    ret = instruction.append(
        "Return exactly one base-10 integer with no units, separators, or surrounding commentary.");
  } else if (ObFloatType == type || ObUFloatType == type
             || ObDoubleType == type || ObUDoubleType == type
             || ObNumberType == type || ObUNumberType == type
             || ObDecimalIntType == type) {
    ret = instruction.append(
        "Return exactly one base-10 numeric value with no units, separators, or surrounding commentary.");
  } else if (ObDateType == type || ObMySQLDateType == type) {
    ret = instruction.append(
        "Return exactly one date in YYYY-MM-DD format with no surrounding commentary.");
  } else if (ObDateTimeType == type || ObTimestampType == type
             || ObMySQLDateTimeType == type) {
    ret = instruction.append(
        "Return exactly one date-time in YYYY-MM-DD HH:MM:SS format with no surrounding commentary.");
  } else if (ObTimeType == type) {
    ret = instruction.append(
        "Return exactly one time in HH:MM:SS format with no surrounding commentary.");
  } else {
    ret = instruction.append(
        "Return exactly one plain text value with no Markdown or surrounding commentary.");
  }
  return ret;
}

int validate_staged_result(ObIAllocator &allocator, sql::ObSQLSessionInfo &session,
    const ObColumnSchemaV2 &column, const ObString &value)
{
  int ret = OB_SUCCESS;
  const ObObjType type = column.get_data_type();
  if (ob_is_string_or_lob_type(type) || ob_is_enumset_tc(type)) {
    int64_t well_formed_len = value.length();
    int32_t well_formed_error = 0;
    if (CS_TYPE_BINARY != column.get_collation_type()
        && OB_FAIL(ObCharset::well_formed_len(column.get_collation_type(),
               value.ptr(), value.length(), well_formed_len, well_formed_error))) {
    } else if (well_formed_error != 0 || well_formed_len != value.length()) {
      ret = OB_ERR_INCORRECT_STRING_VALUE;
    } else {
      const int64_t max_length = column.get_data_length();
      const bool byte_semantics = LS_BYTE == column.get_length_semantics()
          || ob_is_varbinary_or_binary(type, column.get_collation_type())
          || ob_is_blob(type, column.get_collation_type());
      const int64_t actual_length = byte_semantics
          ? value.length()
          : static_cast<int64_t>(ObCharset::strlen_char(
                column.get_collation_type(), value.ptr(), value.length()));
      if (max_length >= 0 && actual_length > max_length) {
        ret = OB_ERR_DATA_TOO_LONG;
      }
    }
  }
  if (OB_SUCC(ret) && ObCollectionSQLType != type) {
    ObObj input;
    ObObj converted;
    sql::ObExprResType result_type;
    ObAccuracy result_accuracy = column.get_accuracy();
    const ObDataTypeCastParams dtc_params = session.get_dtc_params();
    const ObCastMode cast_mode = CM_STRICT_MODE | CM_ERROR_ON_SCALE_OVER
        | CM_STRICT_JSON | CM_NO_ZERO_IN_DATE | CM_NO_ZERO_DATE
        | CM_COLUMN_CONVERT;
    ObCastCtx cast_ctx(&allocator, &dtc_params, ObTimeUtility::current_time(),
        cast_mode, column.get_collation_type(), nullptr, &result_accuracy);
    input.set_varchar(value);
    input.set_collation_type(CS_TYPE_UTF8MB4_BIN);
    input.set_collation_level(CS_LEVEL_COERCIBLE);
    result_type.set_type(type);
    result_type.set_accuracy(column.get_accuracy());
    result_type.set_collation_type(column.get_collation_type());
    const ObIArray<ObString> *type_infos = ob_is_enumset_tc(type)
        ? &column.get_extended_type_info() : nullptr;
    if (OB_FAIL(sql::ObExprColumnConv::convert_skip_null_check(
            converted, input, result_type, true, cast_ctx, type_infos))) {
    } else if (OB_SUCCESS != cast_ctx.warning_) {
      ret = cast_ctx.warning_;
    }
  }
  return ret;
}

int append_column(ObSqlString &sql, const ObColumnSchemaV2 &column)
{
  return sql::ObResolverUtils::append_escaped_identifier(sql, column.get_column_name_str());
}

int get_table_schema(uint64_t table_id, ObSchemaGetterGuard &guard, const ObTableSchema *&table)
{
  int ret = OB_SUCCESS;
  if (OB_ISNULL(GCTX.schema_service_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(GCTX.schema_service_->get_runtime_schema_guard(guard))) {
  } else if (OB_FAIL(guard.get_table_schema(table_id, table))) {
  } else if (OB_ISNULL(table)) {
    ret = OB_TABLE_NOT_EXIST;
  }
  return ret;
}

int append_table(ObSqlString &sql, ObSchemaGetterGuard &guard, const ObTableSchema &table)
{
  int ret = OB_SUCCESS;
  const ObDatabaseSchema *database = nullptr;
  if (OB_FAIL(guard.get_database_schema(table.get_database_id(), database))) {
  } else if (OB_ISNULL(database)) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    ret = sql::ObResolverUtils::append_qualified_identifier(
        sql, database->get_database_name_str(), table.get_table_name_str());
  }
  return ret;
}

int end_transaction(ObMySQLTransaction &trans, int ret)
{
  if (trans.is_started()) {
    const int end_ret = trans.end(OB_SUCCESS == ret);
    if (OB_SUCCESS == ret && OB_SUCCESS != end_ret) {
      ret = end_ret;
    }
  }
  return ret;
}
} // namespace

ObAiColumnWorker::ObAiColumnWorker()
  : share::ObThreadPool(1), is_inited_(false)
{
}

ObAiColumnWorker::~ObAiColumnWorker()
{
  destroy();
}

int ObAiColumnWorker::init()
{
  int ret = OB_SUCCESS;
  if (is_inited_) {
    ret = OB_INIT_TWICE;
  } else if (FALSE_IT(ObThreadPool::set_run_wrapper(share::server_runtime()))) {
  } else if (OB_FAIL(ObThreadPool::init())) {
  } else {
    is_inited_ = true;
  }
  return ret;
}

int ObAiColumnWorker::start()
{
  int ret = OB_SUCCESS;
  if (!is_inited_) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(ObThreadPool::start())) {
  }
  return ret;
}

void ObAiColumnWorker::stop()
{
  ObThreadPool::stop();
}

void ObAiColumnWorker::wait()
{
  ObThreadPool::wait();
}

void ObAiColumnWorker::destroy()
{
  if (is_inited_) {
    stop();
    wait();
    ObThreadPool::destroy();
    is_inited_ = false;
  }
}

void ObAiColumnWorker::run1()
{
  lib::set_thread_name("AiColumnWorker");
  while (!has_set_stop()) {
    const int ret = process_once_();
    if (OB_SUCCESS != ret && OB_NOT_INIT != ret) {
      LOG_WARN("AI column worker scan failed", KR(ret));
    }
    ob_usleep(AI_COLUMN_POLL_INTERVAL_US);
  }
}

int ObAiColumnWorker::process_once_()
{
  int ret = OB_SUCCESS;
  ObArenaAllocator allocator("AiColumnScan");
  ObArray<ObAiColumnTask> tasks;
  ObArray<ObAiColumnTask> publish_groups;
  if (OB_ISNULL(GCTX.sql_proxy_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(ObAiColumnProxy::list_eligible(
                 allocator, *GCTX.sql_proxy_, ObTimeUtility::current_time(), AI_COLUMN_SCAN_LIMIT, tasks))) {
  } else {
    for (int64_t i = 0; i < tasks.count() && !has_set_stop(); ++i) {
      const int tmp_ret = process_task_(tasks.at(i));
      if (OB_SUCCESS != tmp_ret) {
        LOG_WARN("failed to process AI column task", KR(tmp_ret), K(tasks.at(i)));
      }
    }
    if (!has_set_stop() && OB_FAIL(ObAiColumnProxy::list_publishable_groups(
            allocator, *GCTX.sql_proxy_, ObTimeUtility::current_time(),
            AI_COLUMN_SCAN_LIMIT, publish_groups))) {
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < publish_groups.count()
         && !has_set_stop(); ++i) {
      const int tmp_ret = process_publish_group_(publish_groups.at(i));
      if (OB_SUCCESS != tmp_ret) {
        LOG_WARN("failed to publish AI column task group",
                 KR(tmp_ret), K(publish_groups.at(i)));
      }
    }
  }
  return ret;
}

int ObAiColumnWorker::claim_task_(
    const ObAiColumnTask &task, const ObString &lease_owner, bool &claimed)
{
  int ret = OB_SUCCESS;
  ObMySQLTransaction trans;
  const int64_t now = ObTimeUtility::current_time();
  const int64_t lease_interval = std::max(
      AI_COLUMN_MIN_LEASE_INTERVAL_US, 2 * config::internal_sql_execute_timeout());
  claimed = false;
  if (OB_ISNULL(GCTX.sql_proxy_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(trans.start(GCTX.sql_proxy_))) {
  } else if (OB_FAIL(ObAiColumnProxy::claim_task(
                 trans, task.request_id_, task.column_id_, lease_owner,
                 now, now + lease_interval, claimed))) {
  }
  return end_transaction(trans, ret);
}

int ObAiColumnWorker::process_task_(const ObAiColumnTask &task)
{
  int ret = OB_SUCCESS;
  bool claimed = false;
  char owner_buf[64];
  const uint64_t server_hash = static_cast<uint64_t>(GCTX.self_addr().hash());
  const uint64_t lease_sequence = static_cast<uint64_t>(ATOMIC_AAF(&ai_column_lease_sequence, 1));
  const int64_t owner_len = snprintf(owner_buf, sizeof(owner_buf), "w:%lx:%lx:%lx",
      server_hash, static_cast<uint64_t>(ObTimeUtility::current_time()), lease_sequence);
  ObString lease_owner(static_cast<int32_t>(owner_len), owner_buf);
  if (owner_len <= 0 || owner_len >= static_cast<int64_t>(sizeof(owner_buf))) {
    ret = OB_SIZE_OVERFLOW;
  } else if (OB_FAIL(claim_task_(task, lease_owner, claimed))) {
  } else if (claimed) {
    ObArenaAllocator allocator("AiColumnEval");
    ObString result;
    bool is_null = false;
    bool deterministic_failure = false;
    const int eval_ret = evaluate_task_(
        allocator, task, result, is_null, deterministic_failure);
    if (OB_SUCCESS != eval_ret) {
      LOG_WARN("AI column evaluation failed", KR(eval_ret), K(task.table_id_),
          K(task.column_id_), K(task.retry_count_), K(deterministic_failure));
    }
    if (OB_FAIL(persist_result_(task, lease_owner, eval_ret, result, is_null,
            deterministic_failure))) {
    } else if (OB_FAIL(process_publish_group_(task))) {
    }
  }
  return ret;
}

int ObAiColumnWorker::process_publish_group_(const ObAiColumnTask &task)
{
  int ret = try_publish_group_(task);
  if (OB_SUCCESS != ret && OB_NOT_NULL(GCTX.sql_proxy_)) {
    const int publish_ret = ret;
    const int64_t shift = std::min<int64_t>(task.retry_count_, 6);
    const int64_t delay = std::min<int64_t>(
        AI_COLUMN_MIN_RETRY_US << shift, AI_COLUMN_MAX_RETRY_US);
    const ObString error(ob_error_name(publish_ret));
    if (OB_FAIL(ObAiColumnProxy::schedule_publish_retry(
            *GCTX.sql_proxy_, task.table_id_, task.rowkey_hash_, task.request_id_,
            ObTimeUtility::current_time() + delay, error))) {
      LOG_WARN("failed to durably schedule AI column publish retry",
               KR(ret), KR(publish_ret), K(task));
    } else {
      LOG_WARN("AI column publish failed and was durably rescheduled",
               KR(publish_ret), K(delay), K(task));
      ret = OB_SUCCESS;
    }
  }
  return ret;
}

int ObAiColumnWorker::evaluate_task_(ObIAllocator &allocator, const ObAiColumnTask &task,
    ObString &result_value, bool &is_null, bool &deterministic_failure)
{
  int ret = OB_SUCCESS;
  ObAiColumnMeta meta;
  ObSchemaGetterGuard guard;
  const ObTableSchema *table = nullptr;
  const ObColumnSchemaV2 *request_column = nullptr;
  const ObColumnSchemaV2 *spec_column = nullptr;
  const ObColumnSchemaV2 *result_column = nullptr;
  ObSqlString sql;
  ObSqlString completion_instruction;
  is_null = false;
  deterministic_failure = false;
  if (OB_ISNULL(GCTX.sql_proxy_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(ObAiColumnProxy::get_current(
                 allocator, *GCTX.sql_proxy_, task.table_id_, task.column_id_, meta))) {
    if (OB_ENTRY_NOT_EXIST == ret) {
      ret = OB_STATE_NOT_MATCH;
    }
  } else if (meta.is_deleted_ || meta.definition_version_ != task.definition_version_) {
    ret = OB_STATE_NOT_MATCH;
  } else if (OB_FAIL(get_table_schema(task.table_id_, guard, table))) {
    if (OB_TABLE_NOT_EXIST == ret) {
      ret = OB_STATE_NOT_MATCH;
    }
  } else if (OB_ISNULL(result_column = table->get_column_schema(meta.column_id_))
             || OB_ISNULL(request_column = table->get_column_schema(meta.request_column_id_))
             || OB_ISNULL(spec_column = table->get_column_schema(meta.result_spec_column_id_))) {
    ret = OB_STATE_NOT_MATCH;
  } else if (OB_FAIL(build_completion_instruction(*result_column, completion_instruction))) {
  } else if (OB_FAIL(sql.append("SELECT CAST(("))) {
  } else if (OB_FAIL(sql.append(meta.normalized_expr_))) {
  } else if (OB_FAIL(sql.append(") AS CHAR) AS ai_result FROM "))) {
  } else if (OB_FAIL(append_table(sql, guard, *table))) {
  } else if (OB_FAIL(sql.append(" WHERE ("))) {
  } else if (OB_FAIL(sql.append(task.rowkey_predicate_))) {
  } else if (OB_FAIL(sql.append(") AND "))) {
  } else if (OB_FAIL(append_column(sql, *request_column))) {
  } else if (OB_FAIL(sql.append("="))) {
  } else if (OB_FAIL(sql_append_hex_escape_str(task.request_id_, sql))) {
  } else if (OB_FAIL(sql.append(" AND "))) {
  } else if (OB_FAIL(append_column(sql, *spec_column))) {
  } else if (OB_FAIL(sql.append_fmt("=%ld LIMIT 1", task.definition_version_))) {
  } else {
    sqlclient::ObISQLConnectionGuard connection_guard;
    sqlclient::ObISQLConnection *connection = nullptr;
    sql::ObSQLSessionInfo *session = nullptr;
    SMART_VAR(ObMySQLProxy::MySQLResult, res) {
      sqlclient::ObMySQLResult *mysql_result = nullptr;
      ObObj value;
      if (OB_FAIL(GCTX.sql_proxy_->acquire_connection(connection_guard, 0))) {
      } else if (OB_ISNULL(connection = connection_guard.get_ptr())) {
        ret = OB_ERR_UNEXPECTED;
      } else if (OB_ISNULL(session =
                     query::ObInnerSQLConnectionAccess::get_session(connection))) {
        ret = OB_ERR_UNEXPECTED;
      } else {
        sql::ObSQLSessionInfo::AiColumnCompletionInstructionGuard instruction_guard(
            *session, completion_instruction.string());
        ret = connection->execute_read(sql.ptr(), res);
      }
      if (OB_FAIL(ret)) {
      } else if (OB_ISNULL(mysql_result = res.get_result())) {
        ret = OB_ERR_UNEXPECTED;
      } else if (OB_FAIL(mysql_result->next())) {
        if (OB_ITER_END == ret) {
          ret = OB_STATE_NOT_MATCH;
        }
      } else if (OB_FAIL(mysql_result->get_obj("ai_result", value))) {
      } else if (value.is_null()) {
        is_null = true;
      } else {
        ObString value_string;
        if (OB_FAIL(value.get_string(value_string))) {
        } else if (OB_FAIL(validate_staged_result(
                       allocator, *session, *result_column, value_string))) {
          deterministic_failure = true;
        } else if (OB_FAIL(ob_write_string(allocator, value_string, result_value))) {
        }
      }
    }
  }
  return ret;
}

int ObAiColumnWorker::persist_result_(const ObAiColumnTask &task, const ObString &lease_owner,
    int eval_ret, const ObString &result, bool is_null, bool deterministic_failure)
{
  int ret = OB_SUCCESS;
  bool changed = false;
  ObMySQLTransaction trans;
  if (OB_ISNULL(GCTX.sql_proxy_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(trans.start(GCTX.sql_proxy_))) {
  } else if (OB_SUCCESS == eval_ret) {
    ret = ObAiColumnProxy::stage_task_success(
        trans, task.request_id_, task.column_id_, lease_owner, result, changed, is_null);
  } else {
    const ObString error(ob_error_name(eval_ret));
    if (deterministic_failure || OB_STATE_NOT_MATCH == eval_ret
        || task.retry_count_ >= task.max_retries_) {
      ret = ObAiColumnProxy::stage_task_failure(
          trans, task.request_id_, task.column_id_, lease_owner, error, changed);
    } else {
      const int64_t shift = std::min<int64_t>(task.retry_count_, 6);
      const int64_t delay = std::min<int64_t>(AI_COLUMN_MIN_RETRY_US << shift, AI_COLUMN_MAX_RETRY_US);
      ret = ObAiColumnProxy::schedule_retry(trans, task.request_id_, task.column_id_, lease_owner,
          ObTimeUtility::current_time() + delay, error, changed);
    }
  }
  if (OB_SUCC(ret) && !changed) {
    LOG_INFO("AI column task lease was lost before staging", K(task.request_id_), K(task.column_id_));
  }
  return end_transaction(trans, ret);
}

int ObAiColumnWorker::try_publish_group_(const ObAiColumnTask &task)
{
  int ret = OB_SUCCESS;
  ObArenaAllocator allocator("AiColumnPublish");
  ObArray<ObAiColumnTask> tasks;
  ObArray<ObAiColumnMeta> metas;
  ObSchemaGetterGuard guard;
  const ObTableSchema *table = nullptr;
  ObMySQLTransaction trans;
  bool terminal = true;
  bool stale = false;
  if (OB_ISNULL(GCTX.sql_proxy_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(get_table_schema(task.table_id_, guard, table))) {
    if (OB_TABLE_NOT_EXIST == ret) {
      ret = OB_SUCCESS;
      stale = true;
    }
  }
  if (OB_SUCC(ret) && OB_FAIL(trans.start(GCTX.sql_proxy_))) {
  }

  // Match the DML/DDL lock order: user row first, then task and metadata rows.
  // This first lock deliberately carries no request/spec predicates because those
  // columns are validated again after the task group and metadata are locked.
  if (OB_SUCC(ret) && !stale) {
    ObSqlString row_lock_sql;
    if (OB_FAIL(row_lock_sql.append("SELECT 1 FROM "))) {
    } else if (OB_FAIL(append_table(row_lock_sql, guard, *table))) {
    } else if (OB_FAIL(row_lock_sql.append(" WHERE ("))) {
    } else if (OB_FAIL(row_lock_sql.append(task.rowkey_predicate_))) {
    } else if (OB_FAIL(row_lock_sql.append(") FOR UPDATE"))) {
    }
    if (OB_SUCC(ret)) {
      SMART_VAR(ObMySQLProxy::MySQLResult, res) {
        sqlclient::ObMySQLResult *mysql_result = nullptr;
        if (OB_FAIL(trans.read(res, row_lock_sql.ptr()))) {
          if (OB_TABLE_NOT_EXIST == ret) {
            ret = OB_SUCCESS;
            stale = true;
          }
        } else if (OB_ISNULL(mysql_result = res.get_result())) {
          ret = OB_ERR_UNEXPECTED;
        } else if (OB_ITER_END == (ret = mysql_result->next())) {
          ret = OB_SUCCESS;
          stale = true;
        }
      }
    }
  }

  if (OB_SUCC(ret) && OB_FAIL(ObAiColumnProxy::list_group(allocator, trans, task.table_id_,
                 task.rowkey_hash_, task.request_id_, tasks, true))) {
  } else if (tasks.empty()) {
  } else {
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      if (tasks.at(i).table_id_ != task.table_id_
          || tasks.at(i).rowkey_hash_ != task.rowkey_hash_
          || tasks.at(i).request_id_ != task.request_id_
          || tasks.at(i).rowkey_predicate_ != task.rowkey_predicate_) {
        ret = OB_ERR_UNEXPECTED;
      }
    }
    for (int64_t i = 0; OB_SUCC(ret) && !stale && terminal && i < tasks.count(); ++i) {
      terminal = AI_COLUMN_TASK_STAGED_OK == tasks.at(i).state_
          || AI_COLUMN_TASK_STAGED_FAILED == tasks.at(i).state_;
    }
    for (int64_t i = 0; OB_SUCC(ret) && terminal && !stale && i < tasks.count(); ++i) {
      ObAiColumnMeta meta;
      if (OB_FAIL(ObAiColumnProxy::get_current(allocator, trans, task.table_id_,
                     tasks.at(i).column_id_, meta, true))) {
        if (OB_ENTRY_NOT_EXIST == ret) {
          ret = OB_SUCCESS;
          stale = true;
        }
      } else if (meta.is_deleted_ || meta.definition_version_ != tasks.at(i).definition_version_
                 || OB_ISNULL(table->get_column_schema(meta.column_id_))
                 || OB_ISNULL(table->get_column_schema(meta.state_column_id_))
                 || OB_ISNULL(table->get_column_schema(meta.request_column_id_))
                 || OB_ISNULL(table->get_column_schema(meta.result_spec_column_id_))) {
        stale = true;
      } else if (OB_FAIL(metas.push_back(meta))) {
      }
    }
  }

  if (OB_SUCC(ret) && terminal && !tasks.empty() && !stale) {
    ObInnerSQLConnection *connection =
        static_cast<ObInnerSQLConnection *>(trans.get_connection());
    if (OB_ISNULL(connection)) {
      ret = OB_ERR_UNEXPECTED;
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      ObAiColumnTask &group_task = tasks.at(i);
      const ObColumnSchemaV2 *result_column =
          table->get_column_schema(metas.at(i).column_id_);
      if (AI_COLUMN_TASK_STAGED_OK == group_task.state_
          && !group_task.staged_is_null_) {
        const int validate_ret = validate_staged_result(
            allocator, connection->get_session(), *result_column,
            group_task.staged_result_);
        if (OB_SUCCESS != validate_ret) {
          const ObString error(ob_error_name(validate_ret));
          if (OB_FAIL(ObAiColumnProxy::fail_staged_task(
                  trans, group_task.request_id_, group_task.column_id_, error))) {
          } else {
            group_task.state_ = AI_COLUMN_TASK_STAGED_FAILED;
          }
        }
      }
    }
  }

  if (OB_SUCC(ret) && terminal && !tasks.empty() && !stale) {
    ObSqlString verify_sql;
    if (OB_FAIL(verify_sql.append("SELECT 1 FROM "))) {
    } else if (OB_FAIL(append_table(verify_sql, guard, *table))) {
    } else if (OB_FAIL(verify_sql.append(" WHERE ("))) {
    } else if (OB_FAIL(verify_sql.append(task.rowkey_predicate_))) {
    } else if (OB_FAIL(verify_sql.append(")"))) {
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      const ObColumnSchemaV2 *request_col = table->get_column_schema(metas.at(i).request_column_id_);
      const ObColumnSchemaV2 *spec_col = table->get_column_schema(metas.at(i).result_spec_column_id_);
      if (OB_FAIL(verify_sql.append(" AND "))) {
      } else if (OB_FAIL(append_column(verify_sql, *request_col))) {
      } else if (OB_FAIL(verify_sql.append("="))) {
      } else if (OB_FAIL(sql_append_hex_escape_str(task.request_id_, verify_sql))) {
      } else if (OB_FAIL(verify_sql.append(" AND "))) {
      } else if (OB_FAIL(append_column(verify_sql, *spec_col))) {
      } else if (OB_FAIL(verify_sql.append_fmt("=%ld", tasks.at(i).definition_version_))) {
      }
    }
    if (OB_SUCC(ret) && OB_FAIL(verify_sql.append(" FOR UPDATE"))) {
    }
    if (OB_SUCC(ret)) {
      SMART_VAR(ObMySQLProxy::MySQLResult, res) {
        sqlclient::ObMySQLResult *mysql_result = nullptr;
        if (OB_FAIL(trans.read(res, verify_sql.ptr()))) {
        } else if (OB_ISNULL(mysql_result = res.get_result())) {
          ret = OB_ERR_UNEXPECTED;
        } else if (OB_ITER_END == (ret = mysql_result->next())) {
          ret = OB_SUCCESS;
          stale = true;
        }
      }
    }
  }

  if (OB_SUCC(ret) && terminal && !tasks.empty() && !stale) {
    ObSqlString update_sql;
    if (OB_FAIL(update_sql.append("UPDATE /*+ USE_PLAN_CACHE(NONE) NO_PARALLEL */ "))) {
    } else if (OB_FAIL(append_table(update_sql, guard, *table))) {
    } else if (OB_FAIL(update_sql.append(" SET "))) {
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      const ObAiColumnTask &group_task = tasks.at(i);
      const ObAiColumnMeta &meta = metas.at(i);
      const ObColumnSchemaV2 *result_col = table->get_column_schema(meta.column_id_);
      const ObColumnSchemaV2 *state_col = table->get_column_schema(meta.state_column_id_);
      if (i > 0 && OB_FAIL(update_sql.append(", "))) {
      } else if (AI_COLUMN_TASK_STAGED_OK == group_task.state_) {
        const ObObjType result_type = result_col->get_data_type();
        const bool decode_staged_text = !ob_is_varbinary_or_binary(
            result_type, result_col->get_collation_type())
            && !ob_is_blob(result_type, result_col->get_collation_type());
        // Staged values are text; hex literals otherwise use binary/hex-number semantics.
        if (OB_FAIL(append_column(update_sql, *result_col))) {
        } else if (group_task.staged_is_null_) {
          ret = update_sql.append("=NULL, ");
        } else if (OB_FAIL(update_sql.append(decode_staged_text
                                               ? "=CAST(CONVERT(" : "=CAST("))) {
        } else if (OB_FAIL(sql_append_hex_escape_str(group_task.staged_result_, update_sql))) {
        } else if (decode_staged_text
                   && OB_FAIL(update_sql.append(" USING utf8mb4)"))) {
        } else if (OB_FAIL(update_sql.append(" AS "))) {
        } else if (OB_FAIL(append_target_type(meta, *result_col, update_sql))) {
        } else if (OB_FAIL(update_sql.append("), "))) {
        }
        if (OB_SUCC(ret) && OB_FAIL(append_column(update_sql, *state_col))) {
        } else if (OB_SUCC(ret) && OB_FAIL(update_sql.append("="))) {
        } else if (OB_SUCC(ret) && OB_FAIL(sql_append_hex_escape_str(
                       ObString::make_string(get_ai_column_hidden_state_name(AI_COLUMN_HIDDEN_READY)), update_sql))) {
        }
      } else if (OB_FAIL(append_column(update_sql, *result_col))) {
      } else if (OB_FAIL(update_sql.append("=NULL, "))) {
      } else if (OB_FAIL(append_column(update_sql, *state_col))) {
      } else if (OB_FAIL(update_sql.append("="))) {
      } else if (OB_FAIL(sql_append_hex_escape_str(
                     ObString::make_string(get_ai_column_hidden_state_name(AI_COLUMN_HIDDEN_FAILED)), update_sql))) {
      }
    }
    if (OB_SUCC(ret) && OB_FAIL(update_sql.append(" WHERE ("))) {
    } else if (OB_SUCC(ret) && OB_FAIL(update_sql.append(task.rowkey_predicate_))) {
    } else if (OB_SUCC(ret) && OB_FAIL(update_sql.append(")"))) {
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      const ObColumnSchemaV2 *request_col = table->get_column_schema(metas.at(i).request_column_id_);
      const ObColumnSchemaV2 *spec_col = table->get_column_schema(metas.at(i).result_spec_column_id_);
      if (OB_FAIL(update_sql.append(" AND "))) {
      } else if (OB_FAIL(append_column(update_sql, *request_col))) {
      } else if (OB_FAIL(update_sql.append("="))) {
      } else if (OB_FAIL(sql_append_hex_escape_str(task.request_id_, update_sql))) {
      } else if (OB_FAIL(update_sql.append(" AND "))) {
      } else if (OB_FAIL(append_column(update_sql, *spec_col))) {
      } else if (OB_FAIL(update_sql.append_fmt("=%ld", tasks.at(i).definition_version_))) {
      }
    }
    if (OB_SUCC(ret)) {
      int64_t affected_rows = 0;
      ObInnerSQLConnection *connection =
          static_cast<ObInnerSQLConnection *>(trans.get_connection());
      if (OB_ISNULL(connection)) {
        ret = OB_ERR_UNEXPECTED;
      } else {
        sql::ObSQLSessionInfo::AiColumnDmlModeGuard mode_guard(
            connection->get_session(), true, OB_INVALID_ID, task.table_id_);
        ret = trans.write(update_sql.ptr(), affected_rows);
      }
      if (OB_FAIL(ret)) {
      } else if (1 != affected_rows) {
        stale = true;
      }
    }
  }

  if (OB_SUCC(ret) && !tasks.empty() && (terminal || stale)) {
    for (int64_t i = 0; OB_SUCC(ret) && i < tasks.count(); ++i) {
      if (OB_FAIL(ObAiColumnProxy::delete_task(trans, tasks.at(i).request_id_, tasks.at(i).column_id_))) {
      }
    }
  }
  return end_transaction(trans, ret);
}

} // namespace observer
} // namespace oceanbase
