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
