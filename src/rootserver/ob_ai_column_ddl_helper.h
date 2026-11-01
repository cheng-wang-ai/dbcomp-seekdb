/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#pragma once

#include "share/ai_service/ob_ai_column_struct.h"

namespace oceanbase
{
namespace common
{
class ObIAllocator;
class ObISQLClient;
class ObMySQLTransaction;
}
namespace share
{
namespace schema
{
class ObTableSchema;
class AlterTableSchema;
}
}
namespace rootserver
{

class AiColumnDDLHelper
{
public:
  static int remap_alter_args(
      const share::schema::ObTableSchema &resolved_alter_schema,
      const share::schema::ObTableSchema &final_table_schema,
      common::ObIArray<share::ObAiColumnDDLArg> &args);
  static int validate_alter(common::ObIAllocator &allocator,
      common::ObISQLClient &client,
      const share::schema::ObTableSchema &old_table_schema,
      const share::schema::AlterTableSchema &alter_table_schema);
  static int prepare_schema(share::schema::ObTableSchema &table_schema,
      const common::ObIArray<share::ObAiColumnDDLArg> &args);
  static int persist_create(common::ObIAllocator &allocator,
      common::ObMySQLTransaction &trans,
      const share::schema::ObTableSchema &table_schema,
      const common::ObIArray<share::ObAiColumnDDLArg> &args);
  static int persist_alter(common::ObIAllocator &allocator,
      common::ObMySQLTransaction &trans,
      const share::schema::ObTableSchema &old_table_schema,
      const share::schema::ObTableSchema &new_table_schema,
      const common::ObIArray<share::ObAiColumnDDLArg> &args);
  static int persist_drop(common::ObIAllocator &allocator,
      common::ObMySQLTransaction &trans,
      const share::schema::ObTableSchema &table_schema,
      int64_t schema_version,
      bool to_recyclebin);

private:
  static int remap_column_id_(
      const share::schema::ObTableSchema &resolved_alter_schema,
      const share::schema::ObTableSchema &final_table_schema,
      uint64_t &column_id);
  static bool has_ai_result_column_(const share::schema::ObTableSchema &table_schema);
  static int build_meta_(common::ObIAllocator &allocator,
      const share::schema::ObTableSchema &table_schema,
      const share::ObAiColumnDDLArg &arg,
      share::ObAiColumnMeta &meta);
};

} // namespace rootserver
} // namespace oceanbase
