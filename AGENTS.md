# MiniVectorDB development boundaries

- This checkout is for the OceanBase additional round, based on upstream commit f4d4e26653af823a7601668802f80e374ad6643c.
- Use the current STDIO_PROTOCOL.md as the communication contract: JSON Lines wrapping SQL, active ready handshake, immediate flush, matching request IDs, and shutdown acknowledgement.
- mysqltest/, protocol_check/, STDIO_PROTOCOL.md and the original .github/ files are frozen upstream inputs. Do not modify them or hardcode their answers. Add independent tests under tests/.
- The older contest brief describes SQL on stdin; the newer pinned upstream JSONL protocol takes precedence for the transport.
- Keep all source, tests and temporary databases in this checkout. Use a bounded-memory on-disk implementation, not an existing storage or vector-search engine. Do not add dependencies or download libraries.
- Never inspect, print, copy or publish credentials, environment variable values, other projects, other worktrees, active services, host caches or proxy configuration. Do not clean files outside this checkout.
- Preserve genuine prompts, tool results and validation evidence. Do not invent student contributions, dialogue, successful tests, benchmark results or formal scores. The supervisor will assemble agent/conversation.json from actual records.
- At the end report exact files, commands, exit codes, evidence paths, remaining gaps and known limits. Public tests passing does not establish hidden-test or formal-score success.
- Before final validation, read agent/SUPERVISOR_REVIEW.md if present. It contains the supervisor's independent review findings and is updated while implementation runs.
