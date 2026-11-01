/*
 * Copyright (c) 2026 OceanBase.
 * Licensed under the Apache License, Version 2.0.
 */

#pragma once

#include "share/ob_thread_pool.h"
#include "share/ai_service/ob_ai_column_struct.h"

namespace oceanbase
{
namespace observer
{

class ObAiColumnWorker : public share::ObThreadPool
{
public:
  ObAiColumnWorker();
  ~ObAiColumnWorker() override;

  int init();
  int start();
  void stop();
  void wait();
  void destroy();

protected:
  void run1() override;

private:
  int process_once_();
  int process_task_(const share::ObAiColumnTask &task);
  int process_publish_group_(const share::ObAiColumnTask &task);
  int claim_task_(const share::ObAiColumnTask &task, const common::ObString &lease_owner, bool &claimed);
  int evaluate_task_(common::ObIAllocator &allocator, const share::ObAiColumnTask &task,
      common::ObString &result, bool &is_null, bool &deterministic_failure);
  int persist_result_(const share::ObAiColumnTask &task, const common::ObString &lease_owner,
      int eval_ret, const common::ObString &result, bool is_null, bool deterministic_failure);
  int try_publish_group_(const share::ObAiColumnTask &task);

  bool is_inited_;
  DISALLOW_COPY_AND_ASSIGN(ObAiColumnWorker);
};

} // namespace observer
} // namespace oceanbase
