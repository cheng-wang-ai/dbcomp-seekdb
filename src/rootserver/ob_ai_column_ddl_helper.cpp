/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#define USING_LOG_PREFIX RS
#include "rootserver/ob_ai_column_ddl_helper.h"

#include "share/ai_service/ob_ai_column_proxy.h"
#include "share/schema/ob_schema_service.h"
#include "share/schema/ob_table_schema.h"
#include "common/mysqlclient/ob_mysql_transaction.h"

using namespace oceanbase::common;
using namespace oceanbase::share;
using namespace oceanbase::share::schema;

namespace oceanbase
{
namespace rootserver
{

bool AiColumnDDLHelper::has_ai_result_column_(const ObTableSchema &table_schema)
{
  bool found = false;
  for (ObTableSchema::const_column_iterator iter = table_schema.column_begin();
       !found && iter != table_schema.column_end(); ++iter) {
    found = OB_NOT_NULL(*iter) && (*iter)->is_ai_result_column();
  }
  return found;
}

int AiColumnDDLHelper::remap_column_id_(
    const ObTableSchema &resolved_alter_schema,
    const ObTableSchema &final_table_schema,
    uint64_t &column_id)
{
  int ret = OB_SUCCESS;
  const ObColumnSchemaV2 *resolved_column =
      resolved_alter_schema.get_column_schema(column_id);
  const ObColumnSchemaV2 *final_column = nullptr;
  if (OB_NOT_NULL(resolved_column)) {
    final_column = final_table_schema.get_column_schema(
        resolved_column->get_column_name_str());
  } else {
    final_column = final_table_schema.get_column_schema(column_id);
  }
  if (OB_ISNULL(final_column)) {
    ret = OB_SCHEMA_ERROR;
  } else {
    column_id = final_column->get_column_id();
  }
  return ret;
}

int AiColumnDDLHelper::remap_alter_args(
    const ObTableSchema &resolved_alter_schema,
    const ObTableSchema &final_table_schema,
    ObIArray<ObAiColumnDDLArg> &args)
{
  int ret = OB_SUCCESS;
  for (int64_t i = 0; OB_SUCC(ret) && i < args.count(); ++i) {
    ObAiColumnDDLArg &arg = args.at(i);
    const ObColumnSchemaV2 *result_column =
        final_table_schema.get_column_schema(arg.column_name_);
    if (OB_ISNULL(result_column)) {
      ret = OB_SCHEMA_ERROR;
    } else {
      arg.table_id_ = final_table_schema.get_table_id();
      arg.column_id_ = result_column->get_column_id();
    }
    if (OB_SUCC(ret) && OB_FAIL(remap_column_id_(
            resolved_alter_schema, final_table_schema, arg.state_column_id_))) {
    } else if (OB_SUCC(ret) && OB_FAIL(remap_column_id_(
                   resolved_alter_schema, final_table_schema, arg.request_column_id_))) {
    } else if (OB_SUCC(ret) && OB_FAIL(remap_column_id_(
                   resolved_alter_schema, final_table_schema,
                   arg.result_spec_column_id_))) {
    }
    for (int64_t j = 0; OB_SUCC(ret) && j < arg.dependency_column_ids_.count(); ++j) {
      uint64_t dependency_id = arg.dependency_column_ids_.at(j);
      if (OB_FAIL(remap_column_id_(
              resolved_alter_schema, final_table_schema, dependency_id))) {
      } else {
        arg.dependency_column_ids_.at(j) = dependency_id;
      }
    }
  }
  return ret;
}

int AiColumnDDLHelper::validate_alter(ObIAllocator &allocator,
    ObISQLClient &client, const ObTableSchema &old_table_schema,
    const AlterTableSchema &alter_table_schema)
{
  int ret = OB_SUCCESS;
  ObArray<ObAiColumnMeta> metas;
  ObSEArray<uint64_t, 4> dropped_result_ids;
  if (!has_ai_result_column_(old_table_schema)) {
  } else if (OB_FAIL(ObAiColumnProxy::list_current_by_table(
                 allocator, client, old_table_schema.get_table_id(), metas))) {
  }
  for (ObTableSchema::const_column_iterator iter = alter_table_schema.column_begin();
       OB_SUCC(ret) && iter != alter_table_schema.column_end(); ++iter) {
    const AlterColumnSchema *alter_column =
        static_cast<const AlterColumnSchema *>(*iter);
    const ObColumnSchemaV2 *old_column = nullptr;
    if (OB_ISNULL(alter_column)) {
      ret = OB_ERR_UNEXPECTED;
    } else if (OB_ISNULL(old_column = old_table_schema.get_column_schema(
                   alter_column->get_origin_column_name()))) {
      old_column = old_table_schema.get_column_schema(alter_column->get_column_id());
    }
    if (OB_SUCC(ret) && OB_NOT_NULL(old_column)
        && old_column->is_ai_result_column()
        && OB_DDL_DROP_COLUMN == alter_column->alter_type_
        && OB_FAIL(dropped_result_ids.push_back(old_column->get_column_id()))) {
    }
  }
  for (ObTableSchema::const_column_iterator iter = alter_table_schema.column_begin();
       OB_SUCC(ret) && iter != alter_table_schema.column_end(); ++iter) {
    const AlterColumnSchema *alter_column =
        static_cast<const AlterColumnSchema *>(*iter);
    const ObColumnSchemaV2 *old_column = nullptr;
    bool is_result = false;
    bool is_companion = false;
    bool is_dependency = false;
    bool companion_of_dropped_result = false;
    if (OB_ISNULL(alter_column)) {
      ret = OB_ERR_UNEXPECTED;
    } else if (OB_ISNULL(old_column = old_table_schema.get_column_schema(
                   alter_column->get_origin_column_name()))) {
      old_column = old_table_schema.get_column_schema(alter_column->get_column_id());
    }
    for (int64_t i = 0; OB_SUCC(ret) && OB_NOT_NULL(old_column)
         && i < metas.count(); ++i) {
      const ObAiColumnMeta &meta = metas.at(i);
      is_result = is_result || old_column->get_column_id() == meta.column_id_;
      const bool this_companion = old_column->get_column_id() == meta.state_column_id_
          || old_column->get_column_id() == meta.request_column_id_
          || old_column->get_column_id() == meta.result_spec_column_id_;
      is_companion = is_companion || this_companion;
      for (int64_t j = 0; this_companion && !companion_of_dropped_result
           && j < dropped_result_ids.count(); ++j) {
        companion_of_dropped_result = meta.column_id_ == dropped_result_ids.at(j);
      }
      for (int64_t j = 0; !is_dependency
           && j < meta.dependency_column_ids_.count(); ++j) {
        is_dependency = old_column->get_column_id()
            == meta.dependency_column_ids_.at(j);
      }
    }
    if (OB_SUCC(ret) && OB_NOT_NULL(old_column)) {
      const ObSchemaOperationType operation = alter_column->alter_type_;
      const bool drops_result = is_result && OB_DDL_DROP_COLUMN == operation;
      const bool drops_expected_companion = is_companion
          && companion_of_dropped_result && OB_DDL_DROP_COLUMN == operation;
      const bool unsafe_change = OB_DDL_DROP_COLUMN == operation
          || OB_DDL_CHANGE_COLUMN == operation
          || OB_DDL_MODIFY_COLUMN == operation;
      if (!drops_result && !drops_expected_companion && unsafe_change
          && (is_result || is_companion || is_dependency)) {
        ret = OB_NOT_SUPPORTED;
        LOG_USER_ERROR(OB_NOT_SUPPORTED,
            "altering a column used by an AI column is");
      }
    }
  }
  return ret;
}

int AiColumnDDLHelper::prepare_schema(ObTableSchema &table_schema,
    const ObIArray<ObAiColumnDDLArg> &args)
{
  int ret = OB_SUCCESS;
  for (int64_t i = 0; OB_SUCC(ret) && i < args.count(); ++i) {
    const ObAiColumnDDLArg &arg = args.at(i);
    ObColumnSchemaV2 *result_column = table_schema.get_column_schema(arg.column_name_);
    const ObColumnSchemaV2 *state_column = table_schema.get_column_schema(arg.state_column_id_);
    const ObColumnSchemaV2 *request_column = table_schema.get_column_schema(arg.request_column_id_);
    const ObColumnSchemaV2 *result_spec_column =
        table_schema.get_column_schema(arg.result_spec_column_id_);
    if (!arg.is_valid()) {
      ret = OB_INVALID_ARGUMENT;
    } else if (OB_ISNULL(result_column) || !result_column->is_ai_result_column()
               || OB_ISNULL(state_column) || !state_column->is_ai_companion_column()
               || OB_ISNULL(request_column) || !request_column->is_ai_companion_column()
               || OB_ISNULL(result_spec_column) || !result_spec_column->is_ai_companion_column()) {
      ret = OB_SCHEMA_ERROR;
    } else {
      result_column->set_ai_state_column_id(arg.state_column_id_);
      result_column->set_ai_request_column_id(arg.request_column_id_);
      result_column->set_ai_result_spec_column_id(arg.result_spec_column_id_);
      result_column->set_ai_definition_version(arg.definition_version_);
      result_column->set_ai_max_retries(arg.max_retries_);
    }
  }
  return ret;
}

int AiColumnDDLHelper::build_meta_(ObIAllocator &allocator,
    const ObTableSchema &table_schema,
    const ObAiColumnDDLArg &arg,
    ObAiColumnMeta &meta)
{
  int ret = OB_SUCCESS;
  const ObColumnSchemaV2 *result_column = nullptr;
  const ObColumnSchemaV2 *state_column = nullptr;
  const ObColumnSchemaV2 *request_column = nullptr;
  const ObColumnSchemaV2 *result_spec_column = nullptr;
  if (!arg.is_valid()) {
    ret = OB_INVALID_ARGUMENT;
  } else if (OB_ISNULL(result_column = table_schema.get_column_schema(arg.column_name_))
             || !result_column->is_ai_result_column()) {
    ret = OB_SCHEMA_ERROR;
  } else if (OB_ISNULL(state_column = table_schema.get_column_schema(arg.state_column_id_))
             || OB_ISNULL(request_column = table_schema.get_column_schema(arg.request_column_id_))
             || OB_ISNULL(result_spec_column = table_schema.get_column_schema(arg.result_spec_column_id_))
             || !state_column->is_ai_companion_column()
             || !request_column->is_ai_companion_column()
             || !result_spec_column->is_ai_companion_column()) {
    ret = OB_SCHEMA_ERROR;
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < arg.dependency_column_ids_.count(); ++i) {
    if (OB_ISNULL(table_schema.get_column_schema(arg.dependency_column_ids_.at(i)))) {
      ret = OB_SCHEMA_ERROR;
    }
  }
  if (OB_SUCC(ret)) {
    if (OB_FAIL(meta.assign(allocator, arg))) {
    } else {
      meta.table_id_ = table_schema.get_table_id();
      meta.column_id_ = result_column->get_column_id();
      meta.schema_version_ = table_schema.get_schema_version();
      meta.is_deleted_ = false;
    }
  }
  return ret;
}

int AiColumnDDLHelper::persist_create(ObIAllocator &allocator,
    ObMySQLTransaction &trans,
    const ObTableSchema &table_schema,
    const ObIArray<ObAiColumnDDLArg> &args)
{
  int ret = OB_SUCCESS;
  for (int64_t i = 0; OB_SUCC(ret) && i < args.count(); ++i) {
    ObAiColumnMeta meta;
    if (OB_FAIL(build_meta_(allocator, table_schema, args.at(i), meta))) {
    } else if (OB_FAIL(ObAiColumnProxy::insert_current(trans, meta))) {
    } else if (OB_FAIL(ObAiColumnProxy::insert_history(trans, meta))) {
    }
  }
  return ret;
}

int AiColumnDDLHelper::persist_alter(ObIAllocator &allocator,
    ObMySQLTransaction &trans,
    const ObTableSchema &old_table_schema,
    const ObTableSchema &new_table_schema,
    const ObIArray<ObAiColumnDDLArg> &args)
{
  int ret = OB_SUCCESS;
  bool changed = !args.empty();
  ObArray<ObAiColumnMeta> current_metas;
  if (!has_ai_result_column_(old_table_schema) && args.empty()) {
  } else if (OB_FAIL(ObAiColumnProxy::list_current_by_table(
                 allocator, trans, old_table_schema.get_table_id(), current_metas))) {
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < current_metas.count(); ++i) {
    const ObAiColumnMeta &current = current_metas.at(i);
    const ObColumnSchemaV2 *new_column = new_table_schema.get_column_schema(current.column_id_);
    if (OB_ISNULL(new_column) || !new_column->is_ai_result_column()) {
      ObAiColumnMeta tombstone;
      if (OB_FAIL(tombstone.assign(allocator, current))) {
      } else {
        tombstone.schema_version_ = new_table_schema.get_schema_version();
        tombstone.is_deleted_ = true;
        changed = true;
      }
      if (OB_FAIL(ret)) {
      } else if (OB_FAIL(ObAiColumnProxy::insert_history(trans, tombstone))) {
      } else if (OB_FAIL(ObAiColumnProxy::delete_current(
                     trans, current.table_id_, current.column_id_))) {
      }
    }
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < args.count(); ++i) {
    ObAiColumnMeta meta;
    if (OB_FAIL(build_meta_(allocator, new_table_schema, args.at(i), meta))) {
    } else if (OB_FAIL(ObAiColumnProxy::upsert_current(trans, meta))) {
    } else if (OB_FAIL(ObAiColumnProxy::insert_history(trans, meta))) {
    }
  }
  if (OB_SUCC(ret) && changed
      && OB_FAIL(ObAiColumnProxy::delete_table_tasks(trans, new_table_schema.get_table_id()))) {
  }
  return ret;
}

int AiColumnDDLHelper::persist_drop(ObIAllocator &allocator,
    ObMySQLTransaction &trans,
    const ObTableSchema &table_schema,
    int64_t schema_version,
    bool to_recyclebin)
{
  int ret = OB_SUCCESS;
  ObArray<ObAiColumnMeta> current_metas;
  if (!has_ai_result_column_(table_schema)) {
  } else if (OB_FAIL(ObAiColumnProxy::delete_table_tasks(trans, table_schema.get_table_id()))) {
  } else if (to_recyclebin) {
  } else if (OB_FAIL(ObAiColumnProxy::list_current_by_table(
                 allocator, trans, table_schema.get_table_id(), current_metas))) {
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < current_metas.count(); ++i) {
    ObAiColumnMeta tombstone;
    if (OB_FAIL(tombstone.assign(allocator, current_metas.at(i)))) {
    } else {
      tombstone.schema_version_ = schema_version;
      tombstone.is_deleted_ = true;
    }
    if (OB_FAIL(ret)) {
    } else if (OB_FAIL(ObAiColumnProxy::insert_history(trans, tombstone))) {
    } else if (OB_FAIL(ObAiColumnProxy::delete_current(
                   trans, tombstone.table_id_, tombstone.column_id_))) {
    }
  }
  return ret;
}

} // namespace rootserver
} // namespace oceanbase
