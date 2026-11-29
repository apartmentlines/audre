# AUDRE

## Overview

AUDRE (Automated Unified Data Retrieval and Extraction) collects website content
through local browsers and configurable Python/AI workflows. It stores structured
results, provides a local web reader with discussion views and analytics, and
exposes records and diagnostics through an authenticated, observation-only MCP service.

Collection, local administration, OAuth/MCP serving and the external ChatGPT
integration checkpoint are implemented and verified. See the
[implementation specification](implementation-spec.md) and
[implementation checklist](implementation-checklist.md) for scope and verification.
The [extension guide](docs/extensions.md) covers new sites, entities, steps and
providers. [Acceptance evidence](docs/acceptance.md) records verification scope
and remaining deployment choices.

## Dependencies
 
 * Python **3.14 or newer**

SQLite is used for storage by default, other databases can be configured via
an SQLAlchemy connection string.

Model API credentials are needed only when a step calls
a model. Remote MCP access requires a public HTTPS endpoint supplied by your
tunnel or reverse proxy.

## Installation

From the repository root:

```sh
python -m pip install -e .
python -m camoufox fetch
```

The second command downloads the Camoufox browser.

## Configuration

### Initialize

```sh
audre init
```

This creates starter configuration, initializes SQLite through Alembic, and
prints the resolved paths. It neither runs collection nor overwrites existing
configuration or data when repeated.
For an existing installation, the same command applies pending database
migrations and reports the revision change and migration descriptions. It
reports “Nothing to do” when configuration and schema are already up to date.

Linux defaults follow XDG; macOS and Windows use native paths selected by
[platformdirs](https://platformdirs.readthedocs.io/en/latest/).

| Location on Linux | Contents | Base-directory override |
| --- | --- | --- |
| `~/.config/audre/` | Configuration and optional `.env` | `XDG_CONFIG_HOME` |
| `~/.local/share/audre/` | `audre.sqlite3` and persistent application data | `XDG_DATA_HOME` |
| `~/.local/state/audre/` | Browser sessions, logs, history, debugging evidence | `XDG_STATE_HOME` |
| `~/.cache/audre/` | Disposable caches and temporary collection data | `XDG_CACHE_HOME` |

XDG variables name base directories; AUDRE appends `audre`. To choose complete
application paths explicitly:

```sh
audre init --config-dir /srv/audre/config --data-dir /srv/audre/data --state-dir /srv/audre/state --cache-dir /srv/audre/cache
```

Initialization saves the data, state, and cache paths. Subsequent commands need
only `--config-dir /srv/audre/config` to locate a custom configuration directory.
Directory precedence is **CLI override → saved configuration → platform/XDG
default**. Runtime overrides do not rewrite configuration or move data.

### Configure collection

Inside the configuration directory, initialization creates:

```text
audre.toml
.env.example
entities/
  facebook_groups.toml
  reddit_subreddits.toml
plans/
  collect_facebook.toml
  collect_reddit.toml
profiles/
  default.toml
```

The entity definitions describe **Facebook groups** and
**Reddit subreddits**. They contain record identity rules,
field descriptions, and update policies. Generated plans supply the example
workflows; you do not need to author those definitions to configure the examples.

Edit the top-level `targets = []` in each plan you intend to run. Supply Facebook
group URLs in `collect_facebook.toml` and subreddit URLs in `collect_reddit.toml`.
For example, replace these illustrative paths with your actual targets:

```toml
targets = ["https://www.facebook.com/groups/YOUR_GROUP/"]
```

```toml
targets = ["https://www.reddit.com/r/YOUR_SUBREDDIT/"]
```

The generated `profiles/default.toml` selects the plans and execution settings:

```toml
name = "default"
plans = ["collect_facebook", "collect_reddit"]
execution_mode = "sequential"
pacing = "human"
headless = true
```

Remove a plan name if you are not configuring it yet. Names resolve automatically
to files in `plans/`. Selected collection plans must have nonempty target lists.
Profiles keep separate browser sessions; collected records belong to entities and
are shared across profiles.

Starter collection settings use a three-day historical backstop, a 24-hour
timestamp overlap and a one-hour active deadline per target. Reddit requires
both New Posts and Recent Comments, including recent replies on old posts.
Facebook requires New Posts plus the first 25 distinct Recent Activity
discussions. Selected full discussions expand all accessible comments/replies.
Both passes and every target must complete before the plan publishes records
and feed checkpoints together. See [collection settings and coverage](docs/collection.md)
for configuration, unavailable ancestors and source limitations.

### Credentials and models

For optional automatic site login, copy `.env.example` to `.env` in the same
configuration directory and fill in the documented variables, or set those
variables in the process environment. You can instead use manual login to
save a browser session.

Every profile uses the same default `.env`. Select another file with
`--env-file /path/to/account.env`. **Existing environment variables override
values in either file.** Profiles do not contain credential mappings.

Initialization leaves global model defaults unset. If your selected steps need
a model, edit `[models]` in `audre.toml` and supply the corresponding API key
using the variables documented in `.env.example`:

```toml
[models]
provider = "YOUR_PROVIDER"
model = "YOUR_MODEL_ID"
```

Replace the provider placeholder with `openai`, `anthropic`, `google` (Gemini),
or `openrouter`, and the model placeholder with that provider's model ID. Any plan
step can override `provider` and/or `model`; omitted values inherit the global
defaults. Python steps that do not call models need no model configuration.

### Configure MCP access

For remote read access, edit the generated `[mcp]` table in `audre.toml`:

```toml
[mcp]
listen_address = "127.0.0.1"
port = 8000
public_base_url = "https://audre.example.com"
```

Replace the example URL with your public HTTPS origin and forward it to the
listener through your tunnel or reverse proxy. The service provides MCP and
OAuth endpoints together; collection itself does not require MCP configuration.

Create a user and grant access to the desired entities:

```sh
audre users add alice
audre users grant alice facebook_groups
audre users grant alice reddit_subreddits
```

User creation prompts for a password with hidden input. New users have no entity
access until granted. These are MCP user credentials, separate from website
login credentials and execution profiles.

## Running

### Validate, log in, and collect

```sh
audre validate default
audre login default facebook
audre login default reddit
audre run default
```

Validation checks configuration without browsing. Login commands open a visible
standalone Camoufox browser. Complete login privately and close its window;
AUDRE verifies and saves the session headlessly. Use these commands when manual
login is needed. A run reuses saved sessions and attempts configured credentials when
necessary. Interactive runs can pause for human login assistance.

Run overrides apply to one invocation without editing TOML:

| Command | Purpose |
| --- | --- |
| `audre run default --headed` | Watch the browser while the profile runs. |
| `audre run default --pacing fast` | Skip intentional human pacing; retain correctness waits. |
| `audre run default --execution-mode parallel` | Run plans concurrently when their sites do not overlap. |
| `audre run default --env-file /path/to/account.env` | Select a different credential file. |
| `audre run default --config-dir /srv/audre/config` | Use an alternate configuration location. |
| `audre run default --non-interactive` | Run unattended for cron or an operating agent. |

For cron, schedule the last command using the installed `audre` executable's
absolute path and the intended environment. Unattended runs defer plans that
still need human login assistance and continue other plans. An overlapping start
of the same profile is declined immediately.

Plans publish results only on success. Failed or deferred attempts discard
partial collection data; a later run starts fresh. Logs and browser sessions
remain available.

Rate limiting pauses the affected site's traffic and resumes the same attempt
with completed work retained. The default cooldown is 15 minutes, escalating to
30 and then 60 minutes, plus positive jitter; longer server timing is honored.
Cooldown is shared across workers using the same state directory and excluded
from active target deadlines. Configure global defaults and site overrides in
`audre.toml`; see [rate-limit configuration](docs/configuration.md).

### Interactive shell

```sh
audre
```

Inside the shell, omit the `audre` prefix: `validate default`, `run default`,
`users list`, and the other commands below work the same way. Use `help`,
`help <command>` (or `?<command>`), and `exit`. `history` shows entered commands;
arrow keys recall them, and `history --clear` clears saved and current history.
The REPL exposes Audre operations and prompt settings. Use your OS shell for
general command execution and scripting.

Use `edit audre.toml`, `edit profiles/default.toml`, `edit plans/collect_reddit.toml`,
or `edit .env` to open user configuration. `edit <TAB>` discovers files in the
selected installation, including entities and the selected credential file.
The editor uses `VISUAL`, then `EDITOR`; `--editor 'code --wait'` overrides it
for one invocation, and `set editor 'code --wait'` sets a REPL override.
Editing works even when application TOML is invalid.

Tab completion includes profiles, entities, plans, sites, users, recent run and
attempt IDs, log filters, and directory/file arguments. Observation commands
also suggest retained historical names. `status` stays concise; `status --run ID`
or `status --attempt ID` shows execution details and commands for reading its logs.

### Browse collected data locally

```sh
audre web serve
```

Open the printed URL, normally `http://127.0.0.1:8001/`. Entity tabs provide
nested conversations, a chronological feed, focused full threads, and analytics
with accessible chart tables. Target and UTC date filters apply to the selected
entity. The reader uses committed data and needs no profile, source login, model
credentials, or JavaScript. In the interactive shell, use `web serve`; Ctrl-C
stops the listener and returns control.

Use `audre web serve --config-dir /srv/audre/config` for a selected installation.
Configure the listener and display limits in `[web]` in `audre.toml`. This is
local, unauthenticated read access to every entity in that installation; only
literal loopback listener addresses are accepted. See the [web guide](docs/web.md)
for configuration, date and metric definitions, stale-page refresh, large-record
inspection, and source formatter/provider registration.

### Serve MCP and manage access

MCP serving supports OAuth and explicit local development access. See
[MCP serving and authentication](docs/mcp.md) for protocol behavior and verification limits.

```sh
audre mcp serve
```

Keep the service running independently of collection jobs. It prints the MCP
connection URL, normally `https://YOUR_HOST/mcp`. Configure your MCP client with
that URL and authorize through the OAuth flow using the AUDRE account created
above. Clients can read permitted entity data, diagnostics, and execution status;
they cannot launch jobs or change configuration.

| Command | Purpose |
| --- | --- |
| `audre users list` | List users and entity grants. |
| `audre users passwd alice` | Change the password through hidden prompts. |
| `audre users grant alice <entity-name>` | Grant entity read access. |
| `audre users revoke alice <entity-name>` | Revoke entity read access. |
| `audre users delete alice` | Delete the user after confirmation; preserve collected data. |

Password changes require fresh authentication. For automation, add or change
passwords with `--password-stdin`; confirm deletion explicitly with `--yes`.

For local development without accounts, grants, or a public HTTPS endpoint:

```sh
audre mcp serve --no-auth
```

This invocation exposes all local data and diagnostics through the read-only MCP
tools. It requires a literal loopback listener IP, such as the default
`127.0.0.1`, and prints the local URL, normally `http://127.0.0.1:8000/mcp`.
Host and Origin checks restrict access to that local address. Do not forward
this mode through public ingress. Omitting `--no-auth` requires OAuth.

### Inspect and export diagnostics

```sh
audre status
audre logs --severity warning
audre logs --run <run-id>
audre logs --run <run-id> --tail all --follow
audre logs --run <run-id> --tail 0 --follow
audre diagnostics export <run-id>
```

Use a run ID from `audre status`. Logs also accept `--entity`, `--since`, and
`--until` filters. Export reports the bundle path and includes the run summary,
logs, and available evidence, with secrets excluded. It does not send the bundle
to an AI service.

Logs default to 30 days of retention and debugging artifacts to 7 days; both
are configurable, and deletion can be disabled. DEBUG recording is the default;
`[diagnostics] record_level` controls storage while `--debug` controls display.
Foreground runs show INFO progress on stderr. Interactive REPL follows print above
the editable prompt; use `logs refine`, `logs stop`, or another follow to replace
the view. MCP exposes bounded history and cursor catch-up, with no live streaming.
See [diagnostics](docs/diagnostics.md) for filters, resume and NDJSON output.
