# Profile runs and publication

Foreground `audre run` prints its ID promptly and streams concise INFO progress to
stderr. Add `--debug` for detailed operations. The final result goes to stdout,
including one envelope with `--json`. Collection continues if its renderer fails.
Another terminal can use `audre logs --run RUN_UUID --tail all --follow` for replay
and live activity, or `--tail 0 --follow` for new events only. The same command in
the interactive REPL keeps an editable prompt; `logs refine` changes filters and
`logs stop` detaches. Detaching a viewer never cancels collection. See
[diagnostics](diagnostics.md) for continuation and output contracts.

`RunService.validate(profile)` resolves only the profile's selected plans,
entities, explicit registrations and required model capabilities. Selected empty
target lists, missing references, invalid site URLs, conflicting published schema
versions and incompatible final contracts fail before browsers open. Unselected
starter plans and unset MCP configuration do not block a collection. A Python
step that dynamically calls a model validates that call at its service boundary.

`RunService.run(profile)` immediately acquires the resolved profile file's lease,
then validates and creates new run/attempt IDs. Sequential plans follow configured
order. Parallel plans must have disjoint declared site sets. Each worker creates
and closes its own browser contexts; it receives no shared ORM session. Pacing,
visibility and execution mode remain independent invocation settings.

Tracking reads close before collection starts. Each replay gets a new private
temporary directory and fresh step outputs. The configured last step supplies
`CollectedRecords`; a skipped final step can produce an empty publication only
when no required collection or retained receipt is omitted.
Intermediate collection results are never implicitly combined. Plans declaring
entities must finish with that contract. Steps have no publisher capability.

Browser and temporary-resource cleanup must succeed before publication. The
publisher locks all declared entities, reconciles against current committed data,
and commits records, identity observations, revisions, target aliases and feed
checkpoints in one
transaction. Failure, cancellation or login deferral discards the plan's results;
other plans retain their successful commits. SQLite write transactions acquire
the write reservation at entry so parallel short audit writes cannot deadlock
while upgrading read snapshots. Read transactions remain separate snapshots.

## Tracking and target resolution

`CollectedRecords.targets` records each requested target's observed canonical
identity. Aliases require supporting records or validated empty-target completion
evidence. This lets
named Facebook groups retain incremental tracking after resolving to numeric
URLs. Aliases share the collection's transaction and publication provenance;
they never record traversal position or incomplete results.

A new invocation snapshots independently committed feed tracking by entity, site,
canonical target and feed. Reddit has post and comment checkpoints; Facebook has
a post checkpoint. The fixed UTC run boundary and configured overlap/backstop
define each feed's source interval. History records can supply ancestors but
cannot establish successful feed coverage or seed a checkpoint.

Both mandatory passes produce validated completion receipts. The publisher checks
their scope, boundaries and supporting staged records before atomically committing
all target proposals. Context-only records never advance a feed timestamp. A
verified empty completion retains the newest timestamp while advancing completion
provenance; a failed plan advances neither. Reconciliation never moves tracking
backward or lets a stale attempt replace newer completion provenance. These are
source-coverage checkpoints, not resumable execution positions. See
[collection.md](collection.md) for source-specific limits.

## Retry, login and cancellation

Registration declares `retry_safe` for both steps and tools. It defaults to false.
Built-in collection operations are read-only and explicitly safe to repeat. AI
replay also requires every supplied tool to be safe. A transient failure replays
such a plan from its beginning, without reusing intermediate outputs. Paid model
calls may repeat. Unknown exceptions are hard failures, and SDK retries remain
disabled so retry ownership is centralized.

The `[execution]` application settings are:

| Setting | Default |
| --- | --- |
| `max_workers` | 4 |
| `max_attempts` | 3, including the initial execution |
| `initial_backoff_seconds` | 2 |
| `max_backoff_seconds` | 60 |
| `max_retry_wait_seconds` | 300 total across transient waits |
| `jitter_fraction` | 0.2 |
| `max_auth_recoveries` | 2 per plan attempt |

For ordinary transient errors, backoff grows exponentially with bounded jitter. A server's retry delay is a
minimum; if it exceeds the remaining wait budget, the plan fails exhausted
without retrying early. Retry events include the number and next eligible time.
Cancellation interrupts retry waits and is checked between meaningful operations,
before publication and during native browser login. In-flight browser/model
requests retain their configured finite timeouts.

Browser HTTP 429 uses `[rate_limits]`, independently of these attempt/wait limits.
The attempt remains in a visible retrying state while its site's browser traffic
is paused. A durable site lease and cooldown prevent another collection process
sharing the state directory from immediately retrying. After the wait, the same
attempt resumes a verified read unit, retaining completed discussions, passes and
the unread Reddit comment queue. Throttling does not restart the whole pipeline
or consume ordinary retry attempts. It continues until recovery or cancellation.
The fixed source window remains unchanged, and records/checkpoints remain
unpublished until the complete plan succeeds. Trusted cooldown time, starting
when the response is observed, is excluded from active target deadlines. See
[configuration.md](configuration.md) for defaults, server timing and scope.

Authentication first records a warning and awaiting-login state. Available
credentials are submitted at most once per owned site session. Unattended work
then defers immediately if authentication remains unverified. Interactive work
can open standalone Camoufox, wait for private login and verify saved state
headlessly after the window closes. Human assistance is serialized across
parallel workers; unrelated collection continues. The original warning remains
in history after recovery. A recovered safe plan replays with fresh temporary
state. An unsafe plan cannot silently repeat external actions.

## Crash recovery and evidence

Only after obtaining a profile's exclusive lease does the runner reconcile its
nonterminal local-host audit history. A matching durable publication proves that
an attempt committed; otherwise the attempt is interrupted. The old run is
closed as interrupted, and the new invocation starts from the beginning with new
IDs. No step or conversation is reconstructed. Browser profiles and committed
records are retained; abandoned temporary directories are removed only after
their kernel owner leases are available.

Events persist independently of collection. Failures retain normalized categories,
exception types and traceback locations without local variables, raw source
values or provider response bodies. Model prompts and intermediate outputs are
not persistent execution state.

Runner integration tests cover real SQLite transactions and ownership, sequential
ordering, parallel worker isolation, independent rollback, retry/exhaustion,
unsafe-operation refusal, cancellation, credential-attempt limits, verified and
unverified recovery, target aliases, closed tracking reads and crash reconciliation.
Generated starter TOML also runs twice through real headless Camoufox against
controlled Facebook/Reddit pages, preserving nested parents and deduplicating the
second run. Actual authenticated evidence and developer source-content comparisons
are recorded separately in the [retrieval checklist](../data-retrieval-implementation-checklist.md).
