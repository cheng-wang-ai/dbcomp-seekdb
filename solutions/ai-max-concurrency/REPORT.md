# AI endpoint `max_concurrency`

## Implemented contract

- Endpoint JSON accepts `max_concurrency` only as a JSON `J_INT` or `J_UINT` in the inclusive range `1..1024`. Zero, out-of-range values, strings, booleans, and floating-point values return `OB_AI_FUNC_PARAM_VALUE_INVALID` (`11116`). An invalid ALTER value is not assigned, so the copied endpoint retains its prior value and the failed transaction cannot persist a partial change.
- The endpoint DTO resets to internal sentinel `0`, deep-copies the field, exposes a getter, and validates persisted values. Sentinel `0` is not accepted from endpoint JSON.
- `__all_ai_model_endpoint.max_concurrency` is a nullable signed integer appended after the existing endpoint columns. Sentinel `0` is written as SQL `NULL`; SQL `NULL` is read back as `0`. `DBA_OB_AI_MODEL_ENDPOINTS` exposes the nullable value as `MAX_CONCURRENCY`.
- The synchronous completion-vector and embedding-vector paths pass the endpoint value to `ObAIFuncClient`. The existing virtual HTTP interface is unchanged.
- One CURLM batch creates handles and response buffers in input order. It initially attaches at most `max_concurrency` handles and refills only slots released by completed transfers until no running or pending request remains. Response buffers stay indexed by the original inputs, and all completion messages remain available to the existing result collector.
- Retry remains whole-batch: a retry begins only after cleanup of every handle and buffer from the failed attempt. No chunk-level retry was introduced. The original absolute timeout applies across all attempts.
- The unused no-wait API and the independent HNSW embedding task path are unchanged. No process-global or endpoint-global fail-fast gate was added.
- Endpoint parameters and HTTP authorization headers/request bodies are no longer emitted by the touched logging paths.

## Default inference

The release requirement defines batch request concurrency control but does not define a default. Internal `0` therefore preserves the previous unlimited-per-batch behavior for omitted values and pre-feature rows, while explicit user JSON remains constrained to `1..1024`.

## Verification performed

- Real Clang syntax checks passed for all four touched C++ translation units using repository-generated headers.
- Python compilation passed for `ob_inner_table_schema_def.py`.
- `git diff --check` passed.
- The frozen endpoint DDL test was inspected but not edited; its create/alter/range/type expectations match the implemented validation and persistence behavior.

No linked seekdb build or mysqltest was run in this sparse, low-disk worktree.

## Required linked/runtime QA

After a linked build and fresh-instance schema generation, run the frozen `ai_model_endpoint_ddl.test`, then exercise both completion-vector and embedding-vector calls against a delayed local mock service that records active and peak requests:

1. Configure a batch larger than the cap (for example, 12 requests with `max_concurrency = 3`). Assert peak active HTTP requests is exactly 3, every response maps to its original input position, and all 12 requests complete.
2. Repeat with cap 1, cap equal to batch size, cap greater than batch size, and omitted `max_concurrency`. Assert peaks are respectively 1, batch size, batch size, and the prior unlimited batch behavior.
3. Make one request return a retryable status after other requests have completed. Assert cleanup occurs before the next attempt, the whole batch is retried once, no response is duplicated, and peak active requests never exceeds the cap in either attempt.
4. Delay requests beyond the SQL timeout. Assert the original absolute deadline terminates the batch and pending handles are never dispatched afterward.
5. Verify a fresh endpoint without the field shows SQL `NULL`, runtime extraction produces sentinel `0`, and invalid ALTER values leave the last valid value unchanged.
