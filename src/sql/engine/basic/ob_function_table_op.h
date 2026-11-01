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

#ifndef OCEANBASE_BASIC_OB_FUNCTION_TABLE_OP_H_
#define OCEANBASE_BASIC_OB_FUNCTION_TABLE_OP_H_

#include "sql/engine/ob_operator.h"
#include "sql/engine/basic/ob_chunk_datum_store.h"
#include "lib/charset/ob_charset.h"
#include "sql/engine/basic/ob_file_scan_utils.h"
#include "sql/engine/basic/ob_jsonl_scan_utils.h"
#include "sql/engine/basic/ob_parquet_scan_utils.h"
#include "sql/engine/basic/ob_file_glob_utils.h"

namespace oceanbase
{
namespace pl
{
class ObPLCollection;
}
namespace sql
{

class ObExpr;
class ObFunctionTableSpec : public ObOpSpec
{
OB_UNIS_VERSION_V(1);
public:
  ObFunctionTableSpec(common::ObIAllocator &alloc, const ObPhyOperatorType type)
    : ObOpSpec(alloc, type), value_expr_(nullptr), column_exprs_(alloc), has_correlated_expr_(false),
      file_path_(), file_secure_root_(), file_format_(FILE_TABLE_NONE), file_column_types_(alloc), file_column_idxs_(alloc),
      file_schema_names_(alloc), file_schema_types_(alloc), file_schema_lengths_(alloc),
      file_schema_nullable_(alloc), file_header_(true),
      file_delimiter_(','), file_quote_('"'), file_escape_('"'), file_null_string_(), file_device_(0), file_inode_(0),
      file_size_(0), file_mtime_sec_(0), file_mtime_nsec_(0), file_ctime_sec_(0), file_ctime_nsec_(0),
      file_describe_(false)
  {}
  ObExpr *value_expr_;
  common::ObFixedArray<ObExpr*, common::ObIAllocator> column_exprs_;
  bool has_correlated_expr_;
  common::ObString file_path_;
  common::ObString file_secure_root_;
  int32_t file_format_;
  common::ObFixedArray<int32_t, common::ObIAllocator> file_column_types_;
  common::ObFixedArray<int64_t, common::ObIAllocator> file_column_idxs_;
  common::ObFixedArray<common::ObString, common::ObIAllocator> file_schema_names_;
  common::ObFixedArray<int32_t, common::ObIAllocator> file_schema_types_;
  common::ObFixedArray<int64_t, common::ObIAllocator> file_schema_lengths_;
  common::ObFixedArray<bool, common::ObIAllocator> file_schema_nullable_;
  bool file_header_;
  char file_delimiter_;
  char file_quote_;
  char file_escape_;
  common::ObString file_null_string_;
  uint64_t file_device_;
  uint64_t file_inode_;
  int64_t file_size_;
  int64_t file_mtime_sec_;
  int64_t file_mtime_nsec_;
  int64_t file_ctime_sec_;
  int64_t file_ctime_nsec_;
  bool file_describe_;
};

class ObFunctionTableOp : public ObOperator
{
public:
  ObFunctionTableOp(ObExecContext &exec_ctx, const ObOpSpec &spec, ObOpInput *input)
    : ObOperator(exec_ctx, spec, input),
    node_idx_(0),
    already_calc_(false),
    row_count_(0),
    col_count_(0),
    value_table_(NULL),
    file_reader_(),
    jsonl_reader_(),
    parquet_reader_(),
    file_fields_(),
    file_nulls_(),
    glob_files_(),
    glob_idx_(0),
    describe_idx_(0),
    file_resources_destroyed_(false),
    next_row_func_(NULL)
  {}

  virtual int inner_open() override;
  virtual int inner_rescan() override;
  virtual int inner_get_next_row() override;
  //virtual int inner_get_next_batch(int64_t max_row_cnt) override;
  virtual int inner_close() override;
  virtual void destroy() override;
private:
  int inner_get_next_row_udf();
  int inner_get_next_row_sys_func();
  int inner_get_next_row_file();
  int map_file_status(CsvFileReader::Status status, const std::string &error) const;
  int get_current_result(common::ObObj &result);
  int64_t node_idx_;
  bool already_calc_;
  int64_t row_count_;
  int64_t col_count_;
  common::ObObj value_;
  pl::ObPLCollection *value_table_;
  CsvFileReader file_reader_;
  JsonlFileReader jsonl_reader_;
  ParquetFileReader parquet_reader_;
  std::vector<std::string> file_fields_;
  std::vector<bool> file_nulls_;
  std::vector<std::string> glob_files_;
  int64_t glob_idx_;
  int64_t describe_idx_;
  bool file_resources_destroyed_;
  int (ObFunctionTableOp::*next_row_func_)();
};

} // end namespace sql
} // end namespace oceanbase

#endif /* OCEANBASE_BASIC_OB_FUNCTION_TABLE_OP_H_ */
