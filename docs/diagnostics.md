# Troubleshoot AUDRE

## Start with the affected run

```sh
audre status
audre status --limit 50
```

Status defaults to the 10 newest runs. Long terminal output from status and
records opens a pager: Space advances, `q` exits. Use `--no-pager` to print directly.

Replace `RUN_ID` below with an ID from the output:

```sh
audre status --run RUN_ID
audre logs --run RUN_ID --severity warning
audre logs --run RUN_ID --severity debug --tail all
```

Detailed status shows outcomes, publication counts, retries, and recent activity
for each plan and target. Plan counts already include their targets; do not add
both totals together. An old error can remain visible after recovery; use the
current outcome to judge whether execution is still failing.

Copy the failing target's attempt ID from status and pass it as
`--attempt ATTEMPT_ID` to either command. In logs, a plan attempt ID selects only
the plan's own events; use `--run RUN_ID` with `--plan PLAN_NAME` to include its targets.
Replace `PLAN_NAME` with the plan name shown in status.

After fixing a failure, [rerun only the affected target](runs.md#run-selected-plans-or-targets).

| Symptom | Next action |
| --- | --- |
| Validation rejects empty targets | Configure targets for every selected plan, or remove the unused plan from the profile |
| Configuration cannot load | Use `audre edit` on the reported file; editing works even when TOML is invalid |
| Database needs initialization or upgrade | Run `audre init` with the same installation paths |
| Login is deferred or unverified | Run `audre login PROFILE SITE` in a terminal with a graphical display, then rerun collection |
| Profile or browser is busy | Wait for its active owner to finish; check for another run or login window |
| Run is retrying after throttling | Check the next eligible time in status/logs and allow the site cooldown to finish |
| Collection is incomplete or times out | Inspect the failing target/pass; check account access and source availability, then review the [window and deadline](collection.md) |
| Collection produced no visible records | Check the selected installation and [compare records with target outcomes](collection.md#inspect-published-records) |
| Web or MCP startup fails | Check the configured address and port; see [web](web.md) or [MCP](mcp.md) setup |

## Follow and filter logs

In a second terminal, show retained history and continue with new events:

```sh
audre logs --run RUN_ID --tail all --follow
```

Use `--tail 0 --follow` for new events only. Without a tail or time filter, logs
show the latest 50 matches, oldest first. `--tail N` selects the latest N.
A run-specific follow ends when the run's final state is drained. Ctrl-C detaches
the viewer and leaves collection running. Live following requires Unix and a local
SQLite database; historical queries remain available without live following.

```sh
audre logs --site reddit --severity debug --tail 100
audre logs --since 2026-11-28T00:00:00Z --until 2026-11-29T00:00:00Z
audre logs --operation rate_limit.wait --tail all
```

Replace the sample dates with your desired interval. Time filters include `since`
and exclude `until`. Severity is a minimum. Repeat a filter for alternatives;
combine different filters to narrow results. `audre help logs` lists all filters.
`--limit` controls batch size, not the total retained history selected.

In the interactive shell, following leaves the prompt usable:

```text
logs --run RUN_ID --tail all --follow
logs refine --severity debug --site reddit
logs refine --clear-filter site
logs stop
```

Refinement applies to subsequent output. Start another follow to change the run
or replay older history. Human log output and `logs stop` report a numeric
`--after-event` position. To continue later, replace `EVENT_ID` with that number
and repeat the same filters and installation:

```sh
audre logs --run RUN_ID --severity debug --after-event EVENT_ID --follow
```

Omit `--follow` to read the available events and exit.

## Inspect page-load failures

Replace `RUN_ID` with the affected run:

```sh
audre logs --run RUN_ID --operation browser.failure --tail all --json
audre logs --run RUN_ID --operation browser.response.failed --tail all --json
```

`browser.failure` captures JavaScript errors, failed requests, and outstanding
requests with their ages. `browser.response.failed` identifies failures reading
source responses, such as HTTP errors or interrupted downloads. Both are included
in diagnostic exports without enabling screenshots or traces. Keep `record_level`
at `warning`, `info`, or `debug` to retain them.

Outstanding requests may be normal background activity; compare them with the
errors before identifying a cause. Nonzero `dropped_errors`, `dropped_requests`,
or `capture_errors` indicate incomplete evidence.

Use `page_health` in `browser.failure` to check whether the page had text or visible
application elements. An unavailable snapshot does not prove the page was blank.

Check `collection.read.retry` for read recovery, including browser restarts, and
`retry.scheduled` for target replays; see [retry limits](runs.md#retries-and-rate-limits).

## Export evidence

```sh
audre diagnostics export RUN_ID
```

The command prints the path to a local ZIP containing summaries, redacted logs,
settings, version information, and available evidence. Missing or expired evidence
is identified. Export does not send the bundle to a model or external service.
Browser profiles, `.env` files, cookies, and credentials are excluded.

## Configure recording and retention

Edit the existing `[diagnostics]` table in `audre.toml`:

```toml
[diagnostics]
record_level = "debug"
event_retention_days = 30
artifact_retention_days = 7
delete_events = true
delete_artifacts = true
screenshots = false
snapshots = false
traces = false
```

`record_level` chooses what is stored: `debug`, `info`, `warning`, or `error`.
Viewing with `--debug` or `--severity debug` cannot recover detail that was never
recorded. Retention days must be positive; set the corresponding `delete_*` flag
to false to keep events or artifacts indefinitely. Cleanup leaves collected
records, configuration, and browser sessions intact.

Enable screenshots, text snapshots, or action traces before reproducing an issue
that needs browser evidence. Capture occurs at the end of an attempt and may be
unavailable for pages already closed. Screenshots and snapshots can contain source
content; retain and share bundles accordingly. Action traces are AUDRE operation
summaries, not Playwright trace archives.

## Use command output in automation

Most commands support `--json` with a single result envelope. Run progress goes
to stderr. `logs --json` emits NDJSON with `event`, `checkpoint`, `notice`, `error`,
and `end` records; checkpoints carry resume cursors. A successful log query
returns zero even if the run being inspected failed.

| Exit code | Meaning |
| --- | --- |
| 0 | Success or help |
| 1 | Runtime failure or interrupted execution |
| 2 | Invalid configuration/usage or required interaction unavailable |
| 3 | Login deferred or saved login unverified |
| 4 | Profile or browser ownership unavailable |
| 130 | Cancellation or declined deletion |

For mixed run outcomes, an actual failure takes precedence over cancellation or
deferral. Inspect individual plan outcomes when deciding what to rerun.
