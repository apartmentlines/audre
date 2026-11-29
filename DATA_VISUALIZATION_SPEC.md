# Audre data visualization specification

Status: implementation specification. This document and [the implementation checklist](DATA_VISUALIZATION_CHECKLIST.md) define the complete first release. They describe work to implement, not functionality already delivered.

## 1. Purpose and scope

Provide an attractive local web interface for inspecting committed Audre data without writing database queries. A developer starts `audre web serve`, opens the printed URL, selects an entity, and browses its records or analytics.

Required capabilities:

- Entity tabs with a restrained statistics header.
- Nested conversations, a flat chronological feed, and an individual thread view.
- Date filtering, ascending/descending ordering, bounded pagination, source links, and links from feed records into their thread context.
- Explicitly registered presentation adapters that translate source-specific JSON into a common display model, with entity overrides and site defaults.
- Useful analytics based on collected evidence, including activity over time and observed discussion size.
- Server-rendered HTML, shared Jinja templates, custom CSS, and at most small progressive JavaScript enhancements.
- A foreground CLI/shell service with top-level configuration and the selected installation's database.

This release does not include collection controls, editing/deleting records, social interactions, a public hosting/authentication product, a SPA, a frontend build pipeline, live polling, semantic search, sentiment analysis, or a LinkedIn collector. LinkedIn is an extension example, not a required integration. Revision-history browsing and exports are also outside this release.

## 2. Repository integration map

Use these boundaries when implementing. New paths below are proposed; existing paths are integration references.

| Concern | Repository integration |
| --- | --- |
| Application configuration | `src/audre/config/settings.py`, `src/audre/config/paths.py`, `src/audre/config/templates/application.toml` |
| Entity definition and inheritance | `src/audre/config/entities.py`, `Entity` in `src/audre/domain/contracts.py` |
| Explicit registration | `src/audre/domain/registry.py`; composition pattern in `src/audre/sites/registry.py` |
| CLI and shell | `src/audre/cli/parsers.py`, `src/audre/cli/shell.py`, `src/audre/cli/main.py`, `src/audre/cli/options.py` |
| Service lifecycle | `src/audre/mcp/service.py` provides the existing Uvicorn/a2wsgi composition pattern |
| Committed reads and metadata | `src/audre/storage/queries.py`, `src/audre/domain/queries.py`, `src/audre/storage/schemas.py` |
| Persistence | `src/audre/storage/database.py`, `src/audre/storage/tables.py`, `src/audre/storage/catalog.py` |
| Schema and payload examples | `src/audre/config/templates/entities/facebook_groups.toml`, `src/audre/config/templates/entities/reddit_subreddits.toml` |
| Source normalization | `src/audre/sites/facebook_data.py`, `src/audre/sites/reddit_data.py` |
| Extension conventions | `docs/extensions.md`, `tests/test_extensions.py` |

Recommended new modules:

- `audre/presentation/contracts.py`, `registry.py`, `generic.py`, `facebook.py`, `reddit.py`: framework-independent display adapters and models.
- `audre/domain/browse.py`: typed browsing/filter/page contracts.
- `audre/storage/browse.py`: database selection, chronological pagination, ancestry, thread membership, and summaries.
- `audre/analytics/contracts.py`, `service.py`, `registry.py`: aggregation and optional source metric providers.
- `audre/web/app.py`, `service.py`, `routes.py`, `viewmodels.py`, `charts.py`, `templates/`, `static/`: HTTP, page assembly, charts, and assets.

File boundaries may be adjusted for cohesion. Preserve the separation of storage, presentation mapping, aggregation, and HTTP. Templates must not issue queries; storage must not import Flask or Jinja. Web requests must not instantiate collection sites, browser sessions, model providers, or an MCP client.

Flask, a2wsgi, Uvicorn, SQLAlchemy, and Pydantic are already declared dependencies. Use Flask/Jinja behind a2wsgi/Uvicorn; no new web framework or JavaScript chart dependency is needed. Reference: [Flask routing and templates](https://flask.palletsprojects.com/en/stable/quickstart/).

## 3. Data interpretation rules

The stored JSON payload is source-specific. Shared record metadata supplies internal ID, entity, schema version, target, source URL, source dates, retrieval/publication dates, and parent/root source identities. Do not infer those fields from arbitrary payload keys when shared metadata exists.

`Entity` is a namespace, not a website or a target. One entity can contain multiple Facebook groups or subreddits. Tabs represent entities; provide a target filter within each entity. Neither `Entity` nor `StoredRecord` provides a universal authoritative `site` field. Presentation-site selection must therefore be explicit configuration, as specified below. Do not infer it from an entity name, URL hostname, most recent plan, or expiring diagnostic events.

Read the immutable `EntitySchemaRow.definition` for each record's `(entity, schema_version)`. Current entity configuration must not replace the meaning of a stored schema. Display configuration is operational metadata and must not be added to the immutable payload-schema digest or require a payload schema-version change.

Render current committed values only. Do not claim historical payload snapshots, complete social-platform coverage, or a source's full comment total. Preserve these distinctions:

- Missing field: not collected/unknown.
- Explicit `null`: present without an available value.
- Zero: an observed numeric zero.
- Empty text: empty text, not a missing record.
- Source posting time, retrieval time, first publication time, and content-change time: separate timestamps with separate labels.
- A root has no source parent identity. A null local `parent_id` alone does not identify a root.

Use `parent_status`, unavailable-parent reason, verification time, and source-root identity. An unavailable parent is a labeled structural boundary, never a fabricated post or comment counted in statistics. Never associate records across entities or targets using an unscoped source ID.

## 4. Configuration and service contract

### 4.1 Application settings

Add a typed `WebSettings` under `ApplicationSettings.web`, and include this section in the packaged application template used to generate `audre.toml`:

```toml
[web]
listen_address = "127.0.0.1"
port = 8001
page_size = 50
max_context_records = 2000
max_response_bytes = 4000000
```

Defaults apply when the section is absent. Validate port 1–65535, page size 1–200, context limit 200–20000, and response-byte limit 65536–32000000. The context limit includes matches and ancestors. Unknown fields follow existing configuration error rules.

This release is a local, unauthenticated reader with access to all entities in the selected installation. Accept literal loopback IPv4/IPv6 listener addresses only; reject wildcard/non-loopback bindings at service startup. Use a separate future design for authenticated remote access. Do not require an MCP public origin or OAuth account to start the web service. These restrictions belong to web startup, not unrelated collection commands.

### 4.2 Command and lifecycle

Implement both `audre web serve` and `web serve` in the interactive shell using the shared cmd2 grammar. Common directory, dotenv, debug, machine-output, and non-interactive options apply normally. Host and port come from configuration; extra host/port flags are not required.

Resolve `Setup` through existing installation/path mechanisms. Require initialized configuration and an up-to-date database, with an actionable error identifying `audre init` when initialization/upgrading is needed. Do not create an empty database accidentally or migrate during an HTTP request.

Run in the foreground with the Flask debugger/reloader disabled, proxy headers disabled, and application assets served locally. Print the actual URL, for example `http://127.0.0.1:8001/`, and identify local read access. Machine output must use existing structured output conventions with a `connection_url`. Handle an occupied port as a clear command failure. Ctrl-C stops the listener, releases sessions/engine resources, and returns control to the shell when applicable. Do not open a browser automatically.

Reuse the command configuration/logging lifecycle where practical. Read-only means no changes to collected records, schemas, feed checkpoints, accounts, or collection configuration. Normal diagnostic logging is permitted; never log payload bodies, credential values, or raw query strings. A web debug flag must not enable Werkzeug's interactive debugger.

## 5. Presentation extension contract

### 5.1 Entity binding and inheritance

Add optional `presentation` configuration to both `EntityDefinition` and resolved `Entity`:

```toml
[presentation]
site = "facebook"
# adapter = "my_custom_facebook"
# analytics = "my_custom_metrics"
```

Each field is an optional registered logical name. `site` selects a presentation site default, not collection ownership. `adapter` selects the entity's formatter directly. `analytics` selects an independent optional metrics provider. Names obey existing `Name` constraints; TOML must never name import paths or cause dynamic code loading.

An omitted presentation block inherits the parent's block. An explicitly supplied block replaces the entire inherited block; do not merge individual fields. Extend `clear` with `presentation` so a child can remove the inherited binding. Reject simultaneously setting and clearing it. Empty presentation configuration uses the registered entity default, otherwise generic rendering. Explicit `adapter = "generic"` selects generic rendering. Do not merge record namespaces through inheritance.

Add `presentation.site` to the packaged Facebook and Reddit starter entity definitions. Register built-in entity defaults for `facebook_groups` and `reddit_subreddits` so existing and stored-only namespaces need no configuration edits. Other stored-only entities remain browsable through the generic fallback.

### 5.2 Registry and selection

Create an explicit presentation registry composed in Python, independent of `Sites.builtins()`. It contains named adapters, site-to-default-adapter bindings, and optional site-to-default-analytics bindings. The web application factory accepts an injected registry for embedding/tests; the ordinary CLI supplies built-ins. Duplicate registrations and references to unregistered configured names are configuration errors. Validate selected configuration before listening, without importing collection implementations.

Resolve formatting in this order:

1. Entity `presentation.adapter` if supplied.
2. Registered site default for entity `presentation.site` if supplied.
3. Registered built-in entity default when no explicit site is supplied.
4. Generic adapter.

An explicitly configured unknown adapter/site is an error, not a silent fallback. A registered adapter that does not support a particular stored schema uses the generic adapter for that record, with a small “Generic display for this schema” notice. A record-level adapter failure also produces a generic display and a sanitized diagnostic; it must not break the whole page. Do not catch unrelated database failures as formatter failures.

### 5.3 Adapter interface and display model

Define a typed synchronous protocol with a stable name, `supports(schema_context) -> bool`, and `present(record, schema_context) -> PresentedContent`. These are conceptual signatures; use the project's typed contract conventions. `schema_context` contains the immutable schema/version/field descriptions, plus optional current entity metadata clearly distinguished from the snapshot.

`PresentedContent` must represent:

| Field | Meaning |
| --- | --- |
| `kind` | `post`, `comment`, `reply`, or `record`; unknown/non-discussion data uses `record` |
| `title` | Optional observed title; do not invent one by parsing arbitrary body text |
| `body` | Optional plain text preserving line breaks |
| `author` | Optional observed display name and validated public URL |
| `attachments` | Optional labeled links and media kind, only when actually stored |
| `metrics` | Named values with labels/units; absent values are omitted, not converted to zero |
| `extra_fields` | Structured labeled values for useful unmapped fields |
| `notices` | Missing/unsupported display information in a bounded, readable form |

The page assembler combines this content with immutable record identity, shared timestamps, source link, target, provenance, and ancestry. A formatter cannot override record IDs, dates, entity, or thread relationships. Adapters receive detached/read-only values, perform no database/network calls, and do not mutate payloads. They return data, not HTML, SQL, Flask responses, or JavaScript.

Shared templates render all standard fields. A specialized adapter may optionally register a trusted, package-owned template fragment for unusual content. The fragment key must be allowlisted at Python registration; neither payloads nor TOML may supply arbitrary template/file paths. The shared record shell, escaping, navigation, and accessibility remain common. Built-in adapters must not require specialized templates.

### 5.4 Built-in adapters and generic behavior

Ship Facebook, Reddit, and generic adapters. Facebook supports stored schema versions `2` and `3`; Reddit supports `2`. Facebook version `2` can declare `node_type` at the schema root; verify that known definition along with the required kind/content/author structure. Version numbers are scoped to entities, so support must also validate the stored schema's expected field structure. Both built-ins map `kind`, `content`, and optional `author.name`/`author.url`. Use shared `source_url` and dates. `node_type` is an identity namespace, not a reason to render a reply as a top-level comment.

Reddit's stored `content` combines its observed title and body; do not claim a separately stored title or split the first line heuristically. Facebook may store an explicit `[AUDRE: ...]` attachment description in `content`; show it as collected text, not a newly inferred attachment. The starter schemas do not provide reaction/vote metrics or media URLs. Omit those displays rather than fabricating them.

The generic adapter renders shared metadata and labeled payload fields, using immutable field descriptions when present. It must support arbitrary JSON scalars, arrays, nested objects, nulls, and non-discussion schemas. Current entity `mappings.text` may be used only when compatible with the record's schema; the full generic field view remains available regardless. Do not guess website-specific semantics from arbitrary keys.

Every record provides a collapsed raw-data/metadata disclosure, including the schema version and escaped formatted JSON. Use native HTML `details`/`summary` for disclosure. Unknown fields must remain inspectable even when a specialized adapter handles the main content. Large payloads use explicit previews and a separate complete-record page; no silent loss of content.

### 5.5 Adding another source

Document an executable extension example using a small synthetic LinkedIn-like schema with different field names. Its implementation must:

1. Define a pure formatter and schema support check.
2. Register it under a name such as `linkedin` and register that site's default.
3. Configure an entity with `[presentation] site = "linkedin"`.
4. Render through the same entity/feed/thread routes without editing those routes or templates.
5. Demonstrate an entity-level override, unsupported-schema fallback, and a non-discussion generic entity.

Adding an actual LinkedIn collector remains separate. Display changes must not require modifying collectors or published JSON.

## 6. Browsing queries and pagination

### 6.1 Storage service

Implement a dedicated typed `BrowseQueries` service using `Database.read()`. Reuse/refactor shared record/schema materialization and ancestry helpers rather than copying divergent interpretations. Keep `RecordQueries` and MCP query contracts semantically unchanged. Do not fetch arbitrary ID-ordered MCP pages and sort them in Python to simulate a chronological database query.

The browse request includes entity, optional exact target, time field, UTC bounds, order, page size, optional cursor, and optional thread selector. Supported time fields are `source_posted`, `first_published`, and `content_changed`; default is `source_posted`. Lists default to newest first. A “Chronological feed” is a flat sequence with an explicit newest/oldest control.

Use SQL keyset ordering on `(timestamp-is-null, selected_timestamp, internal_record_id)`. Null timestamps sort last in both directions; the timestamp and ID use the chosen direction. The cursor must encode the null bucket explicitly. Unknown source dates are included without date bounds and excluded when comparing to a date bound. Never substitute retrieval/publication time for unknown source time.

Bounds are half-open, `since <= timestamp < until`, using aware UTC values. The HTML form uses UTC dates labeled “From (inclusive)” and “Before (exclusive)”; query URLs may contain ISO-8601 UTC instants. Reject naive, malformed, or reversed intervals. Empty bounds mean all available dates. Date filtering does not filter ancestor context.

Page size defaults to configuration and accepts values 1–200. Apply limits at the database boundary. A page result includes matching records, separately identified ancestor context, schemas, exact match count, next cursor, data boundary, and notices. Ancestors and placeholders never inflate match totals. Shared ancestors are deduplicated within a page.

### 6.2 Consistency contract

Use short, real database snapshots per request. This release deliberately does not retain historical payload/ancestry snapshots across requests. To avoid skipped/duplicated records when dates or relationships change between pages, bind browse cursors to the entity's committed publication watermark. Compute that watermark as the greatest publication ID referenced by its record observations or feed tracking (zero if absent), in the same read snapshot as selection.

On continuation, a different watermark returns HTTP 409 with “Data changed while browsing” and a link to restart the same filtered view. Never silently restart, loop, or combine incompatible pages. New publications in other entities must not invalidate this entity's pagination. This simple policy may require restarting a browse after a recollection, even if payloads did not change; make that limitation explicit in user documentation. No server-side browser session or long-lived database transaction is required.

Cursors also bind database identity, entity, target, filters, sort, view/thread selection, and format version. Bound token size to 4096 characters and validate all decoded fields. Malformed/mismatched tokens yield HTTP 400 with a reset link. A cursor is not an access credential. Settings/adapter changes are loaded at service startup; restart to apply them.

Keep this browse cursor contract separate from the existing record-query publication-horizon contract. Generic decode/fingerprint utilities may be shared without changing MCP behavior.

### 6.3 Nested match pages

Flat and nested entity views paginate the same set of matching records. In nested view, add their complete current ancestor chains and render parent before child. This makes page size mean “matching records,” not “threads.” An entity page must say, for example, “50 matching records; ancestors shown for context.” A thread may appear on multiple pages; display “Matching records on this page” and a “View full thread” link so the page never implies all its comments were loaded.

Sort thread groups by the newest matching timestamp in each group for descending order, or oldest for ascending order, with the matching record ID as tie-breaker. Sort siblings by selected timestamp and ID, with unknown times last. Parent-first structure takes precedence over global chronological order. Context-only ancestors have a subtle “Context” label, including ancestors outside the date filter.

Do not paginate an already-assembled Python list of every record. Select matches in SQL, then load bounded ancestors. Detect cycles, self-links, and cross-entity/contradictory relationships rather than recursing indefinitely. Use an iterative traversal for deep chains; cap visual indentation after six levels while retaining depth labels and parent links.

### 6.4 Thread membership, missing roots, and focus

Use an internal record ID as the thread entry point. Resolve its stored root and ancestor chain within the same entity. A confirmed root's thread consists of itself, resolved descendants, and records whose explicit source-root identity points to that root through unavailable-parent boundaries. Compare full source identities after any digest lookup. Respect target scope and do not use substring matching of identities.

For generic hierarchical entities without explicit source-root metadata, derive membership from verified parent chains. For records with no available root, show the accessible fragment with an “Unavailable root/parent” boundary. Group fragments only when they share explicit root evidence; otherwise keep them separate. An unavailable parent must remain visible between a known root and child rather than implying a direct-parent relationship.

The thread page always shows the root/accessible boundary and a paginated set of descendants, adding their necessary ancestors. Default descendant page size is 50; the root and ancestor context do not consume match slots. The thread uses the chosen order, defaults newest first, and shows “All collected records in this thread,” not “All comments on the source.” Nested/flat date filters do not silently limit the thread; the back link preserves the originating filters.

A feed link passes `focus=<internal-record-id>#record-<id>`. The server must select a descendant page containing that record, add its complete available ancestor chain, open containing disclosures, and highlight the anchor. Root focus selects the first page. A fragment anchor alone is insufficient because the record may not be on page one. Focus and continuation are mutually exclusive; focus links are fresh reads. Do not accept a focus ID outside the selected thread/entity. Navigation links must allow every stored descendant to be reached without JavaScript.

### 6.5 Bounds and large content

Do not silently truncate ancestor chains or pretend an incomplete thread is complete. When a complete match/context page exceeds configured limits, return a clear bounded error with a smaller-page link and direct record inspection link. Thread pagination must not require loading an entire discussion into memory merely to produce its first page.

Limit HTML output by bounding payload previews as well as record counts. Record cards preview at most 4000 body characters and show an explicit “Read full record” link; do not embed the full hidden JSON for a huge payload on every list page. Complete-record inspection displays the full escaped payload when within the configured byte limit. If larger, provide a same-origin attachment response streaming the full JSON record, using an internal-ID route and a fixed safe filename. This is a large-record inspection fallback, not a general export feature. Include no credentials or filesystem paths. A single oversized value must not render every entity page unusable.

## 7. Pages, routes, and visual behavior

### 7.1 Routes

| GET route | Result |
| --- | --- |
| `/` | Redirect to the first entity in deterministic display-name/name order, or render an empty installation page |
| `/entities/<entity>` | Entity nested view by default; `view=nested` or `view=chronological` |
| `/entities/<entity>/threads/<record_id>` | Full collected thread/accessible fragment, optionally focused |
| `/entities/<entity>/records/<record_id>` | Complete record content, shared metadata, and raw payload |
| `/entities/<entity>/records/<record_id>/data` | Oversized-record JSON attachment fallback |
| `/analytics` | Global analytics, with optional entity/target/date filters |
| `/entities/<entity>/analytics` | Redirect to `/analytics?entity=<entity>` preserving dashboard filters |
| `/static/...` | Packaged CSS and any small optional enhancement script |

Query parameters include `target`, `time_field`, `since`, `until`, `order=asc|desc`, `page_size`, and `cursor` where applicable; thread focus adds `focus`. Analytics also accepts `bucket=day|week|month`. Validate only meaningful parameters for each route. Unknown entities, records, or entity/record mismatches return a styled 404. Invalid filters return 400 with a corrective form; database unavailability returns a controlled error without traceback disclosure.

Use ordinary GET forms and links. View switches preserve valid filters/order/page size but discard cursors. Entity switches reset target, cursor, and thread focus; retain applicable date/time/order choices. Analytics links retain entity, target, and date/time selections. Back links are constructed from validated local parameters, not an arbitrary redirect URL. Provide Next, First/refresh, and normal browser Back navigation; numbered pages and arbitrary page jumps are not required.

### 7.2 Entity discovery and header

List the union of configured entities and stored entity namespaces. Configuration supplies display names; stored-only entities fall back to their names and registered entity-default formatting, or generic formatting when no default exists. Configured entities with no records have empty tabs and usable zero/unknown states. Discovery must not create database namespaces. A malformed configured entity produces an actionable startup error naming its file; do not quietly hide it.

Use a top entity tab strip with active state and horizontal scrolling when necessary. Within an entity, show “Records” and “Analytics,” with a nested/chronological switch under Records. A target selector lists canonical stored targets, including feed-tracking targets with no records. Use a bounded, searchable or paginated ordinary-HTML selector when target counts are large; do not emit an unbounded option list.

Keep the header compact: collected record count, known posts and comments/replies for supported discussion schemas, source-date range, first/last committed observation times, and latest verified feed boundary if available. Label comments as “Comments incl. replies.” When classification is incomplete, show an unclassified count instead of claiming a complete post/comment split.

Header summary scope is the whole selected entity/target. Label that scope explicitly. Show filtered match totals next to the list separately, so date-filtered results cannot be confused with all-time collection totals. The collection observation range comes from successful `PublicationRow.published_at` values associated through record observations or feed tracking; it is not the source-date range or proof of continuous collection. Feed tracking retains the latest boundary per feed, not a complete history of empty collections. When only feed evidence exists, label the available latest observation rather than claiming a historical first collection date.

Provide the independent analytics-provider registry and basic schema-aware classification capability during the browsing foundation, before header counts are implemented. The header uses that capability for post/comment/unclassified totals without invoking display formatters or dashboard calculations. Detailed aggregates and charts follow later. Compose this capability above the generic storage layer; storage must not hard-code website names. Compute header and page data against the same boundary, or detect a changed boundary and retry the read as a unit rather than mixing totals from different publications.

### 7.3 Visual design

Use a quiet light background, readable dark text, one restrained accent color, thin borders, generous vertical spacing, and a system font stack. Use a centered readable content width around 1100–1200 px; keep body text lines comfortable. Differentiate threads with spacing and a subtle vertical ancestry guide. Avoid large metric tiles overwhelming the records.

Each record shows author when known, readable absolute UTC time, kind, source link, body, and restrained metadata disclosure. Show “Source time unknown” where applicable. Render text as paragraphs with preserved line breaks and wrap long URLs/words. Render collected fields as readable text, labeled nested objects, and lists, never JSON-encoded strings for ordinary values. Collected fields are expanded by default; raw data and metadata are collapsed by default. Provide native collapsible reply/context groups and raw-data sections. Do not hide the focused record inside a closed disclosure.

The interface must work with JavaScript disabled. CSS, server-rendered SVG charts, standard links/forms, and native disclosures provide all required behavior. Optional JavaScript is limited to conveniences such as copying a permalink; it must not own fetching, routing, filtering, or chart computation. No third-party asset/CDN requests, source embeds, remote fonts, or automatic external media loads.

Use semantic navigation, headings, lists, forms, and tables; keyboard-visible focus; labeled inputs; `aria-current` for active navigation; and sufficient text contrast. At 375 px width, tabs scroll, controls wrap, and deep threads remain readable without whole-page horizontal overflow. Do not require hover or color alone to understand metrics or hierarchy.

## 8. Analytics

### 8.1 Required dashboard and definitions

Analytics is a top-level section at `/analytics`, defaulting to all entities. An optional entity selector filters the same dashboard alongside target and date/time filters. Entity Analytics links select that entity on the main dashboard. Global counts and cohorts use all selected records once, recomputing means and medians over the combined post cohort. Source-specific additional metrics are shown in entity scope to keep differing units and meanings separate. Feed pagination keys include entity so matching site/target/feed values in different namespaces remain distinct. Default to all collected dates; choose daily buckets for spans up to 90 days, weekly up to two years, and monthly beyond that. The user may choose day/week/month; reject a request exceeding 1000 buckets with an actionable coarser-bucket suggestion. Weeks start Monday UTC; months are calendar months. Clip first/last buckets to the selected interval.

| Measure | Definition and presentation |
| --- | --- |
| Records over time | Count each selected current record once in the bucket of the selected timestamp; never count observations/recollections as additional posts |
| Posts and comments over time | For supported schemas, separate posts and comments including replies; show unclassified records separately |
| Source-date range | Min/max known `source_posted_at`, with the count of unknown dates shown separately |
| First collected over time | The `first_published` time-field selection counts first publications, labeled accordingly |
| Mean observed comments per post | For selected known post records, count all currently stored comment/reply descendants belonging to each post; include zero-comment posts. Numerator may include comments outside the post cohort's date window; label this cohort definition explicitly |
| Median observed comments per post | Median of those same per-post descendant counts; even-sized samples average the two middle values |
| Discussion-size distribution | Number of selected posts with 0, 1–5, 6–20, 21–100, or 101+ observed comments/replies |
| Collection freshness | Latest successful publication timestamp and per-target/feed `last_completed_run` evidence; label the latter a verified run boundary, not a wall-clock completion time |

Replies count once as comments, not both as a comment and a second reply total. A child behind a missing parent can count toward a post only if explicit root evidence identifies that post. Comments with no known post are shown separately and excluded from per-post denominators. Unknown kind/schema is unclassified, not assumed to be a post. If there are no eligible posts, averages are “Not available,” not zero. No numeric rates or coverage percentages may be derived from an unproven observation interval.

For unknown posting dates, an unbounded source-time dashboard shows an “Unknown date” count outside the time chart. A bounded source-date filter excludes those records and states that exclusion. Empty time buckets within a displayed range show zero collected records, with wording explaining that zero does not prove no source activity or continuous collection. With no known dates and no explicit interval, show an empty-chart explanation instead of inventing dates.

Use line charts for activity trends and bars for distributions. Pie charts are unnecessary. Render small inline SVG charts from numeric server-side data, with titles, axis labels, units, and an adjacent accessible data table (which may be in a disclosure). Keep source posting and collection/publication series clearly distinguished. Never plot reaction/vote histories from latest-value snapshots.

### 8.2 Analytics extension and execution

Analytics providers are separate from display adapters. Define a registry and typed contract for schema support, record classification, metric definitions (label, unit, missing-value policy), and bounded aggregation. They must return typed values/series, never arbitrary HTML or raw SQL from configuration. Presentation adapters are not required to implement metrics.

Provide built-in discussion classification for the supported Facebook/Reddit schemas. Optional provider selection follows explicit entity `presentation.analytics`, then the configured site's optional analytics default or registered built-in entity default, then generic metadata-only metrics. As with formatter selection, an explicitly configured unknown provider is a startup error. An unsupported schema contributes generic record/date counts and an unclassified notice. Do not combine differently defined metrics under one “engagement” label. Missing provider capability is visible, not an exception that removes generic analytics. If a provider fails for a record or aggregate, retain generic metrics, omit the affected derived result, and show a scoped unavailable-result notice; never publish a partial sum as a complete metric. Log sanitized provider/entity/schema identifiers.

Do common counts/date grouping in SQL where practical. Source classification may use bounded batch iteration over required payload fields, with fixed-size accumulators and batched relationship lookups. Never call the display formatter once for every row merely to compute analytics, perform a query per comment, or load every JSON payload at once. Per-post distribution/median calculation may use database grouping or temporary/query-local aggregate counts rather than retaining content. An exact on-demand aggregate can scan matching data; document that cost. Persistent rollups, materialized views, and a background analytics worker are not required.

Read one coherent snapshot per analytics request and include its data boundary. Keep source-specific calculations behind their providers. If caching is introduced, keep it bounded and key it by installation/entity/target/filter/bucket/provider and publication watermark; never return stale cached results after a new publication. Do not add persistent derived tables without a demonstrated need and a packaged migration.

## 9. HTTP and data handling

Escape all payload values, author names, field labels, and JSON in Jinja. Treat body text as text; rich HTML/Markdown rendering is not required. Source/author/attachment links must use validated HTTP(S) URLs without embedded credentials; reject executable schemes and malformed URLs. External links opened in a new tab use `noopener noreferrer`. Do not fetch those URLs on the server.

Validate Host against the configured local listener and permitted loopback host aliases; reject foreign/null Origin headers when present, while allowing normal local GET navigation without Origin. Do not enable permissive CORS. Use locally served assets and a restrictive content policy compatible with the implemented templates/SVG, disable framing, and mark data pages/responses `Cache-Control: no-store`. Forwarded headers must not widen the local boundary. Reuse applicable transport validation concepts without making web serving depend on MCP configuration.

Only read routes are required. Error pages must preserve navigation, provide an actionable message, and omit secrets, raw exceptions, database URLs, and installation filesystem paths. Adapter errors can identify the entity, record ID, schema version, and registered adapter name in sanitized logs. Database/session errors are request errors, not empty data.

## 10. Performance and implementation constraints

- One shared engine per service; sessions are request/query-local and closed promptly. No ORM sessions in global objects or templates.
- Database-limited record matches, batched schema/provenance loads, bounded ancestor expansion, and no per-card provenance query.
- No complete-entity JSON load for a feed page, no unbounded recursive Python rendering, and no external network calls during display/analytics.
- Use existing entity/parent/time indexes; inspect SQLite query plans on a representative fixture. Add indexes only where evidence justifies them, through a packaged Alembic revision with focused migration tests.
- For lists, keep exact counts in SQL; do not compute a full analytics dashboard to render each header. Factor/cache bounded classification summaries where needed, with the same publication boundary.
- Initialization, serving, and wheel resources work independent of the current working directory. Package templates, CSS, optional JS, and any adapter fragments under `src/audre`.
- Preserve generic storage and explicit extension composition. Do not add one database table per website or require a payload rewrite for presentation.
- Implement in the current editable Audre Python environment. Follow repository instructions: do not stage changes, do not inspect `archive`, and run focused rather than full-suite tests.

## 11. Acceptance and verification

Tests must use controlled local fixtures; no live source account, model call, or network collection is necessary. Build fixtures through supported publication/schema mechanisms where practical, including Facebook, Reddit, a differently shaped synthetic third source, a generic non-discussion entity, empty entities, multiple targets, and multiple stored schema versions.

The implementation is complete when all of the following hold:

| ID | Acceptance criterion |
| --- | --- |
| A1 | CLI and interactive shell launch the configured local listener, print a usable URL, require no profile/credentials, handle occupied ports, and shut down cleanly |
| A2 | Config defaults, invalid values, presentation inheritance/clearing, explicit registrations, and startup errors are covered by focused tests |
| A3 | Entity tabs include configured-empty and stored-only entities; target filters and scoped header statistics are correct |
| A4 | Flat records are globally timestamp/ID ordered across pages, including ties and nulls in both directions; date bounds are UTC and half-open |
| A5 | Nested pages preserve parent-child structure, identify context matches, order siblings deterministically, and never count context as additional matches |
| A6 | Threads are reachable from any feed record, focus works beyond page one, all descendants are reachable, and missing ancestors/roots remain explicit |
| A7 | Pagination rejects stale entity publication watermarks, invalid/filter-mismatched cursors, and entity/thread mismatches without silently losing records |
| A8 | Facebook, Reddit, third-source, override, unsupported-schema, adapter-failure, and generic nested-JSON cases render through the shared application |
| A9 | Distinct stored schemas are interpreted from their snapshots; null, absent, zero, empty content, and source timestamps retain their meaning |
| A10 | All required analytics match hand-computed fixture results, including repeated observations, zero-comment posts, orphan comments, unknown dates, empty cohorts, and even-sized medians |
| A11 | Charts have equivalent labeled tables; filters/navigation/disclosures work without JavaScript; mobile, keyboard, long text, and deep-thread layouts are visually checked |
| A12 | Escaping, URL validation, local Host/Origin boundary, error handling, response limits, and oversized-record inspection are tested |
| A13 | Reads do not change records/schema/feed/account state, do not start collection, and remain coherent during concurrent publication; later fresh reads see committed changes |
| A14 | A synthetic large fixture proves bounded list materialization and no N+1 provenance/adapter queries; query plans and aggregate cost are recorded without flaky timing thresholds |
| A15 | Packaged assets render outside the repo working directory; focused existing query/MCP/entity/CLI tests still pass where their shared code was touched |
| A16 | User and extension documentation explains serving, config, view/filter semantics, stale-cursor refresh, metric definitions, generic fallback, and adding a source formatter/provider |

Suggested new suites: `tests/test_presentation.py`, `tests/test_browse.py`, `tests/test_analytics.py`, `tests/test_web.py`, and `tests/test_web_browser.py`. Extend existing configuration/entity/command tests as appropriate. Browser tests should use a local app and controlled fixtures, follow existing browser marker conventions, and capture representative desktop/mobile screenshots for visual review. Run formatting, lint, and type checks on changed Python modules and the focused relevant tests; do not run the full expensive suite by default.

The [implementation checklist](DATA_VISUALIZATION_CHECKLIST.md) defines five required testing gates: foundation before storage work, storage correctness before HTTP work, usable browsing before dashboard aggregation, numerical analytics correctness before chart rendering, and final acceptance after integration/documentation. Pass each gate before proceeding to its dependent steps, recording commands/results and manual evidence. These are engineering checks, not user-approval checkpoints. Required skipped/unavailable checks remain pending; they do not satisfy a gate. Use independent expected results for numerical and pagination tests, deterministic synchronization for concurrency tests, and row/query bounds for scale checks. Revisit a passed gate only when subsequent changes affect its evidence. All A1–A16 criteria must have passing evidence at the final gate; the gates do not require the full expensive test suite.

Update `README.md`, `docs/configuration.md`, `docs/extensions.md`, and `docs/queries.md`; add `docs/web.md`. Operational documentation must describe the implemented system directly, without comparisons to abandoned approaches. Report any unverified platform/dialect behavior honestly.
