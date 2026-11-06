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

#include "lib/allocator/page_arena.h"
#include "share/schema/ob_column_schema.h"
#include "share/schema/ob_table_schema.h"
#include "storage/ob_table_dml_param.h"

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
  require(OB_SUCCESS == schema.add_column(column), "add column");
  if (column_id > schema.get_max_used_column_id()) {
    schema.set_max_used_column_id(column_id);
  }
}

void require_valid_schema(const ObTableSchema &schema, const char *message)
{
  require(schema.is_valid(), message);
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

} // namespace

} // namespace schema
} // namespace share
} // namespace oceanbase

int main()
{
  oceanbase::share::schema::test_legacy_boundaries();
  oceanbase::share::schema::test_direct_schema_boundaries();
  oceanbase::share::schema::test_schema_param_roundtrips();
  std::puts("fts_direct_pk_stage1_test: PASS");
  return 0;
}
