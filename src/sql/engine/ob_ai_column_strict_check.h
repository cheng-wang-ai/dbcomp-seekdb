/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#pragma once

#include "lib/ob_define.h"
#include "lib/container/ob_iarray.h"
#include "lib/utility/ob_print_utils.h"
#include "lib/utility/ob_unify_serialize.h"

namespace oceanbase
{
namespace sql
{

class ObSQLSessionInfo;

struct ObAiColumnStrictCheck
{
  OB_UNIS_VERSION(1);
public:
  ObAiColumnStrictCheck() { reset(); }
  ObAiColumnStrictCheck(uint64_t table_id, uint64_t column_id, uint64_t state_column_id)
    : table_id_(table_id), column_id_(column_id), state_column_id_(state_column_id)
  {}
  void reset()
  {
    table_id_ = common::OB_INVALID_ID;
    column_id_ = common::OB_INVALID_ID;
    state_column_id_ = common::OB_INVALID_ID;
  }
  bool is_valid() const
  {
    return common::OB_INVALID_ID != table_id_
        && common::OB_INVALID_ID != column_id_
        && common::OB_INVALID_ID != state_column_id_;
  }
  bool operator==(const ObAiColumnStrictCheck &other) const
  {
    return table_id_ == other.table_id_
        && column_id_ == other.column_id_
        && state_column_id_ == other.state_column_id_;
  }
  TO_STRING_KV(K_(table_id), K_(column_id), K_(state_column_id));

  uint64_t table_id_;
  uint64_t column_id_;
  uint64_t state_column_id_;
};

class ObAiColumnStrictChecker
{
public:
  static int check(ObSQLSessionInfo &session,
      const common::ObIArray<ObAiColumnStrictCheck> &checks);
};

} // namespace sql
} // namespace oceanbase
