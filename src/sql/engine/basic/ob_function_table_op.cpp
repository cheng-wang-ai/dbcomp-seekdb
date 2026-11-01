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

#define USING_LOG_PREFIX SQL_ENG

#include "sql/engine/basic/ob_function_table_op.h"
#include "sql/engine/ob_exec_context.h"
#include "sql/engine/expr/ob_expr_lob_utils.h"
#include "sql/engine/expr/ob_obj_cast_runtime.h"
#include "sql/resolver/ob_resolver_utils.h"
#include "share/system_variable/ob_sys_var_class_type.h"

#include <strings.h>
#include <limits.h>


namespace oceanbase
{
using namespace common;
namespace sql
{

namespace
{
const char *file_column_type_name(const FileColumnType type)
{
  const char *name = "VARCHAR";
  switch (type) {
    case FILE_COLUMN_NULL: name = "NULL"; break;
    case FILE_COLUMN_BIGINT: name = "BIGINT"; break;
    case FILE_COLUMN_DOUBLE: name = "DOUBLE"; break;
    case FILE_COLUMN_BOOLEAN: name = "BOOLEAN"; break;
    case FILE_COLUMN_DATE: name = "DATE"; break;
    case FILE_COLUMN_DATETIME: name = "DATETIME"; break;
    case FILE_COLUMN_VARCHAR:
    default: name = "VARCHAR"; break;
  }
  return name;
}
} // namespace

OB_SERIALIZE_MEMBER((ObFunctionTableSpec, ObOpSpec), value_expr_, column_exprs_, has_correlated_expr_,
                    file_path_, file_secure_root_, file_format_, file_column_types_, file_column_idxs_, file_schema_names_,
                    file_schema_types_, file_schema_lengths_, file_schema_nullable_, file_header_, file_delimiter_,
                    file_quote_, file_escape_, file_null_string_, file_device_, file_inode_, file_size_, file_mtime_sec_,
                    file_mtime_nsec_, file_ctime_sec_, file_ctime_nsec_, file_describe_);

int ObFunctionTableOp::inner_open()
{
  int ret = OB_SUCCESS;
  node_idx_ = 0;
  describe_idx_ = 0;
  already_calc_ = false;
  if (!MY_SPEC.file_path_.empty()) {
    bool enabled = false;
    ObString secure_file_priv;
    CsvFileOptions options;
    JsonlFileOptions jsonl_options;
    ParquetFileOptions parquet_options;
    std::vector<FileColumnSchema> schema;
    FileFingerprint expected;
    std::string error;
    options.header_ = MY_SPEC.file_header_;
    options.delimiter_ = MY_SPEC.file_delimiter_;
    options.quote_ = MY_SPEC.file_quote_;
    options.escape_ = MY_SPEC.file_escape_;
    if (!MY_SPEC.file_null_string_.empty()) {
      options.null_string_.assign(MY_SPEC.file_null_string_.ptr(), MY_SPEC.file_null_string_.length());
    }
    expected.device_ = MY_SPEC.file_device_;
    expected.inode_ = MY_SPEC.file_inode_;
    expected.size_ = MY_SPEC.file_size_;
    expected.mtime_sec_ = MY_SPEC.file_mtime_sec_;
    expected.mtime_nsec_ = MY_SPEC.file_mtime_nsec_;
    expected.ctime_sec_ = MY_SPEC.file_ctime_sec_;
    expected.ctime_nsec_ = MY_SPEC.file_ctime_nsec_;
    for (int64_t i = 0; i < MY_SPEC.file_schema_names_.count(); ++i) {
      FileColumnSchema column;
      if (!MY_SPEC.file_schema_names_.at(i).empty()) {
        column.name_.assign(MY_SPEC.file_schema_names_.at(i).ptr(), MY_SPEC.file_schema_names_.at(i).length());
      }
      column.type_ = static_cast<FileColumnType>(MY_SPEC.file_schema_types_.at(i));
      column.max_length_ = MY_SPEC.file_schema_lengths_.at(i);
      column.nullable_ = MY_SPEC.file_schema_nullable_.at(i);
      schema.push_back(column);
    }
    if (OB_FAIL(GET_MY_SESSION(ctx_)->get_sys_variable(share::SYS_VAR_ENABLE_FILE_SQL, enabled))) {
    } else if (!enabled) {
      ret = OB_NOT_SUPPORTED;
      LOG_USER_ERROR(OB_NOT_SUPPORTED, "file SQL is disabled; set enable_file_sql to ON");
    } else if (OB_FAIL(GET_MY_SESSION(ctx_)->get_secure_file_priv(secure_file_priv))) {
    } else if (FILE_TABLE_GLOB != static_cast<FileTableFormat>(MY_SPEC.file_format_)
               && !GET_MY_SESSION(ctx_)->is_inner()
               && OB_FAIL(ObResolverUtils::check_secure_path(secure_file_priv, MY_SPEC.file_path_))) {
    } else {
      const std::string path(MY_SPEC.file_path_.ptr(), MY_SPEC.file_path_.length());
      CsvFileReader::Status status = CsvFileReader::INVALID_ARGUMENT;
      switch (static_cast<FileTableFormat>(MY_SPEC.file_format_)) {
        case FILE_TABLE_CSV:
          status = file_reader_.open(path, options, &expected, error);
          break;
        case FILE_TABLE_JSONL:
          status = jsonl_reader_.open(path, jsonl_options, schema, &expected, error);
          break;
        case FILE_TABLE_PARQUET:
          status = parquet_reader_.open(path, parquet_options, schema, &expected, error);
          break;
        case FILE_TABLE_GLOB: {
          std::string secure_root;
          if (!MY_SPEC.file_secure_root_.empty()) {
            secure_root.assign(MY_SPEC.file_secure_root_.ptr(), MY_SPEC.file_secure_root_.length());
          }
          if (!GET_MY_SESSION(ctx_)->is_inner()) {
            char current_root[PATH_MAX] = { 0 };
            const std::string configured(secure_file_priv.ptr(), secure_file_priv.length());
            if (secure_file_priv.empty() || 0 == secure_file_priv.case_compare(N_NULL)
                || NULL == realpath(configured.c_str(), current_root)
                || secure_root != current_root) {
              status = CsvFileReader::INVALID_ARGUMENT;
              error = "secure_file_priv changed since glob resolution";
              break;
            }
          }
          status = discover_glob_files(path, secure_root, 4096, glob_files_, error);
          glob_idx_ = 0;
          break;
        }
        default:
          break;
      }
      if (CsvFileReader::OK != status) {
        ret = map_file_status(status, error);
      } else {
        next_row_func_ = &ObFunctionTableOp::inner_get_next_row_file;
      }
    }
  } else if (OB_ISNULL(MY_SPEC.value_expr_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (ObExtendType == MY_SPEC.value_expr_->datum_meta_.type_) {
    next_row_func_ = &ObFunctionTableOp::inner_get_next_row_udf;
  } else {
    next_row_func_ = &ObFunctionTableOp::inner_get_next_row_sys_func;
  }
  return ret;
}

int ObFunctionTableOp::inner_rescan()
{
  int ret = OB_SUCCESS;
  if (OB_FAIL(ObOperator::inner_rescan())) {
  } else {
    node_idx_ = 0;
    describe_idx_ = 0;
    if (!MY_SPEC.file_path_.empty()) {
      std::string error;
      CsvFileReader::Status status = CsvFileReader::INVALID_ARGUMENT;
      switch (static_cast<FileTableFormat>(MY_SPEC.file_format_)) {
        case FILE_TABLE_CSV: status = file_reader_.rescan(error); break;
        case FILE_TABLE_JSONL: status = jsonl_reader_.rescan(error); break;
        case FILE_TABLE_PARQUET: status = parquet_reader_.rescan(error); break;
        case FILE_TABLE_GLOB: {
          const std::string pattern(MY_SPEC.file_path_.ptr(), MY_SPEC.file_path_.length());
          std::string secure_root;
          if (!MY_SPEC.file_secure_root_.empty()) {
            secure_root.assign(MY_SPEC.file_secure_root_.ptr(), MY_SPEC.file_secure_root_.length());
          }
          status = discover_glob_files(pattern, secure_root, 4096, glob_files_, error);
          glob_idx_ = 0;
          break;
        }
        default: break;
      }
      if (CsvFileReader::OK != status) {
        ret = map_file_status(status, error);
      }
    }
    if (MY_SPEC.has_correlated_expr_) {
      row_count_ = 0;
      col_count_ = 0;
      value_table_ = NULL;
      already_calc_ = false;
    }
  }
  return ret;
}

int ObFunctionTableOp::inner_close()
{
  int ret = OB_SUCCESS;
  node_idx_ = 0;
  row_count_ = 0;
  col_count_ = 0;
  value_table_ = NULL;
  std::string error;
  CsvFileReader::Status status = file_reader_.close(error);
  if (CsvFileReader::OK == status) {
    status = jsonl_reader_.close(error);
  }
  if (CsvFileReader::OK == status) {
    status = parquet_reader_.close(error);
  }
  if (CsvFileReader::OK != status) {
    ret = map_file_status(status, error);
  }
  glob_files_.clear();
  glob_idx_ = 0;
  describe_idx_ = 0;
  return ret;
}

void ObFunctionTableOp::destroy()
{
  if (!file_resources_destroyed_) {
    std::string ignored;
    (void)file_reader_.close(ignored);
    (void)jsonl_reader_.close(ignored);
    (void)parquet_reader_.close(ignored);
    file_reader_.~CsvFileReader();
    jsonl_reader_.~JsonlFileReader();
    parquet_reader_.~ParquetFileReader();
    std::vector<std::string>().swap(file_fields_);
    std::vector<bool>().swap(file_nulls_);
    std::vector<std::string>().swap(glob_files_);
    file_resources_destroyed_ = true;
  }
  ObOperator::destroy();
}

int ObFunctionTableOp::map_file_status(CsvFileReader::Status status, const std::string &error) const
{
  int ret = OB_INVALID_DATA;
  if (CsvFileReader::END == status) {
    ret = OB_ITER_END;
  } else if (CsvFileReader::INVALID_ARGUMENT == status) {
    ret = OB_INVALID_ARGUMENT;
  } else if (CsvFileReader::IO_ERROR == status) {
    ret = OB_IO_ERROR;
  } else if (CsvFileReader::LIMIT_EXCEEDED == status) {
    ret = OB_SIZE_OVERFLOW;
  }
  if (OB_ITER_END != ret) {
    LOG_WARN("file table scan failed", K(ret), K(status), KCSTRING(error.c_str()));
  }
  return ret;
}

int ObFunctionTableOp::inner_get_next_row_file()
{
  int ret = OB_SUCCESS;
  std::string error;
  ObEvalCtx::TempAllocGuard tmp_alloc_guard(eval_ctx_);
  clear_evaluated_flag();
  if (OB_FAIL(ctx_.check_status())) {
  } else if (MY_SPEC.file_describe_) {
    if (describe_idx_ >= MY_SPEC.file_schema_names_.count()) {
      ret = OB_ITER_END;
    } else {
      const int64_t idx = describe_idx_++;
      file_fields_.clear();
      file_nulls_.clear();
      file_fields_.push_back(std::string(MY_SPEC.file_schema_names_.at(idx).ptr(),
                                         MY_SPEC.file_schema_names_.at(idx).length()));
      file_fields_.push_back(file_column_type_name(
          static_cast<FileColumnType>(MY_SPEC.file_schema_types_.at(idx))));
      file_fields_.push_back(MY_SPEC.file_schema_nullable_.at(idx) ? "YES" : "NO");
      file_fields_.push_back(std::string());
      file_fields_.push_back(std::string());
      file_fields_.push_back(std::string());
      file_nulls_.push_back(false);
      file_nulls_.push_back(false);
      file_nulls_.push_back(false);
      file_nulls_.push_back(true);
      file_nulls_.push_back(true);
      file_nulls_.push_back(true);
    }
  } else {
    CsvFileReader::Status status = CsvFileReader::INVALID_ARGUMENT;
    switch (static_cast<FileTableFormat>(MY_SPEC.file_format_)) {
      case FILE_TABLE_CSV: status = file_reader_.next(file_fields_, file_nulls_, error); break;
      case FILE_TABLE_JSONL: status = jsonl_reader_.next(file_fields_, file_nulls_, error); break;
      case FILE_TABLE_PARQUET: status = parquet_reader_.next(file_fields_, file_nulls_, error); break;
      case FILE_TABLE_GLOB:
        if (glob_idx_ >= static_cast<int64_t>(glob_files_.size())) {
          status = CsvFileReader::END;
        } else {
          file_fields_.assign(1, glob_files_.at(glob_idx_++));
          file_nulls_.assign(1, false);
          status = CsvFileReader::OK;
        }
        break;
      default: break;
    }
    if (CsvFileReader::OK != status) {
      ret = map_file_status(status, error);
    }
  }
  for (int64_t i = 0; OB_SUCC(ret) && i < MY_SPEC.column_exprs_.count(); ++i) {
    ObExpr *expr = MY_SPEC.column_exprs_.at(i);
    const int64_t field_idx = MY_SPEC.file_column_idxs_.at(i);
    CK (OB_NOT_NULL(expr));
    CK (field_idx >= 0 && field_idx < static_cast<int64_t>(file_fields_.size()));
    if (OB_FAIL(ret)) {
    } else if (file_nulls_.at(static_cast<size_t>(field_idx))) {
      expr->locate_datum_for_write(eval_ctx_).set_null();
    } else {
      const std::string &field = file_fields_.at(static_cast<size_t>(field_idx));
      ObObj src;
      ObObj dst;
      const FileColumnType file_type = static_cast<FileColumnType>(MY_SPEC.file_column_types_.at(i));
      if (FILE_COLUMN_BOOLEAN == file_type) {
        src.set_tinyint(0 == strcasecmp(field.c_str(), "true") ? 1 : 0);
        dst = src;
      } else {
        src.set_varchar(ObString(static_cast<int32_t>(field.size()), field.data()));
        src.set_collation_type(expr->obj_meta_.get_collation_type());
        const ObDataTypeCastParams dtc_params = ObBasicSessionInfo::create_dtc_params(GET_MY_SESSION(ctx_));
        ObCastCtx cast_ctx(&tmp_alloc_guard.get_allocator(), &dtc_params, CM_NONE,
                           expr->obj_meta_.get_collation_type());
        ObSqlObjCastRuntime cast_runtime(&ctx_);
        cast_ctx.runtime_ = &cast_runtime;
        OZ (ObObjCaster::to_type(expr->obj_meta_.get_type(),
                                 expr->obj_meta_.get_collation_type(),
                                 cast_ctx, src, dst));
      }
      if (OB_SUCC(ret)) {
        ObDatum &datum = expr->locate_datum_for_write(eval_ctx_);
        OZ (datum.from_obj(dst, expr->obj_datum_map_));
      }
    }
    if (OB_SUCC(ret)) {
      expr->set_evaluated_projected(eval_ctx_);
    }
  }
  return ret;
}


int ObFunctionTableOp::get_current_result(ObObj &result)
{
  int ret = OB_SUCCESS;
  void *data = NULL;
  CK (already_calc_);
  if (node_idx_ < 0 || node_idx_ >= row_count_ * col_count_) {
    ret = OB_ERR_UNEXPECTED;
    LOG_WARN("fail to get current result in table function",
              K(node_idx_), K(row_count_), K(col_count_));
  }
  do {
    CK (node_idx_ >= 0);
    if (OB_SUCC(ret) && node_idx_ >= row_count_) {
      ret = OB_ITER_END;
    }
    CK (OB_NOT_NULL(value_table_));
    OX (data = value_table_->get_data());
    CK (OB_NOT_NULL(data));
    OX (result = (static_cast<ObObj*>(data))[node_idx_++]);
  } while (OB_SUCC(ret) && result.get_meta().get_type() == ObMaxType);
  return ret;
}

int ObFunctionTableOp::inner_get_next_row()
{
  return (this->*next_row_func_)();
}

int ObFunctionTableOp::inner_get_next_row_udf()
{
  int ret = OB_SUCCESS;
  ObPhysicalPlanCtx *plan_ctx = nullptr;
  clear_evaluated_flag();
  if (OB_ISNULL(plan_ctx = ctx_.get_physical_plan_ctx())) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_ISNULL(MY_SPEC.value_expr_)) {
    ret = OB_ERR_UNEXPECTED;
  } else if (ObExtendType != MY_SPEC.value_expr_->datum_meta_.type_) {
    ret = OB_ERR_UNEXPECTED;
  } else if (FALSE_IT(plan_ctx->set_autoinc_id_tmp(0))) {
  } else if (OB_FAIL(ctx_.check_status())) {
  } else {
    ObDatum *value = nullptr;
    if (!already_calc_) {
      if (OB_FAIL(MY_SPEC.value_expr_->eval(eval_ctx_, value))) {
      } else if (value->is_null()) {
        //do nothing
      } else if (OB_ISNULL(value_table_ 
                 = reinterpret_cast<pl::ObPLCollection*>(value->get_ext()))) {
        ret = OB_ERR_UNEXPECTED;
      } else {
        row_count_ = value_table_->is_inited() ? value_table_->get_count() : 0;
        col_count_ = value_table_->get_column_count();
      }
      already_calc_ = true;
    }
    if (OB_SUCC(ret) && OB_UNLIKELY(node_idx_ >= row_count_)) {
      ret = OB_ITER_END;
    }
    CK (MY_SPEC.column_exprs_.count() >= col_count_);
    ObObj obj_stack[col_count_];
    if (OB_SUCC(ret)) {
      if (nullptr != value_table_ 
          && ObExtendType == value_table_->get_element_type().get_obj_type()) {
        pl::ObPLComposite *composite = NULL;
        pl::ObPLRecord *record = NULL;
        ObObj record_obj;
        OZ (get_current_result(record_obj));
        if (OB_FAIL(ret)) {
        } else if (ObUserDefinedSQLType == record_obj.get_type()) {
          obj_stack[0] = record_obj;   
        } else if (record_obj.is_pl_extend()) {
          CK (OB_NOT_NULL(composite = reinterpret_cast<pl::ObPLComposite*>(record_obj.get_ext())));
          if (OB_SUCC(ret)) {
            if (composite->is_record()) {
              OX (record = static_cast<pl::ObPLRecord*>(composite));
              CK (record->get_count() == col_count_);
              for (int64_t i = 0; OB_SUCC(ret) && i < col_count_; ++i) {
                OZ (record->get_element(i, obj_stack[i]));
              }
            } else if (composite->is_collection()) {
              OX (obj_stack[0] = record_obj);
            } else {
              ret = OB_ERR_UNEXPECTED;
            }
          }
        } else {
          ret = OB_ERR_UNEXPECTED;
          LOG_ERROR("unexpected here", K(ret), K(record_obj), K(record_obj.meta_));
        }
      } else {
        for (int64_t i = 0; OB_SUCC(ret) && i < col_count_; ++i) {
          if (OB_FAIL(get_current_result(obj_stack[i]))) {
          }
        }
      }
    }
    if (OB_SUCC(ret)) {
      for (int64_t i = 0; OB_SUCC(ret) && i < col_count_; ++i) {
        if (obj_stack[i].is_null()) {
          MY_SPEC.column_exprs_.at(i)->locate_datum_for_write(eval_ctx_).set_null();
        } else {
          const ObObjDatumMapType &datum_map = MY_SPEC.column_exprs_.at(i)->obj_datum_map_;
          ObExpr * const &expr = MY_SPEC.column_exprs_.at(i);
          ObDatum &datum = expr->locate_datum_for_write(eval_ctx_);
          if (OB_FAIL(datum.from_obj(obj_stack[i], datum_map))) {
          } else if (is_lob_storage(obj_stack[i].get_type()) &&
                     OB_FAIL(ob_adjust_lob_datum(get_exec_ctx(), obj_stack[i],
                                                 expr->obj_meta_, datum_map,
                                                 get_exec_ctx().get_allocator(), datum))) {
          }
        }
        if (OB_SUCC(ret)) {
          MY_SPEC.column_exprs_.at(i)->set_evaluated_projected(eval_ctx_);
        }
      }
    }
  }
  return ret;
}

int ObFunctionTableOp::inner_get_next_row_sys_func()
{
  int ret = OB_SUCCESS;
  ObPhysicalPlanCtx *plan_ctx = nullptr;
  ObDatum *value = nullptr;
  clear_evaluated_flag();
  if (OB_ISNULL(plan_ctx = ctx_.get_physical_plan_ctx())) {
    ret = OB_ERR_UNEXPECTED;
  } else if (OB_FAIL(ctx_.check_status())) {
  } else if (OB_FAIL(MY_SPEC.value_expr_->eval(eval_ctx_, value))) {
    if (OB_ITER_END != ret) {
    }
  } else {
    MY_SPEC.column_exprs_.at(0)->locate_datum_for_write(eval_ctx_).set_datum(*value);
    MY_SPEC.column_exprs_.at(0)->set_evaluated_projected(eval_ctx_);
  }
  return ret;
}


} // end namespace sql
} // end namespace oceanbase
