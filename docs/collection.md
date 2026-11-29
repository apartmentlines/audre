# Understand collected data

The starter plans collect accessible Facebook group and Reddit subreddit
discussions. A plan succeeds only when every target completes its required
passes. Results become visible together after success; progress counts during
collection describe observations awaiting publication.

## Adjust collection settings

Edit the existing `[steps.settings]` table in the relevant plan:

```toml
[steps.settings]
historical_backstop_days = 3
timestamp_overlap_hours = 24
collection_timeout_seconds = 3600
```

For Facebook, the table also supports `recent_activity_posts = 25`.

| Setting | Effect |
| --- | --- |
| `historical_backstop_days` | Maximum age considered by chronological feeds, measured from the run boundary |
| `timestamp_overlap_hours` | How far before the last successful feed timestamp to reread, limited by the backstop |
| `collection_timeout_seconds` | Active time allowed per target across its passes and ordinary retries |
| `recent_activity_posts` | Number of distinct Facebook Recent Activity discussions to inspect |

Increase the backstop before an initial run if you need more history. Increasing
it later does not force a full backfill: existing feed checkpoints and overlap
still determine the start. Larger windows or activity samples can take longer.
Login assistance and site cooldown time are excluded from active deadlines.

## Understand repeat runs

On the first collection, each chronological feed reads back to the historical
backstop. On later runs it starts from the later of the backstop or its last
successful timestamp minus the overlap. The end boundary stays fixed for the
attempt; records exactly on a boundary are included.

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

An unavailable required feed or incomplete discussion fails the plan. Images,
media transcripts, and external linked articles are outside collection coverage.

## Facebook coverage

**New Posts** reads back to its cutoff and expands accessible comments and replies
for each qualifying post, regardless of the comments' age.

**Recent Activity** inspects the first configured number of distinct discussions
in displayed order, or the available feed if shorter. It has no date cutoff.
Discussions already read in New Posts count toward this sample.

Recent Activity is a sample: new comments on other old posts may be missed.
Textless attachments receive an `[AUDRE: ...]` description; that description is
generated metadata, not OCR or source text. Media is not downloaded.

## Interpret missing content and counts

Deleted or removed ancestors can leave labeled gaps in a conversation. AUDRE
preserves known parent relationships and the reason for an unavailable parent;
it does not invent missing text. A later collection can resolve the gap.

Coverage depends on what your logged-in account can access. Collection controls
target the English website interface. Source changes during collection, hidden
content, and Facebook's activity sample limit completeness. A successful run
reports completed coverage of those passes, not a snapshot of everything on the
website. See [browsing and analytics](web.md) for interpreting stored counts.
