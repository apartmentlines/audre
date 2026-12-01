# Search collected content

## Enable search

With Meilisearch running, update AUDRE's database and edit the `[meilisearch]`
table in `audre.toml` (add it if absent):

```sh
audre init
audre edit audre.toml
```

```toml
[meilisearch]
enabled = true
http_address = "http://localhost:7700"
master_key = "" # Add the key if authentication is required.
```

You can also supply the key through `MEILI_MASTER_KEY` in the environment or
`.env`, overriding `master_key`. Restart running web/MCP servers after enabling
search.

Index existing collected content:

```sh
audre search sync
```

New collection results are indexed automatically. Search is available in the
[web reader](web.md) and [MCP clients](mcp.md).

## Check coverage and recover

Use `audre search status` to check index coverage. Collection continues when
search is unavailable; run `audre search sync` after the service recovers to
index anything missed.

To clear and rebuild the search index, keeping collected records intact:

```sh
audre search clear
audre search sync
```
