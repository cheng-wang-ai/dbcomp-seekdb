# AI runtime log diagnostics

The selected AI mysqltest wrapper starts its owned seekdb instance with
`syslog_level=WARN` and `enable_async_syslog=false`. This is a diagnostic-only
launch setting intended to make the first SQL failure observable; it is not a
product behavior fix and does not affect the FTS benchmark runner.

For the first failed or interrupted attempt, the wrapper records a bounded
inventory of regular, non-symlink `base/log/seekdb.log*` files. It opens at most
four newest unique syslog inodes plus one console log, then saves 2 MiB tails
both before and after the unchanged official destroy call. The manifest records
relative paths, families, sizes, mtimes, devices, and inodes.

Process evidence is emitted only when the sdb marker and PID file are regular,
the PID is live, and `/proc/<pid>/cwd` resolves inside the owned base directory.
It contains at most 128 thread names and 128 file descriptors whose targets
resolve to regular files under the owned `base/log` directory. Environment,
command-line, socket, pipe, and external file-descriptor targets are not saved.

`runtime-log-parameters.txt` records the AI suite, obclient exit status, and the
output of a forced `SHOW PARAMETERS` query for the four relevant syslog
settings. A nonzero exit remains explicit in the artifact.

Run the bounded regression fixture with:

```bash
bash tools/build-runtime/tests/test_runtime_log_capture.sh
```
