/*
 * Copyright (c) 2025 OceanBase.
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
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <new>
#include <string>
#include <vector>

#include "lib/allocator/page_arena.h"
#include "share/schema/ob_column_schema.h"
#include "share/schema/ob_table_schema.h"
#include "share/ob_rpc_struct.h"
#include "sql/resolver/ddl/ob_fts_index_builder_util.h"
#include "rootserver/ob_ddl_service.h"
#include "rootserver/ob_domain_index_builder_util.h"
#include "rootserver/ob_index_builder.h"
#include "rootserver/ddl_task/ob_fts_index_build_task.h"
#include "storage/ob_table_dml_param.h"

namespace oceanbase
{
namespace rootserver
{

struct DurableTaskIdentity
{
  common::ObDocIDType doc_id_type_;
  uint64_t doc_id_source_col_id_;
  bool use_doc_id_;
  uint64_t aux_table_ids_[4];
  bool submitted_[4];
  bool succeeded_[4];
  bool owned_[2];
  int64_t child_task_ids_[4];
  bool drop_index_submitted_;
  int64_t drop_index_task_id_;
  bool dependency_exact_[4];
  int64_t dependency_count_;
  bool dependency_set_exact_;
};

class ObFtsDirectPkStage2ATest
{
public:
  static int select_direct_fts_alter(
      const obcall::ObAlterTableArg &alter_table_arg,
      const share::schema::ObTableSchema &origin_table_schema,
      bool &direct_fts_alter_active,
      common::ObDocIDType &direct_fts_doc_id_type,
      uint64_t &direct_fts_source_col_id)
  {
    return ObDDLService::select_direct_fts_alter_(
        alter_table_arg,
        origin_table_schema,
        direct_fts_alter_active,
        direct_fts_doc_id_type,
        direct_fts_source_col_id);
  }

  static bool use_empty_table_index_optimization(
      const bool is_only_add_index_on_empty_table,
      const bool direct_fts_alter_active)
  {
    return ObDDLService::use_empty_table_index_optimization_(
        is_only_add_index_on_empty_table, direct_fts_alter_active);
  }

  static bool is_standalone_fts_create_arg(const obcall::ObCreateIndexArg &arg)
  {
    return ObIndexBuilder::is_standalone_fts_create_arg_(arg);
  }

  static int validate_standalone_fts_generated_schema(
      const share::schema::ObTableSchema &data_schema,
      const share::schema::ObTableSchema &index_schema,
      const common::ObDocIDType selected_doc_id_type,
      const uint64_t selected_source_col_id)
  {
    return ObIndexBuilder::validate_standalone_fts_generated_schema_(
        data_schema, index_schema, selected_doc_id_type, selected_source_col_id);
  }

  static void set_decision(ObFtsIndexBuildTask &task,
                           const common::ObDocIDType type,
                           const uint64_t source_col_id)
  {
    task.doc_id_type_ = type;
    task.doc_id_source_col_id_ = source_col_id;
    task.use_doc_id_ = common::ObDocIDType::TABLET_SEQUENCE == type;
  }

  static void set_legacy_mapping_task_type(ObFtsIndexBuildTask &task,
                                           const share::ObDDLType task_type)
  {
    task.task_type_ = task_type;
    task.use_doc_id_ = true;
  }

  static bool has_decision(const ObFtsIndexBuildTask &task,
                           const common::ObDocIDType type,
                           const uint64_t source_col_id)
  {
    return task.doc_id_type_ == type
        && task.doc_id_source_col_id_ == source_col_id
        && task.use_doc_id_ == (common::ObDocIDType::TABLET_SEQUENCE == type);
  }

  static void set_status_and_mapping_state(
      ObFtsIndexBuildTask &task,
      const share::ObDDLTaskStatus status,
      const bool rowkey_submitted,
      const bool doc_rowkey_submitted,
      const uint64_t rowkey_id = OB_INVALID_ID,
      const uint64_t doc_rowkey_id = OB_INVALID_ID,
      const int64_t rowkey_task_id = 0,
      const int64_t doc_rowkey_task_id = 0,
      const bool rowkey_owned = false,
      const bool doc_rowkey_owned = false)
  {
    task.task_status_ = status;
    task.rowkey_doc_task_submitted_ = rowkey_submitted;
    task.doc_rowkey_task_submitted_ = doc_rowkey_submitted;
    task.rowkey_doc_aux_table_id_ = rowkey_id;
    task.doc_rowkey_aux_table_id_ = doc_rowkey_id;
    task.rowkey_doc_task_id_ = rowkey_task_id;
    task.doc_rowkey_task_id_ = doc_rowkey_task_id;
    task.rowkey_doc_schema_owned_by_parent_ = rowkey_owned;
    task.doc_rowkey_schema_owned_by_parent_ = doc_rowkey_owned;
  }

  static int validate_state(const ObFtsIndexBuildTask &task)
  {
    return task.validate_persisted_task_state(
        static_cast<share::ObDDLTaskStatus>(task.task_status_));
  }

  static void set_status(ObFtsIndexBuildTask &task,
                         const share::ObDDLTaskStatus status)
  {
    task.task_status_ = status;
  }

  static bool rowkey_doc_task_submitted(const ObFtsIndexBuildTask &task)
  {
    return task.rowkey_doc_task_submitted_;
  }

  static int validate_mapping_schema(
      const uint64_t data_table_id,
      const uint64_t expected_table_id,
      const bool expect_rowkey_doc,
      const int64_t child_task_id,
      const bool require_ready_dependency,
      const share::schema::ObTableSchema *mapping_schema)
  {
    return ObFtsIndexBuildTask::validate_mapping_aux_schema(
        data_table_id, expected_table_id, expect_rowkey_doc,
        child_task_id, require_ready_dependency, mapping_schema);
  }

  static int merge_mapping_ownership(
      ObFtsIndexBuildTask &task,
      const share::schema::ObTableSchema &schema,
      const uint64_t table_id,
      const bool newly_created,
      bool &effective_owned)
  {
    return task.merge_mapping_schema_ownership(
        schema, table_id, newly_created, effective_owned);
  }

  static int apply_initial_rowkey_doc_provenance(
      ObFtsIndexBuildTask &task,
      const share::schema::ObTableSchema &schema,
      const bool newly_created)
  {
    return task.apply_initial_rowkey_doc_provenance(schema, newly_created);
  }

  static bool mapping_ownership(const ObFtsIndexBuildTask &task,
                                const bool rowkey)
  {
    return rowkey ? task.rowkey_doc_schema_owned_by_parent_
                  : task.doc_rowkey_schema_owned_by_parent_;
  }

  static int validate_pair(
      const uint64_t data_table_id,
      const common::ObDocIDType type,
      const uint64_t doc_id_col_id,
      const share::schema::ObTableSchema *inverse,
      const share::schema::ObTableSchema *docword)
  {
    return ObFtsIndexBuildTask::validate_fts_aux_schema_pair(
        data_table_id, type, doc_id_col_id, inverse, docword);
  }

  static void set_family_identity(ObFtsIndexBuildTask &task,
                                  const uint64_t data_table_id,
                                  const char *index_name)
  {
    task.object_id_ = data_table_id;
    task.create_index_arg_.index_type_ = share::schema::INDEX_TYPE_FTS_INDEX_LOCAL;
    task.create_index_arg_.index_name_ = ObString::make_string(index_name);
  }

  static int validate_family_identity(
      const ObFtsIndexBuildTask &task,
      const share::schema::ObTableSchema *inverse,
      const share::schema::ObTableSchema *docword)
  {
    return task.validate_fts_aux_family_identity(inverse, docword);
  }

  static bool has_dependency(const ObFtsIndexBuildTask &task,
                             const uint64_t table_id,
                             const int64_t task_id)
  {
    ObFtsIndexBuildTask::DependTaskStatus status;
    return OB_SUCCESS == task.dependent_task_result_map_.get_refactored(table_id, status)
        && status.task_id_ == task_id;
  }

  static void set_durable_identity_fixture(
      ObFtsIndexBuildTask &task,
      const common::ObDocIDType type,
      const uint64_t source_col_id)
  {
    set_decision(task, type, source_col_id);
    const bool sequence = common::ObDocIDType::TABLET_SEQUENCE == type;
    task.rowkey_doc_aux_table_id_ = sequence ? 710001 : OB_INVALID_ID;
    task.doc_rowkey_aux_table_id_ = sequence ? 710002 : OB_INVALID_ID;
    task.domain_index_aux_table_id_ = 710003;
    task.fts_doc_word_aux_table_id_ = 710004;
    task.rowkey_doc_task_submitted_ = true;
    task.doc_rowkey_task_submitted_ = true;
    task.domain_index_aux_task_submitted_ = true;
    task.fts_doc_word_task_submitted_ = true;
    task.rowkey_doc_schema_owned_by_parent_ = sequence;
    task.doc_rowkey_schema_owned_by_parent_ = false;
    task.rowkey_doc_task_id_ = sequence ? 810001 : 0;
    task.doc_rowkey_task_id_ = 0;
    task.domain_index_aux_task_id_ = 810003;
    task.fts_doc_word_task_id_ = 810004;
    task.drop_index_task_id_ = 810005;
    task.drop_index_task_submitted_ = true;
    task.is_rowkey_doc_succ_ = true;
    task.is_doc_rowkey_succ_ = false;
    task.is_domain_aux_succ_ = true;
    task.is_fts_doc_word_succ_ = false;
  }

  static void set_shared_aux_dependency_conflict(ObFtsIndexBuildTask &task)
  {
    task.rowkey_doc_aux_table_id_ = 710099;
    task.doc_rowkey_aux_table_id_ = 710099;
    task.rowkey_doc_task_id_ = 810099;
    task.doc_rowkey_task_id_ = 810100;
  }

  static void observe_durable_identity(const ObFtsIndexBuildTask &task,
                                       DurableTaskIdentity &identity)
  {
    identity.doc_id_type_ = task.doc_id_type_;
    identity.doc_id_source_col_id_ = task.doc_id_source_col_id_;
    identity.use_doc_id_ = task.use_doc_id_;
    identity.aux_table_ids_[0] = task.rowkey_doc_aux_table_id_;
    identity.aux_table_ids_[1] = task.doc_rowkey_aux_table_id_;
    identity.aux_table_ids_[2] = task.domain_index_aux_table_id_;
    identity.aux_table_ids_[3] = task.fts_doc_word_aux_table_id_;
    identity.submitted_[0] = task.rowkey_doc_task_submitted_;
    identity.submitted_[1] = task.doc_rowkey_task_submitted_;
    identity.submitted_[2] = task.domain_index_aux_task_submitted_;
    identity.submitted_[3] = task.fts_doc_word_task_submitted_;
    identity.succeeded_[0] = task.is_rowkey_doc_succ_;
    identity.succeeded_[1] = task.is_doc_rowkey_succ_;
    identity.succeeded_[2] = task.is_domain_aux_succ_;
    identity.succeeded_[3] = task.is_fts_doc_word_succ_;
    identity.owned_[0] = task.rowkey_doc_schema_owned_by_parent_;
    identity.owned_[1] = task.doc_rowkey_schema_owned_by_parent_;
    identity.child_task_ids_[0] = task.rowkey_doc_task_id_;
    identity.child_task_ids_[1] = task.doc_rowkey_task_id_;
    identity.child_task_ids_[2] = task.domain_index_aux_task_id_;
    identity.child_task_ids_[3] = task.fts_doc_word_task_id_;
    identity.drop_index_submitted_ = task.drop_index_task_submitted_;
    identity.drop_index_task_id_ = task.drop_index_task_id_;
    int64_t expected_dependency_count = 0;
    identity.dependency_set_exact_ = true;
    for (int64_t i = 0; i < 4; ++i) {
      ObFtsIndexBuildTask::DependTaskStatus status;
      const int get_ret = task.dependent_task_result_map_.get_refactored(
          identity.aux_table_ids_[i], status);
      if (identity.child_task_ids_[i] > 0) {
        ++expected_dependency_count;
        identity.dependency_exact_[i] = OB_SUCCESS == get_ret
            && status.task_id_ == identity.child_task_ids_[i];
      } else {
        identity.dependency_exact_[i] = OB_HASH_NOT_EXIST == get_ret;
      }
      identity.dependency_set_exact_ = identity.dependency_set_exact_
          && identity.dependency_exact_[i];
    }
    identity.dependency_count_ = task.dependent_task_result_map_.size();
    identity.dependency_set_exact_ = identity.dependency_set_exact_
        && expected_dependency_count == identity.dependency_count_;
  }

  static int has_mapping_consumer_excluding(
      const common::ObIArray<const share::schema::ObTableSchema *> &schemas,
      const common::ObIArray<int64_t> *excluded_ids,
      bool &has_consumer)
  {
    return ObIndexBuilder::has_mapping_consumer_excluding_(
        schemas, excluded_ids, has_consumer);
  }
};

} // namespace rootserver
} // namespace oceanbase

namespace oceanbase
{
namespace share
{
namespace schema
{

using namespace common;

namespace
{

void require(const bool condition, const char *message)
{
  if (!condition) {
    std::fprintf(stderr, "FAIL: %s\n", message);
    std::abort();
  }
}

const int64_t MAX_TASK_MESSAGE_BYTES = 1024 * 1024;

int hex_digit(const char value)
{
  if (value >= '0' && value <= '9') {
    return value - '0';
  } else if (value >= 'a' && value <= 'f') {
    return value - 'a' + 10;
  } else if (value >= 'A' && value <= 'F') {
    return value - 'A' + 10;
  }
  return -1;
}

bool parse_task_message_hex(std::string text,
                            std::vector<char> &message,
                            std::string &error)
{
  if (!text.empty() && '\n' == text[text.size() - 1]) {
    text.resize(text.size() - 1);
    if (!text.empty() && '\r' == text[text.size() - 1]) {
      text.resize(text.size() - 1);
    }
  }
  if (text.empty()) {
    error = "task message hex is empty";
    return false;
  } else if (0 != text.size() % 2) {
    error = "task message hex has odd length";
    return false;
  } else if (text.size() / 2 > static_cast<size_t>(MAX_TASK_MESSAGE_BYTES)) {
    error = "task message exceeds 1 MiB decoded limit";
    return false;
  }
  message.resize(text.size() / 2);
  for (size_t i = 0; i < message.size(); ++i) {
    const int high = hex_digit(text[2 * i]);
    const int low = hex_digit(text[2 * i + 1]);
    if (high < 0 || low < 0) {
      error = "task message contains a non-hex character";
      message.clear();
      return false;
    }
    message[i] = static_cast<char>((high << 4) | low);
  }
  return true;
}

bool decode_task_message(const std::vector<char> &message,
                         rootserver::DurableTaskIdentity &identity,
                         std::string &error)
{
  if (message.empty() || message.size() > static_cast<size_t>(MAX_TASK_MESSAGE_BYTES)) {
    error = "decoded task message size is invalid";
    return false;
  }
  rootserver::ObFtsIndexBuildTask task;
  int64_t pos = 0;
  const int ret = task.deserialize_params_from_message(
      message.data(), static_cast<int64_t>(message.size()), pos);
  if (OB_SUCCESS != ret) {
    error = "product task-message deserializer rejected the payload";
    return false;
  } else if (pos != static_cast<int64_t>(message.size())) {
    error = "product task-message deserializer did not consume the full payload";
    return false;
  }
  const int64_t serialized_size = task.get_serialize_param_size();
  if (serialized_size != static_cast<int64_t>(message.size())) {
    error = "payload does not satisfy the current serialized-size contract";
    return false;
  }
  std::vector<char> roundtrip(static_cast<size_t>(serialized_size));
  pos = 0;
  if (OB_SUCCESS != task.serialize_params_to_message(
                        roundtrip.data(), serialized_size, pos)
      || pos != serialized_size
      || 0 != std::memcmp(message.data(), roundtrip.data(), message.size())) {
    error = "payload does not satisfy the current exact roundtrip contract";
    return false;
  }
  rootserver::ObFtsDirectPkStage2ATest::observe_durable_identity(task, identity);
  return true;
}

std::string encode_hex(const char *data, const int64_t size)
{
  static const char DIGITS[] = "0123456789abcdef";
  std::string result;
  result.resize(static_cast<size_t>(size * 2));
  for (int64_t i = 0; i < size; ++i) {
    const unsigned char value = static_cast<unsigned char>(data[i]);
    result[static_cast<size_t>(2 * i)] = DIGITS[value >> 4];
    result[static_cast<size_t>(2 * i + 1)] = DIGITS[value & 0x0f];
  }
  return result;
}

bool read_task_message_file(const char *path, std::string &text, std::string &error)
{
  std::ifstream input(path, std::ios::in | std::ios::binary | std::ios::ate);
  if (!input) {
    error = "cannot open task message hex file";
    return false;
  }
  const std::ifstream::pos_type end = input.tellg();
  const size_t max_hex_file_size = static_cast<size_t>(2 * MAX_TASK_MESSAGE_BYTES + 2);
  if (end < 0 || static_cast<unsigned long long>(end) > max_hex_file_size) {
    error = "task message hex file exceeds bounded input size";
    return false;
  }
  text.resize(static_cast<size_t>(end));
  input.seekg(0, std::ios::beg);
  if (!text.empty()) {
    input.read(&text[0], static_cast<std::streamsize>(text.size()));
  }
  if (!input) {
    error = "cannot read complete task message hex file";
    return false;
  }
  return true;
}

void print_task_identity_json(const rootserver::DurableTaskIdentity &identity,
                              const int64_t message_bytes)
{
  std::printf(
      "{\"format_version\":1,\"message_bytes\":%lld,"
      "\"doc_id_type\":%d,\"doc_id_source_col_id\":%llu,\"use_doc_id\":%s,"
      "\"rowkey_doc_aux_table_id\":%llu,\"doc_rowkey_aux_table_id\":%llu,"
      "\"domain_index_aux_table_id\":%llu,\"fts_doc_word_aux_table_id\":%llu,"
      "\"rowkey_doc_task_submitted\":%s,\"doc_rowkey_task_submitted\":%s,"
      "\"domain_index_aux_task_submitted\":%s,\"fts_doc_word_task_submitted\":%s,"
      "\"rowkey_doc_succeeded\":%s,\"doc_rowkey_succeeded\":%s,"
      "\"domain_index_aux_succeeded\":%s,\"fts_doc_word_succeeded\":%s,"
      "\"rowkey_doc_schema_owned_by_parent\":%s,"
      "\"doc_rowkey_schema_owned_by_parent\":%s,"
      "\"rowkey_doc_task_id\":%lld,\"doc_rowkey_task_id\":%lld,"
      "\"domain_index_aux_task_id\":%lld,\"fts_doc_word_task_id\":%lld,"
      "\"drop_index_task_submitted\":%s,\"drop_index_task_id\":%lld,"
      "\"rowkey_doc_dependency_exact\":%s,\"doc_rowkey_dependency_exact\":%s,"
      "\"domain_index_aux_dependency_exact\":%s,"
      "\"fts_doc_word_dependency_exact\":%s,\"dependency_count\":%lld,"
      "\"dependency_set_exact\":%s,\"roundtrip_exact\":true}\n",
      static_cast<long long>(message_bytes), static_cast<int>(identity.doc_id_type_),
      static_cast<unsigned long long>(identity.doc_id_source_col_id_),
      identity.use_doc_id_ ? "true" : "false",
      static_cast<unsigned long long>(identity.aux_table_ids_[0]),
      static_cast<unsigned long long>(identity.aux_table_ids_[1]),
      static_cast<unsigned long long>(identity.aux_table_ids_[2]),
      static_cast<unsigned long long>(identity.aux_table_ids_[3]),
      identity.submitted_[0] ? "true" : "false",
      identity.submitted_[1] ? "true" : "false",
      identity.submitted_[2] ? "true" : "false",
      identity.submitted_[3] ? "true" : "false",
      identity.succeeded_[0] ? "true" : "false",
      identity.succeeded_[1] ? "true" : "false",
      identity.succeeded_[2] ? "true" : "false",
      identity.succeeded_[3] ? "true" : "false",
      identity.owned_[0] ? "true" : "false",
      identity.owned_[1] ? "true" : "false",
      static_cast<long long>(identity.child_task_ids_[0]),
      static_cast<long long>(identity.child_task_ids_[1]),
      static_cast<long long>(identity.child_task_ids_[2]),
      static_cast<long long>(identity.child_task_ids_[3]),
      identity.drop_index_submitted_ ? "true" : "false",
      static_cast<long long>(identity.drop_index_task_id_),
      identity.dependency_exact_[0] ? "true" : "false",
      identity.dependency_exact_[1] ? "true" : "false",
      identity.dependency_exact_[2] ? "true" : "false",
      identity.dependency_exact_[3] ? "true" : "false",
      static_cast<long long>(identity.dependency_count_),
      identity.dependency_set_exact_ ? "true" : "false");
}

void init_aux_schema(ObTableSchema &schema, const ObIndexType index_type)
{
  schema.set_table_id(500101);
  schema.set_data_table_id(500001);
  schema.set_database_id(500000);
  schema.set_schema_version(1);
  schema.set_table_type(USER_INDEX);
  schema.set_index_type(index_type);
  schema.set_charset_type(CHARSET_UTF8MB4);
  schema.set_collation_type(CS_TYPE_UTF8MB4_BIN);
  require(OB_SUCCESS == schema.set_table_name(ObString::make_string("__idx_500001_fts_stage1")),
          "set aux table name");
}

void init_base_schema(ObTableSchema &schema)
{
  schema.set_table_id(500001);
  schema.set_database_id(500000);
  schema.set_schema_version(1);
  schema.set_table_type(USER_TABLE);
  schema.set_charset_type(CHARSET_UTF8MB4);
  schema.set_collation_type(CS_TYPE_UTF8MB4_BIN);
  require(OB_SUCCESS == schema.set_table_name(ObString::make_string("fts_stage2a_base")),
          "set base table name");
}

void add_column(ObTableSchema &schema,
                ObIAllocator &allocator,
                const uint64_t column_id,
                const ObObjType data_type,
                const int64_t flags,
                const char *name,
                const int64_t rowkey_position = 0,
                const bool is_nullable = false)
{
  ObColumnSchemaV2 column(&allocator);
  column.set_table_id(schema.get_table_id());
  column.set_column_id(column_id);
  column.set_data_type(data_type);
  column.set_column_flags(flags);
  column.set_nullable(is_nullable);
  column.set_rowkey_position(rowkey_position);
  if (ObVarcharType == data_type) {
    if (0 != (flags & GENERATED_DOC_ID_COLUMN_FLAG)) {
      column.set_data_length(OB_DOC_ID_COLUMN_BYTE_LENGTH);
      column.set_charset_type(CHARSET_BINARY);
      column.set_collation_type(CS_TYPE_BINARY);
    } else {
      column.set_data_length(128);
      column.set_charset_type(CHARSET_UTF8MB4);
      column.set_collation_type(CS_TYPE_UTF8MB4_BIN);
    }
  }
  require(OB_SUCCESS == column.set_column_name(name), "set column name");
  const int add_ret = schema.add_column(column);
  if (OB_SUCCESS != add_ret) {
    std::fprintf(stderr, "add_column failed: ret=%d id=%llu type=%d name=%s\n",
                 add_ret, static_cast<unsigned long long>(column_id),
                 static_cast<int>(data_type), name);
  }
  require(OB_SUCCESS == add_ret, "add column");
  if (column_id > schema.get_max_used_column_id()) {
    schema.set_max_used_column_id(column_id);
  }
}

void require_valid_schema(const ObTableSchema &schema, const char *message)
{
  require(schema.is_valid(), message);
}

class AlterFtsArgFixture
{
public:
  AlterFtsArgFixture() : arg_(), allocated_args_()
  {
    arg_.is_alter_indexs_ = true;
    add_index(INDEX_TYPE_FTS_INDEX_LOCAL);
  }

  ~AlterFtsArgFixture()
  {
    arg_.index_arg_list_.reset();
    for (size_t i = 0; i < allocated_args_.size(); ++i) {
      allocated_args_[i]->~ObCreateIndexArg();
      arg_.allocator_.free(allocated_args_[i]);
    }
  }

  obcall::ObCreateIndexArg *add_index(const ObIndexType index_type)
  {
    void *buf = arg_.allocator_.alloc(sizeof(obcall::ObCreateIndexArg));
    require(nullptr != buf, "allocate ALTER index argument");
    obcall::ObCreateIndexArg *index_arg = new (buf) obcall::ObCreateIndexArg();
    index_arg->index_type_ = index_type;
    require(OB_SUCCESS == arg_.index_arg_list_.push_back(index_arg),
            "append ALTER index argument");
    allocated_args_.push_back(index_arg);
    return index_arg;
  }

  obcall::ObCreateIndexArg &first_index() { return *allocated_args_[0]; }

  obcall::ObAlterTableArg arg_;

private:
  std::vector<obcall::ObCreateIndexArg *> allocated_args_;
};

void expect_direct_fts_alter_selection(
    const ObTableSchema &origin_table_schema,
    const obcall::ObAlterTableArg &alter_table_arg,
    const bool expected_active,
    const ObDocIDType expected_type,
    const uint64_t expected_source_col_id,
    const char *message)
{
  bool active = false;
  ObDocIDType type = ObDocIDType::INVALID;
  uint64_t source_col_id = OB_INVALID_ID;
  require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::select_direct_fts_alter(
              alter_table_arg, origin_table_schema, active, type, source_col_id),
          message);
  require(expected_active == active, message);
  require(expected_type == type, message);
  require(expected_source_col_id == source_col_id, message);
}

template <typename Mutator>
void expect_direct_fts_alter_rejected(
    const ObTableSchema &origin_table_schema,
    const char *message,
    Mutator mutator)
{
  AlterFtsArgFixture fixture;
  mutator(fixture);
  expect_direct_fts_alter_selection(
      origin_table_schema,
      fixture.arg_,
      false,
      ObDocIDType::INVALID,
      OB_INVALID_ID,
      message);
}

void test_direct_fts_alter_activation_boundary()
{
  ObArenaAllocator allocator;
  ObTableSchema signed_schema(&allocator);
  init_base_schema(signed_schema);
  add_column(signed_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "signed_pk", 1);
  add_column(signed_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType, 0, "body");
  require_valid_schema(signed_schema, "signed ALTER base schema is valid");

  ObTableSchema unsigned_schema(&allocator);
  init_base_schema(unsigned_schema);
  add_column(unsigned_schema, allocator, OB_APP_MIN_COLUMN_ID, ObUInt64Type, 0, "unsigned_pk", 1);
  add_column(unsigned_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType, 0, "body");
  require_valid_schema(unsigned_schema, "unsigned ALTER base schema is valid");

  for (int signed_case = 0; signed_case < 2; ++signed_case) {
    const ObTableSchema &schema = 0 == signed_case ? signed_schema : unsigned_schema;
    const ObDocIDType expected_type = 0 == signed_case
        ? ObDocIDType::DIRECT_SIGNED_BIGINT_PK
        : ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK;
    for (int empty_case = 0; empty_case < 2; ++empty_case) {
      AlterFtsArgFixture fixture;
      fixture.arg_.foreign_key_checks_ = false;
      expect_direct_fts_alter_selection(
          schema,
          fixture.arg_,
          true,
          expected_type,
          OB_APP_MIN_COLUMN_ID,
          "signed/unsigned empty/nonempty ALTER selects direct FTS with FK checks disabled");
      const bool reported_empty = 0 == empty_case;
      require(!rootserver::ObFtsDirectPkStage2ATest::use_empty_table_index_optimization(
                  reported_empty, true),
              "direct FTS ALTER disables empty-table optimization for empty and nonempty tables");
    }
  }

  expect_direct_fts_alter_rejected(signed_schema, "ALTER requires is_alter_indexs", [](AlterFtsArgFixture &f) {
    f.arg_.is_alter_indexs_ = false;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER column action excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_alter_columns_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER option action excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_alter_options_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER partition action excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_alter_partitions_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER character conversion excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_convert_to_character_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER constraint action excluded", [](AlterFtsArgFixture &f) {
    f.arg_.alter_constraint_type_ = obcall::ObAlterTableArg::ADD_CONSTRAINT;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER partition type must be no-op", [](AlterFtsArgFixture &f) {
    f.arg_.alter_part_type_ = obcall::ObAlterTableArg::ADD_PARTITION;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER requires one index argument", [](AlterFtsArgFixture &f) {
    f.arg_.index_arg_list_.reset();
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER rejects multiple index arguments", [](AlterFtsArgFixture &f) {
    f.add_index(INDEX_TYPE_NORMAL_LOCAL);
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER rejects null index argument", [](AlterFtsArgFixture &f) {
    f.arg_.index_arg_list_.reset();
    require(OB_SUCCESS == f.arg_.index_arg_list_.push_back(nullptr), "append null ALTER index argument");
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER requires ADD INDEX", [](AlterFtsArgFixture &f) {
    f.first_index().index_action_type_ = obcall::ObIndexArg::DROP_INDEX;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER rebuild action excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_action_type_ = obcall::ObIndexArg::REBUILD_INDEX;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ALTER rebuild excluded", [](AlterFtsArgFixture &f) {
    f.first_index().is_rebuild_index_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "ordinary index excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_type_ = INDEX_TYPE_NORMAL_LOCAL;
  });
  expect_direct_fts_alter_rejected(signed_schema, "multivalue index excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_type_ = INDEX_TYPE_NORMAL_MULTIVALUE_LOCAL;
  });
  expect_direct_fts_alter_rejected(signed_schema, "built-in FTS auxiliary excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_type_ = INDEX_TYPE_FTS_DOC_WORD_LOCAL;
  });
  expect_direct_fts_alter_rejected(signed_schema, "vector index excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_type_ = INDEX_TYPE_VEC_DELTA_BUFFER_LOCAL;
  });
  expect_direct_fts_alter_rejected(signed_schema, "SPIV index excluded", [](AlterFtsArgFixture &f) {
    f.first_index().index_type_ = INDEX_TYPE_VEC_SPIV_DIM_DOCID_VALUE_LOCAL;
  });
  expect_direct_fts_alter_rejected(signed_schema, "foreign key list excluded", [](AlterFtsArgFixture &f) {
    obcall::ObCreateForeignKeyArg foreign_key_arg;
    require(OB_SUCCESS == f.arg_.foreign_key_arg_list_.push_back(foreign_key_arg),
            "append foreign key ALTER argument");
  });
  expect_direct_fts_alter_rejected(signed_schema, "AI column list excluded", [](AlterFtsArgFixture &f) {
    share::ObAiColumnDDLArg ai_column_arg;
    require(OB_SUCCESS == f.arg_.ai_column_args_.push_back(ai_column_arg),
            "append AI column ALTER argument");
  });
  expect_direct_fts_alter_rejected(signed_schema, "rebuild index list excluded", [](AlterFtsArgFixture &f) {
    ObTableSchema rebuild_schema(&f.arg_.allocator_);
    require(OB_SUCCESS == f.arg_.rebuild_index_arg_list_.push_back(rebuild_schema),
            "append rebuild ALTER argument");
  });
  expect_direct_fts_alter_rejected(signed_schema, "DDL task type excluded", [](AlterFtsArgFixture &f) {
    f.arg_.ddl_task_type_ = share::REBUILD_INDEX_TASK;
  });
  expect_direct_fts_alter_rejected(signed_schema, "inner ALTER excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_inner_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "global-index update ALTER excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_update_global_indexes_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "skip-system-check ALTER excluded", [](AlterFtsArgFixture &f) {
    f.arg_.skip_sys_table_check_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "trigger-rebuild ALTER excluded", [](AlterFtsArgFixture &f) {
    f.arg_.need_rebuild_trigger_ = true;
  });
  expect_direct_fts_alter_rejected(signed_schema, "scheduler ALTER excluded", [](AlterFtsArgFixture &f) {
    f.arg_.is_add_to_scheduler_ = true;
  });

  {
    ObTableSchema generated_doc_schema(&allocator);
    init_base_schema(generated_doc_schema);
    add_column(generated_doc_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk", 1);
    add_column(generated_doc_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
               GENERATED_DOC_ID_COLUMN_FLAG, "doc_id");
    AlterFtsArgFixture fixture;
    expect_direct_fts_alter_selection(generated_doc_schema, fixture.arg_, false,
        ObDocIDType::INVALID, OB_INVALID_ID, "existing generated DOC_ID remains legacy");
  }
  {
    ObTableSchema hidden_schema(&allocator);
    init_base_schema(hidden_schema);
    hidden_schema.set_table_organization_mode(TOM_HEAP_ORGANIZED);
    add_column(hidden_schema, allocator, OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
               ObUInt64Type, 0, "hidden_pk", 1);
    AlterFtsArgFixture fixture;
    expect_direct_fts_alter_selection(hidden_schema, fixture.arg_, false,
        ObDocIDType::INVALID, OB_INVALID_ID, "hidden PK remains legacy");
  }
  {
    ObTableSchema partitioned_schema(&allocator);
    init_base_schema(partitioned_schema);
    partitioned_schema.set_part_level(PARTITION_LEVEL_ONE);
    add_column(partitioned_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk", 1);
    require(OB_SUCCESS == partitioned_schema.get_part_option().set_part_expr(
                ObString::make_string("pk")),
            "set ALTER partition expression");
    AlterFtsArgFixture fixture;
    expect_direct_fts_alter_selection(partitioned_schema, fixture.arg_, false,
        ObDocIDType::INVALID, OB_INVALID_ID, "partitioned PK remains legacy");
  }
  {
    ObTableSchema composite_schema(&allocator);
    init_base_schema(composite_schema);
    add_column(composite_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk1", 1);
    add_column(composite_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObIntType, 0, "pk2", 2);
    AlterFtsArgFixture fixture;
    expect_direct_fts_alter_selection(composite_schema, fixture.arg_, false,
        ObDocIDType::INVALID, OB_INVALID_ID, "composite PK remains legacy");
  }
  {
    ObTableSchema non_bigint_schema(&allocator);
    init_base_schema(non_bigint_schema);
    add_column(non_bigint_schema, allocator, OB_APP_MIN_COLUMN_ID, ObVarcharType, 0, "pk", 1);
    AlterFtsArgFixture fixture;
    expect_direct_fts_alter_selection(non_bigint_schema, fixture.arg_, false,
        ObDocIDType::INVALID, OB_INVALID_ID, "non-BIGINT PK remains legacy");
  }
}

void add_word_column(ObTableSchema &schema, ObIAllocator &allocator)
{
  add_column(schema,
             allocator,
             OB_APP_MIN_COLUMN_ID + 1,
             ObVarcharType,
             GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG,
             "word",
             2);
}

void assert_typed_schema(const ObTableSchema &schema,
                         const int expected_ret,
                         const uint64_t expected_id,
                         const ObDocIDType expected_type)
{
  uint64_t doc_id = 700001;
  uint64_t word_id = 700002;
  ObDocIDType type = ObDocIDType::INVALID;
  const int ret = schema.get_fulltext_typed_col_ids(doc_id, type, word_id);
  require(expected_ret == ret, "typed schema return code");
  if (OB_SUCCESS == ret) {
    require(expected_id == doc_id, "typed schema doc ID");
    require(expected_type == type, "typed schema doc ID type");
  }
}

void test_legacy_boundaries()
{
  ObArenaAllocator allocator;
  {
    ObTableSchema schema(&allocator);
    uint64_t doc_id = 700001;
    uint64_t word_id = 700002;
    ObDocIDType type = ObDocIDType::DIRECT_SIGNED_BIGINT_PK;
    require(OB_SUCCESS == schema.get_fulltext_typed_col_ids(doc_id, type, word_id),
            "empty schema succeeds");
    require(700001 == doc_id && 700002 == word_id
            && ObDocIDType::DIRECT_SIGNED_BIGINT_PK == type,
            "empty schema preserves outputs");
  }
  {
    ObTableSchema schema(&allocator);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "ordinary");
    uint64_t doc_id = 700001;
    uint64_t word_id = 700002;
    ObDocIDType type = ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK;
    require(OB_SUCCESS == schema.get_fulltext_typed_col_ids(doc_id, type, word_id),
            "unmarked schema succeeds");
    require(700001 == doc_id && 700002 == word_id
            && ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK == type,
            "unmarked schema preserves outputs");
  }
  {
    ObTableSchema schema(&allocator);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 2, ObVarcharType,
               GENERATED_DOC_ID_COLUMN_FLAG, "generated_one");
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 3, ObVarcharType,
               GENERATED_DOC_ID_COLUMN_FLAG, "generated_two");
    assert_typed_schema(schema, OB_SUCCESS, OB_APP_MIN_COLUMN_ID + 3,
                        ObDocIDType::TABLET_SEQUENCE);
  }
  {
    ObTableSchema schema(&allocator);
    add_column(schema, allocator, OB_HIDDEN_PK_INCREMENT_COLUMN_ID, ObUInt64Type, 0, "hidden_pk");
    assert_typed_schema(schema, OB_SUCCESS, OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
                        ObDocIDType::HIDDEN_INC_PK);
  }
}

void test_direct_schema_boundaries()
{
  static_assert(static_cast<uint16_t>(ObDocIDType::DIRECT_SIGNED_BIGINT_PK) == 3,
                "signed direct enum must remain appended");
  static_assert(static_cast<uint16_t>(ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK) == 4,
                "unsigned direct enum must remain appended");
  static_assert(FTS_DIRECT_DOC_ID_COLUMN_FLAG == (INT64_C(1) << 18),
                "direct marker must remain persistent low-word bit 18");

  ObArenaAllocator allocator;
  {
    ObColumnSchemaV2 source(&allocator);
    source.set_column_id(OB_APP_MIN_COLUMN_ID);
    source.set_data_type(ObIntType);
    source.set_column_flags(FTS_DIRECT_DOC_ID_COLUMN_FLAG);
    require(OB_SUCCESS == source.set_column_name("direct_pk"), "set marker column name");
    require(source.is_fts_direct_doc_id_column() && !source.is_fulltext_column()
            && !source.is_doc_id_column(),
            "direct marker helpers remain independent");
    const int64_t size = source.get_serialize_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate column serialization buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize(buffer, size, pos) && size == pos,
            "serialize direct marker column");
    ObColumnSchemaV2 decoded(&allocator);
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize(buffer, size, pos) && size == pos,
            "deserialize direct marker column");
    require(decoded.is_fts_direct_doc_id_column() && !decoded.is_fulltext_column()
            && !decoded.is_doc_id_column() && ObIntType == decoded.get_data_type(),
            "direct marker and exact type persist");
  }
  for (int i = 0; i < 2; ++i) {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    const ObObjType data_type = 0 == i ? ObIntType : ObUInt64Type;
    const ObDocIDType expected_type = 0 == i
        ? ObDocIDType::DIRECT_SIGNED_BIGINT_PK
        : ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK;
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, data_type,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "direct_pk", 1);
    add_word_column(schema, allocator);
    require_valid_schema(schema, "typed direct aux fixture is valid");
    assert_typed_schema(schema, OB_SUCCESS, OB_APP_MIN_COLUMN_ID, expected_type);
  }
  {
    ObTableSchema schema(&allocator);
    schema.set_table_type(USER_TABLE);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "base_direct", 1);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObVarcharType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "wrong_type", 1);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "not_a_rowkey");
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "nullable_direct", 1, true);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG | GENERATED_DOC_ID_COLUMN_FLAG,
               "conflicting_roles", 1);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "direct_one", 1);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 2, ObUInt64Type,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "direct_two", 2);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "direct_pk", 1);
    add_column(schema, allocator, OB_HIDDEN_PK_INCREMENT_COLUMN_ID, ObUInt64Type,
               0, "hidden_pk", 2);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG | GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG,
               "direct_word_conflict", 1);
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
  {
    ObTableSchema schema(&allocator);
    init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "direct_pk", 1);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 2, ObVarcharType,
               GENERATED_DOC_ID_COLUMN_FLAG, "generated_doc_id");
    assert_typed_schema(schema, OB_SCHEMA_ERROR, 0, ObDocIDType::INVALID);
  }
}

void test_persisted_fts_aux_classifier()
{
  ObArenaAllocator allocator;
  for (int type_idx = 0; type_idx < 4; ++type_idx) {
    const ObDocIDType expected_type = static_cast<ObDocIDType>(type_idx + 1);
    const uint64_t doc_id = ObDocIDType::HIDDEN_INC_PK == expected_type
        ? OB_HIDDEN_PK_INCREMENT_COLUMN_ID
        : (ObDocIDType::TABLET_SEQUENCE == expected_type
            ? OB_APP_MIN_COLUMN_ID + 2 : OB_APP_MIN_COLUMN_ID);
    const ObObjType obj_type = ObDocIDType::TABLET_SEQUENCE == expected_type
        ? ObVarcharType
        : (ObDocIDType::DIRECT_SIGNED_BIGINT_PK == expected_type ? ObIntType : ObUInt64Type);
    const int64_t flags = ObDocIDType::TABLET_SEQUENCE == expected_type
        ? GENERATED_DOC_ID_COLUMN_FLAG
        : ((ObDocIDType::DIRECT_SIGNED_BIGINT_PK == expected_type
            || ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK == expected_type)
            ? FTS_DIRECT_DOC_ID_COLUMN_FLAG : 0);
    for (int family_idx = 0; family_idx < 2; ++family_idx) {
      ObTableSchema schema(&allocator);
      const bool inverse = 0 == family_idx;
      init_aux_schema(schema, inverse ? INDEX_TYPE_FTS_INDEX_LOCAL : INDEX_TYPE_FTS_DOC_WORD_LOCAL);
      if (inverse) {
        add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
                   GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 1, true);
        add_column(schema, allocator, doc_id, obj_type, flags, "doc_id", 2);
      } else {
        add_column(schema, allocator, doc_id, obj_type, flags, "doc_id", 1);
        add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
                   GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 2, true);
      }
      require_valid_schema(schema, "persisted FTS classifier fixture is valid");
      uint64_t actual_doc_id = OB_INVALID_ID;
      uint64_t actual_word_id = OB_INVALID_ID;
      ObDocIDType actual_type = ObDocIDType::INVALID;
      require(OB_SUCCESS == ObFtsIndexBuilderUtil::classify_persisted_fts_aux(
                  schema, actual_type, actual_doc_id, actual_word_id),
              "classify persisted FTS auxiliary");
      require(expected_type == actual_type && doc_id == actual_doc_id
              && OB_APP_MIN_COLUMN_ID + 1 == actual_word_id,
              "persisted FTS auxiliary identity");
    }
  }

  {
    ObTableSchema wrong_order(&allocator);
    init_aux_schema(wrong_order, INDEX_TYPE_FTS_INDEX_LOCAL);
    add_column(wrong_order, allocator, OB_APP_MIN_COLUMN_ID, ObIntType,
               FTS_DIRECT_DOC_ID_COLUMN_FLAG, "doc_id", 1);
    add_column(wrong_order, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
               GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 2, true);
    uint64_t doc_id = OB_INVALID_ID;
    uint64_t word_id = OB_INVALID_ID;
    ObDocIDType type = ObDocIDType::INVALID;
    require(OB_SCHEMA_ERROR == ObFtsIndexBuilderUtil::classify_persisted_fts_aux(
                wrong_order, type, doc_id, word_id),
            "inverse rowkey order is strict");
  }
  {
    ObTableSchema mapping(&allocator);
    init_aux_schema(mapping, INDEX_TYPE_ROWKEY_DOC_ID_LOCAL);
    uint64_t doc_id = OB_INVALID_ID;
    uint64_t word_id = OB_INVALID_ID;
    ObDocIDType type = ObDocIDType::INVALID;
    require(OB_SCHEMA_ERROR == ObFtsIndexBuilderUtil::classify_persisted_fts_aux(
                mapping, type, doc_id, word_id),
            "mapping auxiliary is outside persisted FTS classifier");
  }
}

void set_fts_family_name(ObTableSchema &schema,
                         ObIAllocator &allocator,
                         const uint64_t data_table_id,
                         const ObString &user_index_name,
                         const ObIndexType index_type)
{
  ObString family_name = user_index_name;
  ObString inner_name;
  if (INDEX_TYPE_FTS_DOC_WORD_LOCAL == index_type) {
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::generate_fts_aux_index_name(
                &allocator, index_type, user_index_name, family_name),
            "generate FTS docword name");
  }
  require(OB_SUCCESS == ObTableSchema::build_index_table_name(
              allocator, data_table_id, family_name, inner_name),
          "build internal FTS family name");
  require(OB_SUCCESS == schema.set_table_name(inner_name), "set FTS family name");
}

void init_persisted_family(ObTableSchema &inverse,
                           ObTableSchema &docword,
                           ObIAllocator &allocator,
                           const ObDocIDType doc_id_type,
                           const char *family_name = "family")
{
  const uint64_t data_table_id = 500001;
  const uint64_t doc_id = ObDocIDType::HIDDEN_INC_PK == doc_id_type
      ? OB_HIDDEN_PK_INCREMENT_COLUMN_ID
      : (ObDocIDType::TABLET_SEQUENCE == doc_id_type
          ? OB_APP_MIN_COLUMN_ID + 2 : OB_APP_MIN_COLUMN_ID);
  const ObObjType obj_type = ObDocIDType::TABLET_SEQUENCE == doc_id_type
      ? ObVarcharType
      : (ObDocIDType::DIRECT_SIGNED_BIGINT_PK == doc_id_type ? ObIntType : ObUInt64Type);
  const int64_t flags = ObDocIDType::TABLET_SEQUENCE == doc_id_type
      ? GENERATED_DOC_ID_COLUMN_FLAG
      : ((ObDocIDType::DIRECT_SIGNED_BIGINT_PK == doc_id_type
          || ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK == doc_id_type)
          ? FTS_DIRECT_DOC_ID_COLUMN_FLAG : 0);
  init_aux_schema(inverse, INDEX_TYPE_FTS_INDEX_LOCAL);
  init_aux_schema(docword, INDEX_TYPE_FTS_DOC_WORD_LOCAL);
  set_fts_family_name(inverse, allocator, data_table_id,
                      ObString::make_string(family_name), INDEX_TYPE_FTS_INDEX_LOCAL);
  set_fts_family_name(docword, allocator, data_table_id,
                      ObString::make_string(family_name), INDEX_TYPE_FTS_DOC_WORD_LOCAL);
  add_column(inverse, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
             GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 1, true);
  add_column(inverse, allocator, doc_id, obj_type, flags, "doc_id", 2);
  add_column(docword, allocator, doc_id, obj_type, flags, "doc_id", 1);
  add_column(docword, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
             GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 2, true);
  require_valid_schema(inverse, "persisted inverse fixture is valid");
  require_valid_schema(docword, "persisted docword fixture is valid");
}

void init_mapping_pair(ObTableSchema &rowkey_doc,
                       ObTableSchema &doc_rowkey,
                       ObIAllocator &allocator)
{
  init_aux_schema(rowkey_doc, INDEX_TYPE_ROWKEY_DOC_ID_LOCAL);
  init_aux_schema(doc_rowkey, INDEX_TYPE_DOC_ID_ROWKEY_LOCAL);
  doc_rowkey.set_table_id(500102);
  add_column(rowkey_doc, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk", 1);
  add_column(rowkey_doc, allocator, OB_APP_MIN_COLUMN_ID + 2, ObVarcharType,
             GENERATED_DOC_ID_COLUMN_FLAG, "doc_id");
  add_column(doc_rowkey, allocator, OB_APP_MIN_COLUMN_ID + 2, ObVarcharType,
             GENERATED_DOC_ID_COLUMN_FLAG, "doc_id", 1);
  add_column(doc_rowkey, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk");
  require_valid_schema(rowkey_doc, "rowkey-doc mapping fixture is valid");
  require_valid_schema(doc_rowkey, "doc-rowkey mapping fixture is valid");
}

void test_retrieve_complete_fts_family()
{
  ObArenaAllocator allocator;
  const uint64_t data_table_id = 500001;
  {
    ObTableSchema inverse(&allocator);
    ObTableSchema docword(&allocator);
    init_persisted_family(inverse, docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK);
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == domains.push_back(inverse), "append direct inverse");
    require(OB_SUCCESS == auxiliaries.push_back(docword), "append direct docword");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "retrieve direct FTS family without shared mappings");
    require(2 == rebuilt.count() && rebuilt.at(0).is_fts_index_aux()
            && rebuilt.at(1).is_fts_doc_word_aux(),
            "direct FTS family is complete without mappings");
  }
  {
    ObTableSchema inverse(&allocator);
    ObTableSchema docword(&allocator);
    init_persisted_family(inverse, docword, allocator, ObDocIDType::TABLET_SEQUENCE);
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == domains.push_back(inverse), "append sequence inverse");
    require(OB_SUCCESS == auxiliaries.push_back(docword), "append sequence docword");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "omit incomplete sequence FTS family");
    require(rebuilt.empty(), "sequence family without mappings is omitted");

    ObTableSchema rowkey_doc(&allocator);
    ObTableSchema doc_rowkey(&allocator);
    init_mapping_pair(rowkey_doc, doc_rowkey, allocator);
    require(OB_SUCCESS == shared.push_back(rowkey_doc), "append rowkey-doc mapping");
    require(OB_SUCCESS == shared.push_back(doc_rowkey), "append doc-rowkey mapping");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "retrieve complete sequence FTS family");
    require(4 == rebuilt.count() && rebuilt.at(0).is_rowkey_doc_id()
            && rebuilt.at(1).is_doc_id_rowkey()
            && rebuilt.at(2).is_fts_index_aux()
            && rebuilt.at(3).is_fts_doc_word_aux(),
            "sequence mappings are prepended once");
  }
  {
    ObTableSchema inverse(&allocator);
    ObTableSchema docword(&allocator);
    init_persisted_family(inverse, docword, allocator, ObDocIDType::HIDDEN_INC_PK);
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == domains.push_back(inverse), "append hidden inverse");
    require(OB_SUCCESS == auxiliaries.push_back(docword), "append hidden docword");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "retrieve hidden FTS family without shared mappings");
    require(2 == rebuilt.count(), "hidden FTS family is complete without mappings");
  }
  {
    ObTableSchema inverse(&allocator);
    ObTableSchema docword(&allocator);
    init_persisted_family(inverse, docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK, "missing_docword");
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == domains.push_back(inverse), "append orphan inverse");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "missing docword retains omission semantics");
    require(rebuilt.empty(), "orphan inverse is omitted");
  }
  {
    ObTableSchema signed_inverse(&allocator);
    ObTableSchema signed_docword(&allocator);
    ObTableSchema unsigned_inverse(&allocator);
    ObTableSchema unsigned_docword(&allocator);
    init_persisted_family(signed_inverse, signed_docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK, "mismatch");
    init_persisted_family(unsigned_inverse, unsigned_docword, allocator,
                          ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK, "mismatch");
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == domains.push_back(signed_inverse), "append mismatched inverse");
    require(OB_SUCCESS == auxiliaries.push_back(unsigned_docword), "append mismatched docword");
    require(OB_SCHEMA_ERROR == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "inverse/docword identity mismatch fails");
  }
  {
    ObTableSchema direct_inverse(&allocator);
    ObTableSchema direct_docword(&allocator);
    ObTableSchema sequence_inverse(&allocator);
    ObTableSchema sequence_docword(&allocator);
    init_persisted_family(direct_inverse, direct_docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK, "mixed_direct");
    init_persisted_family(sequence_inverse, sequence_docword, allocator,
                          ObDocIDType::TABLET_SEQUENCE, "mixed_sequence");
    ObTableSchema rowkey_doc(&allocator);
    ObTableSchema doc_rowkey(&allocator);
    init_mapping_pair(rowkey_doc, doc_rowkey, allocator);
    ObArray<ObTableSchema> shared;
    ObArray<ObTableSchema> domains;
    ObArray<ObTableSchema> auxiliaries;
    ObArray<ObTableSchema> rebuilt;
    require(OB_SUCCESS == shared.push_back(rowkey_doc), "append mixed rowkey-doc");
    require(OB_SUCCESS == shared.push_back(doc_rowkey), "append mixed doc-rowkey");
    require(OB_SUCCESS == domains.push_back(direct_inverse), "append mixed direct inverse");
    require(OB_SUCCESS == domains.push_back(sequence_inverse), "append mixed sequence inverse");
    require(OB_SUCCESS == auxiliaries.push_back(direct_docword), "append mixed direct docword");
    require(OB_SUCCESS == auxiliaries.push_back(sequence_docword), "append mixed sequence docword");
    require(OB_SUCCESS == rootserver::ObDomainIndexBuilderUtil::retrieve_complete_domain_index(
                shared, domains, auxiliaries, allocator, data_table_id, rebuilt, false),
            "retrieve mixed FTS families");
    require(6 == rebuilt.count() && rebuilt.at(0).is_rowkey_doc_id()
            && rebuilt.at(1).is_doc_id_rowkey(),
            "mixed families prepend one shared mapping pair");
  }
}

void assert_param_roundtrip(const ObDocIDType expected_type,
                            const uint64_t doc_id_column_id,
                            const ObObjType data_type,
                            const int64_t flags,
                            const char *name)
{
  ObArenaAllocator allocator;
  ObTableSchema schema(&allocator);
  init_aux_schema(schema, INDEX_TYPE_FTS_INDEX_LOCAL);
  add_column(schema, allocator, doc_id_column_id, data_type, flags, name, 1);
  add_word_column(schema, allocator);
  require_valid_schema(schema, "schema param roundtrip fixture is valid");

  ObTableSchemaParam source(allocator);
  require(OB_SUCCESS == source.convert(&schema), "convert FTS aux schema param");
  require(source.get_read_info().is_valid(),
          "converted FTS aux read info has real datum comparison functions");
  uint64_t reconstructed_id = OB_INVALID_ID;
  ObDocIDType reconstructed_type = ObDocIDType::INVALID;
  require(OB_SUCCESS == source.get_typed_doc_id_col_id(reconstructed_id, reconstructed_type),
          "reconstruct converted doc ID type");
  require(doc_id_column_id == reconstructed_id && expected_type == reconstructed_type,
          "converted doc ID identity");

  const int64_t size = source.get_serialize_size();
  char *buffer = static_cast<char *>(allocator.alloc(size));
  require(nullptr != buffer, "allocate serialization buffer");
  int64_t pos = 0;
  require(OB_SUCCESS == source.serialize(buffer, size, pos) && size == pos,
          "serialize schema param");

  ObTableSchemaParam decoded(allocator);
  pos = 0;
  require(OB_SUCCESS == decoded.deserialize(buffer, size, pos) && size == pos,
          "deserialize schema param");
  require(decoded.get_read_info().is_valid(),
          "deserialized FTS aux read info has real datum comparison functions");
  reconstructed_id = OB_INVALID_ID;
  reconstructed_type = ObDocIDType::INVALID;
  require(OB_SUCCESS == decoded.get_typed_doc_id_col_id(reconstructed_id, reconstructed_type),
          "reconstruct deserialized doc ID type");
  require(doc_id_column_id == reconstructed_id && expected_type == reconstructed_type,
          "serialized doc ID identity");
}

void test_schema_param_roundtrips()
{
  assert_param_roundtrip(ObDocIDType::TABLET_SEQUENCE,
                         OB_APP_MIN_COLUMN_ID + 2,
                         ObVarcharType,
                         GENERATED_DOC_ID_COLUMN_FLAG,
                         "generated_doc_id");
  assert_param_roundtrip(ObDocIDType::HIDDEN_INC_PK,
                         OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
                         ObUInt64Type,
                         0,
                         "hidden_pk");
  assert_param_roundtrip(ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                         OB_APP_MIN_COLUMN_ID,
                         ObIntType,
                         FTS_DIRECT_DOC_ID_COLUMN_FLAG,
                         "signed_pk");
  assert_param_roundtrip(ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
                         OB_APP_MIN_COLUMN_ID,
                         ObUInt64Type,
                         FTS_DIRECT_DOC_ID_COLUMN_FLAG,
                         "unsigned_pk");
}

void test_stage2a_decision_roundtrips()
{
  ObArenaAllocator allocator;
  {
    obcall::ObCreateAuxIndexArg optional;
    require(optional.is_fts_doc_id_decision_valid(), "both-invalid RPC decision preserves legacy path");
    const int64_t size = optional.get_serialize_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate legacy RPC decision buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == optional.serialize(buffer, size, pos) && size == pos,
            "serialize both-invalid legacy RPC decision");
    obcall::ObCreateAuxIndexArg decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize(buffer, size, pos) && size == pos,
            "deserialize both-invalid legacy RPC decision");
    require(decoded.is_fts_doc_id_decision_valid()
            && !decoded.has_fts_doc_id_decision(),
            "both-invalid RPC roundtrip remains on legacy path");
    optional.fts_doc_id_type_ = ObDocIDType::DIRECT_SIGNED_BIGINT_PK;
    require(!optional.is_fts_doc_id_decision_valid(), "type-only RPC decision is rejected");
    optional.reset();
    optional.fts_doc_id_source_col_id_ = OB_APP_MIN_COLUMN_ID;
    require(!optional.is_fts_doc_id_decision_valid(), "ID-only RPC decision is rejected");
  }
  {
    obcall::ObCreateAuxIndexArg source;
    source.fts_doc_id_type_ = ObDocIDType::DIRECT_SIGNED_BIGINT_PK;
    source.fts_doc_id_source_col_id_ = OB_APP_MIN_COLUMN_ID;
    require(source.is_fts_doc_id_decision_valid(), "both-valid RPC decision is accepted");
    const int64_t size = source.get_serialize_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate RPC decision buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize(buffer, size, pos) && size == pos,
            "serialize RPC decision");
    obcall::ObCreateAuxIndexArg decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize(buffer, size, pos) && size == pos,
            "deserialize RPC decision");
    require(decoded.fts_doc_id_type_ == source.fts_doc_id_type_
            && decoded.fts_doc_id_source_col_id_ == source.fts_doc_id_source_col_id_,
            "RPC decision identity");
  }
  {
    rootserver::ObFtsIndexBuildTask source;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        source, ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID);
    const int64_t size = source.get_serialize_param_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate task decision buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize_params_to_message(buffer, size, pos) && size == pos,
            "serialize task decision");
    rootserver::ObFtsIndexBuildTask decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize_params_from_message(buffer, size, pos) && size == pos,
            "deserialize task decision");
    require(rootserver::ObFtsDirectPkStage2ATest::has_decision(
                decoded, ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID),
            "task decision identity");
  }
  {
    rootserver::ObFtsIndexBuildTask source;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        source, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    const int64_t size = source.get_serialize_param_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate sequence task decision buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize_params_to_message(buffer, size, pos) && size == pos,
            "serialize sequence task decision");
    rootserver::ObFtsIndexBuildTask decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize_params_from_message(buffer, size, pos) && size == pos,
            "deserialize sequence task decision");
    require(rootserver::ObFtsDirectPkStage2ATest::has_decision(
                decoded, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2),
            "sequence task decision identity");
  }
  {
    rootserver::ObFtsIndexBuildTask source;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        source, ObDocIDType::HIDDEN_INC_PK, OB_HIDDEN_PK_INCREMENT_COLUMN_ID);
    const int64_t size = source.get_serialize_param_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate hidden task decision buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize_params_to_message(buffer, size, pos) && size == pos,
            "serialize hidden task decision");
    rootserver::ObFtsIndexBuildTask decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize_params_from_message(buffer, size, pos) && size == pos,
            "deserialize hidden task decision");
    require(rootserver::ObFtsDirectPkStage2ATest::has_decision(
                decoded, ObDocIDType::HIDDEN_INC_PK, OB_HIDDEN_PK_INCREMENT_COLUMN_ID),
            "hidden task decision identity");
  }
}

void test_task_message_decoder()
{
  const ObDocIDType types[] = {
      ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
      ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
      ObDocIDType::HIDDEN_INC_PK,
      ObDocIDType::TABLET_SEQUENCE,
  };
  const uint64_t source_ids[] = {
      OB_APP_MIN_COLUMN_ID,
      OB_APP_MIN_COLUMN_ID + 1,
      OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
      OB_APP_MIN_COLUMN_ID + 2,
  };
  std::string valid_hex;
  for (int64_t i = 0; i < 4; ++i) {
    rootserver::ObFtsIndexBuildTask source;
    rootserver::ObFtsDirectPkStage2ATest::set_durable_identity_fixture(
        source, types[i], source_ids[i]);
    const int64_t size = source.get_serialize_param_size();
    std::vector<char> serialized(static_cast<size_t>(size));
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize_params_to_message(serialized.data(), size, pos)
            && size == pos,
            "serialize task-message decoder fixture");
    const std::string hex = encode_hex(serialized.data(), size);
    std::vector<char> parsed;
    std::string error;
    require(parse_task_message_hex(hex + "\n", parsed, error),
            "parse task-message fixture with one trailing newline");
    rootserver::DurableTaskIdentity identity;
    require(decode_task_message(parsed, identity, error),
            "decode current exact task-message fixture");
    require(identity.doc_id_type_ == types[i]
            && identity.doc_id_source_col_id_ == source_ids[i]
            && identity.use_doc_id_ == (ObDocIDType::TABLET_SEQUENCE == types[i]),
            "decoded task-message decision identity");
    const bool sequence = ObDocIDType::TABLET_SEQUENCE == types[i];
    require(identity.aux_table_ids_[0] == (sequence ? 710001 : OB_INVALID_ID)
            && identity.aux_table_ids_[1] == (sequence ? 710002 : OB_INVALID_ID)
            && identity.aux_table_ids_[2] == 710003
            && identity.aux_table_ids_[3] == 710004,
            "decoded task-message auxiliary identities");
    require(identity.submitted_[0] && identity.submitted_[1]
            && identity.submitted_[2] && identity.submitted_[3]
            && identity.succeeded_[0] && !identity.succeeded_[1]
            && identity.succeeded_[2] && !identity.succeeded_[3],
            "decoded task-message durable flags");
    require(identity.owned_[0] == sequence && !identity.owned_[1]
            && identity.child_task_ids_[0] == (sequence ? 810001 : 0)
            && identity.child_task_ids_[1] == 0
            && identity.child_task_ids_[2] == 810003
            && identity.child_task_ids_[3] == 810004
            && identity.drop_index_submitted_
            && identity.drop_index_task_id_ == 810005,
            "decoded task-message ownership and child tasks");
    require(identity.dependency_exact_[0]
            && identity.dependency_exact_[1]
            && identity.dependency_exact_[2]
            && identity.dependency_exact_[3]
            && identity.dependency_count_ == (sequence ? 3 : 2)
            && identity.dependency_set_exact_,
            "deserializer reconstructs the exact child dependency set");
    if (!sequence) {
      require(identity.aux_table_ids_[0] == identity.aux_table_ids_[1]
              && OB_INVALID_ID == identity.aux_table_ids_[0]
              && identity.dependency_exact_[0]
              && identity.dependency_exact_[1],
              "native no-op mapping lanes share INVALID without a dependency");
    }
    valid_hex = hex;
  }

  {
    rootserver::ObFtsIndexBuildTask conflicting;
    rootserver::ObFtsDirectPkStage2ATest::set_durable_identity_fixture(
        conflicting, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    rootserver::ObFtsDirectPkStage2ATest::set_shared_aux_dependency_conflict(conflicting);
    const int64_t size = conflicting.get_serialize_param_size();
    std::vector<char> serialized(static_cast<size_t>(size));
    int64_t pos = 0;
    require(OB_SUCCESS == conflicting.serialize_params_to_message(
                              serialized.data(), size, pos)
            && size == pos,
            "serialize shared-aux dependency conflict fixture");
    rootserver::DurableTaskIdentity conflict_identity;
    std::string conflict_error;
    const bool decoded = decode_task_message(serialized, conflict_identity, conflict_error);
    require(!decoded || !conflict_identity.dependency_set_exact_,
            "shared aux ID with conflicting positive children is never exact");
  }

  std::vector<char> parsed;
  std::string error;
  require(!parse_task_message_hex("", parsed, error), "reject empty task-message hex");
  require(!parse_task_message_hex("0", parsed, error), "reject odd task-message hex");
  require(!parse_task_message_hex("0g", parsed, error), "reject non-hex task-message input");
  require(!parse_task_message_hex(valid_hex + "\n\n", parsed, error),
          "reject more than one trailing newline");
  require(!parse_task_message_hex(
              std::string(static_cast<size_t>(2 * MAX_TASK_MESSAGE_BYTES + 2), '0'),
              parsed, error),
          "reject task-message input above the decoded size bound");
  require(parse_task_message_hex(valid_hex.substr(0, valid_hex.size() - 2), parsed, error),
          "parse byte-truncated task-message hex");
  rootserver::DurableTaskIdentity identity;
  require(!decode_task_message(parsed, identity, error),
          "reject optional-tail truncation using current serialization contract");
  require(parse_task_message_hex(valid_hex + "00", parsed, error),
          "parse task-message hex with trailing decoded input");
  require(!decode_task_message(parsed, identity, error),
          "reject trailing decoded task-message input");
}

void test_durable_task_validation_and_provenance()
{
  ObArenaAllocator allocator;
  {
    rootserver::ObFtsIndexBuildTask task;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        task, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID);
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::PREPARE, false, false);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native PREPARE permits not-yet-reached mapping no-ops");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::PREPARE, true, true);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native PREPARE retry preserves already persisted no-ops");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::WAIT_ROWKEY_DOC_TABLE_COMPLEMENT, false, false);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native WAIT_ROWKEY requires durable rowkey no-op");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::GENERATE_DOC_AUX_SCHEMA, true, false);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native GENERATE_DOC accepts independently persisted no-ops");
    const int64_t durable_size = task.get_serialize_param_size();
    char *durable_buffer = static_cast<char *>(allocator.alloc(durable_size));
    require(nullptr != durable_buffer, "allocate native rowkey no-op task message");
    int64_t durable_pos = 0;
    require(OB_SUCCESS == task.serialize_params_to_message(
                durable_buffer, durable_size, durable_pos)
            && durable_size == durable_pos,
            "serialize native rowkey no-op before status advance");
    rootserver::ObFtsIndexBuildTask reloaded;
    durable_pos = 0;
    require(OB_SUCCESS == reloaded.deserialize_params_from_message(
                durable_buffer, durable_size, durable_pos)
            && durable_size == durable_pos,
            "reload native rowkey no-op task message");
    rootserver::ObFtsDirectPkStage2ATest::set_status(
        reloaded, share::ObDDLTaskStatus::GENERATE_DOC_AUX_SCHEMA);
    require(rootserver::ObFtsDirectPkStage2ATest::rowkey_doc_task_submitted(reloaded)
            && OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(reloaded),
            "reloaded GENERATE_DOC retains the durable rowkey no-op");
    rootserver::ObFtsIndexBuildTask stale_message;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        stale_message, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID);
    const int64_t stale_size = stale_message.get_serialize_param_size();
    char *stale_buffer = static_cast<char *>(allocator.alloc(stale_size));
    require(nullptr != stale_buffer, "allocate stale native task message");
    int64_t stale_pos = 0;
    require(OB_SUCCESS == stale_message.serialize_params_to_message(
                stale_buffer, stale_size, stale_pos)
            && stale_size == stale_pos,
            "serialize stale native task message");
    rootserver::ObFtsIndexBuildTask stale_reloaded;
    stale_pos = 0;
    require(OB_SUCCESS == stale_reloaded.deserialize_params_from_message(
                stale_buffer, stale_size, stale_pos)
            && stale_size == stale_pos,
            "reload stale native task message");
    rootserver::ObFtsDirectPkStage2ATest::set_status(
        stale_reloaded, share::ObDDLTaskStatus::GENERATE_DOC_AUX_SCHEMA);
    require(!rootserver::ObFtsDirectPkStage2ATest::rowkey_doc_task_submitted(
                stale_reloaded)
            && OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                stale_reloaded),
            "status advance with an unpersisted rowkey no-op is rejected");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::WAIT_AUX_TABLE_COMPLEMENT, true, true);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native WAIT_AUX requires both durable no-ops");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::FAIL, false, false);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native FAIL preserves the reached-stage no-op state");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::FAIL, false, false,
        610001, OB_INVALID_ID, 77, 0, true, false);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(task),
            "native state rejects fabricated mapping identity and ownership");
  }
  {
    ObTableSchema rowkey_doc(&allocator);
    ObTableSchema doc_rowkey(&allocator);
    init_mapping_pair(rowkey_doc, doc_rowkey, allocator);
    const uint64_t rowkey_id = rowkey_doc.get_table_id();
    const uint64_t doc_rowkey_id = doc_rowkey.get_table_id();
    rootserver::ObFtsIndexBuildTask sequence_state;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        sequence_state, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        sequence_state, share::ObDDLTaskStatus::WAIT_ROWKEY_DOC_TABLE_COMPLEMENT,
        false, false);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                sequence_state),
            "sequence WAIT_ROWKEY rejects absent mapping persistence");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        sequence_state, share::ObDDLTaskStatus::WAIT_ROWKEY_DOC_TABLE_COMPLEMENT,
        false, false, rowkey_id);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                sequence_state),
            "sequence WAIT_ROWKEY requires the durable submitted marker");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        sequence_state, share::ObDDLTaskStatus::WAIT_ROWKEY_DOC_TABLE_COMPLEMENT,
        true, false, rowkey_id, OB_INVALID_ID, 0, 0);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                sequence_state),
            "reused AVAILABLE rowkey mapping needs no positive child task ID");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        sequence_state, share::ObDDLTaskStatus::WAIT_AUX_TABLE_COMPLEMENT,
        true, false, rowkey_id, OB_INVALID_ID, 0, 0);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                sequence_state),
            "sequence WAIT_AUX rejects absent doc-rowkey persistence");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        sequence_state, share::ObDDLTaskStatus::WAIT_AUX_TABLE_COMPLEMENT,
        true, true, rowkey_id, doc_rowkey_id, 0, 0);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_state(
                sequence_state),
            "reused AVAILABLE mapping pair needs no positive child task IDs");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, rowkey_id, true, 0, true, nullptr),
            "required persisted mapping schema cannot be absent");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, rowkey_id, true, 0, true, &rowkey_doc)
            && OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, doc_rowkey_id, false, 0, true, &doc_rowkey),
            "non-readable mappings cannot lose their child task dependency");
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, rowkey_id, true, 910001, true, &rowkey_doc)
            && OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, doc_rowkey_id, false, 910002, true, &doc_rowkey),
            "positive child tasks retain non-readable mapping dependencies");
    rowkey_doc.set_index_status(INDEX_STATUS_AVAILABLE);
    doc_rowkey.set_index_status(INDEX_STATUS_AVAILABLE);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, rowkey_id, true, 0, true, &rowkey_doc)
            && OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, doc_rowkey_id, false, 0, true, &doc_rowkey),
            "reused AVAILABLE mapping schemas validate exact ID, base, and role");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, rowkey_id + 99, true, 0, true, &rowkey_doc)
            && OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500001, doc_rowkey_id, true, 0, true, &doc_rowkey)
            && OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_mapping_schema(
                500999, rowkey_id, true, 0, true, &rowkey_doc),
            "persisted mapping schema rejects wrong ID, role, or base");
    rootserver::ObFtsIndexBuildTask initial;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        initial, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::apply_initial_rowkey_doc_provenance(
                initial, rowkey_doc, true)
            && rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(initial, true),
            "proven newly generated initial rowkey-doc schema is owned");
    rootserver::ObFtsIndexBuildTask direct_initial;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        direct_initial, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID);
    require(OB_INVALID_ARGUMENT == rootserver::ObFtsDirectPkStage2ATest::apply_initial_rowkey_doc_provenance(
                direct_initial, rowkey_doc, true),
            "native direct task cannot claim initial mapping provenance");
    rootserver::ObFtsIndexBuildTask multivalue_initial;
    rootserver::ObFtsDirectPkStage2ATest::set_legacy_mapping_task_type(
        multivalue_initial, share::DDL_CREATE_MULTIVALUE_INDEX);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::apply_initial_rowkey_doc_provenance(
                multivalue_initial, rowkey_doc, true)
            && rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(
                multivalue_initial, true),
            "multivalue task preserves proven initial mapping provenance");
    rootserver::ObFtsIndexBuildTask spiv_initial;
    rootserver::ObFtsDirectPkStage2ATest::set_legacy_mapping_task_type(
        spiv_initial, share::DDL_CREATE_VEC_SPIV_INDEX);
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::apply_initial_rowkey_doc_provenance(
                spiv_initial, rowkey_doc, true)
            && rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(
                spiv_initial, true),
            "SPIV task preserves proven initial mapping provenance");

    rootserver::ObFtsIndexBuildTask task;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        task, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    bool effective = false;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::merge_mapping_ownership(
                task, rowkey_doc, rowkey_id, true, effective)
            && effective
            && rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(task, true),
            "new mapping schema establishes parent ownership");
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        task, share::ObDDLTaskStatus::PREPARE, false, false,
        rowkey_id, OB_INVALID_ID, 0, 0, true, false);
    effective = false;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::merge_mapping_ownership(
                task, rowkey_doc, rowkey_id, false, effective)
            && effective,
            "same-ID retry preserves durable mapping ownership");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::merge_mapping_ownership(
                task, rowkey_doc, rowkey_id + 99, false, effective),
            "mapping ownership never migrates to a different retry ID");

    rootserver::ObFtsIndexBuildTask external;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        external, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    effective = true;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::merge_mapping_ownership(
                external, doc_rowkey, doc_rowkey.get_table_id(), false, effective)
            && !effective
            && !rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(external, false),
            "external AVAILABLE or pending mapping remains unowned");
  }
  {
    rootserver::ObFtsIndexBuildTask source;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        source, ObDocIDType::TABLET_SEQUENCE, OB_APP_MIN_COLUMN_ID + 2);
    rootserver::ObFtsDirectPkStage2ATest::set_status_and_mapping_state(
        source, share::ObDDLTaskStatus::WAIT_AUX_TABLE_COMPLEMENT, true, true,
        620001, 620002, 0, 0, true, false);
    source.set_fts_index_aux_table_id(620003);
    source.set_fts_index_aux_task_id(820003);
    source.set_fts_index_aux_task_submitted(true);
    const int64_t size = source.get_serialize_param_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    require(nullptr != buffer, "allocate durable provenance task buffer");
    int64_t pos = 0;
    require(OB_SUCCESS == source.serialize_params_to_message(buffer, size, pos)
            && size == pos,
            "serialize durable mapping provenance");
    rootserver::ObFtsIndexBuildTask decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize_params_from_message(buffer, size, pos)
            && size == pos,
            "deserialize durable mapping provenance");
    require(rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(decoded, true)
            && !rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(decoded, false),
            "mapping ownership flags roundtrip independently");
    require(rootserver::ObFtsDirectPkStage2ATest::has_dependency(
                decoded, 620003, 820003),
            "positive child task reloads under its exact aux table ID");

    rootserver::ObFtsIndexBuildTask legacy_decoded;
    pos = 0;
    require(OB_SUCCESS == legacy_decoded.deserialize_params_from_message(
                buffer, size - 2, pos)
            && size - 2 == pos,
            "older task payload without provenance flags remains readable");
    require(!rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(
                legacy_decoded, true)
            && !rootserver::ObFtsDirectPkStage2ATest::mapping_ownership(
                legacy_decoded, false),
            "missing provenance defaults conservatively to unowned");
  }
  {
    ObTableSchema inverse(&allocator);
    ObTableSchema docword(&allocator);
    init_persisted_family(inverse, docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                          "durable_pair");
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_pair(
                500001,
                ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                OB_APP_MIN_COLUMN_ID,
                &inverse,
                &docword),
            "durable inverse/docword pair validates actual identity");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_pair(
                500999,
                ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                OB_APP_MIN_COLUMN_ID,
                &inverse,
                &docword),
            "durable pair rejects the wrong base owner");
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_pair(
                500001,
                ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                OB_APP_MIN_COLUMN_ID,
                nullptr,
                nullptr),
            "post-drop FAIL cleanup tolerates already absent owned auxiliaries");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_pair(
                500001,
                ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
                OB_APP_MIN_COLUMN_ID,
                &inverse,
                &docword),
            "durable pair rejects a mismatched saved doc-id type");
    rootserver::ObFtsIndexBuildTask family_task;
    rootserver::ObFtsDirectPkStage2ATest::set_decision(
        family_task, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID);
    rootserver::ObFtsDirectPkStage2ATest::set_family_identity(
        family_task, 500001, "durable_pair");
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_family_identity(
                family_task, &inverse, &docword),
            "saved original FTS name binds the durable family");

    ObTableSchema sibling_inverse(&allocator);
    ObTableSchema sibling_docword(&allocator);
    ObTableSchema direct_inverse(&allocator);
    ObTableSchema direct_docword(&allocator);
    init_persisted_family(sibling_inverse, sibling_docword, allocator,
                          ObDocIDType::TABLET_SEQUENCE,
                          "same_alter_sequence_sibling");
    init_persisted_family(direct_inverse, direct_docword, allocator,
                          ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                          "same_alter_direct_sibling");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_family_identity(
                family_task, &direct_inverse, &direct_docword),
            "same-base same-type sibling family cannot replace saved IDs");
    inverse.set_table_id(640001);
    docword.set_table_id(640002);
    sibling_inverse.set_table_id(640003);
    sibling_docword.set_table_id(640004);
    direct_inverse.set_table_id(640005);
    direct_docword.set_table_id(640006);
    ObArray<const ObTableSchema *> consumers;
    require(OB_SUCCESS == consumers.push_back(&inverse)
            && OB_SUCCESS == consumers.push_back(&docword)
            && OB_SUCCESS == consumers.push_back(&sibling_inverse)
            && OB_SUCCESS == consumers.push_back(&sibling_docword)
            && OB_SUCCESS == consumers.push_back(&direct_inverse)
            && OB_SUCCESS == consumers.push_back(&direct_docword),
            "append same-ALTER consumer fixtures");
    ObArray<int64_t> current_failure_ids;
    require(OB_SUCCESS == current_failure_ids.push_back(640001)
            && OB_SUCCESS == current_failure_ids.push_back(640002),
            "exclude current failed FTS family");
    bool has_consumer = false;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::has_mapping_consumer_excluding(
                consumers, &current_failure_ids, has_consumer)
            && has_consumer,
            "same-ALTER sequence sibling protects newly shared mappings");
    require(OB_SUCCESS == current_failure_ids.push_back(640003)
            && OB_SUCCESS == current_failure_ids.push_back(640004),
            "exclude both sequence families");
    has_consumer = true;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::has_mapping_consumer_excluding(
                consumers, &current_failure_ids, has_consumer)
            && !has_consumer,
            "direct siblings do not consume sequence mappings");
    current_failure_ids.pop_back();
    current_failure_ids.pop_back();
    sibling_inverse.set_index_status(INDEX_STATUS_INDEX_ERROR);
    sibling_docword.set_index_status(INDEX_STATUS_INDEX_ERROR);
    has_consumer = true;
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::has_mapping_consumer_excluding(
                consumers, &current_failure_ids, has_consumer)
            && !has_consumer,
            "INDEX_ERROR sequence siblings do not retain shared mappings");
  }
  {
    obcall::ObCreateAuxIndexRes source;
    source.aux_table_id_ = 630001;
    source.ddl_task_id_ = 830001;
    source.schema_generated_ = true;
    source.newly_created_schema_ = true;
    source.mapping_schema_owned_by_parent_ = true;
    const int64_t size = source.get_serialize_size();
    char *buffer = static_cast<char *>(allocator.alloc(size));
    int64_t pos = 0;
    require(nullptr != buffer
            && OB_SUCCESS == source.serialize(buffer, size, pos)
            && size == pos,
            "serialize raw and effective create-aux provenance");
    obcall::ObCreateAuxIndexRes decoded;
    pos = 0;
    require(OB_SUCCESS == decoded.deserialize(buffer, size, pos)
            && size == pos
            && decoded.newly_created_schema_
            && decoded.mapping_schema_owned_by_parent_,
            "create-aux provenance roundtrips");
  }
}

void test_stage2a_selector()
{
  ObArenaAllocator allocator;
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "signed_pk", 1);
    require_valid_schema(schema, "signed selector fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "select signed direct doc ID");
    require(ObDocIDType::DIRECT_SIGNED_BIGINT_PK == type
            && OB_APP_MIN_COLUMN_ID == source_col_id,
            "signed direct selector identity");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObUInt64Type, 0, "unsigned_pk", 1);
    require_valid_schema(schema, "unsigned selector fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "select unsigned direct doc ID");
    require(ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK == type
            && OB_APP_MIN_COLUMN_ID == source_col_id,
            "unsigned direct selector identity");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObUInt64Type, 0, "unsigned_pk", 1);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 2, ObVarcharType,
               GENERATED_DOC_ID_COLUMN_FLAG, "existing_doc_id");
    require_valid_schema(schema, "generated precedence fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "select existing generated doc ID");
    require(ObDocIDType::TABLET_SEQUENCE == type
            && OB_APP_MIN_COLUMN_ID + 2 == source_col_id,
            "generated doc ID precedes direct eligibility");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0,
               "nullable_pk", 1, true);
    require_valid_schema(schema, "nullable fallback fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "fallback nullable PK");
    require(ObDocIDType::TABLET_SEQUENCE == type && OB_INVALID_ID == source_col_id,
            "nullable PK remains sequence fallback");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "pk_one", 1);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObIntType, 0, "pk_two", 2);
    require_valid_schema(schema, "composite fallback fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "fallback composite PK");
    require(ObDocIDType::TABLET_SEQUENCE == type && OB_INVALID_ID == source_col_id,
            "composite PK remains sequence fallback");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    schema.set_part_level(PARTITION_LEVEL_ONE);
    add_column(schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "partitioned_pk", 1);
    require(OB_SUCCESS == schema.get_part_option().set_part_expr(
                ObString::make_string("partitioned_pk")),
            "set real partition expression");
    require_valid_schema(schema, "partitioned fallback fixture is valid");
    require(schema.is_partitioned_table(), "fixture is observably partitioned");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "fallback partitioned PK");
    require(ObDocIDType::TABLET_SEQUENCE == type && OB_INVALID_ID == source_col_id,
            "partitioned PK remains sequence fallback");
  }
  {
    ObTableSchema schema(&allocator);
    init_base_schema(schema);
    schema.set_table_organization_mode(TOM_HEAP_ORGANIZED);
    add_column(schema, allocator, OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
               ObUInt64Type, 0, "hidden_pk", 1);
    require_valid_schema(schema, "hidden selector fixture is valid");
    ObDocIDType type = ObDocIDType::INVALID;
    uint64_t source_col_id = OB_INVALID_ID;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
                schema, type, source_col_id),
            "select hidden PK");
    require(ObDocIDType::HIDDEN_INC_PK == type
            && OB_HIDDEN_PK_INCREMENT_COLUMN_ID == source_col_id,
            "hidden PK precedes direct eligibility");
  }
}

void test_stage2a_aux_marker_transport()
{
  ObArenaAllocator allocator;
  ObTableSchema base_schema(&allocator);
  init_base_schema(base_schema);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "signed_pk", 1);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType,
             GENERATED_FTS_WORD_SEGMENT_COLUMN_FLAG, "word", 0);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID + 2, ObUInt64Type,
             GENERATED_FTS_WORD_COUNT_COLUMN_FLAG, "word_count", 0);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID + 3, ObUInt64Type,
             GENERATED_FTS_DOC_LENGTH_COLUMN_FLAG, "doc_length", 0);
  require_valid_schema(base_schema, "aux marker base fixture is valid");

  obcall::ObCreateIndexArg arg;
  arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
  obcall::ObColumnSortItem word_item;
  word_item.column_name_ = ObString::make_string("word");
  obcall::ObColumnSortItem doc_id_item;
  doc_id_item.column_name_ = ObString::make_string("signed_pk");
  require(OB_SUCCESS == arg.index_columns_.push_back(word_item), "append word index item");
  require(OB_SUCCESS == arg.index_columns_.push_back(doc_id_item), "append direct index item");
  require(OB_SUCCESS == arg.store_columns_.push_back(ObString::make_string("word_count")),
          "append word count store column");
  require(OB_SUCCESS == arg.store_columns_.push_back(ObString::make_string("doc_length")),
          "append doc length store column");

  ObTableSchema aux_schema(&allocator);
  init_aux_schema(aux_schema, INDEX_TYPE_FTS_INDEX_LOCAL);
  // Production set_basic_infos copies this before building auxiliary columns.
  aux_schema.set_max_used_column_id(base_schema.get_max_used_column_id());
  require(OB_SUCCESS == ObFtsIndexBuilderUtil::set_fts_index_table_columns(
              arg, base_schema, aux_schema),
          "copy direct PK into real FTS aux schema");
  require_valid_schema(aux_schema, "copied direct aux fixture is valid");
  require(OB_SUCCESS == ObFtsIndexBuilderUtil::mark_fts_direct_doc_id_column(
              aux_schema, ObDocIDType::DIRECT_SIGNED_BIGINT_PK, OB_APP_MIN_COLUMN_ID),
          "mark copied direct PK");
  const ObColumnSchemaV2 *base_pk = base_schema.get_column_schema(OB_APP_MIN_COLUMN_ID);
  const ObColumnSchemaV2 *aux_pk = aux_schema.get_column_schema(OB_APP_MIN_COLUMN_ID);
  require(nullptr != base_pk && nullptr != aux_pk
          && !base_pk->is_fts_direct_doc_id_column()
          && aux_pk->is_fts_direct_doc_id_column(),
          "marker provenance stays on aux copy only");

  ObTableSchema conflicting_aux_schema(&allocator);
  init_aux_schema(conflicting_aux_schema, INDEX_TYPE_FTS_INDEX_LOCAL);
  conflicting_aux_schema.set_max_used_column_id(base_schema.get_max_used_column_id());
  require(OB_SUCCESS == ObFtsIndexBuilderUtil::set_fts_index_table_columns(
              arg, base_schema, conflicting_aux_schema),
          "copy direct PK into conflicting FTS aux schema");
  add_column(conflicting_aux_schema,
             allocator,
             OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
             ObUInt64Type,
             0,
             "conflicting_hidden_pk",
             3);
  require_valid_schema(conflicting_aux_schema, "conflicting aux fixture is structurally valid");
  require(OB_SCHEMA_ERROR == ObFtsIndexBuilderUtil::mark_fts_direct_doc_id_column(
              conflicting_aux_schema,
              ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
              OB_APP_MIN_COLUMN_ID),
          "reject conflicting typed marker roles before persistence");
  require(!conflicting_aux_schema.get_column_schema(OB_APP_MIN_COLUMN_ID)
               ->is_fts_direct_doc_id_column(),
          "failed marker validation rolls back the direct flag");

  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID + 4, ObVarcharType,
             GENERATED_DOC_ID_COLUMN_FLAG, "later_generated_doc_id");
  ObDocIDType mutable_base_type = ObDocIDType::INVALID;
  uint64_t mutable_base_source_col_id = OB_INVALID_ID;
  require(OB_SUCCESS == ObFtsIndexBuilderUtil::determine_fts_docid_type(
              base_schema, mutable_base_type, mutable_base_source_col_id)
          && ObDocIDType::TABLET_SEQUENCE == mutable_base_type,
          "mutable base may later select generated sequence ID");
  uint64_t persisted_doc_id_col_id = OB_INVALID_ID;
  uint64_t persisted_word_col_id = OB_INVALID_ID;
  ObDocIDType persisted_type = ObDocIDType::INVALID;
  require(OB_SUCCESS == aux_schema.get_fulltext_typed_col_ids(
              persisted_doc_id_col_id, persisted_type, persisted_word_col_id)
          && ObDocIDType::DIRECT_SIGNED_BIGINT_PK == persisted_type
          && OB_APP_MIN_COLUMN_ID == persisted_doc_id_col_id,
          "persisted aux decision is stable after base mutation");
}

void test_standalone_fts_activation_boundary()
{
  {
    obcall::ObCreateIndexArg arg;
    arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
    require(rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "plain FTS domain arg has standalone provenance");
    arg.is_inner_ = true;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "inner FTS auxiliary is not standalone");
    arg.is_inner_ = false;
    arg.is_rebuild_index_ = true;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "rebuild FTS is not standalone");
    arg.is_rebuild_index_ = false;
    arg.is_offline_rebuild_ = true;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "offline rebuild FTS is not standalone");
    arg.is_offline_rebuild_ = false;
    arg.index_type_ = INDEX_TYPE_FTS_DOC_WORD_LOCAL;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "docword auxiliary is not standalone");
    arg.index_type_ = INDEX_TYPE_ROWKEY_DOC_ID_LOCAL;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "mapping auxiliary is not standalone");
    arg.index_type_ = INDEX_TYPE_VEC_DELTA_BUFFER_LOCAL;
    require(!rootserver::ObFtsDirectPkStage2ATest::is_standalone_fts_create_arg(arg),
            "vector auxiliary is not standalone FTS");
  }

  ObArenaAllocator allocator;
  const ObDocIDType native_types[] = {
      ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
      ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
      ObDocIDType::HIDDEN_INC_PK,
  };
  for (const ObDocIDType type : native_types) {
    const bool hidden = ObDocIDType::HIDDEN_INC_PK == type;
    const uint64_t source_id = hidden
        ? OB_HIDDEN_PK_INCREMENT_COLUMN_ID : OB_APP_MIN_COLUMN_ID;
    const ObObjType obj_type = ObDocIDType::DIRECT_SIGNED_BIGINT_PK == type
        ? ObIntType : ObUInt64Type;
    ObTableSchema base(&allocator);
    init_base_schema(base);
    if (hidden) {
      base.set_table_organization_mode(TOM_HEAP_ORGANIZED);
    }
    add_column(base, allocator, source_id, obj_type, 0, "native_source", 1);
    if (hidden) {
      ObColumnSchemaV2 *hidden_col = base.get_column_schema(source_id);
      require(nullptr != hidden_col, "hidden source exists");
      hidden_col->set_is_hidden(true);
      hidden_col->set_charset_type(CHARSET_BINARY);
      hidden_col->set_collation_type(CS_TYPE_BINARY);
    }
    require_valid_schema(base, "standalone native base fixture is valid");

    ObTableSchema inverse(&allocator);
    ObTableSchema unused_docword(&allocator);
    init_persisted_family(inverse, unused_docword, allocator, type, "activation_gate");
    require(OB_SUCCESS == rootserver::ObFtsDirectPkStage2ATest::validate_standalone_fts_generated_schema(
                base, inverse, type, source_id),
            "native generated inverse passes pre-persistence gate");
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_standalone_fts_generated_schema(
                base, unused_docword, type, source_id),
            "docword role cannot satisfy the initial inverse gate");

    ObTableSchema cross_base_inverse(&allocator);
    require(OB_SUCCESS == cross_base_inverse.assign(inverse), "copy inverse for base binding check");
    cross_base_inverse.set_data_table_id(base.get_table_id() + 1);
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_standalone_fts_generated_schema(
                base, cross_base_inverse, type, source_id),
            "inverse from another base fails before persistence");

    ObTableSchema malformed_base(&allocator);
    require(OB_SUCCESS == malformed_base.assign(base), "copy native base fixture");
    ObColumnSchemaV2 *malformed_source = malformed_base.get_column_schema(source_id);
    require(nullptr != malformed_source, "copied native source exists");
    if (hidden) {
      malformed_source->set_is_hidden(false);
    } else {
      malformed_source->set_nullable(true);
    }
    require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_standalone_fts_generated_schema(
                malformed_base, inverse, type, source_id),
            "changed base identity fails before persistence");

    if (!hidden) {
      ObTableSchema unmarked_inverse(&allocator);
      require(OB_SUCCESS == unmarked_inverse.assign(inverse), "copy direct inverse fixture");
      ObColumnSchemaV2 *direct_col = unmarked_inverse.get_column_schema(source_id);
      require(nullptr != direct_col, "copied direct source exists");
      direct_col->del_column_flag(FTS_DIRECT_DOC_ID_COLUMN_FLAG);
      require(OB_SCHEMA_ERROR == rootserver::ObFtsDirectPkStage2ATest::validate_standalone_fts_generated_schema(
                  base, unmarked_inverse, type, source_id),
              "missing direct marker fails before persistence");
    }
  }
}

void test_stage2a_explicit_adjust()
{
  ObArenaAllocator allocator;
  ObTableSchema base_schema(&allocator);
  init_base_schema(base_schema);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "signed_pk", 1);
  add_column(base_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType, 0, "body");
  require_valid_schema(base_schema, "explicit direct adjust fixture is valid");

  const ObIndexType mapping_types[] = {
      INDEX_TYPE_ROWKEY_DOC_ID_LOCAL,
      INDEX_TYPE_DOC_ID_ROWKEY_LOCAL,
  };
  for (const ObIndexType mapping_type : mapping_types) {
    obcall::ObCreateIndexArg mapping_arg;
    mapping_arg.index_type_ = mapping_type;
    ObArray<ObColumnSchemaV2 *> mapping_gen_columns;
    require(OB_SCHEMA_ERROR == ObFtsIndexBuilderUtil::adjust_fts_args(
                mapping_arg,
                base_schema,
                allocator,
                mapping_gen_columns,
                ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
                OB_APP_MIN_COLUMN_ID),
            "direct decision rejects mapping auxiliary");
  }

  obcall::ObCreateIndexArg mismatch_arg;
  mismatch_arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
  obcall::ObColumnSortItem mismatch_item;
  mismatch_item.column_name_ = ObString::make_string("body");
  require(OB_SUCCESS == mismatch_arg.index_columns_.push_back(mismatch_item),
          "append mismatch FTS source column");
  ObArray<ObColumnSchemaV2 *> mismatch_gen_columns;
  require(OB_SCHEMA_ERROR == ObFtsIndexBuilderUtil::adjust_fts_args(
              mismatch_arg,
              base_schema,
              allocator,
              mismatch_gen_columns,
              ObDocIDType::DIRECT_UNSIGNED_BIGINT_PK,
              OB_APP_MIN_COLUMN_ID),
          "reject explicit direct type mismatch");

  obcall::ObCreateIndexArg direct_arg;
  direct_arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
  obcall::ObColumnSortItem body_item;
  body_item.column_name_ = ObString::make_string("body");
  require(OB_SUCCESS == direct_arg.index_columns_.push_back(body_item),
          "append direct FTS source column");
  ObArray<ObColumnSchemaV2 *> gen_columns;
  require(OB_SUCCESS == ObFtsIndexBuilderUtil::adjust_fts_args(
              direct_arg,
              base_schema,
              allocator,
              gen_columns,
              ObDocIDType::DIRECT_SIGNED_BIGINT_PK,
              OB_APP_MIN_COLUMN_ID),
          "adjust explicit signed direct FTS args");
  const ObColumnSchemaV2 *base_pk = base_schema.get_column_schema(OB_APP_MIN_COLUMN_ID);
  require(nullptr != base_pk && !base_pk->is_fts_direct_doc_id_column(),
          "explicit adjust does not mark base PK");
  require(2 == direct_arg.index_columns_.count() && 2 == direct_arg.store_columns_.count(),
          "direct FTS uses inverse/docword four-column layout");
  for (int64_t i = 0; i < gen_columns.count(); ++i) {
    require(nullptr != gen_columns.at(i) && !gen_columns.at(i)->is_doc_id_column(),
            "direct adjust never generates sequence DOC_ID");
  }

  {
    ObTableSchema sequence_schema(&allocator);
    init_base_schema(sequence_schema);
    add_column(sequence_schema, allocator, OB_APP_MIN_COLUMN_ID, ObIntType, 0, "sequence_pk", 1);
    add_column(sequence_schema, allocator, OB_APP_MIN_COLUMN_ID + 1, ObVarcharType, 0, "sequence_body");
    require_valid_schema(sequence_schema, "explicit sequence adjust fixture is valid");
    obcall::ObCreateIndexArg sequence_arg;
    sequence_arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
    obcall::ObColumnSortItem sequence_body_item;
    sequence_body_item.column_name_ = ObString::make_string("sequence_body");
    require(OB_SUCCESS == sequence_arg.index_columns_.push_back(sequence_body_item),
            "append sequence FTS source column");
    ObArray<ObColumnSchemaV2 *> sequence_gen_columns;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::adjust_fts_args(
                sequence_arg,
                sequence_schema,
                allocator,
                sequence_gen_columns,
                ObDocIDType::TABLET_SEQUENCE,
                OB_INVALID_ID),
            "explicit sequence decision may generate a new DOC_ID");
    bool generated_doc_id = false;
    for (int64_t i = 0; i < sequence_gen_columns.count(); ++i) {
      generated_doc_id = generated_doc_id
          || (nullptr != sequence_gen_columns.at(i)
              && sequence_gen_columns.at(i)->is_doc_id_column());
    }
    require(generated_doc_id, "sequence adjust generates DOC_ID");
  }

  {
    ObTableSchema hidden_schema(&allocator);
    init_base_schema(hidden_schema);
    hidden_schema.set_table_organization_mode(TOM_HEAP_ORGANIZED);
    add_column(hidden_schema,
               allocator,
               OB_HIDDEN_PK_INCREMENT_COLUMN_ID,
               ObUInt64Type,
               0,
               "hidden_pk",
               1);
    add_column(hidden_schema, allocator, OB_APP_MIN_COLUMN_ID, ObVarcharType, 0, "hidden_body");
    require_valid_schema(hidden_schema, "explicit hidden adjust fixture is valid");
    obcall::ObCreateIndexArg hidden_arg;
    hidden_arg.index_type_ = INDEX_TYPE_FTS_INDEX_LOCAL;
    obcall::ObColumnSortItem hidden_body_item;
    hidden_body_item.column_name_ = ObString::make_string("hidden_body");
    require(OB_SUCCESS == hidden_arg.index_columns_.push_back(hidden_body_item),
            "append hidden FTS source column");
    ObArray<ObColumnSchemaV2 *> hidden_gen_columns;
    require(OB_SUCCESS == ObFtsIndexBuilderUtil::adjust_fts_args(
                hidden_arg,
                hidden_schema,
                allocator,
                hidden_gen_columns,
                ObDocIDType::HIDDEN_INC_PK,
                OB_HIDDEN_PK_INCREMENT_COLUMN_ID),
            "explicit hidden decision remains supported");
    require(2 == hidden_arg.index_columns_.count() && 2 == hidden_arg.store_columns_.count(),
            "hidden FTS keeps inverse/docword four-column layout");
    for (int64_t i = 0; i < hidden_gen_columns.count(); ++i) {
      require(nullptr != hidden_gen_columns.at(i)
              && !hidden_gen_columns.at(i)->is_doc_id_column(),
              "hidden adjust never generates sequence DOC_ID");
    }
  }
}

} // namespace

} // namespace schema
} // namespace share
} // namespace oceanbase

int main(int argc, char **argv)
{
  if (3 == argc && 0 == std::strcmp(argv[1], "--decode-task-message")) {
    std::string text;
    std::string error;
    std::vector<char> message;
    oceanbase::rootserver::DurableTaskIdentity identity;
    if (!oceanbase::share::schema::read_task_message_file(argv[2], text, error)
        || !oceanbase::share::schema::parse_task_message_hex(text, message, error)
        || !oceanbase::share::schema::decode_task_message(message, identity, error)) {
      std::fprintf(stderr, "decode-task-message: %s\n", error.c_str());
      return 2;
    }
    oceanbase::share::schema::print_task_identity_json(
        identity, static_cast<int64_t>(message.size()));
    return 0;
  } else if (1 != argc) {
    std::fprintf(stderr, "usage: %s [--decode-task-message <hex-file>]\n", argv[0]);
    return 2;
  }
  oceanbase::share::schema::test_legacy_boundaries();
  oceanbase::share::schema::test_direct_schema_boundaries();
  oceanbase::share::schema::test_persisted_fts_aux_classifier();
  oceanbase::share::schema::test_retrieve_complete_fts_family();
  oceanbase::share::schema::test_schema_param_roundtrips();
  oceanbase::share::schema::test_stage2a_decision_roundtrips();
  oceanbase::share::schema::test_task_message_decoder();
  oceanbase::share::schema::test_durable_task_validation_and_provenance();
  oceanbase::share::schema::test_stage2a_selector();
  oceanbase::share::schema::test_stage2a_aux_marker_transport();
  oceanbase::share::schema::test_standalone_fts_activation_boundary();
  oceanbase::share::schema::test_direct_fts_alter_activation_boundary();
  oceanbase::share::schema::test_stage2a_explicit_adjust();
  std::puts("fts_direct_pk_stage1_test: PASS");
  return 0;
}
