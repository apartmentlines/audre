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

`DiagnosticQueries.events(EventQuery(...))` delegates to the shared `EventReader`.
It accepts run/attempt identity, arrays of entities/profiles/plans/steps/sites/
operations/categories/outcomes, minimum severity and half-open time bounds.
Different dimensions combine with AND, array alternatives with OR. DEBUG is stored
by default, while queries default to INFO. Initial selection defaults to latest 50
unless a time bound is supplied; explicit `tail="all"`, `tail=N` and `tail=0` select
all retained matches, latest N, and a new-only starting boundary respectively.

Each bounded `EventBatch` has `schema_version`, `events`, `next_cursor`,
`resume_cursor` and scoped `notices`. Snapshot continuation fixes its committed
horizon; after it drains, use resume with the same filters to capture a new horizon.
Encrypted tokens bind generation, principal, permissions and normalized filters.
Empty pages can advance position without revealing skipped global IDs. Retention
may shorten pages; it never rewinds ordering. Gap notices conservatively describe
the selected entity scope, since deleted event contents are unavailable. Artifact
references report managed availability without filesystem paths.

`DiagnosticQueries.status()` returns bounded recent run/attempt summaries,
warning/error counts, retries and scheduled waits using `StatusQuery`. Time bounds
select run start; event-only filters are rejected. States remain available when
events were not recorded. Counts cover retained authorized evidence, with notices
for recording/retention limits. Partially authorized attempts have unknown current
outcome and hidden shared plan details; a run's remote outcome is `scoped`.
Outcome filtering uses current attempt status. Local reads can see unscoped
events. Explicit entity-scoped reads exclude unscoped events, strip mixed-entity
general details/artifacts, and return only permitted per-entity details and
summaries. Account-to-scope resolution uses current user grants. The runner and
local diagnostic service reconcile abandoned ownership; queries never resume
execution.
