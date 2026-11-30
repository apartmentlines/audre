# Run and schedule collection

## Save a website login

```sh
audre login default reddit
audre login default facebook
```

Run the command for each site selected by your profile. It requires a terminal
and graphical display. Complete login privately in the opened browser, including
any challenges, then close its window normally. AUDRE verifies the saved session
headlessly. An unverified result means collection cannot yet rely on that session;
repeat login and check that the account can access your targets.

Sessions belong to a profile and site. During interactive collection, AUDRE can
pause for manual login. Unattended runs try configured credentials when available,
then defer plans that still need assistance and continue other plans.

## Run a profile

```sh
audre validate default
audre run default
```

The run prints its ID, progress, and outcomes for each selected plan and target.
Use the run ID with [status and logs](diagnostics.md) to investigate failures
and check publication counts.

| One-run override | Effect |
| --- | --- |
| `audre run default --headed` | Show the collection browser |
| `audre run default --pacing fast` | Remove intentional pacing delays |
| `audre run default --execution-mode parallel` | Run plans concurrently when their sites do not overlap |
| `audre run default --env-file /path/to/account.env` | Select credentials for this invocation |
| `audre run default --non-interactive` | Defer work needing human assistance |

Overrides leave the profile file unchanged. A second run of the same profile is
declined while it is active. Targets execute in their configured order. Each
publishes after all required passes and its complete pipeline succeed. A failed
or deferred target publishes nothing, and remaining targets are still attempted.
Cancellation or a shared database or browser failure can stop further work.
Previously committed targets retain their results in every case. A plan succeeds
only when all its targets succeed.

## Run selected plans or targets

Use the same profile and saved login to rerun only the work you need:

```sh
audre run default --plan collect_reddit
audre run default --plan collect_facebook --plan collect_reddit
audre config plans collect_reddit
```

Copy a target exactly as shown in the [configuration view](configuration.md#inspect-configuration).
Replace `TARGET_URL` below with that value, including any trailing slash:

```sh
audre validate default --plan collect_reddit --target 'TARGET_URL'
audre run default --plan collect_reddit --target 'TARGET_URL'
```

Repeat `--target` for several targets. Without `--plan`, targets are matched across
the profile's plans. With both flags, only matching targets in the selected plans
run; plans with no matching targets are omitted. If a target occurs in several
selected plans, it runs in each. Each selected target restarts from the beginning.

## Schedule unattended runs

First complete a manual run with the intended profile and credentials. Find the
installed executable for your scheduler:

```sh
command -v audre
```

For example, this cron entry runs hourly. Replace the executable, configuration,
and output paths with absolute paths from your installation; ensure the log
directory exists:

```cron
0 * * * * /path/to/bin/audre run default --config-dir /path/to/config --non-interactive >> /path/to/job.log 2>&1
```

Run as the same OS user that owns the installation. Supply any environment
variables the job needs, or use `.env`. Scheduling more frequently than a run
can finish causes overlapping starts to be declined. Check `audre status` for
deferred logins and failures; a scheduler cannot complete browser challenges.

## Retries and rate limits

Transient failures while opening a Facebook feed or reading a discussion retry
without repeating completed discussions. At most two local retries are allowed
per read and six across a target's execution, including target restarts. These
retries consume the target's collection deadline.

Ordinary transient failures can retry the affected target from the beginning
when its steps are safe to repeat. Completed targets are not repeated by that
retry. Model calls for the retried target may be charged again. The `[execution]`
table in `audre.toml` controls:

| Setting | Default | Purpose |
| --- | --- | --- |
| `max_workers` | 4 | Maximum concurrent plan workers |
| `max_attempts` | 3 | Total executions per target, including the first |
| `initial_backoff_seconds` | 2 | Initial transient retry delay |
| `max_backoff_seconds` | 60 | Maximum calculated backoff |
| `max_retry_wait_seconds` | 300 | Total ordinary retry wait budget per target |
| `jitter_fraction` | 0.2 | Variation in calculated backoff |
| `max_auth_recoveries` | 2 | Login recovery limit per target attempt |

Site throttling uses a separate cooldown. The affected site's traffic pauses;
the same attempt resumes with completed work retained. Default waits escalate
from 15 to 30 to 60 minutes, with positive jitter. Longer server delays are
honored. Cooldown continues until recovery or cancellation and is excluded from
the active collection deadline.

Edit the existing defaults in `audre.toml`, or add a partial site override:

```toml
[rate_limits.defaults]
initial_cooldown_seconds = 900
multiplier = 2
max_cooldown_seconds = 3600
jitter_fraction = 0.1
server_margin_seconds = 30
recovery_successes = 5
recovery_window_seconds = 600

[rate_limits.sites.reddit]
initial_cooldown_seconds = 1800
```

The margin extends server-specified waits. Recovery resets escalation only after
the configured successful navigations span the recovery window. Workers sharing
the state directory share site cooldowns, which persist across restarts. Leave
that state intact so restarts respect the next permitted attempt.

## Stop or restart

Ctrl-C in the foreground run requests cancellation. An in-flight operation can
take until its timeout to stop. Ctrl-C in a separate log viewer only detaches
that viewer.

After a crash or cancelled run, invoke `audre run default` again. Saved sessions
and published results are retained; unfinished targets start over. The new run
visits every configured target unless you [select specific work](#run-selected-plans-or-targets), using
the [incremental collection window](collection.md#understand-repeat-runs).
Recollected records are deduplicated according to their entity definition.

## Use the interactive shell

```sh
audre
```

Omit the `audre` prefix inside the shell. Use `help`, `help run`, Tab completion,
and `exit`. Arrow keys recall commands; `history --clear` clears saved history.
`edit` opens configuration, and `set editor 'code --wait'` chooses a shell editor.
Use your OS shell for cron setup and general scripting.

## Use an agent

This repository includes two skills for agents with local shell access:

- [audre-operate](../.agents/skills/audre-operate/SKILL.md): validate and run
  collection, monitor progress, diagnose failures, and verify published records.
- [audre-repair](../.agents/skills/audre-repair/SKILL.md): investigate a code defect,
  reproduce it, apply a focused fix, and verify recovery.

Give the agent the configuration directory, profile, intended collection scope,
and whether code repair is part of the task. In a client that discovers repository
skills, invoke `$audre-operate` or `$audre-repair`. Repairs require access to the
source checkout and its Python environment. Interactive website login still needs
a human with a terminal and graphical display. The skills guide work within the
agent's session; use a scheduler for recurring collection.
