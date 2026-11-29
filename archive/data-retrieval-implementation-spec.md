# AUDRE discussion retrieval enhancement specification

Status: implemented and verified; see the completed
[retrieval checklist](data-retrieval-implementation-checklist.md) for evidence
and coverage limits. Sections 3 and 12 define the live verification requirements.

## 1. Purpose and authority

Implement simple, deterministic, browser-scripted collection of new Facebook
group and Reddit subreddit information with substantially better coverage than
a small discussion sample. Collect posts, comments, and replies at every
accessible depth. Prefer useful coverage and explicit failure over complex
heuristics or silent omissions.

MUST denotes required behavior. Implementation evidence must distinguish tested
behavior from assumptions. There is no promise to retrieve content the platform
does not expose, or to detect every edit or deletion.

## 2. Scope and transaction boundary

### 2.1 One coupled operation

Each configured site collection plan MUST execute both required passes for every
selected community. Both passes are mandatory, including on the first run and
when the other pass returns no items. Do not split passes into separate plans,
allow a posts-only fallback, or expose a setting that disables a required pass.

For Reddit, the passes are New Posts and subreddit-wide Recent Comments. For
Facebook, they are New Posts and Recent Activity, including discussion retrieval.

All records, revisions, target resolutions, and proposed collection checkpoints
remain temporary until the **entire plan** succeeds. Publish them in one short
database transaction. Failure in either pass or any target discards the plan's
temporary results and advances no checkpoints. A failed publication rolls back
records and checkpoints together. Other independent plans retain their own
transaction boundaries.

An inaccessible Reddit comments feed is a hard failure requiring investigation.
This applies whether it is inaccessible on the first run or becomes inaccessible
after earlier success. Transient transport retries and established login
recovery are allowed; they must never substitute a different collection method
or convert the failure into successful posts-only collection.

### 2.2 Reuse and boundaries

Use AUDRE's worker-owned Camoufox browser, persistent authenticated profiles,
human-speed pacing, cancellation, retry ownership, scope validation, entity
schemas, identity resolution, diagnostics, and publisher. Keep site navigation
and parsing separate from persistence. Do not bypass pacing with independent
requests to private endpoints. Reading structured data delivered by normal
browser navigation and interactions is permitted within existing capture limits.

No AI inference is needed for extraction or navigation. No new external service,
scheduler, durable browser cursor, or cross-process execution resume is required.
Completed collection timestamps are durable source tracking, not execution
checkpoints. Temporary spill storage is allowed but is never published or reused
to resume another process.

## 3. Mandatory live browser availability gate

Before implementing dependent feed parsers, test all four required views with
the **actual AUDRE browser stack and authenticated local profiles**:

| Site | Required view | Initial navigation |
| --- | --- | --- |
| Reddit | New Posts | `https://www.reddit.com/r/{subreddit}/new/` |
| Reddit | Recent Comments | `https://www.reddit.com/r/{subreddit}/comments/` |
| Facebook | New Posts | Open the configured group and select New Posts. |
| Facebook | Recent Activity | Open the configured group and select Recent Activity. |

Use the developer's authorized test communities, initially
`https://www.reddit.com/r/PropertyManagement/` and
`https://www.facebook.com/groups/9111508275567242`.
Use headless collection mode, normal human-speed actions, and existing sessions.
Do not wipe profiles, publish diagnostic reads, change credentials, or alter
group/account settings. If a login is needed, use the normal developer login
handoff; do not automate private credential entry.

For each view, record the selected target, browser/package versions, timestamp,
authentication outcome, final URL, selected sort evidence, recognizable content
shape, source timestamp availability, and pagination/loading mechanism. Perform
one small continuation read where available. For Reddit comments, verify a
comment permalink can open its source discussion and the comments feed can be
resumed. For Facebook, verify the two sort choices actually take effect and
inspect a discussion's comment sorting and expansion controls.

Sort selection may use normal browser navigation to a site-supported sorted
view URL when the switcher is hidden, provided returned source metadata verifies
the selected mode and the live investigation confirms mode-specific behavior.
An echoed URL parameter alone is insufficient evidence. See
[the browser investigation](docs/retrieval-browser-investigation.md) for observed
Reddit layout differences and Facebook sort selection mechanics.

This gate proves access and basic mechanics, not exhaustive coverage. A valid
empty view needs positive evidence of emptiness. A timeout, redirect, challenge,
unrecognized page, or no matching selector does not prove an empty feed.

Public web fetches, a regular user browser, mocked responses, and synthetic
fixtures do not satisfy this gate. Retain sanitized structural evidence, not
cookies, tokens, full response bodies, or unnecessary discussion content.

If any required view is unavailable or its mode cannot be verified, report the
specific failure and stop dependent implementation. Investigate or obtain an
explicit developer decision; do not silently change the algorithm. The checklist
must keep this gate open until actual browser evidence exists.

## 4. Configuration and ownership

### 4.1 Collection settings

Expose these validated settings under the collecting plan's step settings:

| Setting | Default | Valid values and meaning |
| --- | --- | --- |
| `historical_backstop_days` | 3 | Integer 1–3650; historical window for each chronological pass. |
| `timestamp_overlap_hours` | 24 | Integer 0–8760; overlap before a committed feed timestamp, bounded by the backstop. |
| `recent_activity_posts` | 25 | Facebook only; integer 1–1000; distinct posts in the activity pass. |
| `collection_timeout_seconds` | 3600 | Positive finite number; maximum elapsed collection time per target across both passes. |

Reject unknown and site-inapplicable settings. Do not retain count caps on
chronological posts, comments, pages, expansion actions, or reply depth as normal
successful stopping conditions. The Facebook activity count is the intentional
coverage limit. Operational exhaustion is failure, as specified in section 10.

Settings apply to all targets in that plan. Different community policies use
separate configured plans, each still containing its complete two-pass operation.
Entities continue to own schemas, identity, and update policy; no second copy of
the same settings is added to entity metadata. Profile pacing remains shared.
Scheduling remains external; once daily is a suggested initial frequency, not an
algorithm requirement. All timestamp calculations use UTC.

### 4.2 Generated configuration and existing local data

Update the starter plans, validation, CLI help where relevant, and documentation
to describe these settings. No compatibility aliases or tests asserting absence
of removed flags/settings are required in this greenfield project.

Persist new tracking without deleting collected records or browser sessions.
An existing target without verified feed checkpoints starts with the normal
backstop window. Never seed a successful-feed checkpoint from the newest stored
record: earlier sampling or context retrieval does not prove feed coverage.
Preserve user-edited configuration and staged changes. If local test settings
must change, make the specific edits reviewable and retain target selections.

## 5. Time windows and persistent source tracking

### 5.1 Scope and state

Persist source tracking keyed by entity, site, canonical community identity, and
feed (`posts` or Reddit `comments`). It is shared across profiles collecting the
same entity and community, but never across different entity namespaces.

Store a nullable newest successfully collected feed-item timestamp, the last
successful run boundary, and publication provenance. Keep these independent of
individual record existence. Reddit has separate post and comment values;
Facebook has a post value only. Separate values do not imply separate commits.

Capture `run_start` once for the plan attempt at UTC whole-second precision and
reuse it across targets and retries within that attempt. Snapshot committed
tracking before browsing and
close the database read transaction. Preserve the existing ownership rules;
reconcile checkpoint updates under publication ownership without moving values
backward or allowing a stale attempt to replace newer completion metadata.

### 5.2 Effective cutoff

For each chronological feed:

```text
backstop = run_start - historical_backstop_days
cutoff = backstop if checkpoint is null else max(
    checkpoint - timestamp_overlap_hours,
    backstop,
)
```

Retrieve items with creation times in the inclusive interval `[cutoff, run_start]`.
Items newer than `run_start` do not advance the checkpoint and must not prevent
traversal of older entries. They may be observed incidentally during full-thread
retrieval; they remain eligible for the next chronological pass.

Equality at the cutoff MUST be processed and deduplicated. A known ID does not
terminate a chronological pass. IDs may still identify pagination cursors,
deduplicate records, and detect repeated pages.

Overlap mitigates delayed visibility and feed movement; it does not guarantee
recovery of arbitrarily delayed moderation or indexing. If the backstop excludes
a period since the last successful feed boundary, emit a coverage-gap warning
with that interval. On first collection, identify the initial historical limit
without implying earlier coverage. Repeated failures can cause information to
age beyond the backstop; report this rather than silently implying continuity.

### 5.3 Valid completion and checkpoint advancement

A chronological pass completes only when it reaches a validated item older than
the cutoff in the verified chronological stream, or a verified true end of feed.
Platform truncation before the cutoff is not true exhaustion. If the interface
does not permit distinguishing these outcomes, report incomplete retrieval and
fail. Inspect the full loaded batch before accepting its cutoff boundary.

Verify the requested sort and validate ordering across pages. Ignore recognized
non-feed inserts such as recommendations; handle pinned placements separately so
they cannot trigger early termination. Timestamp-less eligible items, ambiguous
source structure, or unexplained ordering violations fail chronological
completion. Do not infer exact dates from relative text or observation time.

Only feed items actually persisted from this chronological interval contribute
to the proposed maximum timestamp. Context ancestors and comments found through
thread expansion do not advance either feed's checkpoint unless also observed
and processed as qualifying items in that feed. With no newer eligible items,
retain the timestamp but record successful completion metadata, including for
a verified empty feed. Commit proposals only under section 2.1.

Preserve the precision supplied by each source view. Reddit's comments listing
supplies whole seconds, while discussion pages may supply fractional seconds.
Feed evidence records that precision explicitly and may match a finer record time
within the same source second. Keep the finer record timestamp; checkpoint
proposals use the feed's own timestamp. A finer timestamp after `run_start` is
context for this attempt and must not contribute to its checkpoint. Whole-second
run boundaries and comment-feed checkpoints keep inclusive comment cutoffs at
the precision the listing can actually supply.

## 6. Identity, deduplication, and discussion relationships

### 6.1 Source identity and accumulation

Retain entity-scoped, target-qualified stable source identities. Reddit `t3_`
post and `t1_` comment IDs preserve their namespaces. Top-level comments and
replies must be classified from explicit parent evidence, not visual indentation
or text semantics. Never change kind merely because an ancestor is unloaded.

For the starter discussion entities, use a source `node_type` of `post` or
`comment` plus source ID and target for identity; replies share the comment node
namespace. Retain `kind` (`post`, `comment`, `reply`) as descriptive structure,
not an identity component. This permits referencing an unavailable comment
ancestor without knowing that ancestor's own nesting level. Update the starter
schemas and migrate their stored identities and references together, rejecting
collisions and preserving record IDs, content, and publication history. Respect
custom entity identity rules or report an explicit configuration incompatibility;
do not silently rewrite arbitrary custom entities.

Accumulate one record per source identity across passes, pages, context reads,
and thread revisits. Consistent observations merge; later explicitly observed
fields can update earlier ones. Missing fields never erase known data. Conflicting
root/parent identities or ambiguous contradictory observations fail validation.
Deduplication happens before calling the publisher as well as against stored
records. Preserve configured update/version behavior for incidentally observed
edits; systematic edit/deletion discovery is outside scope.

For a Facebook post with an explicitly absent message and verified attachment
metadata, use a bracketed `[AUDRE: ...]` description instead of an unexplained
null display. Distinguish a photo, a shared post containing a photo, and generic
attachments from observed metadata. The description is collector-generated,
never quoted source text or OCR. Preserve actual accompanying text when present;
do not borrow a shared post's text, classify avatars as attachments, infer text
absence from an omitted message field, or download media. Describe this meaning
in the entity schema metadata and retain immutable published schema snapshots.

### 6.2 Existing and missing parents

Resolve parents using temporary records and committed records from the same
entity and target. Do not require re-fetching an existing ancestor solely to
include it in the batch. Recheck references during publication. Root post and
immediate parent source identities must remain distinct and verifiable.

When a Reddit feed comment references a post absent from both temporary and
committed history, open its scoped permalink, retrieve the post and **all its
accessible comments and replies**, regardless of age, then resume the comments
feed. Do this at most once per post per attempt after successful full expansion.
If the post exists but an intermediate comment ancestor is missing, retrieve
the necessary context chain; a full thread traversal is an acceptable simple
implementation. Deduplicate all resulting records.

If a feed comment is absent from the retrieved thread view, follow its scoped
comment permalink. Retain already verified thread ancestry and follow explicit
parent permalinks when the context view omits an ancestor. Require source identity
and parent agreement across these reads. A source removal notice may appear only
at the direct permalink; record that exclusion evidence while retaining genuinely
readable feed content and its independently verified parent. Missing context
without such source evidence still fails the collection.

### 6.3 Deleted or unavailable individual content

Confirmed deletion/removal or an explicit content-unavailable response for an
individual item is different from a broken feed, timeout, challenge, or parser.
Retain existing records; do not infer deletion from absence in a feed. Store an
observed deletion marker when it is genuine source content. Record confirmed
individual exclusions with scoped diagnostics, and continue other accessible
items. These exclusions qualify the coverage report, not the required-feed
availability rule.

If a collected child has an explicitly known but unavailable ancestor that was
never stored, preserve the child's source parent/root references without inventing
an ancestor body or attaching it to the root instead. Support an explicit
unresolved relationship: the source identity remains known, the local parent ID
is null, and relationship status distinguishes it from a true root. Only a
confirmed unavailable ancestor permits this condition. Unknown parent identity
or unexplained missing context is an extraction failure.

Extend normalization, persistence, schema metadata, and queries coherently for
this representation. Resolve the local relationship if that ancestor is later
collected, under the normal atomic publication and entity-scope rules. Ancestor
queries return verified accessible ancestors and expose the unresolved boundary
honestly; they must not invent hierarchy or leak another entity's records.
Preserve publication snapshot semantics when relationship resolution changes.

## 7. Reddit algorithm

### 7.1 Preflight and New Posts

Validate authenticated access to both required feeds before substantial work,
and validate again during traversal. Successful preflight does not excuse a
later comments-feed failure.

Navigate to `/r/{subreddit}/new/`, verify the subreddit and New ordering, and
traverse to the post cutoff using section 5. Collect each qualifying post and its
source metadata. This pass does not require expanding every known new post's
thread: the required comments pass discovers qualifying comments independently.
Stage records and the proposed post checkpoint; publish nothing yet.

A feed card that omits its body does not prove the post is title-only, even when
no truncation control is visible. Read the discussion to establish complete current
text before staging that observation as final. This also applies to committed
posts: preserve legitimate edits without replacing known text with an incomplete
feed representation. Normalize rendered text consistently across Reddit's feed
and discussion layouts, preserving paragraph breaks and preformatted text; use
stable identity-based record URLs so source view differences do not create updates.

### 7.2 Recent Comments

Navigate to `/r/{subreddit}/comments/` and verify that it is the community-wide
recent-comments feed, not a post's thread or ranked post feed. Traverse to its
independent comment cutoff. Collect top-level comments and nested replies
regardless of root post age. Resolve hierarchy under section 6.

Preserve feed position before opening context: use a browser-worker-owned
secondary page if supported cleanly, or a validated cursor/permalink plus an
in-memory queue of unread entries. No concurrent browser ownership is needed.
On return, verify target and feed mode; deduplicate repeated entries. Browser
Back alone is insufficient unless tested to preserve traversal correctly.

After both passes and hierarchy validation succeed, return the complete temporary
result with both checkpoint proposals for whole-plan publication. If the comments
feed disappears, redirects incorrectly, loses its required semantics, or cannot
reach completion, fail the plan. Do not silently substitute visiting a sample of
post threads.

## 8. Facebook algorithm

### 8.1 New Posts

Open the configured group, select New Posts, and verify the selected mode.
Traverse the post feed using the chronological cutoff. For every qualifying post,
retrieve its source content and fully expand the accessible discussion under
section 9. Comments of any age are eligible; do not apply the post cutoff to
comment traversal. Stage the proposed post checkpoint only after this pass
completes, without publishing it.

### 8.2 Recent Activity

Select and verify Recent Activity. Collect the first `recent_activity_posts`
distinct in-scope discussion IDs in displayed order, or all IDs up to verified
feed exhaustion. Do not apply a post or comment date cutoff. Collect each post
and all its accessible comments/replies, including posts absent from history.

Duplicates do not consume extra slots. A post already expanded in the New Posts
pass does count toward the selected activity set; reuse its successful traversal
unless newly observed source evidence requires further expansion. Do not replace
overlapping posts with additional lower-ranked posts. Record the observation
boundary: the site is changing during collection, not a transactional snapshot.

A selected discussion that is confirmed individually unavailable still occupies
its position in this distinct activity sample. Retain its source identity and
dated exclusion evidence in completion metadata and scoped diagnostics; do not
fabricate a post record or replace it with a lower-ranked discussion. This does
not permit an excluded item without a persisted record to advance a chronological
checkpoint.

Only after both passes complete may their combined records and post checkpoint
publish with the rest of the plan. Missing sort modes, incomplete expansions,
or premature activity-feed stalls fail the plan. Recent Activity is a heuristic
for older discussions; success does not mean every new comment in the group was
captured. The value 25 is a configurable starting choice, not a measured coverage
guarantee.

## 9. Full discussion expansion

Use an iterative work queue for comment pages, continuation links, collapsed
threads, and nested reply controls. There is no arbitrary nesting depth limit.
Select a verified inclusive comment mode where offered; do not treat Most
Relevant as complete. If an inclusive traversal cannot be established for a
required full discussion, fail explicitly.

A source-linked focused reply continuation may omit global sorting controls.
It can inherit the verified inclusive traversal only when its link was observed
in that traversal and its returned thread permalink, focused comment identity,
and explicit parent evidence agree. Contradictory sort metadata, an unlinked
page, or requested URL parameters alone cannot establish completeness. Relative
visual depth on a focused page never overrides an explicit source parent ID.

If an empty discussion offers no sort control, completion requires both an
explicit visible empty-discussion message and source metadata for that same post
reporting zero total comments. Any readable comment or positive total contradicts
that proof. Missing controls, missing metadata, a ranked empty result, and counts
alone are insufficient. The discussion must still settle and all text-expansion
work must finish before returning the root record.

Scope controls to the active discussion; never click unrelated feed actions.
Expand truncated source text as well as collapsed replies when required to
retrieve the complete text. Follow only validated community/thread links.

After each action, wait for a meaningful load outcome and merge newly observed
IDs and content. Progress can be new IDs, changed pagination state, or verified
removal/exhaustion of a loading control; element count alone is insufficient for
virtualized pages. Track repeated cursors and controls to detect loops.

A discussion completes when its accessible continuation work is exhausted and
loading has settled. The absence of a selector during loading is not completion.
A visible remaining control that repeatedly yields no progress is a failure,
not a silent skip. Displayed total comment counts are useful diagnostics but are
not exact acceptance counts because moderation and visibility may differ.

Retain incremental browser response capture and parsing limits. Drain captures
promptly; overflow or unreadable source fragments fail the read. Large traversals
may stage normalized records in temporary disk storage to avoid retaining every
raw page in memory. Do not remove resource protections to simulate completeness.

## 10. Recovery, operational limits, and diagnostics

### 10.1 Recovery

Use the finite transient retry policy for transport and server failures other
than HTTP 429, honoring server retry timing and avoiding nested retry multiplication.
All automatic attempts remain read-only on
the source sites. Retry state must not duplicate staged records or partially
advance tracking. A subsequent process starts the algorithm again from committed
source tracking. Check cancellation between navigation, parsing, and expansion
units and before publication.

Preserve the main document's HTTP status and `Retry-After` evidence even when
the browser raises a navigation exception for an empty error response. An empty
429 remains a rate-limit response; an empty 403 remains a hard HTTP failure.
Subresource and child-frame responses must not determine navigation failure.
Do not infer a server-requested delay when the header is absent.

The target deadline covers both passes and ordinary automatic retry waits, is
monotonic, and does not reset on retry. Exclude explicit interactive login handoffs
and trusted rate-limit cooldown waits, including waits inherited from another
worker. Collection code and model tools cannot arbitrarily suspend the clock.
Give each browser action a
finite readiness timeout. Permit at most three consecutive completed load attempts
without meaningful progress before reporting a stalled traversal; reset this
counter only on actual progress. These are recovery safeguards, not content caps.

Deadline exhaustion, response limits, pagination loops,
and unresolved loading failures produce a failed plan with incomplete-coverage
diagnostics. Confirmed individual unavailable items follow section 6.3. Never
publish an otherwise partial batch under a successful outcome.

### 10.1.1 Site cooldown policy

HTTP 429 opens a site-wide traffic circuit, independently of ordinary retry
attempts and their cumulative wait budget. Keep waiting and retrying under this
policy until the source recovers or the operator cancels. Repeated 429 responses
are not a successful empty result, an unavailable item, or ordinary retry
exhaustion. Cancellation retains committed data and discards unpublished work.

Configure `[rate_limits.defaults]` and partial `[rate_limits.sites.<site>]`
overrides in `audre.toml`. Resolve each omitted site field from the global default.
Use these defaults: initial cooldown 900 seconds, multiplier 2, maximum fallback
cooldown 3600 seconds, positive jitter 0–10%, and a 30-second server-timing safety
margin. Thus consecutive fallback waits are 15, 30, then 60 minutes, plus jitter.
The cap applies only to the fallback; never shorten a valid longer server delay.
Honor the longest of the fallback, `Retry-After` seconds/date, and applicable
quota-reset timing, then add the margin to server timing and positive jitter.
Reject nonfinite, negative, malformed and overflowing timing values safely.

For Reddit, interpret `X-Ratelimit-Reset` as seconds only when accompanied by an
exhausted numeric `X-Ratelimit-Remaining`. Observe those headers on successful
responses too: a positively exhausted allowance triggers a preventive wait.
Do not assume this header convention for other sites. Do not encode community
reports of website quotas as established request allowances. The OAuth API's
documented limits do not establish the browser website's limits.

Retain the existing human pacing, including the 2–5-second page-review pause.
Cooldown governs traffic suspension after positive throttling evidence.

Persist the cooldown deadline, escalation level and recovery history under the
installation's shared state directory. Serialize automated site browser ownership
across profiles/plans using that directory; acquire multiple sites in sorted
order. A new process must honor the existing cooldown before launching its
browser. Separate installations and unrelated applications sharing an IP cannot
be coordinated by this local mechanism.

When throttled, quiesce the entire affected context, including background tabs,
XHR/fetch, and polling. Block new requests while cooling down; already transmitted
requests cannot be recalled. Only the owning worker may reopen traffic for a
controlled read after the deadline. A browser navigation includes its necessary
subrequests; do not describe it as literally one HTTP request. Another 429 closes
the circuit again and increases the next cooldown. One successful response does
not clear escalation: require at least five completed navigations spanning 600
seconds since the first successful recovery navigation before resetting it.
Expose those thresholds as `recovery_successes` and `recovery_window_seconds`.

### 10.1.2 Resumption and evidence

Retry a failed top-level navigation at the same validated URL. For an interrupted
expansion or feed load, replay an explicitly read-only source unit from a verified
document boundary; never blindly repeat an arbitrary click or treat an aborted
load as exhaustion. Preserve completed discussions, completed passes, unread
comment entries and the saved comment-feed cursor. An incomplete discussion may
be reread; it is never cached as complete. Reloading a dynamically paginated feed
may require replaying its source-provided navigation to reconstruct the current
batch, with identity deduplication and all mode/order/cutoff checks intact.

Keep the fixed source window and whole-plan atomic publication boundary throughout
cooldown. In-process recovery preserves temporary work; process restart honors
the cooldown but begins collection from committed tracking. Persisting unfinished
source bodies or resumable execution snapshots is not required.

Emit scoped cooldown-start, next-attempt and recovery events, including delay,
escalation, header-derived timing, active versus excluded duration, and safe
request counts over 1, 10 and 60 minutes. Observe normal traffic; never send extra
diagnostic probes. Request metadata may include status, request type and hostname,
but not query strings, cookies, authorization headers, source text or raw error
pages. Allowlist parsed rate-limit headers. Test with local synthetic responses,
fake clocks, cancellation and separate owners before another live Reddit run.

### 10.2 Diagnostic contract

Emit scoped events for pass start/completion, retries, missing capabilities,
confirmed unavailable items, coverage gaps, and terminal failure. Include:

- Site, entity, canonical target, pass, run and attempt identifiers.
- Run boundary, cutoff, previous and proposed checkpoint, and commit outcome.
- Unique posts/comments/replies, duplicates, context fetches, expansion actions,
  pagination progress, elapsed time, and confirmed unavailable-item counts.
- Completion reason: cutoff reached, verified feed exhausted, activity count
  reached, or a specific failure reason.
- Coverage qualification, including Facebook's activity limit and any unavailable
  ancestors or backstop gap.

Pass completion events before commit describe staged work, not durable success.
Record the final publication outcome separately. Existing CLI, status, and MCP
observations must accurately reflect failures; no silent partial-success category
is introduced. Do not log credentials, cookies, tokens, complete response payloads,
or private content for debugging. Existing authorization applies to all new
events, tracking disclosures, and unresolved-parent metadata.

## 11. Implementation integration and documentation

Extend typed collection results to carry deduplicated records, target resolutions,
feed completion evidence, and proposed source tracking. Collector code has no
database publication authority. Keep intermediate state private to the attempt.
Ensure Python collection steps and any registered collection tool use the same
contracts and cannot bypass mandatory passes or commit tracking independently.

Use portable SQLAlchemy/Alembic changes for tracking and relationship metadata,
with short transactions. Support successful empty collection with explicit
validated target evidence, without manufacturing a record to establish an alias.
Migrate existing local databases without erasing history; do not infer feed
coverage in migrations. Production database selection remains outside scope.

Update the general implementation spec, applicable checklist evidence, README,
collection/configuration/query documentation, and generated templates to agree
with the implemented behavior. Document new source tracking separately from
unsupported execution resume. Remove obsolete collection settings and claims
from current documentation without adding compatibility scaffolding. Preserve
unrelated work; only the developer stages changes.

## 12. Acceptance and evidence

| ID | Required evidence |
| --- | --- |
| A1 | Actual authenticated AUDRE browser access to all four required views, with verified modes and basic continuation evidence (section 3). |
| A2 | Configuration validation and default tests; no arbitrary successful chronological or discussion content caps (section 4). |
| A3 | Independent scoped feed timestamps, inclusive boundaries, overlap/backstop behavior, fixed run boundary, empty completion, and monotonic atomic updates (section 5). |
| A4 | Missing Reddit root triggers full accessible thread retrieval and reliable comments-feed continuation; old roots and nested replies are retained (sections 6–7). |
| A5 | Facebook chronological collection plus exactly the configured distinct activity sample, with complete accessible discussions and cross-pass deduplication (sections 8–9). |
| A6 | Missing Reddit comments feed or Facebook required mode fails the plan; no staged records or checkpoints publish (sections 2, 7–8). |
| A7 | Deleted/unavailable ancestors, later relationship resolution, and ancestor queries preserve truthful hierarchy and entity authorization (section 6). |
| A8 | Stalls, unknown timestamps, bad ordering, retries, cancellation, deadlines, and response-limit failures are explicit and recover safely (sections 5, 9–10). |
| A9 | Failure of the second pass, another target, or publication rolls back every record and checkpoint in the plan; restart repeats safely (sections 2, 5, 11). |
| A10 | Existing deduplication, updates, parent queries, publication snapshots, and MCP scope protections remain correct (sections 6, 11). |
| A11 | Real first and subsequent runs reviewed against source discussions, with distinct live and fixture evidence and honest limitations (sections 3, 7–10). |
| A12 | Required tests, type checking, lint, formatting, documentation, and final diff review pass; no live credentials/content leaked (sections 11–12). |

Use meaningful unit, database integration, runner, and headless browser tests.
Synthetic browser fixtures must exercise real navigation/loading behavior and
controlled failures. All automated browser tests run headlessly with isolated
profiles. Live checks use authorized targets and existing authentication, with
separate test storage/configuration for publication where practical.

The developer must review representative live content and hierarchy, including a
nested reply and a comment on an old post. Do not fabricate such live cases or
post content to create them. If a case is unavailable, record it as unverified
and obtain evidence or an explicit scope decision. No reset of working profiles
or collected history is needed. A passing fixture is not a passed live gate.
