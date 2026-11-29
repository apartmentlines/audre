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

`status` and `logs` accept run, entity, profile, plan, site, severity, category,
outcome and timezone-aware ISO timestamp filters. Repeat `--entity` to select
several entities. Time windows include `--since` and exclude `--until`.
`--limit` defaults to 50 and permits 1–500. For events, use the returned cursor
with identical filters for the next snapshot page, or `--after-event` for later
polling. Run IDs refer to profile invocations, not plan-attempt IDs.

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

Age-based cleanup runs after collection and before local status/log reads.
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

## Output and exit status

`--json` returns one envelope with `schema_version`, `status`, and `data`.
Help remains text. Diagnostics and user listings provide structured values;
errors use a safe `data.message`. Exit codes distinguish:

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
