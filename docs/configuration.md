# Configuration contracts

Names use lowercase letters, digits, underscores and hyphens, beginning with a
letter (up to 100 characters). Profiles, plans and entities resolve to
`<config-dir>/<category>/<name>.toml`; path syntax and escaping symlinks are
rejected. Declared names must match filename stems. Unknown fields are rejected.
Errors identify the file and field without echoing invalid input values.

`PathResolver` first selects configuration from `--config-dir` or platformdirs.
For data/state/cache, precedence is an explicit invocation path, then
`[paths].data_dir/state_dir/cache_dir`, then platformdirs defaults. Saved paths
are absolute. Runtime resolution creates no files and never rewrites settings.
Initialization persists resolved paths and creates the setup.
`audre init` creates missing configuration files and applies pending database
migrations independently. Its output reports which files were created, the
database revisions before and after an upgrade, and each applied migration's
description. Existing configuration files are preserved. Repeating it with no
pending work reports “Nothing to do”; first-time setup guidance appears only
when the application configuration is newly created. JSON output includes
`database_update.previous_revisions`, `current_revisions`, and `migrations`.
The selected platformdirs release ignores relative/empty XDG values itself.
Native macOS/Windows path behavior is delegated to platformdirs; this development
environment has only verified Linux execution.

The application tables are `paths`, `database`, `browser`, `diagnostics`, `mcp`, `web`,
`models`, `execution`, and `rate_limits`.
`database.url` is optional; absent it, SQLite is derived from the current data
directory. URLs do not migrate data. Diagnostic fields are
`event_retention_days=30`, `artifact_retention_days=7`, `delete_events=true`,
`delete_artifacts=true`, and opt-in `screenshots`, `snapshots`, `traces` (false).
MCP defaults to `listen_address="127.0.0.1"`, `port=8000`, with no
`public_base_url`. Its required public-origin validation belongs to serving.

The local web reader uses these defaults when `[web]` is absent:

```toml
[web]
listen_address = "127.0.0.1"
port = 8001
page_size = 50
max_context_records = 2000
max_response_bytes = 4000000
```

Port accepts 1–65535, page size 1–200, context records 200–20000, and HTML
response bytes 65536–32000000. Context includes matching records and their
ancestors. `web serve` accepts only literal loopback IPv4/IPv6 listener
addresses, such as `127.0.0.1` or `::1`; that startup restriction does not affect
unrelated collection commands. Host/Origin validation restricts requests to the
configured local port and loopback aliases. Web access is unauthenticated and
covers all entities in the selected installation. No MCP public origin, OAuth
account, source credentials or model profile is required. Restart the listener
to apply configuration/adapter changes. See [the web guide](web.md).

`[browser].identity_mode = "host"` is the default and only supported identity
mode. Python detects the host OS and selects the matching Camoufox OS while
leaving canvas/WebGL masking automatic. Unsupported host operating systems are
rejected when opening a driven browser. This setting applies to collection and
saved-login verification; manual login uses the native browser directly.

Collection throttling uses a global `[rate_limits.defaults]` table and partial
`[rate_limits.sites.<site>]` overrides. Unspecified site fields inherit the global
policy. Normal interaction and review pacing remains independent of cooldown.

```toml
[rate_limits.defaults]
initial_cooldown_seconds = 900
multiplier = 2
max_cooldown_seconds = 3600
jitter_fraction = 0.1
server_margin_seconds = 30
recovery_successes = 5
recovery_window_seconds = 600

```

HTTP 429 pauses site traffic for 15, then 30, then 60 minutes on consecutive
recovery rounds, plus 0–10% positive jitter. The fallback cap does not shorten a
longer `Retry-After`. Reddit's exhausted `X-Ratelimit-Remaining` and delta-seconds
`X-Ratelimit-Reset` can also extend the wait, including on a successful response.
Server-derived timing receives the configured safety margin. Website quotas are
not assumed to equal the OAuth API limits.

Cooldown is independent of `[execution]` retry limits and does not consume the
target's active collection deadline. It continues until recovery or cancellation.
Escalation resets only after at least five successful navigations spanning ten
minutes since the first successful recovery navigation. One successful page
does not reset it. Settings are per site because plans and entities can share a
quota. No entity or plan override is needed.

Private operational state under `<state-dir>/rate-limits/` preserves the next
permitted attempt and escalation across restarts. Collection workers sharing that
directory serialize each site's browser ownership, even across profiles. Separate
installations and unrelated browsers cannot be coordinated by this mechanism.
Restarting retains cooldown but starts collection from committed feed tracking;
unfinished source content is not saved in the cooldown file. Do not delete that
state to force an earlier retry.

Global `models.provider` and `models.model` are absent until configured.
Each step inherits those fields separately and can override either, for Python
and AI steps alike. Merely selecting a provider does not require credentials.
Provider tables (`models.openai`, `models.anthropic`, `models.google`,
`models.openrouter`) accept a non-secret `base_url` and `timeout_seconds` (60).

Fixed credential names for generated documentation and runtime adapters:

| Component | Variables |
| --- | --- |
| Facebook | `AUDRE_FACEBOOK_USERNAME`, `AUDRE_FACEBOOK_PASSWORD` |
| Reddit | `AUDRE_REDDIT_USERNAME`, `AUDRE_REDDIT_PASSWORD` |
| OpenAI | `OPENAI_API_KEY` |
| Anthropic | `ANTHROPIC_API_KEY` |
| Google Gemini | `GOOGLE_API_KEY` |
| OpenRouter | `OPENROUTER_API_KEY` |

Each command reads only the optional `<config-dir>/.env`, or the explicit
`--env-file` replacing it. An explicit relative file resolves from invocation
cwd. Existing environment values win, including explicit empty strings.
Dotenv quoting is supported, variable interpolation is disabled, and file-loaded
values never enter `os.environ`. Profiles neither map variable names nor select
credential files. Missing optional credentials are checked only by consumers.

Profile defaults remain sequential, human-paced, headless. Invocation overrides
return a new effective profile; they never write the source TOML. Command flags
overlay shell launch defaults for that command only.

Entity definitions use `name`, `display_name`, optional `parent`, `schema_version`
(default `"1"`), `payload_schema` or a registered `schema_ref`, `identity`,
`field_descriptions`, `mappings`, `tracking_policy` (default `"update"`), and an
optional `base_url` and `presentation`. Payload schemas use JSON Schema 2020-12 and document-local
references; validation never retrieves remote schemas. Registered schema rules
remain explicit Python registrations.

Single-parent inheritance merges `field_descriptions` and `mappings` by name.
Other explicitly supplied values replace the inherited value; schema and identity
definitions replace in full. Omission inherits. `clear = ["base_url"]` removes an
inherited optional URL; `field_descriptions` and `mappings` may likewise be cleared
in full. Setting and clearing the same field is rejected. Required schema/identity
definitions cannot be cleared. Missing parents and cycles fail before execution.
An entity's namespace remains its own name regardless of inherited identity rules.

`presentation` binds operational display and analytics names independently of
collection ownership:

```toml
[presentation]
site = "facebook"
# adapter = "custom_facebook"
# analytics = "custom_metrics"
```

Omission inherits the parent's entire block. An explicit block replaces it in
full, including `{}`/an empty table; `clear = ["presentation"]` removes it.
Setting and clearing the block together is invalid. Names resolve through
explicit Python registrations, never module paths in TOML. Adapter selection
is entity override, then site default, then generic. Analytics selection is
independent: entity override, optional site default, then generic metadata.
Unknown configured names fail before listening; a supported registration with an
unsupported stored schema falls back per record. These operational bindings do
not enter immutable schema digests or require schema-version changes.

Packaged Facebook/Reddit entity templates bind `site = "facebook"` and
`site = "reddit"`. Initialization preserves existing entity files. Add the
matching `[presentation]` block to an installation's entity file to select that
formatter/provider. Stored-only entities remain available with generic display.

Identity definitions select either `fields = ["node_type", "id"]` (dotted fields are
supported) or a registered `rule`, with optional `include_target = true` when IDs
repeat across targets. Composite identities encode scalar types and component
boundaries as JSON, avoiding concatenation collisions. Include the record type in
the fields when a source reuses IDs across types.

Starter discussion entities distinguish stable `node_type` (`post` or `comment`)
from descriptive `kind` (`post`, `comment`, `reply`). Replies share the comment
namespace, so a source parent can be identified without guessing its nesting depth.

Creation validates the full payload without inserting schema defaults. Updates
merge with the current stored values before validating: omitted keys survive,
nonempty nested objects merge recursively, explicit empty objects clear that
object, and arrays/scalars/null replace their previous values. Clearing succeeds
only when the resulting payload satisfies the schema. No-op merged values do not
imply a content revision. The publication service compares these values under
entity write ownership.

Each stored record identifies its entity and schema version. A version's schema
and field meanings must be retained as an immutable snapshot by storage; a changed
definition requires a new version to preserve interpretation of older records.
Queries return these definitions once per relevant `(entity, schema_version)`.

Implemented commands include `init`, `edit`, `login`, `validate`, `run`, `status`, `logs`,
`diagnostics export`, `mcp serve`, `web serve`, and `users add/list/passwd/delete/grant/revoke`. They share
commands with the `audre` interactive shell, alongside `help` and `exit`.
The shared cmd2 grammar accepts directory/env/debug flags after command arguments; flags supplied
when launching the shell provide defaults for subsequent commands. `--non-interactive`
prohibits prompts, and opening an interactive shell requires a terminal.

`edit FILE` completes user files relative to the selected configuration directory:
`audre.toml`, `profiles/*.toml`, `plans/*.toml`, `entities/*.toml`, `.env.example`,
and `.env`. The `.env` choice refers to `--env-file` when supplied, including a
shell-launch default. A missing credential file is created with mode 0600;
other files must already exist. Arbitrary repository files are not edit targets.
Neither discovery nor editing requires valid TOML, initialized storage, or valid
credentials, so `audre edit audre.toml` can repair invalid configuration.

Editor precedence is `--editor`, the REPL's `set editor` override, `VISUAL`,
`EDITOR`, then an available `nano` or `vi`. Editor commands can include arguments,
for example `--editor 'code --wait'`. Use the editor's wait option when needed.
The resolved file path is printed before launching, arguments are passed literally
without shell expansion, and editor failures return a nonzero exit status.
`--non-interactive` rejects editing.

`validate PROFILE` performs preflight checks on the selected profile and its plans.
Its override flags select the effective configuration to validate. It does not
execute plans, open browsers, generate model responses, or test login sessions
and service availability. `run PROFILE` executes the selected plans.

`init` creates seven configuration files with mode 0600 in private application
directories and a migrated SQLite database (or upgrades the explicitly configured
database). Existing files are preserved, including edited profiles, secrets and
the selected database URL. Rerunning with only a custom `--config-dir` finds the
saved paths. It never creates users, grants, real targets or collection jobs.

`login default facebook` and `login default reddit` require a real terminal and
open standalone Camoufox directly at the site's login page. Complete login, SSO,
2FA and other challenges privately, then close the browser window normally.
AUDRE verifies the saved session headlessly after the browser exits; no terminal
confirmation or login-mode flag is needed. Manual login never submits credentials
from the environment or dotenv file. Automatic run recovery retains its separate
one-shot credential attempt.

The storage lease stays held through manual login and headless verification.
Success saves the session under `<state-dir>/browsers/<profile>/<site>`; a failed
verification retains that data and reports an unverified result. Missing plans
or targets do not prevent login. Concurrent owners of the same storage directory
are rejected. No page snapshots or login input values are stored in diagnostics.
Authentication interruptions remain warnings, with separate recovery events.
Site selectors target the English interfaces. Live session evidence and remaining
checkpoint requirements are in [checkpoint A](developer-checkpoint-a.md).

Use `--json` for a single result envelope on commands other than `logs`:
`{"schema_version": 1, "status": "success", "data": {...}}`.
Initialization data reports resolved paths, created/preserved files, migration
completion and remaining configuration steps. Command errors use a non-success
status and a safe `data.message`. Help is text. Exit codes are 0 for success/help, 1 for runtime failure, 2 for invalid
configuration/usage or unavailable interaction, 3 for login deferral/unverified
login, 4 for unavailable ownership, and 130 for cancellation or declined deletion.
Run results retain each plan attempt and publication summary.

`logs --json` instead emits versioned NDJSON event/checkpoint/notice/end records,
with stream-framed errors after output starts. `run --json` keeps progress on stderr
and one final envelope on stdout. See [diagnostics](diagnostics.md).

Set `[diagnostics] record_level = "debug"` (the default) to retain DEBUG and higher
events. `info`, `warning`/`warn`, and `error` reduce stored detail. Viewer severity
and `--debug` are independent display choices, never recording overrides. Run
metadata retains the effective policy even if lifecycle events are suppressed.

Starter plans use a three-day historical backstop, 24-hour timestamp overlap and
a 3600-second per-target deadline. Facebook also selects 25 distinct discussions
from Recent Activity. Both required passes must complete before publication.
Older parent/thread context can still be retrieved to preserve relationships.
The plans reference registered Python collection steps and require no model credentials.
See [collection.md](collection.md), [pipelines.md](pipelines.md) and
[runs.md](runs.md) for extraction, composition and retry settings.
