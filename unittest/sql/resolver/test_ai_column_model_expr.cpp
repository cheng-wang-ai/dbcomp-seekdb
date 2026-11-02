/* Copyright (c) 2026 OceanBase. Licensed under the Apache License, Version 2.0. */
#include "sql/resolver/ddl/ob_ddl_resolver.h"

#include <cassert>

namespace oceanbase
{
namespace sql
{

class TestDDLResolver : public ObDDLResolver
{
public:
  using ObDDLResolver::is_valid_ai_column_model_expr;
};

} // namespace sql
} // namespace oceanbase

int main()
{
  using namespace oceanbase;
  using namespace oceanbase::common;
  using namespace oceanbase::sql;

  ObObj model_value;
  model_value.set_varchar(ObString::make_string("model"));
  ObConstRawExpr model_literal(model_value, T_VARCHAR);
  assert(TestDDLResolver::is_valid_ai_column_model_expr(&model_literal));

  ObSysFunRawExpr implicit_cast;
  implicit_cast.set_expr_type(T_FUN_SYS_CAST);
  assert(OB_SUCCESS == implicit_cast.set_param_expr(&model_literal));
  assert(OB_SUCCESS == implicit_cast.add_flag(IS_OP_OPERAND_IMPLICIT_CAST));
  assert(TestDDLResolver::is_valid_ai_column_model_expr(&implicit_cast));

  ObSysFunRawExpr explicit_cast;
  explicit_cast.set_expr_type(T_FUN_SYS_CAST);
  assert(OB_SUCCESS == explicit_cast.set_param_expr(&model_literal));
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(&explicit_cast));

  ObObj empty_value;
  empty_value.set_varchar(ObString());
  ObConstRawExpr empty_literal(empty_value, T_VARCHAR);
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(&empty_literal));

  ObObj null_value;
  null_value.set_null();
  ObConstRawExpr null_literal(null_value, T_NULL);
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(&null_literal));

  ObObj dynamic_value;
  dynamic_value.set_unknown(0);
  ObConstRawExpr dynamic_param(dynamic_value, T_QUESTIONMARK);
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(&dynamic_param));

  ObColumnRefRawExpr column_ref;
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(&column_ref));
  assert(!TestDDLResolver::is_valid_ai_column_model_expr(NULL));
}
