# Event catalog and integration boundaries

All operations emit structured events through the diagnostic event store. Context
is bound explicitly at run, attempt, step, and site/entity boundaries. Entity
scope reflects the operation's actual authority. Severity selects visibility;
operation names are stable machine-readable identifiers.

`[diagnostics] record_level = "debug"` records DEBUG and higher severities by
default. Set it to `info`, `warning` (or `warn`), or `error` to record fewer events.
This setting applies to new publisher invocations and is independent of console
verbosity. Raising viewing verbosity cannot recover events that were not recorded.

## Restoring a database

Stop all AUDRE clients and the local notification service before restoring a
SQLite backup. After opening the restored database through `Database`, call
`EventStream.rotate(database)` from `audre.diagnostics.stream` before restarting
clients. This maintenance API assigns a new generation and cursor key without
changing retained events or the committed high-water position. Previously issued
cursors must be rejected after a restore, even when the restored filename is the
same. Creating a fresh database through packaged migrations assigns a generation
automatically. Do not manually reset the event sequence or stream high-water value.

## Operation details

| Operation | Severity | Context and safe details |
| --- | --- | --- |
| `run.started` | INFO | Run, profile; effective recording level |
| `run.configuration` | DEBUG | Run; safe effective execution settings and versions |
| `run.completed` | INFO or ERROR | Run; outcome, attempt count, duration |
| `attempt.started` | INFO | Run, attempt, plan, entities |
| `attempt.completed` | INFO or ERROR | Attempt; outcome and publication counts |
| `step.started` | INFO | Step; iteration |
| `step.completed` | INFO | Step; iteration and duration |
| `step.skipped` | INFO | Step; condition did not match |
| `collection.target.started` | INFO | Site, entities; safe target identifier |
| `collection.target.completed` | INFO | Site, entities; observed counts |
| `collection.pass.started` | INFO | Site, entities; pass name |
| `collection.pass.completed` | INFO | Site, entities; pass name and observed counts |
| `collection.progress` | INFO | Target/pass; changed observed counts, at most once per five seconds and on completion |
| `collection.traversal` | DEBUG | Site, step; pagination, expansion and stopping decisions |
| `retry.scheduled` | WARNING | Attempt/site; category, retry number, next eligible time |
| `retry.checked` | DEBUG | Attempt/site; eligibility and bounded recovery decision |
| `login.required` | WARNING | Site; authentication category and awaiting-login outcome |
| `login.recovered` | INFO | Site; authentication restored |
| `rate_limit.wait` | WARNING | Site; delay, next eligible time, cooldown level |
| `rate_limit.resume` | INFO | Site; next eligible time and cooldown level |
| `browser.navigation` | DEBUG | Site; safe host and navigation phase |
| `browser.response` | DEBUG | Site; host, status, resource type, rate/count metadata |
| `browser.wait` | DEBUG | Site; reason and duration |
| `model.started` | INFO | Step; provider and model |
| `model.completed` | INFO or ERROR | Step; duration, token/tool counts and safe failure category |
| `model.selection` | DEBUG | Step; effective provider/model and safe request metadata |
| `publication.started` | INFO | Attempt, entities; observed staging count |
| `publication.completed` | INFO | Attempt, entities; committed publication ID and new/updated/unchanged counts |
| `publication.validation` | DEBUG | Attempt, entities; schema/checkpoint validation decisions |
| `collection.coverage.staged` | DEBUG | Site/entity/target/pass; proposed checkpoints and verified coverage awaiting commit |
| `collection.target.staged` | DEBUG | Site/entity/target; detailed counts and coverage metrics awaiting commit |
| `collection.coverage.gap` | WARNING | Site/entity/target/pass; excluded historical interval |
| `collection.individual.unavailable` | WARNING | Site/entity/target; source-confirmed exclusion, ID and reason |
| `collection.incomplete` | INFO/WARNING/ERROR | Site/entity/target/pass; cancellation, recoverable interruption or failure; no publication claim |
| `attempt.deferred`, `attempt.stopped` | WARNING, INFO/ERROR | Attempt; deferred login, cancellation or terminal failure |
| `attempt.restarted` | INFO | Attempt; restart after an eligible retry |
| `attempt.reconciled`, `run.reconciled` | INFO/WARNING/ERROR | Recovered ownership; permanent publication evidence determines the terminal outcome |
| `browser.pacing` | DEBUG | Effective pacing mode |
| `browser.evidence` | INFO/WARNING | Site; opt-in artifact references and availability |
| `login.started`, `login.verified`, `login.cancelled` | INFO | Standalone profile/site login lifecycle |
| `login.unverified` | WARNING | Saved session could not be verified |
| `login.credentials.unverified` | WARNING | Site; automated credential attempt could not establish verified login |
| `tool.completed` | INFO | Step; registered tool name, without inputs or output |
| `library.log` | Normalized logger severity | Selected application/library integration records with explicit bound context and central redaction |

Failures use ERROR when an operation cannot recover; authentication interruptions
remain WARNING. Cancellation events carry a cancelled outcome. Counts before
publication describe observations and must not be described as committed records.
Events never include raw source bodies, credentials, model prompts or results.
Progress uses a monotonic clock and work-driven checks, with at most one changed
INFO count per five seconds plus a final count for each completed pass. Counts are
cumulative observations for the target, labeled `count_scope: target_observed`;
the pass identifies the active traversal. Pagination and discussion expansion
decisions are DEBUG metadata and never contain continuation URLs or source cursors.

## Integration and verification map

`diagnostics/events.py` and `AuditLifecycle` own audit insertion; `plans/recovery.py`
reconciles abandoned ownership. `Database.transaction()` provides the commit and
rollback boundary. `diagnostics/service.py` owns retention and export. These paths
must all participate in committed stream tracking and notification.

`plans/context.py` supplies worker-owned step scope. `plans/runner.py` owns run and
attempt execution; `plans/pipeline.py` owns step iterations. Browser, site, model
and publication services emit through those scopes. `diagnostics/queries.py`
supplies shared reading for CLI and `users/observation.py`; `mcp/observations.py`
exposes bounded, freshly authorized requests.

Focused verification groups are event contracts/configuration; diagnostics/storage
transactions and retention; query/cursor authorization; notification subprocesses;
CLI and MCP transports; and runner/pipeline/recovery/publication instrumentation.
Use synthetic events and temporary SQLite installations for these groups.
