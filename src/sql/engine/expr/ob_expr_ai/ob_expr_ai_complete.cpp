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
#include "ob_expr_ai_complete.h"
#include "query/ai/ob_ai_endpoint_resolver.h"
#include "share/rc/ob_server_runtime.h"
#include "sql/session/ob_sql_session_info.h"

using namespace oceanbase::common;
using namespace oceanbase::sql;

namespace oceanbase 
{
namespace sql 
{
namespace
{
const char *JSON_COMPLETION_INSTRUCTION =
    "Return exactly one valid JSON value with no Markdown or surrounding commentary.";
const char *JSON_PROMPT_SUFFIX = " Return exactly one valid JSON value.";

ObString get_ai_completion_user_prompt(const ObString &prompt,
                                       const bool ai_column_mode,
                                       const ObString &system_instruction)
{
  ObString user_prompt = prompt;
  if (ai_column_mode
      && system_instruction == JSON_COMPLETION_INSTRUCTION
      && prompt.suffix_match(JSON_PROMPT_SUFFIX)) {
    user_prompt.assign_ptr(prompt.ptr(),
        static_cast<ObString::obstr_size_t>(prompt.length() - strlen(JSON_PROMPT_SUFFIX)));
  }
  return user_prompt;
}
}

ObExprAIComplete::ObExprAIComplete(common::ObIAllocator &alloc)
    : ObFuncExprOperator(alloc, 
                        T_FUN_SYS_AI_COMPLETE, 
                        N_AI_COMPLETE,
                        MORE_THAN_ZERO, 
                        NOT_VALID_FOR_GENERATED_COL,
                        NOT_ROW_DIMENSION) 
{
}

ObExprAIComplete::~ObExprAIComplete() 
{
}

int ObExprAIComplete::calc_result_typeN(ObExprResType &type,
                                        ObExprResType *types_stack,
                                        int64_t param_num,
                                        common::ObExprTypeCtx &type_ctx) const 
{

  UNUSED(type_ctx);
  int ret = OB_SUCCESS;
  if (OB_UNLIKELY(param_num < 2 || param_num > 3)) {
    ObString func_name_(get_name());
    ret = OB_ERR_PARAM_SIZE;
    LOG_USER_ERROR(OB_ERR_PARAM_SIZE, func_name_.length(), func_name_.ptr());
  } else {
    types_stack[MODEL_IDX].set_calc_type(ObVarcharType);
    types_stack[MODEL_IDX].set_calc_collation_type(CS_TYPE_UTF8MB4_BIN);
    if (ob_is_string_type(types_stack[PROMPT_IDX].get_type())) {
      types_stack[PROMPT_IDX].set_calc_collation_type(CS_TYPE_UTF8MB4_BIN);
    } else if (ob_is_json(types_stack[PROMPT_IDX].get_type())) {
    } else {
      ret = OB_ERR_INVALID_TYPE_FOR_OP;
    }

    if (OB_FAIL(ret)) {
    } else if (param_num == 3) {
      ObObjType in_type = types_stack[CONFIG_IDX].get_type();
      if (OB_FAIL(ObJsonExprHelper::is_valid_for_json(types_stack, CONFIG_IDX, N_AI_COMPLETE))) {
      } else if (ob_is_string_type(in_type) && types_stack[CONFIG_IDX].get_collation_type() != CS_TYPE_BINARY) {
        if (types_stack[CONFIG_IDX].get_charset_type() != CHARSET_UTF8MB4) {
          types_stack[CONFIG_IDX].set_calc_collation_type(CS_TYPE_UTF8MB4_BIN);
        }
      }
    }
    if (OB_SUCC(ret)) {
      type.set_type(ObLongTextType);
      type.set_collation_type(CS_TYPE_UTF8MB4_BIN);
      type.set_collation_level(CS_LEVEL_IMPLICIT);
      type.set_accuracy(ObAccuracy::DDL_DEFAULT_ACCURACY[ObLongTextType]);
    }
  }
  return ret;
}

int ObExprAIComplete::eval_ai_complete(const ObExpr &expr, 
                                       ObEvalCtx &ctx,
                                       ObDatum &res) 
{
  INIT_SUCC(ret);
  ObDatum *arg_model_id = nullptr;
  ObDatum *arg_prompt = nullptr;
  ObDatum *arg_config = nullptr;
  if (OB_FAIL(expr.eval_param_value(ctx, arg_model_id, arg_prompt, arg_config))) {
  } else if (arg_model_id->is_null() || arg_prompt->is_null()) {
    ret = OB_INVALID_ARGUMENT;
    LOG_USER_ERROR(OB_INVALID_ARGUMENT, "ai_complete, parameters is null");
    res.set_null();
  } else {
    ObEvalCtx::TempAllocGuard tmp_alloc_g(ctx);
    
    MultimodeAlloctor temp_allocator(tmp_alloc_g.get_allocator());
    lib::ObMallocHookAttrGuard malloc_guard(lib::ObMemAttr(N_AI_COMPLETE));
    ObAIFuncExprInfo *info = nullptr;
    ObString model_id = arg_model_id->get_string();
    ObString prompt;
    ObJsonObject *config = nullptr;
    ObString config_str;
    share::ObAiModelEndpointInfo resolved_endpoint;
    const share::ObAiModelEndpointInfo *endpoint_info = &resolved_endpoint;
    query::ObIAiEndpointResolver *endpoint_resolver =
        ::oceanbase::share::server_service<::oceanbase::query::ObIAiEndpointResolver>();
    ObExpr *arg_expr_prompt = expr.args_[1];
    if ( OB_ISNULL(arg_expr_prompt) ) {
      ret = OB_ERR_UNEXPECTED;
    } else if (arg_expr_prompt->datum_meta_.type_ == ObJsonType) {
      ObIJsonBase *j_base = nullptr;
      ObIJsonBase *prompt_tree = nullptr;
      ObJsonObject *prompt_object = nullptr;
      bool is_null = false;
      if (OB_FAIL(ObJsonExprHelper::get_json_doc(expr, ctx, temp_allocator, PROMPT_IDX, j_base, is_null))) {
      } else if (is_null || OB_ISNULL(j_base) || j_base->json_type() != ObJsonNodeType::J_OBJECT) {
        ret = OB_INVALID_ARGUMENT;
      } else if (!j_base->is_tree()
                 && OB_FAIL(ObJsonBaseFactory::transform(
                        &temp_allocator, j_base, ObJsonInType::JSON_TREE, prompt_tree))) {
      } else if (OB_FALSE_IT(prompt_tree = j_base->is_tree() ? j_base : prompt_tree)) {
      } else if (OB_FALSE_IT(prompt_object = static_cast<ObJsonObject *>(prompt_tree))) {
      } else if (!ObAIFuncPromptObjectUtils::is_valid_prompt_object(prompt_object)) {
        ret = OB_INVALID_ARGUMENT;
        LOG_USER_ERROR(OB_INVALID_ARGUMENT, "prompt is not valid");
        res.set_null();
      } else if (OB_FAIL(ObAIFuncPromptObjectUtils::replace_all_str_args_in_template(temp_allocator, prompt_object, prompt))) {
      }
    } else if (OB_FAIL(ObTextStringHelper::read_real_string_data(ctx.exec_ctx_, temp_allocator, *arg_prompt, expr.args_[1]->datum_meta_, expr.args_[1]->obj_meta_.has_lob_header(), prompt))) {
    }

    if (OB_FAIL(ret)) {
    } else if (OB_NOT_NULL(arg_config) && !arg_config->is_null()) {
      if (expr.args_[CONFIG_IDX]->datum_meta_.type_ == ObJsonType) {
        ObIJsonBase *config_base = nullptr;
        ObIJsonBase *config_tree = nullptr;
        bool is_null = false;
        if (OB_FAIL(ObJsonExprHelper::get_json_doc(
                expr, ctx, temp_allocator, CONFIG_IDX, config_base, is_null))) {
        } else if (is_null || OB_ISNULL(config_base)
                   || config_base->json_type() != ObJsonNodeType::J_OBJECT) {
          ret = OB_INVALID_ARGUMENT;
        } else if (!config_base->is_tree()
                   && OB_FAIL(ObJsonBaseFactory::transform(
                          &temp_allocator, config_base, ObJsonInType::JSON_TREE, config_tree))) {
        } else {
          config_tree = config_base->is_tree() ? config_base : config_tree;
          config = static_cast<ObJsonObject *>(config_tree);
        }
      } else if (OB_FAIL(ObTextStringHelper::read_real_string_data(
                     ctx.exec_ctx_, temp_allocator, *arg_config, expr.args_[CONFIG_IDX]->datum_meta_,
                     expr.args_[CONFIG_IDX]->obj_meta_.has_lob_header(), config_str))) {
      } else if (OB_FAIL(ObAIFuncJsonUtils::get_json_object_form_str(
                     temp_allocator, config_str, config))) {
      }
    }

    ObSQLSessionInfo *session = ctx.exec_ctx_.get_my_session();
    const bool ai_column_mode = OB_NOT_NULL(session)
        && session->is_ai_column_completion_mode();
    const ObString system_instruction = ai_column_mode
        ? session->get_ai_column_completion_instruction()
        : ObString();
    prompt = get_ai_completion_user_prompt(prompt, ai_column_mode, system_instruction);

    if (OB_FAIL(ret)) {
    } else if (model_id.empty() || prompt.empty()) {
      ret = OB_INVALID_ARGUMENT;
      LOG_USER_ERROR(OB_INVALID_ARGUMENT, "ai_complete, model id or input is empty");
      res.set_null();
    }

    if (OB_FAIL(ret)){
    } else if (OB_FAIL(ObAIFuncUtils::get_ai_func_info(temp_allocator, model_id, info))) {
    } else if (OB_ISNULL(endpoint_resolver)) {
      ret = OB_ERR_UNEXPECTED;
    } else if (OB_FAIL(endpoint_resolver->resolve_by_model_name(
                   model_id, temp_allocator, resolved_endpoint))) {
    } else {
      ObAIFuncModel model(temp_allocator, *info, *endpoint_info);
      model.set_http_retry_enabled(!ai_column_mode);
      ObString result;
      if (OB_FAIL(model.call_completion(
              prompt, config, result, system_instruction, ai_column_mode))) {
      } else if (OB_FAIL(ObAIFuncUtils::set_string_result(expr, ctx, res, result))) {
      }
    }
  }
  return ret;
}

int ObExprAIComplete::eval_ai_complete_batch(const ObExpr &expr,
                                             ObEvalCtx &ctx,
                                             const ObBitVector &skip,
                                             int64_t size)
{
  INIT_SUCC(ret);
  if (expr.arg_cnt_ != 2
      || !ob_is_string_type(expr.args_[PROMPT_IDX]->datum_meta_.type_)
      || expr.args_[MODEL_IDX]->is_batch_result()) {
    ret = expr_default_eval_batch_func(expr, ctx, skip, size);
  } else {
    ObDatumVector model_datums;
    ObDatumVector prompt_datums;
    if (OB_FAIL(expr.eval_batch_param_value(
            ctx, skip, size, model_datums, prompt_datums))) {
    } else {
      ObEvalCtx::TempAllocGuard tmp_alloc_g(ctx);
      MultimodeAlloctor allocator(tmp_alloc_g.get_allocator());
      lib::ObMallocHookAttrGuard malloc_guard(lib::ObMemAttr(N_AI_COMPLETE));
      ObDatumVector result_datums = expr.locate_expr_datumvector(ctx);
      ObBitVector &eval_flags = expr.get_evaluated_flags(ctx);
      ObArray<int64_t> row_indices;
      ObArray<ObString> prompts;
      ObString model_id;
      bool has_model_id = false;
      ObSQLSessionInfo *session = ctx.exec_ctx_.get_my_session();
      const bool ai_column_mode = OB_NOT_NULL(session)
          && session->is_ai_column_completion_mode();
      const ObString system_instruction = ai_column_mode
          ? session->get_ai_column_completion_instruction()
          : ObString();

      for (int64_t i = 0; OB_SUCC(ret) && i < size; ++i) {
        if (skip.at(i) || eval_flags.at(i)) {
        } else if (model_datums.at(i)->is_null() || prompt_datums.at(i)->is_null()) {
          ret = OB_INVALID_ARGUMENT;
          LOG_USER_ERROR(OB_INVALID_ARGUMENT, "ai_complete, parameters is null");
        } else {
          ObString prompt;
          if (!has_model_id) {
            model_id = model_datums.at(i)->get_string();
            has_model_id = true;
          }
          if (OB_FAIL(ObTextStringHelper::read_real_string_data(
                  ctx.exec_ctx_, allocator, *prompt_datums.at(i),
                  expr.args_[PROMPT_IDX]->datum_meta_,
                  expr.args_[PROMPT_IDX]->obj_meta_.has_lob_header(), prompt))) {
          } else if (OB_FALSE_IT(prompt = get_ai_completion_user_prompt(
                         prompt, ai_column_mode, system_instruction))) {
          } else if (model_id.empty() || prompt.empty()) {
            ret = OB_INVALID_ARGUMENT;
            LOG_USER_ERROR(OB_INVALID_ARGUMENT, "ai_complete, model id or input is empty");
          } else if (OB_FAIL(row_indices.push_back(i))) {
          } else if (OB_FAIL(prompts.push_back(prompt))) {
          }
        }
      }

      if (OB_SUCC(ret) && !row_indices.empty()) {
        ObAIFuncExprInfo *info = nullptr;
        share::ObAiModelEndpointInfo endpoint_info;
        query::ObIAiEndpointResolver *endpoint_resolver =
            ::oceanbase::share::server_service<::oceanbase::query::ObIAiEndpointResolver>();
        if (OB_FAIL(ObAIFuncUtils::get_ai_func_info(allocator, model_id, info))) {
        } else if (OB_ISNULL(endpoint_resolver)) {
          ret = OB_ERR_UNEXPECTED;
        } else if (OB_FAIL(endpoint_resolver->resolve_by_model_name(
                       model_id, allocator, endpoint_info))) {
        } else {
          ObAIFuncModel model(allocator, *info, endpoint_info);
          model.set_http_retry_enabled(!ai_column_mode);
          ObArray<ObString> results;
          if (OB_FAIL(model.call_completion_vector(
                  prompts, nullptr, results, system_instruction, ai_column_mode))) {
          } else if (results.count() != row_indices.count()) {
            ret = OB_INVALID_DATA;
          } else {
            for (int64_t i = 0; OB_SUCC(ret) && i < results.count(); ++i) {
              const int64_t batch_idx = row_indices[i];
              ObTextStringDatumResult output(
                  expr.datum_meta_.type_, &expr, &ctx, result_datums.at(batch_idx));
              if (OB_FAIL(output.init_with_batch_idx(results[i].length(), batch_idx))) {
              } else if (OB_FAIL(output.append(results[i]))) {
              } else {
                output.set_result();
                eval_flags.set(batch_idx);
              }
            }
          }
        }
      }
    }
  }
  return ret;
}

int ObExprAIComplete::cg_expr(ObExprCGCtx &expr_cg_ctx,
                              const ObRawExpr &raw_expr,
                              ObExpr &rt_expr) const 
{
  INIT_SUCC(ret);
  // TODO: support schema version match in plan cache for ai func
  // const ObRawExpr *model_key = raw_expr.get_param_expr(0);
  // if (OB_NOT_NULL(model_key)
  //     && (model_key->is_static_scalar_const_expr() || model_key->is_const_expr())
  //     && model_key->get_expr_type() != T_OP_GET_USER_VAR &&
  //     OB_NOT_NULL(expr_cg_ctx.schema_guard_)) {
  //   ObIAllocator *allocator = expr_cg_ctx.allocator_;
  //   ObExecContext *exec_ctx = expr_cg_ctx.session_->get_cur_exec_ctx();
  //   bool got_data = false;
  //   ObObj const_data;
  //   ObAIFuncExprInfo *info = nullptr;
  //   if (OB_ISNULL(allocator)) {
  //     ret = OB_ERR_UNEXPECTED;
  //     LOG_WARN("allocator is null", K(ret));
  //   } else if (OB_FAIL(ObSQLUtils::calc_const_or_calculable_expr(exec_ctx,
  //                                                         model_key,
  //                                                         const_data,
  //                                                         got_data,
  //                                                         *allocator))) {
  //     LOG_WARN("failed to calc offset expr", K(ret));
  //   } else if (!got_data || const_data.is_null()) {
  //   } else if (OB_FAIL(ObAIFuncUtils::get_ai_func_info(*allocator, const_data.get_string(), *expr_cg_ctx.schema_guard_, info))) {
  //     LOG_WARN("failed to get ai func info", K(ret), K(const_data.get_string()));
  //   } else {
  //     rt_expr.extra_info_ = info;
  //   }
  // }

  if (OB_SUCC(ret)) {
    rt_expr.eval_func_ = ObExprAIComplete::eval_ai_complete;
    rt_expr.eval_batch_func_ = ObExprAIComplete::eval_ai_complete_batch;
  }
  return ret;
}

} // namespace sql
} // namespace oceanbase
