# Logging framework acceptance evidence

The logging specification is implemented through the shared event writer, bounded
reader, local notification broker and console/MCP adapters. The implementation
checklist tracks completion; this map links specification section 13 to focused
automated evidence. Tests use temporary SQLite installations, synthetic events,
loopback services and headless fixture pages, without live source/model credentials.

| Acceptance area | Evidence |
| --- | --- |
| Recording thresholds, normalization, independent display and retained state | `test_event_contracts.py`, `test_event_emission.py`, `test_mcp_event_queries.py` |
| Context isolation, one logging emission and safe failure propagation | `test_event_contracts.py`, `test_event_emission.py`, `test_pipeline.py`, `test_runner.py` |
| Redaction, export, entity restrictions and safe model metadata | `test_diagnostics.py`, `test_diagnostic_operations.py`, `test_event_reader.py`, `test_event_instrumentation.py`, `test_users.py` |
| Atomic high-water state, rollback/savepoints, retention, generation and independent processes | `test_event_storage.py` |
| Historical, replay/live, new-only, tail, time and resume semantics | `test_event_reader.py`, `test_event_follow.py`, `test_event_terminal.py` |
| Independent subscribers, retained/duplicate wakeups and filtered scans | `test_event_notifications.py`, `test_event_follow.py` |
| Publisher death before/after commit, lost acknowledgments and broker restart overlapping writes | `test_event_notifications.py`, `tests/workers/event_worker.py`, `test_event_follow.py` |
| Atomic secure socket publication, stale endpoints and restore lease cleanup | `test_event_notifications.py` |
| Bounded frames, slow consumers, large histories and prompt-paused backlog | `test_event_notifications.py`, `test_event_reader.py`, `test_event_output.py` |
| Terminal state despite suppressed events, recovery and viewer cancellation | `test_event_follow.py`, `test_event_terminal.py`, `test_runner.py`, `test_commands.py` |
| Zero healthy-idle discovery queries and subsecond controlled delivery | `test_event_follow.py` |
| NDJSON flushing, stderr/stdout separation, broken pipes and foreground display failure | `test_event_output.py`, `test_commands.py`, `test_event_terminal.py` |
| Colors, plain output, literal content, narrow wrapping and NO_COLOR | `test_event_output.py` |
| Real cmd2 partial input, exclusive questions and stop/refine controls | `test_event_terminal.py`, `tests/workers/repl_worker.py` |
| Refinement boundaries, validation preserving a viewer, replacement and stale alert suppression | `test_event_output.py`, `test_event_follow.py` |
| MCP discovery, bounded snapshots, incremental catch-up and no live input | `test_mcp_event_queries.py`, `test_mcp_transport.py` |
| Current scoped status, grants/revocation, mixed data and opaque cursor misuse | `test_mcp_event_queries.py`, `test_event_reader.py`, `test_users.py`, authenticated HTTP cases in `test_mcp_transport.py` |
| Collection count throttling, lifecycle timings, truthful publication and browser recovery | `test_event_instrumentation.py`, `test_pipeline.py`, `test_publication.py`, `test_retrieval_runner.py`, `test_runner_browser.py`, `test_facebook_retrieval.py`, `test_reddit_retrieval.py`, `test_browser_traffic.py`, `test_site_login.py` |

The console uses installed cmd2 4.4.3 public Rich output and `add_alert()` APIs;
it does not access cmd2's private alert queue or introduce a competing terminal
loop. Tests verify a real pseudo-terminal, not only captured StringIO output.
Direct/non-TTY/machine follow remains blocking. MCP calls remain bounded historical
queries with fresh authorization and no notification dependency.

Live subscriptions and transactional event ordering are supported for local SQLite
on Unix. Other database engines and remote notification brokers are outside this
implementation. Restore workflows must rotate the database generation with clients
stopped, as documented in [events](events.md). Artifact capture remains opt-in.

Repository validation uses focused pytest groups, `basedpyright`, the repository's
flake8 configuration, Black, and `git diff --check`. The developer's existing index
is preserved; implementation changes are left unstaged.
