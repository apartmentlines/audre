# Browse results

## Open the local reader

```sh
audre web serve
```

Open the printed URL, normally `http://127.0.0.1:8001/`. The reader shows committed
data without starting collection. It needs no website login, model key, or MCP
account. Ctrl-C stops the server. Use `--config-dir /path/to/config` to select
another installation.

The reader gives unauthenticated local access to every entity in that installation.
For authenticated remote access, use [MCP](mcp.md).

## Find discussions

For relevance-ranked content queries and links to exact matching records, use
[optional indexed search](search.md).

Choose an entity tab and, optionally, a target. “Find a target” searches the target
choices; “More target choices” continues the list.

| View | Use it to… |
| --- | --- |
| Nested conversations | Read matches with their available parents; a conversation can appear on several pages |
| Chronological feed | Read matching records in newest or oldest order |
| View full thread | Read the collected conversation beyond the current date window, with pagination |
| Read full record | Inspect complete content, metadata, and JSON instead of a card preview |

Missing ancestors appear as labeled gaps. Card previews can be shortened; use
“Read full record” for the complete value. Very large records offer a JSON download.

Dates are UTC. **From** is inclusive and **Before** exclusive: to select January
10, use January 10 through January 11. Choose the date meaning deliberately:

- **Source posted:** when the source says the content was posted.
- **First published:** when AUDRE first collected the record.
- **Content changed:** when AUDRE stored a changed value.

Unknown source dates appear without date bounds and are excluded by source-date
filters. The compact header summarizes all time for the selected entities and
targets; the filtered count belongs to the current list or dashboard.

If collection publishes while you browse, “Data changed while browsing” asks you
to restart the filtered view. Use its refresh link. This can happen even when
recollection leaves the text unchanged.

## Inspect targets

Choose an entity, then **Targets** to search by name or identifier. Open a target
for its description, community creation date, latest membership count, and links
to its records, analytics, and source page. Check **Metadata last observed** to
judge freshness; the community creation date is separate from AUDRE's observations.

Use the membership chart and **Membership observations** table to compare counts
over time; **Older observations** continues the history. Reddit counts subscribers.
Unavailable counts appear as gaps, not zeroes.

For CLI or REPL access, see [inspect stored entity data](collection.md#manage-stored-entity-data).

## Read analytics

Open **Analytics** for all entities, or choose an entity and target. Date filters
select activity and the posts used for discussion statistics. The dashboard
counts each current record once; repeat collection does not multiply counts.

| Measure | Meaning |
| --- | --- |
| Records over time | Records grouped by the selected timestamp; unknown dates are counted separately |
| First collected over time | First publication of each current record |
| Posts/comments/unclassified | Replies count as comments; unsupported record shapes remain unclassified |
| Mean / median comments per post | Observed comment and reply descendants per selected post, including posts with zero comments |
| Discussion-size distribution | Posts with 0, 1–5, 6–20, 21–100, or 101+ observed comments/replies |
| Comments without a known post | Comments whose root is unavailable or cannot be classified as a post |
| Collection freshness | Latest successful publication and available per-feed coverage boundaries for the selected entities and targets, across all time |

Comments outside the selected posts' date range still contribute to discussion
sizes. Counts describe collected content; zero activity does not establish that
nothing happened on the source. See [coverage limits](collection.md).

Time buckets default to days through 90 days, weeks through 730 days, then months.
Weeks start Monday. Select coarser buckets or narrower dates if the dashboard
reports too many buckets. Each chart has a data table. Unavailable metrics are
labeled; they are not silently counted as zero.

## Configure the reader

Edit the existing `[web]` table in `audre.toml` and restart the listener:

```toml
[web]
listen_address = "127.0.0.1"
port = 8001
page_size = 50
max_context_records = 2000
max_response_bytes = 4000000
```

Choose an unused port if startup reports a conflict. The listener accepts literal
loopback addresses such as `127.0.0.1` or `::1`. Page size accepts 1–200;
context includes matches and ancestors and accepts 200–20000 records. Response
limits accept 65536–32000000 bytes. For a page-limit error, try a smaller page or
inspect a record directly before raising limits.
