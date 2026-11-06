# Parent task message observer

This is a read-only adapter for a future owned-instance recovery probe. It is
not wired into the diagnostic runner and has no live database or kernel-decoder
execution evidence yet. Its synthetic tests verify only the Python boundary.

`capture_parent` requires the caller's deadline-bound SQL runner, exact parent,
base and target IDs, and a pinned `fts_direct_pk_stage1_test` executable SHA256.
It selects one task-table row, requiring FTS DDL type 7 and all three requested
IDs. It records task status/version/execution/trace metadata alongside the
message. An absent row is `UNAVAILABLE`, not a successful recovery; malformed
or contradictory rows fail.

The `message` column is already hexadecimal text. The query selects it directly
with a length cap; using `HEX(message)` would encode it twice. The maximum
decoded message is 1 MiB. The helper passes a private temporary hex file to the
kernel executable's `--decode-task-message` mode, then removes that file on
success and failure. The subprocess has a 15-second timeout. Its stdout must
be one bounded JSON object with the exact versioned scalar field set, full
message length, canonical roundtrip and exact reconstructed child dependencies.
The decoder uses production deserialization; this module does not duplicate
the serialized format in Python.

The caller must separately prove that the decoder was built from the same
source as the running server. A matching executable hash pins the requested
file, but does not establish that source relationship. The observer does not
signal a process, restart a server, change SQL data, or assert live schema
ownership. A later recovery adapter must join decoded IDs and ownership flags
to actual schemas and task rows before asserting cleanup or resume behavior.
Raw captured rows, the message hash and decoded scalar fields are retained in
the caller's evidence object, including partial progress on failure.

`bind_native_copy_task` additionally relates a captured native parent in
WAIT_AUX_TABLE_COMPLEMENT (28) to its exact docword child in REDEFINITION (3).
It requires invalid mapping table IDs, nonpositive mapping child IDs, false
mapping ownership and durable mapping no-op flags. It also requires a positive
copy snapshot, the current index-build task version 1,
and the child's exact task/parent/base/target identity. A missed state is
unavailable coverage; a failed task or contradictory identity fails. This is
still a pure observation helper: live catalog identity, held tablet snapshots
and owned-process checks must be proved separately before any fault trigger.
