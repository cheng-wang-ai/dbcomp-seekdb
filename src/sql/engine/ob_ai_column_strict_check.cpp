/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#include "sql/engine/ob_ai_column_strict_check.h"

#include "common/mysqlclient/ob_mysql_proxy.h"
#include "query/session/ob_inner_sql_connection_access.h"
#include "share/ob_server_struct.h"
#include "share/schema/ob_multi_version_schema_service.h"
#include "share/schema/ob_schema_getter_guard.h"
#include "share/schema/ob_table_schema.h"
#include "sql/resolver/ob_resolver_utils.h"
#include "sql/session/ob_inner_sql_connection.h"
#include "sql/session/ob_sql_session_info.h"

namespace oceanbase
{
namespace sql
{

OB_SERIALIZE_MEMBER(ObAiColumnStrictCheck, table_id_, column_id_, state_column_id_);

int ObAiColumnStrictChecker::check(ObSQLSessionInfo &session,
    const common::ObIArray<ObAiColumnStrictCheck> &checks)
{
  int ret = OB_SUCCESS;
  common::sqlclient::ObISQLConnectionGuard connection_guard;
  common::sqlclient::ObISQLConnection *base_connection = nullptr;
  ObIInnerSQLConnection *connection = nullptr;
  share::schema::ObSchemaGetterGuard schema_guard;
  if (checks.empty()) {
  } else if (OB_ISNULL(GCTX.schema_service_)) {
    ret = OB_NOT_INIT;
  } else if (OB_FAIL(GCTX.schema_service_->get_runtime_schema_guard(schema_guard))) {
  } else if (OB_FAIL(query::ObInnerSQLConnectionAccess::
                         create_connection_with_external_session(
                             &session, connection_guard))) {
  } else if (OB_ISNULL(base_connection = connection_guard.get_ptr())) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_ISNULL(connection = as_inner_sql_connection(base_connection))) {
    ret = OB_ERR_UNEXPECTED;
  } else {
    ObSQLSessionInfo::StmtSavedValue saved_session;
    ObIInnerSQLConnection::SavedValue saved_connection;
    bool nested_started = false;
    if (OB_FAIL(connection->begin_nested_session(
            saved_session, saved_connection, false /* skip_current_statement_tables */))) {
    } else {
      nested_started = true;
    }
    for (int64_t i = 0; OB_SUCC(ret) && i < checks.count(); ++i) {
      const ObAiColumnStrictCheck &check = checks.at(i);
      const share::schema::ObTableSchema *table = nullptr;
      const share::schema::ObColumnSchemaV2 *result_column = nullptr;
      const share::schema::ObColumnSchemaV2 *state_column = nullptr;
      const share::schema::ObDatabaseSchema *database = nullptr;
      ObSqlString sql;
      if (!check.is_valid()) {
        ret = OB_INVALID_ARGUMENT;
      } else if (OB_FAIL(schema_guard.get_table_schema(check.table_id_, table))) {
      } else if (OB_ISNULL(table)
                 || OB_ISNULL(result_column = table->get_column_schema(check.column_id_))
                 || OB_ISNULL(state_column = table->get_column_schema(check.state_column_id_))
                 || !result_column->is_ai_result_column()
                 || !state_column->is_ai_companion_column()
                 || result_column->get_ai_state_column_id() != check.state_column_id_) {
        ret = OB_SCHEMA_ERROR;
      } else if (OB_FAIL(schema_guard.get_database_schema(table->get_database_id(), database))) {
      } else if (OB_ISNULL(database)) {
        ret = OB_SCHEMA_ERROR;
      } else if (OB_FAIL(sql.append("SELECT 1 FROM "))) {
      } else if (OB_FAIL(ObResolverUtils::append_qualified_identifier(
                     sql, database->get_database_name_str(), table->get_table_name_str()))) {
      } else if (OB_FAIL(sql.append(" WHERE "))) {
      } else if (OB_FAIL(ObResolverUtils::append_escaped_identifier(
                     sql, state_column->get_column_name_str()))) {
      } else if (OB_FAIL(sql.append(" IS NULL OR "))) {
      } else if (OB_FAIL(ObResolverUtils::append_escaped_identifier(
                     sql, state_column->get_column_name_str()))) {
      } else if (OB_FAIL(sql.append("<>'READY' LIMIT 1"))) {
      } else {
        SMART_VAR(common::ObMySQLProxy::MySQLResult, result) {
          common::sqlclient::ObMySQLResult *mysql_result = nullptr;
          if (OB_FAIL(connection->execute_read(sql.string(), result))) {
          } else if (OB_ISNULL(mysql_result = result.get_result())) {
            ret = OB_ERR_UNEXPECTED;
          } else if (OB_SUCCESS == (ret = mysql_result->next())) {
            ret = OB_ERR_AI_COLUMN_NOT_READY;
            LOG_USER_ERROR(OB_ERR_AI_COLUMN_NOT_READY, check.table_id_, check.column_id_);
          } else if (OB_ITER_END == ret) {
            ret = OB_SUCCESS;
          }
        }
      }
    }
    if (nested_started) {
      const int end_ret = connection->end_nested_session(saved_session, saved_connection);
      if (OB_SUCCESS != end_ret) {
        LOG_WARN("failed to restore session after AI column strict check", KR(end_ret));
        if (OB_SUCCESS == ret) {
          ret = end_ret;
        }
      }
    }
  }
  return ret;
}

} // namespace sql
} // namespace oceanbase
