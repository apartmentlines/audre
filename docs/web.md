# Local data reader

Start the initialized installation's reader and open its printed URL:

```sh
audre init
audre web serve
```

The default is `http://127.0.0.1:8001/`. For a selected installation use
`audre web serve --config-dir /path/to/config`; initialization saves its data,
state and cache paths. The interactive shell accepts `web serve` with the same
grammar. The foreground listener stops on Ctrl-C and releases its port and
database resources. It does not open a browser automatically. `--json` emits
the normal structured startup envelope with `status="starting"` and
`data.connection_url`; `--debug` does not enable an interactive debugger.

Serving needs no execution profile, source login, model credential, OAuth account,
Camoufox session, or collection activity. It requires initialized configuration
and a database at the packaged migration head. Run `audre init` with the same
directory flags if an initialization/upgrade error is reported. That command
reports configuration creation and database changes separately, including the
upgrade's before/after revisions and applied migration descriptions. If neither
needs work, it reports “Nothing to do.” HTTP requests
never migrate or create an installation. An occupied port is an explicit command
failure; choose an available configured port and restart.

## Configuration and local access

In the selected installation's `audre.toml`:

```toml
[web]
listen_address = "127.0.0.1"
port = 8001
page_size = 50
max_context_records = 2000
max_response_bytes = 4000000
```

Defaults apply when omitted. Port accepts 1–65535, page size 1–200, context
records 200–20000, and HTML bytes 65536–32000000. Context includes matches and
ancestors. Only literal loopback IPv4/IPv6 listener addresses are accepted;
wildcards, remote addresses and hostnames such as `localhost` are not listener
configuration values. The printed IPv6 URL uses brackets. Local Host aliases
and optional Origin headers must identify the configured port. Forwarded headers
do not change this boundary.

This unauthenticated local reader exposes every entity in the installation.
It is intended for a developer's local inspection, not authenticated remote
hosting. Responses are read-only and `no-store`, framing is disabled, and assets
are local. Source links open only validated HTTP(S) destinations; the reader
does not fetch or embed external content. Settings and registrations are loaded
at startup; restart to apply changes.

## Entities, targets and display bindings

Tabs are the union of configured entities and stored namespaces. Empty configured
entities remain visible; stored-only entities use their stored name and registered
built-in formatting when recognized, otherwise generic display. An entity can contain many source targets. Select an exact target,
including verified empty feeds, or use all targets. “Find a target” searches
bounded batches of up to 100 choices, with “More target choices” navigation.

The compact header is **all-time for the selected entities and targets**. It reports
record counts, known posts/comments, unclassified records, source dates and
successful observation evidence. It does not inherit the date-filtered list's
scope. “Comments incl. replies” counts each reply once. The filtered total is
shown beside the list or dashboard. Feed-only data reports the latest available
observation, not an invented historical collection start.

Select a site default explicitly in an entity file:

```toml
[presentation]
site = "facebook"
```

Use `site = "reddit"` for the Reddit starter schema. The registry supplies these
site defaults automatically for `facebook_groups` and `reddit_subreddits`, even
without a presentation block or current configuration file. Facebook schemas
2 and 3 and Reddit schema 2 are recognized by their immutable field definitions.
No configuration edits, data rewrites or recollection are required. Other entity
names select a site explicitly or inherit their parent's presentation binding.
Collection plans do not select formatters; a formatter receives record provenance
and schema context if it needs to distinguish collected shapes.

`adapter` overrides the formatter; `analytics` independently overrides the
metrics provider. Omitted blocks inherit; supplied blocks replace the whole
inherited block; `clear = ["presentation"]` removes it. Empty bindings use
registered entity defaults, falling back to generic display for other namespaces.
Set `adapter = "generic"` to explicitly select generic display. Unknown configured names fail startup. Unsupported stored
versions and formatter failures fall back per record with a notice. A stored
record always uses its immutable schema snapshot, not a newly edited schema.
See [extension registration](extensions.md#add-a-web-formatter).

## Browsing and filtering

- **Nested conversations** selects a page of matching records, then adds their
  complete available ancestor chains. Page size counts matches, not conversations;
  context ancestors do not inflate totals. A conversation may appear on several
  pages. Parents appear first, groups follow the newest/oldest matching activity,
  and siblings follow the selected timestamp/ID order.
- **Chronological feed** orders all matching records by timestamp and internal
  ID, with explicit newest/oldest control. Unknown timestamps sort last in either
  direction. “View full thread” opens the record's collected conversation.
- **Full thread** includes all collected descendants, with pagination and
  ancestor context. The originating date window does not limit membership.
  A feed focus link locates the record server-side even beyond page one, opens
  its disclosure and highlights it. Back navigation preserves the original filters.

Source identities remain scoped by entity and target. Missing parents/roots are
labeled boundaries, not fabricated records. A fragment is associated with a
known root only through explicit root evidence. Deep threads retain depth/parent
links while visual indentation stops increasing after six levels.
Native reply-group disclosures collapse on-page descendants together; focused
threads arrive with their containing groups open.

Date meaning selects **Source posted**, **First published** (first collected), or
**Content changed**. These are distinct from retrieval time. Dates are UTC:
“From” is inclusive and “Before” exclusive. Thus January 10 is selected by
`since=2026-01-10&until=2026-01-11`. URLs also accept timezone-aware ISO instants;
forms preserve exact subday values. Unknown source dates are included without
bounds and excluded by a source-date bound. No other timestamp is substituted.

Ordinary forms, links and native disclosures work with JavaScript disabled.
View changes reset cursors and retain meaningful filters. Entity changes reset
the target and focus. Analytics retains target/date/time selections. Use browser
Back, Next records, or First / refresh; arbitrary numbered page jumps are not
provided.

Browse cursors bind the current entity publication watermark and exact selection.
If this entity is published again, continuation returns **409: Data changed while
browsing** with a link to restart the filtered view. This can happen on a
recollection without a content change. Other-entity publications do not invalidate
it. Refresh reads current committed values; no browser session holds historical
payloads. Malformed or mismatched cursors return 400 with reset controls.

## Inspect complete content

Bodies render as paragraphs with preserved line breaks. Collected fields are
expanded by default, with readable strings, nested labeled objects and lists.
Null, empty text, empty containers, booleans and numbers have distinct displays.
Raw data and metadata remain collapsed. All source content is escaped as text;
source HTML cannot become executable markup.

Cards preview at most 4000 body characters and bound raw/field previews. Explicit
truncation notices link to “Read full record.” Raw data and metadata include
unknown fields, the stored schema version and shared provenance. Missing values,
explicit null, numeric zero and empty text are preserved.

The record page shows full escaped JSON when it fits the configured limit. Larger
records offer a same-origin attachment containing the complete record/schema
JSON, streamed under a fixed internal-ID filename. This is an explicit inspection
fallback. Context/HTML limits fail clearly with a smaller-page/direct-inspection
link; ancestors and records are never silently dropped to make a page fit.

## Analytics definitions

The top-level **Analytics** link opens `/analytics`, defaulting to **All entities**.
The Entity selector filters the same dashboard; entity-page Analytics links open
`/analytics?entity=<name>` with meaningful target/date filters preserved. The
`/entities/<entity>/analytics` shortcut redirects to that page. Clear the Entity
selector to return to all entities. Target choices include all selected namespaces.

The dashboard counts **current records once**, not repeated observations. Its
entity, date and target filters select activity and known posts for the discussion cohort.
UTC buckets are daily through 90 days, weekly through 730 days, then monthly;
explicit day/week/month choices are available. Weeks start Monday, months are
calendar months, and edge buckets are clipped to the selected interval. Requests
over 1000 buckets require coarser buckets or narrower dates. No known dates and
no complete explicit interval produces an empty chart, not invented dates.

| Measure | Meaning |
| --- | --- |
| Records over time | Current selected records grouped by the chosen timestamp. Unknown selected dates are shown outside the chart. |
| Posts/comments/unclassified | Independent schema-aware classification; replies count once among comments. Unsupported schemas remain unclassified. |
| First collected over time | First publication of each selected current record. Recollection does not create another first collection. |
| Source-date range | Earliest/latest known posting dates among selected records; unknown source dates have a separate count. |
| Mean comments per post | All currently stored known comment/reply descendants of selected known posts, divided by the number of those posts. Zero-comment posts are included. |
| Median comments per post | Middle per-post observed descendant count, or the average of the two middle counts for an even cohort. No eligible posts means Not available. |
| Discussion-size distribution | Selected post counts with 0, 1–5, 6–20, 21–100 or 101+ observed comments/replies. |
| Comments without a known post | Selected comments/replies whose structural root is unavailable or is not a known post. They do not create a post denominator. |
| Collection freshness | Latest successful publication and retained per-target/feed verified run boundaries, all-time within the selected entities and targets. |

The post cohort's descendants can be outside its date window. A missing-parent
fragment contributes only with explicit evidence of the known root; no association
is guessed across entities/targets. For comment counts `[0, 1, 2, 9]`, the mean is
3, median 1.5, and distribution `[1, 2, 1, 0, 0]`. These are observed discussion
sizes, not full source totals. Zero buckets do not prove source inactivity or
continuous collection. Verified run boundaries are not wall-clock completion
times, and retained feed rows are not a complete history of empty collections.
No coverage percentages, inferred rates, sentiment or reaction histories are
calculated.

Every required chart has a labeled adjacent data table. Open its native
disclosure; wide tables scroll within a keyboard-focusable region on narrow
screens. Chart line styles and labels distinguish series without relying only
on color. Exact UTC interval endpoints are available in the activity table.

Generic counts/date evidence survive provider failures. Affected derived results
are labeled unavailable rather than returning a partial sum. Optional providers
declare their units, missing-value policy and eligible-record count. Source-specific
additional metrics appear when an entity is selected; global discussion statistics
combine classified records and recompute means/medians across the full post cohort,
without averaging per-entity averages. A generic
formatter can use a custom provider independently. See the
[analytics extension contract](extensions.md#add-an-analytics-provider).

## Execution cost and verification scope

Metadata counts and bucket grouping execute in SQL. Exact discussion statistics
scan current records in the selected entities and targets in batches of 300, including
outside-window descendants; numeric per-root counts support median/distribution.
Schema/provenance and relationship lookups are batched. No display formatter is
called per row for analytics, and no dashboard rollup/background worker is needed.
One coherent read snapshot supplies a page's header, results and freshness.
Large analytics requests can take longer as stored data grows; no timing SLA is
claimed. Browse pages select database-limited matches before expanding context.

The implementation report records focused tests and inspected screenshots:
[verification evidence](../DATA_VISUALIZATION_IMPLEMENTATION.md). Linux/SQLite
and Chromium are the exercised environment. Other operating systems, SQL
dialects and browser engines require additional verification. The web reader
has no frontend build or external asset requirement; templates, CSS and the
synthetic extension example are package resources.
