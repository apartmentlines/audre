# <img src="src/audre/assets/brand/logo.svg" alt="" width="48" height="48"> AUDRE

AUDRE (Automated Unified Data Retrieval and Extraction) collects discussions data,
stores the results locally, and provides a web reader and read-only MCP access.

Supported entities:

* Facebook groups
* Reddit subreddits

## Install

Use Python **3.14 or newer**. From the repository root, in your Python environment:

```sh
python -m pip install -e '.[dev]'
python -m camoufox fetch
audre init
```

`init` creates starter configuration and the database, then prints their paths.
It preserves existing configuration and applies any pending database updates.
The starter collection plans need no model API keys.

## Configure one source

Start with Reddit. Open the generated plan:

```sh
audre edit plans/collect_reddit.toml
```

Replace its top-level `targets = []` with a subreddit you can access:

```toml
targets = ["https://www.reddit.com/r/YOUR_SUBREDDIT/"]
```

Select only that plan for the first run:

```sh
audre edit profiles/default.toml
```

```toml
name = "default"
plans = ["collect_reddit"]
execution_mode = "sequential"
pacing = "human"
headless = true
```

For Facebook instead, edit `plans/collect_facebook.toml`, supply a group URL,
and select `plans = ["collect_facebook"]`. See [configuration](docs/configuration.md)
for both sources, credentials, editors, and custom installation paths.

## Validate, log in, and run

```sh
audre validate default
audre login default reddit
audre run default
```

For Facebook, use `audre login default facebook`. Login requires a terminal
and graphical display: complete login in the browser, then close its window.
AUDRE verifies and saves the session. Validation checks configuration; the run
prints its ID, progress, and final outcome.

The default collection window is three days; site throttling can extend the run. See
[collection coverage](docs/collection.md) and [running AUDRE](docs/runs.md).

## Inspect results

```sh
audre web serve
```

Open the printed URL, normally `http://127.0.0.1:8001/`. Select an entity to
browse discussions or open Analytics. Ctrl-C stops the reader.

## Read logs and export diagnostics

```sh
audre status
```

Copy a run ID from that output and replace `RUN_ID` below. In another terminal
you can follow a run while it is active:

```sh
audre status --run RUN_ID
audre logs --run RUN_ID --severity warning
audre logs --run RUN_ID --tail all --follow
audre diagnostics export RUN_ID
```

Export prints the path to a local ZIP with the run summary, logs, and available
evidence. See [troubleshooting](docs/diagnostics.md) for failures and log options.

## More

```sh
audre help
audre help run
audre
```

`audre` opens the [interactive shell](docs/runs.md#use-the-interactive-shell).

Use the [user manual](docs/README.md) for configuration, scheduling, browsing,
MCP access, and advanced plans.

For development, see [running tests](docs/testing.md), including opt-in live tests.
