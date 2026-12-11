# Configure AUDRE

## Find and edit configuration

```sh
audre init
audre edit audre.toml
```

`init` prints the installation paths and initializes empty database storage.
It creates starter files only when `audre.toml` is absent; rerunning it leaves
existing configuration and intentionally removed examples alone. Existing
databases use the [schema upgrade procedure](#upgrade-the-database-schema).
`edit` uses `VISUAL`,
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

## Inspect configuration

```sh
audre config sites
audre config profiles
audre config entities
audre config plans
audre config settings
```

Add an item name to see its full definition, or a section name to focus the
`audre.toml` settings view:

```sh
audre config sites reddit
audre config profiles default
audre config entities reddit_subreddits
audre config plans collect_reddit
audre config settings execution
```

Plan views include targets. Add `--json` for structured output.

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
platform defaults. Changing paths selects new locations; it does not move
existing data.

## Choose database storage

SQLite is the default: AUDRE stores its database in `audre.sqlite3` in the data
directory, with no separate database server or driver installation required.
Leave `url` unset in the `[database]` table of `audre.toml` to use it.

AUDRE also implements PostgreSQL and MySQL/MariaDB backends through SQLAlchemy.

For a server database, install the matching driver in AUDRE's Python environment
and edit the existing `[database]` table in `audre.toml`. These examples assume
an existing database and an account permitted to use and update AUDRE's tables.
Replace `USER`, `PASSWORD`, `HOST`, and `DATABASE` with your connection details
and adjust the port as needed. Percent-encode special characters in the username
and password, such as `@` as `%40`.

**MariaDB**, using [SQLAlchemy's PyMySQL dialect](https://docs.sqlalchemy.org/en/20/dialects/mysql.html#mariadb-only-mode):

```sh
python -m pip install PyMySQL
```

```toml
[database]
url = "mariadb+pymysql://USER:PASSWORD@HOST:3306/DATABASE?charset=utf8mb4"
```

For MySQL, use `mysql+pymysql://` with the same driver.

**PostgreSQL**, using [SQLAlchemy's Psycopg 3 dialect](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#module-sqlalchemy.dialects.postgresql.psycopg):

```sh
python -m pip install 'psycopg[binary]'
```

```toml
[database]
url = "postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE"
```

After saving your chosen URL, initialize AUDRE's tables in an empty database:

```sh
audre init
```

Subsequent commands use that database. Changing the URL selects storage; it does
not transfer existing data. Browser sessions and other local files continue to
use the configured installation paths.

## Upgrade the database schema

After installing updated AUDRE code, inspect the configured database:

```sh
audre db status
```

When migrations are pending, stop collectors, web/MCP servers, and search workers,
then apply the upgrade once during deployment:

```sh
audre db upgrade --non-interactive
```

## Other settings

Edit the existing tables in `audre.toml`; TOML rejects duplicate tables, and
AUDRE rejects unknown settings. These guides own the detailed options:

- [Retries](runs.md#retries-and-rate-limits): `[execution]`.
- [Logging and retention](diagnostics.md#configure-recording-and-retention): `[diagnostics]`.
- [Local reader](web.md#configure-the-reader): `[web]`.
- [Optional indexed search](search.md): `[meilisearch]` and `MEILI_MASTER_KEY`.
- [MCP listener and access](mcp.md): `[mcp]`.
- [Models](models.md): `[models]` and provider settings.
- [Custom plans and entities](pipelines.md): workflow configuration.
