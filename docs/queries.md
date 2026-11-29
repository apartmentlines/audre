# Record and diagnostic queries

`RecordQueries.query(RecordQuery(...))` reads only committed records. Filters
include internal record IDs, entity names, and profile/plan/run provenance from
any successful observation. Profiles filter provenance; they never confer access.
`time_field` selects `source_posted`, `first_published` (default), or
`content_changed`. Time windows are UTC-aware and half-open: `since <= time < until`.
Unknown source dates match an unbounded query but not a source-date comparison.

`new_only` returns matching records. `new_in_context` adds every accessible current
ancestor to each root or explicitly unavailable boundary, including ancestors
older than the filter window. Each response
deduplicates IDs and marks `is_match`; context-only records do not advance the
match cursor. Ancestors may repeat on subsequent pages. Presentation is parent
first, with siblings sorted by known source time then record ID; unknown dates
sort last. Match pagination itself uses immutable internal record IDs.

Records expose `parent_status` (`root`, `resolved`, or `unavailable`) together
with immediate-parent and root source identities. A confirmed unavailable parent
has a reason and verification time; its null local parent ID does not make the
child a root. Queries return verified stored ancestors without fabricating missing
records. Entity authorization applies to every match, ancestor, count and schema;
unavailable-parent metadata cannot reveal records in another entity.

Pagination fixes a publication horizon on the first page. Observation metadata
retains each record's source/publication/change timestamps at that horizon, so a
concurrent update cannot move a match past the page cursor or remove it from a
time window. Pages return **current committed payloads and current ancestry**,
not old payload versions. `matched_observation` reports the timestamp metadata
responsible for membership; it can differ from the current record after a newer
publication. A page's database reads share a real snapshot. Update policy still
does not retain previous payload versions.

The cursor binds the database location, filters, current entity scope, publication
horizon and last match ID. Page size and response bounds may change between pages.
Cursors are continuation parameters, not credentials: authorization is reapplied
on every request. No per-client last-read state is stored.

When the sweep completes, `next_after_publication` is its boundary. Use that as
`after_publication` in the next query to retrieve later first publications or
content changes, selected by `time_field`. This avoids missing equal-timestamp
publications and changes to already-scanned records. No-op recollection is not a
content change. A client choosing only a timestamp should retain an inclusive
overlap and deduplicate by record ID; publication boundaries are the reliable
incremental mechanism. Publication ownership serializes commit order on SQLite;
server advisory ownership includes a global publication-order lease before entity
leases. Actual PostgreSQL/MariaDB behavior remains unverified until selection.

Each page includes the complete JSON payload and shared metadata, plus one schema
definition per relevant `(entity, schema_version)`. `total_matches` counts only
authorized matching records, excluding context. Limits default to 50 matches,
2,000 total records including ancestors and 4 MB of serialized output. Limits
can be raised within validated caps. Oversized complete context/payload responses
fail explicitly; values and ancestor chains are never silently truncated.

Migration 0002 adds observation metadata and change flags. Existing observations
are backfilled from current records; older historical metadata cannot be
reconstructed. There were no supported query cursors before this migration.
New sweeps begin at the current publication boundary, and future observations
retain exact membership metadata.

`DiagnosticQueries.events()` filters run, entities, profile, plan, site, exact
severity/category/outcome and half-open time windows. Event IDs provide keyset
pagination and `next_after_event_id` supports polling. Warning/recovery events
are retained independently. Retention may leave gaps or shorten a pending page;
the cursor does not rewind. Artifact references distinguish available, expired
and unavailable managed files without exposing local paths.

`DiagnosticQueries.status()` returns bounded recent run/attempt summaries,
warning/error counts, retries and scheduled waits. Outcome filtering uses current
attempt status rather than an old warning's outcome. Local reads can see unscoped
events. Explicit entity-scoped reads exclude unscoped events, strip mixed-entity
general details/artifacts, and return only permitted per-entity details and
summaries. Account-to-scope resolution uses current user grants. The runner and
local diagnostic service reconcile abandoned ownership; queries never resume
execution.
