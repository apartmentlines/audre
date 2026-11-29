# Local diagnostics and account commands

Every operation uses the same cmd2/argparse command in direct and interactive
shell modes. Common directory, credential-file, JSON, noninteractive and debug
flags follow the command's arguments. Shell launch flags supply defaults;
individual command overrides do not persist.

```text
audre validate default
audre run default --non-interactive
audre status
audre logs --run RUN_UUID --severity warning
audre diagnostics export RUN_UUID
audre users list
```

Validation resolves selected configuration without browser actions or model
generation. A run returns its ID and every plan's outcome/publication counts.
`--headed`, `--pacing human|fast` and `--execution-mode sequential|parallel`
apply only to that invocation. A lack of terminal access disables human prompts
and interactive login recovery, even without `--non-interactive`.

`logs` accepts run/attempt identity, entity, profile, plan, step, site, operation,
severity, category, outcome and timezone-aware ISO timestamp filters. Repeat array
filters for alternatives; different filters combine with AND. Severity is a minimum:
`--severity info` includes warnings and errors; `warn` aliases `warning`. Operation
matching is exact. Time windows include `--since` and exclude `--until`.

`status` accepts run/attempt, entity/profile/plan/site/outcome and time filters.
Its time bounds apply to run start, and outcomes select current execution state.
Event-only filters belong to `logs`. Both commands accept `--limit` from 1–500
(default 50). For status this limits run summaries; for logs it controls each
read batch, and all selected pages are drained. Run IDs identify profile invocations.

Without an ID selector, `status` prints a concise run/plan overview. Selecting
`--run ID` or `--attempt ID` expands the view with run and attempt boundaries,
elapsed time, attempt IDs, entities, recorded retries, and the latest retained
activity and error. The latest error is historical evidence; it does not override
the current outcome. A lack of retained events is reported explicitly. Recording
and retention notices accompany counts in both overview and detailed views.
Copyable `audre logs` commands preserve explicit installation and env-file overrides.
Targeted JSON status includes `latest_event` and `latest_error` objects (or null)
for each returned run and attempt, using the same authorization projection as logs.

## History and live views

```text
audre run default --debug
audre logs --run RUN_UUID --tail all --follow
audre logs --run RUN_UUID --tail 0 --follow
audre logs --since 2026-11-28T00:00:00Z --until 2026-11-29T00:00:00Z
audre logs --run RUN_UUID --severity warning --resume CURSOR --follow
```

Foreground runs print their ID promptly and progress to stderr, then their final
result to stdout. INFO is the default display; `--debug` adds detailed operations.
Polished human output uses semantic colors and wrapped text, with plain output for
redirected streams, `NO_COLOR` or unsupported terminals. Colors supplement labels.

Without `--follow`, logs reads a fixed snapshot, defaulting to the latest 50 matches
oldest first. `--tail N` narrows that selection; `--tail all` reads all retained
matches; `--tail 0` starts at the current committed boundary. Supplying a time bound
without tail selects all matching history. Follow subscribes before taking history,
drains immediately, then blocks on local notifications without periodic database
queries. A run-specific follower exits after draining terminal state, even if its
terminal event was filtered out. Otherwise it continues until detached.

Saved resume cursors start strictly after the last completed scan. Repeat the same
filters; page size may change. `--cursor` continues a finite snapshot;
`--after-event ID` is an exclusive trusted-local numeric start. Tail, cursor, resume
and numeric starts are mutually exclusive; follow rejects until and snapshot cursor.
Unknown local run IDs cannot be followed. A viewer never cancels the selected run.

### Interactive REPL

Human `logs --follow` in an interactive terminal runs above cmd2's stable editable
prompt. It preserves partially typed commands and defers output during commands or
exclusive questions. One bounded replaceable alert slot holds pending display;
the remaining backlog stays in the database.

```text
audre> logs --run RUN_UUID --tail all --follow
audre> logs refine --severity debug --site reddit
audre> logs refine --clear-filter site
audre> logs stop
```

Refine changes only explicit array filters/severity and continues after the last
completed display/scan; it does not replay older history. Repeat `--clear-filter`
to clear dimensions. Run/attempt identity and starting selection require a new
follow command, which replaces the active viewer after validation. Rejected changes
leave it running. Stop reports a resumable cursor. Prompt Ctrl+C keeps cmd2's editing
behavior. Direct, scripted, non-TTY and JSON follows block; Ctrl+C detaches with 130.
REPL exit closes the viewer. Foreground run Ctrl+C requests execution cancellation.

### Recording and notification service

`[diagnostics] record_level = "debug"` records DEBUG and higher by default. Lower
it to `info`, `warning` or `error` to save less. This is independent of viewer filters;
missing detail cannot be recovered later. Run/attempt state persists even when its
event is suppressed. Recording and retention notices explain incomplete evidence.

Live monitoring requires a local SQLite file on Unix. A lazily started local broker
uses a mode-0600 Unix socket in a private per-user/database directory under the
system temporary directory. Symlink/path aliases resolve to the same database
identity. Subscribers have independent cursors; notifications contain no event
payload. Durable pending transaction leases close the commit/crash notification
window. Slow consumers cannot block producers or grow an event queue in memory.
The broker exits when idle; readers reconnect within bounded deadlines and drain
from their last scan. Unrecoverable errors report a resume cursor. Historical reads
and MCP requests do not require the broker. See [event maintenance](events.md) for
the required database-generation rotation after restoring a backup.

Status maintenance checks local nonterminal runs under their exact profile lease.
Live ownership is left untouched. Abandoned executions are reconciled against
permanent publication evidence, without starting or resuming work.

## Export and retention

An export creates a mode-0600 ZIP in the managed diagnostic artifact directory
and reports its absolute path. It contains a readable summary, structured run
and attempt summaries, redacted event pages, runtime/dependency versions,
non-secret configured settings, and an evidence manifest. Supported available
text snapshots and action traces are redacted again before inclusion; masked PNG
screenshots are included as captured. Missing, expired, active,
oversized or unsupported evidence is identified explicitly; previous exports
are not recursively embedded. Browser profiles, `.env` files, cookies and
credentials are never copied. Nothing is sent to a model or external service.
Capture is opt-in through `[diagnostics]`: `snapshots`, `screenshots`, and `traces`
default to false. At the end of each attempt, before closing its browsers, enabled
capture records the final owned page and/or action history. This is the page still
open at that boundary; a secondary discussion tab already closed by the collector
is not reconstructed. Capture failure records unavailable evidence without changing
the collection outcome.

Page capture requires a passive positive account marker on the expected origin;
login URLs and pages containing password inputs are excluded. Non-form site
extensions without such a marker report page capture as unavailable. Text snapshots
exclude forms, editable fields, scripts, hidden and embedded content and redact
known credentials and credential-shaped text. Screenshots capture the current
viewport with inputs, editable fields, embedded frames/media and known or
credential-shaped text masked. Screenshots still contain visible source content;
enable capture only when that content may be retained locally and exported.

Traces use the `audre.browser-actions.v1` JSON format: operation names, UTC
completion times, elapsed seconds and exception types. They contain no selectors,
entered values, URLs, JavaScript, cookies, headers or request/response bodies.
The last 1,000 actions are retained with an explicit dropped-action count. These
are AUDRE action traces, not Playwright trace archives. Snapshot traversal and
artifact/export sizes are bounded; oversized evidence is reported unavailable.
Artifacts use private mode-0600 files and participate in ordinary retention.

Versions and effective profile settings are captured in `run.configuration`
events when a run starts. `runtime.json` describes the export environment; older
run events retain the execution environment when still available. An active run
can change after the exported snapshot.

Age-based cleanup runs after collection and before local status reads. Historical
log queries do not perform maintenance or require a publisher connection.
`[diagnostics]` controls `event_retention_days` (30),
`artifact_retention_days` (7), `delete_events` (true), and
`delete_artifacts` (true) independently. Explicit export does not first delete
its requested run. Retention removes only registered managed artifact files and
expired diagnostic rows. Active artifacts and nonterminal runs are protected;
exports and cleanup share a file lease. Artifact tombstones let surviving events
report expiry. Browser state, configuration, records, revisions and permanent
publication/target provenance are outside diagnostic cleanup.

## Accounts and private input

`users add NAME` and `users passwd NAME` prompt twice with hidden input. With
redirected input, `--password-stdin` reads one line, preserving password characters
and spaces. Passwords are never accepted as arguments. Noninteractive enrollment
requires that flag and actual input; deletion requires `users delete NAME --yes`.
Interactive deletion names the account and requires an affirmative answer.

New users have no grants. `users grant NAME ENTITY` and
`users revoke NAME ENTITY` use stable configured entity names. `users list`
returns safe account views and grants. Commands involving users are excluded from
shell history, and rejected extra arguments are not echoed back. Completion
suggests current users and configured entities using the command's selected paths,
including entities that have never been collected. cmd2's documented
[dynamic completion interface](https://cmd2.readthedocs.io/en/stable/features/completion/)
is used for these choices.

Completion also covers login profiles/sites, plan/site/outcome filters, step and
operation filters, error categories, recent run/attempt IDs, and diagnostic exports.
IDs carry descriptive profile/plan, outcome, and start-time labels. Configuration
relationships and already-entered selection filters narrow suggestions. Observation
commands merge current configuration names with retained history, including names
whose configuration files no longer exist. Suggestions are bounded to 200 values;
event-derived choices inspect at most 500 recent matching event rows. These are
suggestions, not restrictions on which valid IDs or names can be entered.
Completion does not initialize databases, load dotenv credentials, run maintenance,
or contact collection sites. SQLite history reads use read-only connections with
short lock waits and a query deadline; unavailable history leaves configuration
suggestions usable. Directory flags complete directories; `--env-file` completes paths.

## Output and exit status

Most commands' `--json` returns one envelope with `schema_version`, `status`, and `data`.
Help remains text. Diagnostics and user listings provide structured values;
errors use a safe `data.message`. Exit codes distinguish:

`run --json` preserves that single stdout envelope and sends progress to stderr.
`logs --json` emits flushed NDJSON records, each with `schema_version: 1`, `type`
and `data`. Types are `event`, `checkpoint` (resume cursor after each batch, including
empty scans), `notice` (scoped evidence limitation), `error` (viewer failure), and
`end` (reason and last resume cursor). Normal end reasons are `snapshot_complete`,
`run_completed` or `detached`; errors use `viewer_error` or `transport_error`.
Validation errors before streaming use the ordinary command error envelope.
Human events go to stdout and notices/resume cursors to stderr; background REPL
notices share the prompt-safe alert batch. Viewing a failed run successfully still
returns 0. Broken pipes detach without cancelling collection; rendering failure
does not unwind a foreground execution.

| Code | Meaning |
| --- | --- |
| 0 | Success or help |
| 1 | Runtime failure or interrupted execution |
| 2 | Invalid configuration/usage or required interaction unavailable |
| 3 | Login deferred or saved login unverified |
| 4 | Profile or browser ownership unavailable |
| 130 | Cancellation or declined deletion |

A mixed run retains individual plan outcomes; an actual failure takes priority
over cancellation or deferral in the aggregate status. Unrelated successful
publications remain committed.
