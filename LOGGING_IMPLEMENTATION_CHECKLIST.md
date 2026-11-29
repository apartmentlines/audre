# Structured logging implementation checklist

Implement [LOGGING_SPECIFICATION.md](LOGGING_SPECIFICATION.md) in the order below.
The specification is authoritative. Check a task only when its deliverable and
focused verification are complete. Checked items record completed implementation
and verification; see [acceptance evidence](docs/logging-verification.md).

## 1. Establish the implementation baseline

- [x] Read repository instructions and applicable Python coding skill; inspect git
  status and preserve developer changes. Never stage files.
- [x] Verify the primary environment has AUDRE installed as an editable package;
  stop and ask the developer to repair it if not. Do not create a replacement env.
- [x] Inventory event insertion, lifecycle/state transitions, Python logging,
  retention, recovery, export, MCP tool schemas and authorized query call sites.
- [x] Map the specification's event/store/notifier/reader/renderer boundaries to
  modules and record the event catalog and transaction integration points.
- [x] Identify focused tests for each phase; use synthetic sources and temporary
  installations, with no live browsing or model calls.

## 2. Define contracts, settings and event policy

- [x] Define severity ordering, WARNING normalization and Python level mapping.
- [x] Add validated `diagnostics.record_level = "debug"` and template/help coverage.
- [x] Define canonical event operation names, context fields and detail schemas.
- [x] Define immutable bound context and explicit worker propagation interfaces.
- [x] Define snapshot cursor, stream cursor and versioned JSON record contracts.
- [x] Define repeatable filter fields and normalized AND/OR/threshold semantics.
- [x] Define MCP event-page and separate status-query contracts, opaque scoped
  continuations and safe notice schemas per specification section 10.
- [x] Test contract validation, threshold behavior, normalization and cursor/filter
  fingerprints before building consumers.

## 3. Establish durable ordering and retention metadata

- [x] Add an Alembic migration for database generation, committed high-water state,
  deletion intervals and required query indexes.
- [x] Ensure serialized SQLite writes allocate IDs and advance high-water state in
  the same transaction; committed IDs cannot be reused after retention empties data.
- [x] Add transaction integration for outer commit/rollback and pending-write
  registration hooks without running subscribers inside transactions.
- [x] Preserve atomic run/attempt state plus accepted lifecycle events; retain
  independent publication and diagnostic transaction boundaries.
- [x] Make retention record compact deletion intervals and preserve high-water state.
- [x] Retain minimal entity attribution on deletion intervals so MCP gap notices
  can be scoped without retaining deleted event contents.
- [x] Provide and document database-generation rotation for reset/restore workflows.
- [x] Test rollback, savepoints, multi-event commits, concurrent writers, retention
  holes, full deletion and wrong-generation cursors.

## 4. Implement the canonical event emission path

- [x] Implement validation, central redaction, recording threshold and synchronous
  persistence through one event-store interface.
- [x] Bind execution context at run/attempt/step/site/entity boundaries and propagate
  it explicitly into workers; reject conflicting identity.
- [x] Store effective recording policy in run metadata independently of events.
- [x] Route lifecycle and recovery events through the same contract and storage path.
- [x] Add the limited Python logging bridge and recursion-safe emergency stderr path.
- [x] Test redaction, filtered lifecycle events with intact state, parallel context
  isolation, write failures and duplicate/recursive logging prevention.

## 5. Implement bounded historical reading

- [x] Implement indexed filtering with severity thresholds, repeatable values, exact
  operation matching and half-open timestamp ranges.
- [x] Read committed high-water and event pages in one short snapshot; advance across
  filtered-out ranges without skipping unread matching rows.
- [x] Implement finite tail, all-history, time-range and exclusive numeric starts.
- [x] Implement distinct snapshot pagination and stream resume tokens with generation,
  scope and filter validation.
- [x] Surface deletion-gap metadata and recording-policy notices without claiming
  unavailable events matched a filter.
- [x] Preserve authorized query restrictions and mixed-entity redaction, including
  filter-based information disclosure checks.
- [x] Implement opaque MCP cursor protection bound to principal, effective scope,
  filters and generation; reauthorize every continuation and scope all metadata.
- [x] Test all read/filter combinations, empty matches, page boundaries and cursor
  rejection; verify bounded memory for large retained histories.

## 6. Build the local notification service

- [x] Implement canonical per-user/database rendezvous, private socket permissions,
  OS lease ownership, atomic startup and stale endpoint recovery.
- [x] Implement bounded protocol framing and generation/version handshakes.
- [x] Implement independent subscribers, monotonic change counters, coalesced pending
  wakeups and atomic blocking waits.
- [x] Implement acknowledged pending-transaction registration before writes and
  completion signaling only after commit/rollback.
- [x] Implement disconnect invalidation, pending-publisher heartbeat deadlines,
  bounded reconnect and safe idle service shutdown.
- [x] Wire transaction hooks for event writes, state-only changes and retention;
  ensure every relevant producer participates.
- [x] Test simultaneous startup, path aliases, permissions, slow clients, stale
  sockets, malformed frames and notification acknowledgment loss.
- [x] Test publisher death on both sides of commit and service restart overlapping
  pending writes. Prove a committed event cannot strand a healthy reader asleep.

## 7. Compose replay and blocking follow

- [x] Implement subscribe-before-snapshot and retained notifications during replay.
- [x] Drain all available pages, then atomically wait using the service change counter.
- [x] Implement new-only attachment using the committed attachment boundary.
- [x] Reconnect from the last scan cursor without re-emitting completed ranges in
  the same session; report the resume cursor on unrecoverable transport failure.
- [x] Detect terminal run state independently of event filters/recording policy;
  drain its final boundary before stopping.
- [x] Reconcile abandoned run ownership on attachment and publisher disconnection
  using the existing recovery authority.
- [x] Test deterministic races at registration, snapshot, page drain and wait; test
  multiple viewers, duplicate wakeups and empty filtered batches.
- [x] Assert zero periodic discovery queries during healthy idle following and no
  timer delays while draining backlog.

## 8. Implement rendering and CLI behavior

- [x] Inspect the installed cmd2 output/styling/prompt APIs and choose a compatible
  renderer approach; evaluate a small maintained library only if needed.
- [x] Build the shared concise INFO renderer and detailed DEBUG renderer; make output
  polished and readable with aligned labels, semantic colors, subdued context,
  wrapping/indentation, concurrent plans and narrow terminals.
- [x] Honor `NO_COLOR`, terminal capabilities and cmd2 redirection/styling policy;
  preserve useful plain-text output and keep JSON free of styling/control codes.
- [x] Integrate rendering with cmd2 prompt coordination; preserve partially typed
  input, completion and login questions without blocking event recording or
  introducing a competing terminal redraw loop.
- [x] Use public cmd2 `add_alert()` for one background human REPL follower, with a
  bounded display batch and database-backed backlog while the prompt is inactive.
- [x] Implement `logs stop`, `logs refine`/`--clear-filter`, and validated follow
  replacement per specification section 9.1; carry scan position across refinement
  and invalidate stale queued renderables without cancelling the run.
- [x] Close background viewers on REPL exit/completion/failure; retain blocking
  Ctrl+C behavior for direct, scripted, non-TTY and JSON followers.
- [x] Add/validate `--follow`, `--tail`, `--resume`, operation/step/attempt filters and
  all mutually exclusive combinations in specification section 9.
- [x] Implement the documented default tail, since/until, batch-limit and finite
  snapshot cursor semantics.
- [x] Emit versioned NDJSON event/checkpoint/notice/end records for `logs --json`.
- [x] Register the foreground view before run execution, show its ID promptly and
  drain committed events before the final result.
- [x] Preserve one final stdout envelope for `run --json`; send progress to stderr
  and coordinate event rendering with interactive prompts.
- [x] Implement detach, broken-pipe and foreground cancellation behavior with the
  specified exit codes and independent collection lifecycle.
- [x] Test CLI output, stream flushing, JSON parsing, prompt coordination, exit codes,
  conflicting flags and completion with a filtered terminal event.
- [x] Verify direct CLI and REPL presentation with captured-output tests and a
  pseudo-terminal check, including color cues, wrapping, partial input, concurrent
  events, exclusive prompts, `NO_COLOR` and redirected output.
- [x] Test REPL stop/refine/replace boundaries, rejected changes retaining the active
  view, stale queued output suppression and bounded backlog during prompt pauses.

## 9. Integrate MCP observation tools

- [x] Expand `events` with shared filters, latest-N/time/history selection and
  bounded snapshot/resume requests; enforce input exclusivity and page limits.
- [x] Return typed event pages, continuation tokens and scoped notices, including
  empty/new-only results; keep requests independent of the notification service.
- [x] Give `status` its applicable typed filters and concise scoped execution
  summaries; reject event-only inputs and keep current outcome semantics explicit.
- [x] Update tool descriptions and response schemas so standard MCP discovery
  exposes the expanded capabilities; retain read-only annotations.
- [x] Test actual MCP calls for filtering, paging and incremental catch-up, plus
  revocation, mixed scopes, metadata leakage, inaccessible IDs and cursor misuse.

## 10. Complete operational instrumentation

- [x] Instrument run/attempt/step lifecycle and skip/cancellation outcomes.
- [x] Instrument collection targets, passes, meaningful traversal operations and
  throttled INFO counts with final summaries.
- [x] Instrument browser navigation/response metadata and pacing at appropriate levels.
- [x] Instrument retries, authentication intervention, cooldown and resumption.
- [x] Instrument model requests, outcomes and timings without content payloads.
- [x] Instrument publication validation, start/completion counts and checkpoints;
  distinguish observed data from committed data.
- [x] Remove duplicate direct output/logging paths and complete the event catalog.
- [x] Test severity selection, progress throttling, final counts, safe metadata and
  truthful events on failure; confirm waits have explanatory events.

## 11. Verify integration and deliver documentation

- [x] Run real subprocess/socket scenarios for replay-plus-live, new-only, two viewers,
  reconnect, writer death, service death, retention gaps and cancellation.
- [x] Check bounded memory, writer independence from slow subscribers, prompt local
  delivery and absence of healthy idle database polling.
- [x] Run relevant configuration, contracts, diagnostics, query, CLI, runner, pipeline,
  recovery, publication, MCP transport and authorization regression tests affected
  by the changes.
- [x] Run the repository's applicable formatter, linter and type checks on changed code.
- [x] Update README and diagnostics/configuration/query/run documentation with exact
  commands, recording versus display settings, scope limits and resume behavior.
- [x] Update `docs/mcp.md` with filter/history/page/resume examples, scoped metadata,
  separate status inputs and the bounded-request contract; defer blocking MCP waits.
- [x] Document socket lifecycle, notification failure handling, retention gaps,
  database reset/restore generation rules, and NDJSON/cursor semantics.
- [x] Reconcile every acceptance item in specification section 13 with test evidence;
  resolve failures before declaring completion.
- [x] Review the final diff for unintended changes, secrets and unstated behavior;
  report implemented behavior, focused verification and material limitations.
- [x] Leave all changes unstaged for developer review.
