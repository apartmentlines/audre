# Supervise profiles with automatic repair

From the AUDRE checkout in its editable Python environment:

```sh
audre-supervise PROFILE_A PROFILE_B
```

Replace the profile names with configured AUDRE profiles. Configure the
`audre-repair` Codex CLI profile and authenticate Codex before starting; select
another profile with `--codex-profile NAME`. That Codex profile must permit
unattended source/test edits, focused tests, and isolated browser probes using
the installation's saved sessions. The supervisor uses its configured model and
permissions; it does not bypass approval or sandbox settings. Save the website
[logins](runs.md#save-a-website-login) first.

Profiles run concurrently. Within each profile, plans and their targets run in
configured order, one target at a time. Duplicate profiles are rejected; choose
profiles that can run concurrently. Each plan must have configured targets.
Use `--config-dir /path/to/config` for another installation. Full options and
defaults are in `audre-supervise --help`. The equivalent module command is
`python -m audre.supervisor`.

For cron, set the job's `PATH` explicitly to include the editable Python
environment's `bin` directory, the directory containing `codex`, and its runtime
(`node` for npm installations). Pass `--repository /path/to/audre` with the
checkout's absolute path. Verify `codex --version` with that same `PATH`;
supervision checks CLI startup before collection, but this does not verify Codex
authentication or profile permissions.

Starting this command authorizes bounded Codex diagnosis and code repair after
target failure. A target advances only after its process and recorded outcome
succeed and publication checks pass. These checks compare record totals and a
small sample; they are not an independent audit of website completeness.

## Failure and repair

The supervisor retains failed-run diagnostics and asks Codex for one of three
validated results: `fixed`, `healthy`, or `failed`. A tested fix triggers a target
rerun. Verified parser/login health triggers a delayed retry. A blocker, malformed
response, Codex failure, timeout, or exhausted execution budget stops the remaining
targets of that plan. Later plans and other profiles continue. AUDRE's own retry
policy and persistent site cooldowns remain in effect.

Only one repair edits the checkout at a time. Repairs prevent new target starts;
already-running targets continue. Successful fixes remain unstaged. Unsuccessful
repair edits are retained in the execution directory and restored to the
pre-repair working files, preserving existing developer edits and the Git index.
Avoid editing the checkout while a repair is active: concurrent edits cannot be
distinguished from repair edits. If workspace restoration fails or Git staging or
history changes during repair, supervision stops for manual reconciliation.

## Observe, stop, and resume

The command prints its execution directory at startup. It contains `supervisor.log`,
`state.json`, and per-attempt collection, verification, diagnostic, and Codex
evidence. Keep it private; diagnostics can contain source content. Progress shows
the active plan/target, completed count, elapsed time, and recorded retry deadlines.
The command exits nonzero if any plan failed or execution was interrupted.

Ctrl-C stops new launches and requests cleanup of owned collectors and Codex
processes. Resume an interrupted execution using the printed directory:

```sh
audre-supervise --resume /path/to/execution-directory
```

Resume uses saved settings and retry counts. It rejects changed profile/plan
configuration, refuses potentially live owners, and reconciles recorded run IDs
before launching anything. Verified targets are not collected again. An
interrupted repair is restored and its plan is stopped. Terminally failed plans
remain failed on resume; after resolving their blocker, start a new execution.
Only one supervisor may use a checkout at a time. Do not independently launch
targets or repair agents for profiles already owned by the supervisor.
