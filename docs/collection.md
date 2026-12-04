# Understand collected data

The starter plans collect accessible Facebook group and Reddit subreddit
discussions. Progress counts describe observations awaiting publication. See
[run outcomes](runs.md#run-a-profile) for when results become visible and how
failures affect other targets.

## Inspect published records

Read collected data from the command line without starting a server:

```sh
audre records --entity reddit_subreddits --limit 10
audre records --run RUN_ID --limit 10 --json
```

Replace `RUN_ID` with an ID from `audre status`. A run filter selects records
observed in that run's successful publications, including unchanged records;
returned values reflect their current stored content. Check individual target
outcomes and publication counts alongside the records, including for failed plans.
An empty result can be valid; check the target outcome to distinguish a quiet
source from a collection failure.

Increase `--limit` to read more matches. See
[pager controls](diagnostics.md#start-with-the-affected-run) for terminal navigation.

JSON responses contain one page under `data`, with records, schemas,
`total_matches`, and `next_cursor`. Continue
with `--cursor CURSOR` and the same filters until `next_cursor` is null.
`--mode new_in_context` includes ancestors marked with `is_match: false`.

Use `--time-field source_posted`, `first_published` (default), or `content_changed`
with timezone-aware `--since` and `--until` timestamps. For incremental reads,
save the completed sweep's `next_after_publication` and pass it as
`--after-publication`; select `content_changed` to include updates.
`audre help records` lists selection and response-size options. Local CLI reads
have access to all stored entities; use [MCP](mcp.md) for account-scoped access.

## Manage stored entity data

List stored entities, then inspect one's counts and targets. Replace `ENTITY`
with a name returned by `data list`:

```sh
audre data list
audre data show ENTITY
```

The entity view lists target names, latest membership, and metadata observation
times. To inspect one target's full metadata, replace `TARGET` with its listed
**Target** value:

```sh
audre data show ENTITY --target 'TARGET'
```

Add `--json` for structured output. For membership history,
[open the target in the viewer](web.md#inspect-targets).

To delete that target's collected data, wait for active collection to finish:

```sh
audre data clear ENTITY --target 'TARGET'
```

`clear` previews the scope and deletion counts, then asks for confirmation,
defaulting to no. Omit `--target` to clear the whole entity.

Deletion removes records, their revisions, target metadata and metric history,
and collection checkpoints for every profile sharing that entity and database.
Configuration and run history remain.
Later runs can collect the cleared data again within the
[configured collection window](#adjust-collection-settings).

## Adjust collection settings

Edit the existing `[steps.settings]` table in the relevant plan:

```toml
[steps.settings]
historical_backstop_days = 3
timestamp_overlap_hours = 24
collection_timeout_seconds = 3600
```

For Facebook, the table also supports `recent_activity_posts = 25`.

For Reddit, `confirm_mature_content = true` authorizes clicking “Yes, I'm over 18”
when Reddit prompts. It defaults to `false`; enable it only with the adult account
owner's authorization, since Reddit also enables mature content in that account.

| Setting | Effect |
| --- | --- |
| `historical_backstop_days` | Maximum age considered by chronological feeds and Facebook activity selection, measured from the run boundary |
| `timestamp_overlap_hours` | How far before the last successful collection boundary to reread, limited by the backstop |
| `collection_timeout_seconds` | Active time allowed per target across its passes and ordinary retries |
| `recent_activity_posts` | Maximum number of distinct Facebook Recent Activity discussions within the post window |

Increase the backstop before an initial run if you need more history. Increasing
it later does not force a full backfill: existing feed checkpoints and overlap
still determine the start. Larger windows or activity samples can take longer.
Login assistance and site cooldown time are excluded from active deadlines.

## Understand repeat runs

On the first collection, each chronological feed reads back to the historical
backstop or a verified end of the available feed. On later runs it starts from the
later of the backstop or its last successful collection boundary minus the overlap. The end
boundary stays fixed for the plan execution, including all its targets and
retries; records exactly on a boundary are included.

For example, with a three-day backstop and 24-hour overlap, a feed whose last
successful timestamp is an hour ago rereads roughly 25 hours. After a week
without collection, the next run covers only the last three days. Increase your
collection frequency to avoid such gaps. Overlap helps with delayed visibility
but cannot recover every late moderation or indexing change.

Recollected records keep their identity. Starter entities update changed values;
omitted fields preserve known data. A refreshed missing-parent verification time
can count as an update even when the discussion text is unchanged.

## Reddit coverage

Every target requires both **New Posts** and the community-wide **Recent Comments**
feed. They maintain separate timestamps. Recent Comments can discover new replies
on old posts; AUDRE fetches missing discussion context when needed.

Collected posts include their accessible text and metadata. Complete feed posts
do not require fetching every old comment: the comments pass discovers recent
comments separately. Discussions fetched for missing context include all
accessible comments and replies, including older ones.

Images, media transcripts, and external linked articles are outside collection
coverage.

## Facebook coverage

**New Posts** reads back to its cutoff and expands accessible comments and replies
for each qualifying post, regardless of the comments' age.

**Recent Activity** uses the same post-date window as New Posts. In displayed
order, it stops at the first post before the cutoff, the configured maximum
number of distinct posts, or the available feed's end, whichever comes first.
Discussions already read in New Posts count toward this refresh sample.

New Posts provides chronological coverage; activity order is not post-date order.
Recent Activity does not expand posts outside the window.
Textless attachments receive an `[AUDRE: ...]` description; that description is
generated metadata, not OCR or source text. Media is not downloaded.

## Interpret missing content and counts

Deleted or removed ancestors can leave labeled gaps in a conversation. AUDRE
preserves known parent relationships and the reason for an unavailable parent;
it does not invent missing text. A later collection can resolve the gap.

For Reddit comments with unresolved ancestry, AUDRE follows available parent links
before discarding the comment and any replies whose ancestry also remains
unresolved. A warning identifies each discarded comment, its parent, and the
missing ancestor when known. These comments are excluded from published records
and do not advance the comments feed's timestamp.

Coverage depends on what your logged-in account can access. Collection controls
target the English website interface. Source changes during collection, hidden
content, and Facebook's activity sample limit completeness. A successful run
reports completed coverage of those passes, not a snapshot of everything on the
website. See [browsing and analytics](web.md) for interpreting stored counts.
