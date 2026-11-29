# Structured event logging and monitoring specification

Status: implementation specification. This document describes the required system;
it does not assert that the features are implemented. Execute it using
[LOGGING_IMPLEMENTATION_CHECKLIST.md](LOGGING_IMPLEMENTATION_CHECKLIST.md).

## 1. Objective and scope

AUDRE shall produce one durable, structured event history that supports:

- Concise live progress during foreground `audre run` execution.
- Detailed operational inspection at DEBUG verbosity.
- Historical queries over retained events.
- Replay of retained history followed seamlessly by live events.
- Attachment showing only events committed after attachment.
- Independent simultaneous viewers with identical filtering and rendering rules.
- MCP access to the same event filters, retained history and incremental cursor
  reads, restricted to the client's currently authorized entities.

The database is authoritative. Subscribers block on notifications when caught up;
they must not periodically query the database to discover events. Notifications
are wakeups, not event storage, and consumers never remove another viewer's data.
MCP calls are bounded, client-requested reads; the server does not run a polling
loop or keep a tool call open waiting for future events.

The first supported live transport is same-host, same-user attachment to a durable
SQLite installation on a local filesystem. The notification service is local and
requires no external message broker. Historical queries remain usable without it.
Cross-host subscriptions, distributed brokers, remote streaming through MCP,
arbitrary field expressions, freeform tags, and browser-content capture are out
of scope. PostgreSQL/MariaDB live support must not be advertised without a verified
commit-order and notification implementation for that backend.
Reject an unsupported live backend before starting execution that promises live
monitoring; give a specific configuration error instead of silently substituting
polling. Document local-filesystem deployment as a requirement. Database-only
historical reads do not acquire a live-transport requirement.

## 2. Components and responsibilities

| Component | Responsibility |
| --- | --- |
| Event emitter and execution context | Construct typed events and inherit execution identity. |
| Event store | Validate, redact, apply recording policy, persist events and manage committed positions. |
| Local notification service | Register publishers/subscribers; signal changes after commit; wake readers on transport failure. |
| Event reader | Read bounded pages, maintain independent positions, enforce scope and filters, replay and follow. |
| Console renderer | Render the same event consistently in foreground and attached sessions. |
| MCP observation tools | Expose typed, bounded event queries and execution summaries through the shared reader and per-request authorization. |
| Export/query consumers | Read the same stored event representation without introducing another event history. |

Use named interfaces with injectable clocks and transports. Keep browser handles,
ORM sessions, and mutable execution context private to their owning worker.
No subscriber callback may execute arbitrary consumer work inside a database
transaction or on a collection worker's notification path.

## 3. Event contract and context

Use the domain `Event` contract and storage projections as the canonical schema.
Persist the following fields:

| Field | Required semantics |
| --- | --- |
| `id` | Unique committed stream position within a database generation; never reused after commit. |
| `occurred_at` | UTC-aware event occurrence time; informational and time-filterable, not the ordering key. |
| `severity` | `debug`, `info`, `warning`, or `error`. |
| `operation` | Stable dotted event type, such as `step.started` or `retry.scheduled`. |
| `message` | Short human-readable description, not a parsing interface. |
| `run_id`, `attempt_id` | Execution correlation; an attempt requires a run. |
| `profile`, `plan`, `step`, `site` | Available execution context; absent values remain null. |
| `entities` | Zero or more actual entity scopes; never inferred from a viewer's filters. |
| `category`, `outcome` | Typed error category and execution outcome when applicable. |
| `retry_number`, `next_retry_at` | Retry context when applicable. |
| `details`, `entity_details` | Redacted structured metadata, including counts, durations and safe technical context. |
| `artifacts` | References to explicitly enabled diagnostic artifacts. |

Provide immutable bound emitters or explicitly propagated context. Bind run,
attempt/plan, step, and site/entity contexts at their execution boundaries and
restore scope on exit. Propagate context explicitly into executor workers;
thread creation alone does not transfer context reliably. Detect contradictory
run/attempt identity instead of silently overwriting it.

Run-wide events may be unscoped. A shared operation may legitimately reference
multiple entities. Preserve entity-specific details and the authorization rules
for mixed-entity events. A query cursor never grants access.

There is no TRACE level in this implementation. Use WARNING as the canonical
name and accept `warn` as a CLI/config alias. If bridging Python logging, map
CRITICAL to ERROR. Do not invent progress percentages without a known total.

## 4. Recording, redaction and failure policy

Add this validated application setting and generated template entry:

```toml
[diagnostics]
record_level = "debug"
```

The setting is a minimum threshold and accepts the four severities. DEBUG records
all emitted severities by default. It is resolved per publisher invocation;
changing the file affects subsequent invocations. Record the effective policy in
run metadata independent of event filtering, so inspection can explain omissions.

Display selection is separate: foreground and `logs` default to INFO and above;
`--debug` selects DEBUG display and does not change recording. If recording is
less verbose than requested viewing, explain once that unavailable details cannot
be reconstructed. Run/attempt state rows and final command results remain required
regardless of the recording threshold. The threshold applies to lifecycle events
as well as operational events; subscribers must therefore detect completion from
run state, not require a visible terminal event.

Validate and redact events before persistence and before any event delivery.
Redact messages, structured values, exception details and known secrets. Keep
credentials, raw request/response bodies, full model prompts/results, and private
login inputs out of ordinary event payloads. DEBUG is metadata detail, not implicit
authorization to capture content. Browser artifacts retain explicit opt-in rules.

Use the event interface for AUDRE-owned activity. Provide a recursion-safe Python
logging adapter only where library integration requires it; selected library
records must acquire context, normalization and redaction. Do not capture every
third-party logger or produce both a direct console line and an event for the
same activity. Event storage/transport internals must not recursively log through
their own failing path.

Persist accepted events synchronously in short transactions; do not acknowledge
durability before commit. A database write failure must be surfaced and stop the
affected operation safely rather than silently discard an accepted event. Report
infrastructure failures using a minimal redacted emergency stderr path when the
event system cannot report its own failure. Never claim already committed records
were rolled back because a later diagnostic operation failed.

## 5. Transactions and stream ordering

Persist run/attempt state changes and their accepted audit events in the same
audit transaction. Routine diagnostic transactions remain independent of collected
record publication. Do not combine long browser/model work with database locks.
Preserve publication atomicity and recovery from permanent publication evidence.

For SQLite, every event-bearing write uses `Database.transaction()` and its
`BEGIN IMMEDIATE` serialization. Allocate event IDs only inside that serialized
transaction. Add persistent stream metadata containing a database-generation UUID
and committed high-water event ID. Update the high-water value in the same
transaction as inserted events. A transaction inserting multiple events advances
it to the last inserted ID. Rollback advances nothing visible to readers.

Readers fetch the high-water value and rows in one short read snapshot. They must
never advance beyond that committed boundary. Retention does not lower the
high-water value, and new event IDs must exceed it even after all events are
deleted. A recreated/reset database receives a new generation UUID. Database
backup restoration is an explicit reset for cursor purposes and must rotate the
generation before accepting readers/writers.

Transaction integration must cover `EventWriter.append`, `EventWriter.write`,
`AuditLifecycle`, recovery, and any direct event inserts. Only the outermost
successful commit triggers publication notification. Rollbacks and savepoint
rollbacks never advertise uncommitted rows. Do not rely on generic auto-increment
IDs to establish commit order on other database engines.

## 6. Local blocking notification service

Provide an automatically started private local service, independent of any one
run. Publishers and live readers connect on demand. Use a Unix-domain socket and
an OS-backed startup/lifetime lease. Socket directories are mode 0700 and endpoints
are mode 0600; validate ownership and refuse unsafe paths. No TCP listener or
credentials embedded in endpoint names are required.

Resolve rendezvous from the canonical SQLite file identity and current OS user,
under a private per-user runtime directory. Config/state-directory overrides and
symlink/hard-link aliases of the same database must converge on one service.
Handshake messages include protocol version and database generation. Enforce
bounded framing, validate message types, reject mismatches, and never send event
payloads or secret database URLs through this notification channel.

The service maintains a connection generation and a monotonic change counter.
Each subscriber has its own pending-wakeup state; repeated signals coalesce.
An arbitrarily slow subscriber must not consume unbounded memory or block writers.
Disconnect a stalled socket and let its reader reconnect from its database cursor.
No event is lost merely because a notification is coalesced or a viewer disconnects.

### 6.1 Commit-to-notification failure window

A best-effort `notify()` after commit is insufficient: a publisher could die
between commit and notification while readers sleep forever. Implement this
protocol for every transaction that changes events, run/attempt state, or retention:

1. Register the transaction as pending with the service and receive acknowledgment
   **before** opening its write transaction. Identify concurrent transactions
   separately; do not share one unsafe request/response socket across workers.
2. Execute the short transaction. Close/rollback it before ending registration.
3. After commit, send completion and receive acknowledgment. The service increments
   its change counter and wakes subscribers. Rollback completion can also wake
   subscribers harmlessly.
4. A publisher disconnect with pending work causes a wakeup even if commit outcome
   is unknown. Readers discover the truth from the database.
5. Notification failure closes the publisher connection; do not silently leave
   subscribers registered on an apparently healthy connection. Reconnect and issue
   an invalidation before further writes. Never repeat a committed write merely
   because its notification acknowledgment was lost.

Service failure closes reader and publisher connections. Readers reconnect,
subscribe, and re-read from their last positions before waiting again. Publishers
re-register outstanding transactions with a restarted service before completing
them or beginning further transactions. If an old transaction can commit during
recovery, its subsequent completion or connection closure must wake the new service.
Exercise this overlap explicitly in tests.

Back pending registrations with unique private OS-locked lease files, held from
before registration through commit/rollback completion. A restarted service scans
these registrations and blocks on lease release; process death releases locks
automatically. This closes the restart window in which an old publisher could
commit and die before reconnecting to the new service. Lease watchers must be
bounded, event-driven, and independent of database discovery queries.

Use bounded socket deadlines and a publisher-liveness heartbeat for pending
transactions so a hung process cannot leave a committed event invisible forever.
Heartbeat expiry invalidates subscriptions and signals an infrastructure problem;
it must not launch periodic database scans. Transport liveness timers, reconnect
backoff, and bounded startup retries are permitted; periodic event discovery
queries while a subscription is healthy are prohibited.

Use a one-second heartbeat and a five-second liveness deadline for pending
publishers, a five-second socket acknowledgment deadline, and a 64 KiB maximum
protocol frame. Heartbeats and socket handling must remain independent of browser
work. A heartbeat is connection supervision, not a request for event rows. Keep
these constants injectable in tests; no public tuning settings are required.

If service recovery cannot complete within 10 seconds, fail the attaching viewer
clearly with its last resume cursor. A publisher that cannot establish reliable
notification before a write fails that operation; one whose write already committed
reports that fact without duplicating it. Historical reads do not require service
availability. Idle service shutdown is permitted only with no connected clients or
pending transactions. Clean shutdown and stale socket cleanup must be lease-safe.

## 7. Reading history and following

Use one reader API for snapshot reads and blocking subscriptions. Both use bounded
pages (default 50, maximum 500), stable ID order, and the same filters. Follow mode
repeatedly drains available pages immediately, then blocks; it never sleeps between
already available pages. End read transactions before rendering or waiting.

Subscription algorithm:

1. Connect and register the subscription; obtain the current change counter.
2. Open a database snapshot and establish the initial boundary and starting position.
3. Read matching events in ascending ID order through that boundary, in pages.
4. Advance the scan position through the boundary even if every event is filtered out.
   If a page fills, advance only through the portion actually scanned/returned.
5. Compare the service counter with the observed counter. A change means establish
   a new database boundary and drain again. Otherwise atomically arm a blocking
   wait that immediately returns if the counter has changed in the meantime.
6. Wake on change, disconnection, cancellation or requested run completion. On
   reconnect repeat subscription-before-snapshot using the saved scan position.

The service retains pending change state during replay. Registration-before-read
and atomic wait prevent the empty-query-to-wait race. Spurious and duplicate
notifications are safe. No event at or below a completed scan cursor is emitted
again within that viewer session. A process crash between output and checkpoint
can replay output on resume; do not promise exactly-once terminal delivery.

Snapshot pagination and resumable stream position are distinct tokens. Snapshot
cursors include a fixed horizon; stream cursors do not freeze future horizons.
Version stream cursors and bind them to database generation, normalized filters,
and authorization scope. Reject incompatible filters, impossible future positions,
wrong generations and changed permissions. Cursors contain no secrets and are not
authorization. Reapply authorization on every query.

The database is a backlog, not a permanent archive. During retention deletion,
retain compact merged intervals of removed event IDs, without event contents, and
minimal entity-scope attribution for authorized gap notices; merge only intervals
with equivalent scope. Notify readers. If an initial history request or an unread
or resumed interval intersects deleted history, issue a visible gap notice and
continue through available history.
For trusted-local reads the notice may conservatively cover unfiltered deleted
events. MCP notices must first restrict deletion evidence to authorized/requested
entities; never derive a remote notice from global deletion activity. Do not claim
removed events matched additional filters when retained metadata cannot establish
that. Keep gap metadata for the lifetime of the database generation and never
confuse filtered-out rows with deletion.

## 8. Filters and selection semantics

Expose these flags on `logs` and apply the corresponding event query semantics to
the shared diagnostic service:

| Flag | Meaning |
| --- | --- |
| `--run UUID` | One run; singular to make completion behavior unambiguous. |
| `--attempt UUID` | One attempt; reject a supplied run that does not own it. |
| `--entity NAME` | Any listed entity membership; repeatable. |
| `--profile NAME`, `--plan NAME`, `--step NAME`, `--site NAME` | Exact field match; each repeatable. |
| `--severity LEVEL` | Minimum severity threshold, not equality. |
| `--operation TYPE` | Exact dotted event type; repeatable. |
| `--category CATEGORY`, `--outcome OUTCOME` | Exact typed value; each repeatable. |
| `--since TIME`, `--until TIME` | UTC-normalized aware ISO timestamps; inclusive start, exclusive end. |

Different dimensions combine with AND; repeated values within a dimension combine
with OR. Deduplicate and sort repeated values for cursor fingerprints. Unknown
enum values and malformed timestamps are usage errors. Unknown syntactically valid
names/types produce empty results. `--debug` is shorthand for `--severity debug`;
reject an explicitly conflicting severity. The renderer must not independently
reinterpret filter semantics.

Entity filters exclude unscoped run-wide events; do not silently broaden the query.
Completion control and viewer notices are separate from filtered event output, so
an entity/severity filter cannot prevent a follower from exiting. Authorized remote
queries retain entity restrictions and mixed-entity redaction, including protection
against inferring restricted context through filters. MCP exposes bounded snapshots
and incremental reads through the contracts in section 10.

## 9. CLI and output contract

```text
audre run default
audre run default --debug
audre logs --run RUN_UUID --tail all --follow
audre logs --run RUN_UUID --tail 0 --follow
audre logs --run RUN_UUID --since 2026-11-29T10:00:00Z --follow
audre logs --since 2026-11-28T00:00:00Z --until 2026-11-29T00:00:00Z
audre logs --run RUN_UUID --entity apartments --severity warning --follow
audre logs --resume CURSOR --run RUN_UUID --follow
```

`logs` without `--follow` reads a finite snapshot. Default selection is the latest
50 matching events, displayed oldest first. `--tail N` selects the latest N matches
at the attachment boundary; `--tail all` selects all retained matches. `--tail 0`
starts after that boundary and emits no replay. The boundary is the committed
high-water position captured after registration, not a wall-clock timestamp.

`--since` without explicit tail starts from the requested time without an implicit
50-event truncation. `--until` alone selects all matches before the bound. Explicit
tail may narrow a finite time-window query. `--follow --until` is a usage error;
bounded historical inspection and indefinite follow are separate modes.

`--resume` starts strictly after a stream cursor and is mutually exclusive with
`--tail`, snapshot `--cursor`, and raw `--after-event`. Repeat the same effective
filters used to create the cursor. `--after-event ID` is a trusted-local, exclusive
numeric start position, mutually exclusive with tail/cursor/resume. Validate it
against the high-water value. `--cursor` continues only a finite snapshot page and
cannot be combined with follow. `--limit` controls query batch size, not a total
cap that silently cuts off `--tail all` or follow.

A follower selecting one run drains through its terminal committed state and
exits automatically, even if the terminal event was not recorded or was filtered
out. Subscribe to state-change notifications for this purpose and inspect state
with the final event boundary in one snapshot. For an already terminal run, replay
the requested range then exit. A follower without a run filter continues until
interrupted. Reconcile abandoned runs using the existing ownership/recovery rules
on attachment and publisher-disconnect notifications; never fabricate success.

Foreground `run` registers its view before execution begins, prints the run ID
promptly after run creation, and drains committed events before the final summary.
It uses the same event reader, renderer and severity rules; an in-process notifier
may optimize wakeups only if it preserves the service's recovery guarantees.
Default progress goes to stderr and the final result to stdout. Keep interactive
login prompts usable by synchronizing console output around user input.

Human event lines contain timestamp, severity, available run/plan/step/site/entity
context, and message with a small set of useful counts/timings. DEBUG includes
event ID, operation and redacted technical details. Human console output must be
polished and easy to scan: use aligned severity labels, subdued timestamps/context,
clear message emphasis, and readable wrapping/indentation for debug details. Use
restrained semantic color (for example, yellow warnings, red errors, green successful
completion, and subdued debug metadata), without relying on color alone to communicate
meaning. Draw on well-designed modern CLIs rather than dumping Python representations
or dense unformatted JSON. Adapt to narrow terminals and concurrent-plan context;
avoid repeated banners, excessive decoration and per-event full-screen redraws.

Honor `NO_COLOR`, terminal capabilities and redirected streams. Preserve all useful
content in plain text, with no ANSI formatting when output is redirected. JSON
output must remain free of styling and terminal control sequences. `logs` event
output goes to stdout; viewer notices go to stderr. Background REPL batches include
their notices in cmd2's prompt-safe alert output so they receive the same prompt
coordination as the events.

The same renderer must work in direct CLI commands and the cmd2 REPL. Use cmd2's
supported output/prompt coordination facilities so asynchronous events do not
overwrite a prompt, partially typed input, completion display or interactive login
question. Respect cmd2's own redirection and styling policy as well as stream TTY
detection. Serialize terminal writes, and suspend or safely queue display during
exclusive prompts without blocking durable event recording. Do not introduce an
independent live display loop that competes with cmd2 for cursor control.

A small, maintained Python rendering library may be used if it materially improves
this presentation. Prefer reuse of cmd2's supported rendering facilities where
possible; verify compatibility with the installed cmd2 version before adding a
dependency. Keep presentation behind the renderer interface so event production,
storage and filtering remain independent of the styling library.

`run --json` keeps one final JSON result envelope on stdout with progress on stderr.
`logs --json` uses newline-delimited versioned records in both finite and follow
modes: `event` (stored event), `checkpoint` (resume cursor), `notice` (gap or recording
policy), and `end` (completion reason). Emit checkpoints after each drained batch,
including empty filtered batches that advance position, and on orderly exit; flush
output promptly. Human mode prints the final resume cursor on orderly exit and
transport failure. Machine errors use the same versioned stream framing if output
has started. Document this contract in CLI help and diagnostics documentation.

Ctrl+C on a direct/blocking attached viewer detaches only that viewer and returns 130. Ctrl+C on
foreground `run` requests run cancellation, persists its resulting state/events,
and returns the established cancellation code. Successful viewing returns 0 even
when the observed run failed; viewer errors return 1 and usage errors return 2.
Broken output pipes detach the viewer without cancelling collection. Foreground
rendering failure must not unwind the execution worker; continue durable recording
and report the display failure if an output channel remains available.

### 9.1 REPL streaming controls

Use the installed cmd2 public `add_alert()` API, which accepts Rich renderables,
prints above the active prompt, preserves typed input, and defers alerts during
commands or exclusive prompts. This supports a stable editable command line
without implementing a full-screen terminal UI or changing cmd2's input loop.

In an interactive TTY REPL, human-readable `logs ... --follow` starts one background
viewer and returns the prompt immediately. Show a short confirmation with the
selected run/filters and available controls. Keep at most one active REPL viewer:

```text
audre> logs --run RUN_UUID --tail all --follow
audre> logs refine --severity debug --site reddit
audre> logs refine --clear-filter site
audre> logs stop
audre> logs --run OTHER_RUN_UUID --tail 0 --follow
```

`logs stop` detaches the active viewer, discards its pending display work, and
reports its last resume cursor without cancelling the run. It succeeds harmlessly
if no viewer is active. `logs refine` modifies the current viewer's selection:
explicit severity and array filters replace those dimensions; omitted dimensions
remain unchanged. `--clear-filter` accepts repeatable names `entity`, `profile`,
`plan`, `step`, `site`, `operation`, `category`, and `outcome` to remove those
constraints. Reject setting and clearing the same dimension in one command.
Keep run/attempt identity and initial time/position selection fixed during refine;
use a new follow command to change those. Reject refine without an active viewer.

Refinement continues after the last completed scan/display boundary, re-evaluating
any unread backlog under the new filters. It does not replay previously scanned
history. Do not reuse an old filter-bound cursor with new filters: the trusted-local
controller carries its validated numeric scan position into a newly bound reader.
A new `logs ... --follow` replaces the active viewer using the new command's
requested starting position. Validate and prepare refinements/replacements before
switching; a rejected command leaves the active viewer intact.

Give the viewer a small controller owning its reader, cancellation, configuration
and generation. Keep at most one bounded display batch queued with cmd2; wait for
that batch to render before reading more. Remaining backlog stays in the database,
including while another command/login prompt is active. Invalidate stale queued
renderables on stop/refine/replace; they must not print after the switch. Use public
cmd2 alerts through a single replaceable slot, so repeated switches while the
prompt is paused cannot accumulate stale queued batches. Use public
cmd2 hooks and APIs, never manipulate its private alert queue or prompt state.
Stop the viewer and close its resources on REPL exit, terminal run completion or
transport failure. Ordinary prompt Ctrl+C retains cmd2's editing behavior; use
`logs stop` to detach the background viewer.

Direct invocations, script/non-TTY execution and `logs --json --follow` use the
blocking viewer and Ctrl+C behavior. Reject `logs stop`/`logs refine` outside the
interactive REPL. A machine-output command must not receive asynchronous human log
lines in its output; cmd2's prompt-only alert delivery enforces that separation.

## 10. MCP event and status contracts

Keep the read-only `events` and `status` tool names. Implement their typed schemas
and descriptions in the MCP server, backed by the shared diagnostic query service
and `AuthorizedObservation`. Clients discover the expanded contracts through tool
discovery; no custom client, new event store or separate filtering implementation
is required. `records` and `schemas` remain outside this change.

### 10.1 Bounded `events` queries

Define a typed event-query model with these inputs:

- Singular `run_id` and `attempt_id`; arrays `entities`, `profiles`, `plans`,
  `steps`, `sites`, `operations`, `categories`, and `outcomes`.
- `severity` (minimum threshold, default INFO), `since`, and `until`, with the
  same normalization and matching semantics as section 8. DEBUG requires an
  explicit threshold; it remains limited by the recording policy.
- `tail` (nonnegative integer or `"all"`), `page_size` (default 50, range 1–500),
  `cursor` (snapshot continuation), and `resume` (incremental continuation).

Use the CLI's initial selection defaults: latest 50 matches without a time bound,
all matches in a supplied time range unless explicitly narrowed by tail. `tail: 0`
returns an empty page and a resume position at the current committed boundary.
`tail: "all"` selects all retained matches but still returns only one bounded page
per call. Return oldest-first within the selected range. A finite tail's selected
range and horizon must remain stable across snapshot pages.

`cursor` and `resume` are mutually exclusive and cannot be combined with explicit
tail selection. Repeat the same normalized filters on continuation; page size may
change. A snapshot cursor retains its horizon and initial selection without the
client repeating tail. A resume cursor reads strictly after its position through
a newly captured committed horizon. If that interval spans pages, finish it with
snapshot continuation before advancing to the next resume cursor. An `until`
bound remains part of the query on every request. Do not expose raw global numeric
start positions as an MCP continuation mechanism.

Return one structured result with `schema_version`, `events`, `next_cursor`,
`resume_cursor`, and `notices`. Each event is the authorized/redacted projection
of the canonical event contract, not a formatted console line. `next_cursor` is
non-null while the selected snapshot has unread pages; `resume_cursor` is non-null
once that snapshot is drained, including an empty result. Thus an empty result can
advance the scan position without revealing skipped events. Notices have stable
codes and safe structured details for recording limitations and retention gaps.
Return no CLI NDJSON framing, global high-water fields or global match counts.

This supports client-requested catch-up and later “events since this position”
calls. Each request returns available data promptly without starting a subscription
or requiring the notification service. No `follow` or `wait` input is included.
A future bounded-wait capability would require an explicit contract and use the
same notification service, cancellation and fresh authorization; it is deferred.

### 10.2 Concise `status` and authorization

Give `status` a separate typed query model for run/attempt identity, entity,
profile, plan, site and outcome filters, plus `page_size` (default 50, range 1–500)
as a limit on returned run summaries. Optional `since`/`until` apply to the run's
start time, inclusive/exclusive respectively; describe that explicitly in the
schema. Use the same scalar/array naming and AND/OR rules as `events`. Outcome filters select the
current authorized execution outcome, not a historical event outcome. Event-only
fields such as operation, severity and tail belong to `events` and are rejected
by `status` rather than silently ignored. Preserve concise run/attempt summaries,
retry information and scoped warning/error counts. Counts describe authorized
retained evidence; never present them as complete when recording or retention
omits evidence. Include scoped `notices` on summaries when recording or retention
limits their evidence. Event filtering must not redefine execution success or failure.

When an attempt spans entities outside the caller's scope, hide its shared plan
metadata and return an `unknown` current outcome rather than substituting an old
event outcome. Site selection uses authorized retained site evidence. Remote run
outcomes remain `scoped`; authorized attempt summaries supply the available current
state independently of whether lifecycle events were recorded.

Recheck user state and entity permissions on every call, including every page and
resume request. Deny explicitly unauthorized entities; exclude unscoped events
and protect mixed-entity payloads. Apply equivalent restrictions to notices,
recording-policy metadata, status counts and query errors. Inaccessible run/attempt
IDs must not become an existence oracle through validation errors. Expose a run's
recording policy only when authorized execution evidence permits it, without
revealing unrelated run configuration or entity names.

Bind MCP cursors to the authenticated principal, current effective scope, filters
and database generation. Use opaque authenticated tokens (encrypted payloads or
server-held mappings), not plain encoded global positions. Reject altered,
cross-principal, revoked-scope or reset-generation tokens with safe tool errors;
cursors never bypass current authorization. Deliberately configured trusted-local
no-auth MCP mode retains its local access boundary, using the same query semantics.

Publish field descriptions, defaults, exclusivity rules, response schemas and short
examples in tool discovery and `docs/mcp.md`. Include examples for filtered
history, latest-N, page continuation, new-only cursor initialization, and incremental
catch-up. Keep all tool annotations read-only and test discovery over the actual
MCP transport as well as query-service unit tests.

## 11. Required instrumentation

Document a stable event catalog with severity, context and detail schema. At minimum:

| Area | INFO / WARNING / ERROR | DEBUG |
| --- | --- | --- |
| Execution | Run/attempt/step start and completion; cancellation; final outcome. | Effective safe settings and iteration decisions. |
| Collection | Target/pass start and finish; meaningful collected-count progress. | Page loads, pagination/cursor decisions, expansion and traversal checks. |
| Recovery | Retry scheduling, backoff, authentication intervention, cooldown/resume. | Retry eligibility and recovery decisions. |
| Browser | Important navigation failures and recoveries. | Sanitized navigation/response metadata and pacing waits. |
| Models | Request start/completion, failure and useful duration/token counts. | Provider/model selection and request metadata, without prompt/result bodies. |
| Publication | Publication start/completion; new/updated/unchanged counts. | Validation, staging and checkpoint decisions. |

Use `run.started`, `run.completed`, `attempt.started`, `attempt.completed`,
`step.started`, `step.completed`, `step.skipped`, `collection.progress`,
`retry.scheduled`, `rate_limit.wait`, `rate_limit.resume`, `model.started`,
`model.completed`, `publication.started`, and `publication.completed` as the core
operation vocabulary. Add precise catalog entries for other operations. Preserve
authentication interruptions as WARNING and exhausted failures as ERROR.

Aggregate collection INFO progress per active target/pass: emit on changed counts
at most once every five seconds, plus an unconditional final count at completion.
Use a monotonic clock for throttling and check during work; do not create a timer
that emits fake progress. DEBUG retains individual meaningful operations. Collection
counts are observed counts; publication counts are committed counts. A quiet wait
must have an explanatory start event with reason and known retry/resume time.

## 12. Repository integration map

| Area | Files to inspect and extend |
| --- | --- |
| Contracts and settings | `src/audre/domain/contracts.py`, `domain/queries.py`, `config/settings.py`, `config/templates/application.toml` |
| Storage ordering and schema | `src/audre/storage/database.py`, `tables.py`, `cursors.py`, `locks.py`, `migrations/versions/` |
| Events and lifecycle | `src/audre/diagnostics/events.py`, `redaction.py`, `queries.py`, `service.py` |
| Reader, notification service and rendering | New focused modules under `diagnostics/`; presentation in `cli/presentation.py` |
| CLI | `src/audre/cli/options.py`, `parsers.py`, `shell.py`, `main.py` |
| Execution instrumentation | `src/audre/plans/runner.py`, `pipeline.py`, browser/site/model operations, storage publication and recovery paths |
| MCP contracts and authorized observation | `src/audre/mcp/observations.py`, `mcp/transport.py`, `users/observation.py`, `domain/queries.py`, and shared diagnostic readers |
| User documentation | `README.md`, `docs/diagnostics.md`, `docs/configuration.md`, `docs/queries.md`, `docs/runs.md`, `docs/mcp.md` |

Use packaged Alembic migrations with explicit schema definitions. This is a
greenfield design: align code, help, tests and documentation with this contract;
no compatibility aliases are required except the explicitly specified `warn` alias.

## 13. Acceptance and verification

Completion requires focused automated evidence for all of the following:

- DEBUG recording default and lower recording thresholds; independent display
  filters; final states available even when lifecycle events are filtered out.
- Correct automatic context in parallel plans without leakage, and no duplicate
  events from Python logging bridges.
- Secret redaction in all event fields, exceptions, human/JSON output and export;
  authorization and mixed-entity restrictions preserved.
- SQLite transaction rollback, multi-event commits, concurrent processes, monotonic
  committed boundaries, database reset and deletion of all retained events.
- Historical-only, history-plus-live, new-only, finite-tail, since/until and resume
  semantics; no gaps at subscription, snapshot, catch-up or atomic wait boundaries.
- Multiple viewers each receive the full matching stream; filtered empty batches
  advance; duplicate wakeups do not duplicate displayed events.
- Publisher death before commit, after commit before notification, and after send
  before acknowledgment; broker death/restart with overlapping pending writes;
  hung publisher deadlines; bounded reconnection and clear failure reporting.
- Slow viewers and broken sockets never create unbounded queues or stall collection;
  cursor recovery works and retention gaps are visible.
- Run completion/cancellation/recovery wakes viewers even without a matching event;
  viewer Ctrl+C and broken pipes cannot cancel an attached run.
- An idle healthy follower makes zero periodic database discovery queries. An
  available backlog drains without timer delays; healthy local notifications are
  normally displayed within one second in a controlled integration test.
- JSON framing, stdout/stderr separation, prompt coordination, terminal exits and
  CLI argument validation match section 9.
- Human output is readable and consistently styled in direct commands and cmd2;
  verify severity/color cues, narrow-terminal wrapping, concurrent output, prompt
  and partially typed input preservation, login questions, `NO_COLOR`, cmd2
  redirection, non-TTY plain text and styling-free JSON. Use captured-output tests
  plus a pseudo-terminal integration check for behavior that requires a real TTY.
- REPL background following preserves a usable prompt and partial input; stop,
  filter refinement and replacement have the specified boundaries, rejected changes
  retain the active view, stale queued output is suppressed, prompt pauses keep
  memory bounded, and REPL exit closes the viewer without cancelling collection.
- MCP tool discovery exposes the typed contracts in section 10; bounded event
  requests support filter parity, latest-N, history paging, empty/new-only cursors
  and incremental catch-up without a notification service or blocking wait.
- MCP status retains accurate scoped execution summaries; revoked permissions,
  mixed-entity events, notices, deletion evidence, counts, inaccessible identifiers
  and tampered/cross-user cursors cannot disclose unauthorized information.

Use synthetic events, fake clocks and deterministic synchronization barriers for
race tests, plus real subprocess/socket integration tests on temporary SQLite
installations. No live websites or model credentials are required. Run only focused
tests unless the breadth of the implementation justifies the full suite. Follow
repository Python environment rules and applicable coding skills. Leave all file
changes unstaged for developer review.
