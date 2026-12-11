# Run tests

Use the development environment from [installation](../README.md#install).
From the repository root, select test files covering the changed behavior and
related callers. Replace `tests/test_NAME.py` with the selected file:

```sh
python -m pytest tests/test_NAME.py
```

Prefer focused tests; the full suite is slow. For a broad refactor that warrants
it, run `python -m pytest`.

Tests marked `browser` require Camoufox and Playwright Chromium:

```sh
python -m camoufox fetch
python -m playwright install chromium
```

## Opt-in live search test

Ordinary tests require no Meilisearch server. The live search test is skipped
unless `AUDRE_TEST_MEILI=1` is set. It creates a disposable index and deletes it
afterward.

See [search setup](search.md#enable-search), then run:

```sh
AUDRE_TEST_MEILI=1 python -m pytest tests/test_search_live.py
```

The default address is `http://localhost:7700`. Set `AUDRE_TEST_MEILI_URL` to use
another server.

## Opt-in cross-database backup tests

The archive tests in `tests/test_backup.py` use isolated SQLite databases.
`tests/test_backup_backends.py` additionally verifies data-only and full archives
in both directions between SQLite and a selected server. Install the relevant
[database driver](configuration.md#choose-database-storage), then set
`AUDRE_TEST_BACKUP_DATABASE_URL` to a test-server connection URL with permission
to create and drop databases:

```sh
python -m pytest tests/test_backup.py
AUDRE_TEST_BACKUP_DATABASE_URL='YOUR_TEST_SERVER_URL' python -m pytest tests/test_backup_backends.py
```

Replace `YOUR_TEST_SERVER_URL` with a PostgreSQL, MariaDB, or MySQL URL. The server
tests create uniquely named `audre_backup_test_*` databases and drop them afterward;
they skip when the variable is unset.
