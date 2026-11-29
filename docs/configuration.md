# Configure AUDRE

## Find and edit configuration

```sh
audre init
audre edit audre.toml
```

`init` prints the installation paths, creates missing starter files, and applies
database updates. Existing configuration is preserved. `edit` uses `VISUAL`,
then `EDITOR`, then an available terminal editor. Choose another editor with:

```sh
audre edit audre.toml --editor 'code --wait'
```

| File in the configuration directory | What you change there |
| --- | --- |
| `audre.toml` | Installation paths and shared application settings |
| `profiles/default.toml` | Selected plans, pacing, and browser visibility |
| `plans/collect_reddit.toml` | Subreddit URLs and collection settings |
| `plans/collect_facebook.toml` | Facebook group URLs and collection settings |
| `entities/*.toml` | Record definitions; the supplied definitions suit the starter plans |
| `.env` | Optional site credentials and model API keys |

## Select targets and plans

Edit the top-level `targets` in each plan you want to run. Replace these
placeholders with URLs accessible to your logged-in account:

```toml
# plans/collect_reddit.toml
targets = ["https://www.reddit.com/r/YOUR_SUBREDDIT/"]
```

```toml
# plans/collect_facebook.toml
targets = ["https://www.facebook.com/groups/YOUR_GROUP/"]
```

Each list can contain several targets. In `profiles/default.toml`, select only
plans you have configured:

```toml
name = "default"
plans = ["collect_facebook", "collect_reddit"]
execution_mode = "sequential"
pacing = "human"
headless = true
```

Then check the selected configuration:

```sh
audre validate default
```

Every selected collection plan needs targets. Validation checks configuration,
not website availability or saved login sessions. Adjust source windows using
[collection settings](collection.md#adjust-collection-settings).

## Use separate profiles

Copy a profile file within `profiles/`, change its `name` to match its filename
without `.toml`, and select its plans. Names start with a lowercase letter and
use lowercase letters, digits, underscores, or hyphens, up to 100 characters.
Plan and entity filenames follow the same rule.

Profiles keep separate website login sessions. Profiles selecting the same
entities share collected data. Set `execution_mode = "parallel"` to run plans
concurrently only when their declared sites do not overlap. `pacing = "fast"`
removes intentional browsing delays; `headless = false` shows collection browsers.
See [run overrides](runs.md#run-a-profile) for temporary choices.

## Supply credentials when needed

Manual [login](runs.md#save-a-website-login) works without credentials in files.
For automatic login attempts, open `.env` and add the needed variables from
`.env.example`:

```sh
audre edit .env
```

| Source | Variables |
| --- | --- |
| Facebook | `AUDRE_FACEBOOK_USERNAME`, `AUDRE_FACEBOOK_PASSWORD` |
| Reddit | `AUDRE_REDDIT_USERNAME`, `AUDRE_REDDIT_PASSWORD` |

SSO, two-factor authentication, and challenges require manual login. All profiles
read the same default `.env`. Select a different file for a command with:

```sh
audre run default --env-file /path/to/account.env
```

The selected file replaces the default `.env`; existing process environment
variables take precedence, including empty values. Keep credentials in these
variables or files. Model API keys are covered in [model setup](models.md).

## Choose installation paths

On Linux, default locations are:

| Directory | Contents | Base-directory override |
| --- | --- | --- |
| `~/.config/audre/` | Configuration and `.env` | `XDG_CONFIG_HOME` |
| `~/.local/share/audre/` | SQLite database and persistent data | `XDG_DATA_HOME` |
| `~/.local/state/audre/` | Browser sessions, logs, history, and evidence | `XDG_STATE_HOME` |
| `~/.cache/audre/` | Temporary collection data and caches | `XDG_CACHE_HOME` |

XDG variables select a base directory; AUDRE appends `audre`. macOS and Windows
use native application directories; use the paths printed by `init`.

To create a separate installation, replace these paths with your chosen locations:

```sh
audre init --config-dir /path/to/config --data-dir /path/to/data --state-dir /path/to/state --cache-dir /path/to/cache
audre validate default --config-dir /path/to/config
```

Initialization saves the data, state, and cache paths. Subsequent commands need
only `--config-dir`. Explicit command flags override saved paths, which override
platform defaults. Changing paths or `[database].url` selects storage; it does
not move existing data. SQLite is the default and verified database backend.

## Other settings

Edit the existing tables in `audre.toml`; TOML rejects duplicate tables and
unknown settings. These guides own the detailed options:

- [Retries and site cooldowns](runs.md#retries-and-rate-limits): `[execution]`, `[rate_limits]`.
- [Logging and retention](diagnostics.md#configure-recording-and-retention): `[diagnostics]`.
- [Local reader](web.md#configure-the-reader): `[web]`.
- [MCP listener and access](mcp.md): `[mcp]`.
- [Models](models.md): `[models]` and provider settings.
- [Custom plans and entities](pipelines.md): workflow configuration.
