# Discussion collection

The starter plans collect Facebook groups and Reddit subreddits through AUDRE's
owned Camoufox browser. Each target requires two passes; every target in the plan
must complete before any records or feed checkpoints publish. A failed required
feed, incomplete discussion, or later target rolls back the entire plan's work.

`Facebook.collect` and `Reddit.collect` receive trusted settings and a
`TargetReadContext`, then return a `TargetCollection` containing temporary records
and validated completion evidence. Read-only history lookups close their database
transactions before browser work. Collectors cannot publish or advance tracking.

## Settings and source windows

Set these values in each collection step's `[steps.settings]` table:

| Setting | Default | Meaning |
| --- | --- | --- |
| `historical_backstop_days` | 3 | Earliest source time considered by each chronological pass, relative to the fixed run boundary. |
| `timestamp_overlap_hours` | 24 | Inclusive overlap before that feed's committed newest timestamp, bounded by the backstop. |
| `collection_timeout_seconds` | 3600 | Active time available per target across both passes and ordinary retries. |
| `recent_activity_posts` | 25 | Facebook only: distinct discussions selected from Recent Activity. |

Settings belong to the plan step; entities own schemas, identity and update policy.
Different target policies can use separate plans. Unknown or site-inapplicable
settings fail validation. The profile independently selects human/fast pacing and
headless/headed operation.

Each chronological feed uses its own committed checkpoint:

```text
backstop = run_start - historical_backstop_days
cutoff = backstop if checkpoint is absent else max(
    checkpoint - timestamp_overlap_hours, backstop
)
```

The eligible interval is `[cutoff, run_start]`, inclusive. The UTC whole-second
run boundary stays fixed across targets and retries. Equality is processed;
encountering a known record never terminates traversal. Source ordering and the
entire loaded batch are checked before accepting a strictly older boundary.
Recognized pinned/recommended placements cannot terminate the chronological feed.
Unknown eligible timestamps, unexplained ordering changes, and truncation before
the cutoff fail explicitly. Positive source evidence is required for exhaustion.

Only qualifying feed observations advance that feed's timestamp. Incidental
thread content and old ancestors do not. A successful empty read retains the
timestamp and advances completion provenance. Initial historical limits and gaps
excluded by the backstop are reported. Overlap mitigates delayed visibility; it
cannot recover arbitrarily delayed indexing or moderation.

## Reddit subreddits

Reddit requires verified New Posts and the community-wide Recent Comments feed.
Both are checked before substantial collection and during traversal. Unavailable
comments, wrong redirects or mode loss fail the plan.

The New Posts pass collects every eligible post's title, full accessible text and
metadata. A feed card with an omitted body or truncation control requires a
discussion read, including for a stored post. Omission cannot replace known text
with a title-only value. Other complete post observations do not require expanding
every thread; the separate comments pass discovers recent comments independently.

Recent Comments has its own cutoff. It includes replies on old posts. A missing
root causes retrieval of the post and all accessible comments/replies, regardless
of age, before returning to the unread feed queue and validated cursor. Completed
discussions are reused within the attempt. Existing committed parents can establish
context without fetching them solely for batch membership. Missing intermediate
parents or a comment absent from the main thread require verified context or
direct-permalink reads.

Modern discussion markup and the legacy comments listing use consistent rendered
text extraction, preserving paragraphs and preformatted text. Comment bodies exclude
descendant replies and interface labels. Published URLs use stable source IDs;
source paths used for navigation remain scoped and validated. Whole-second listing
times retain their precision while finer discussion timestamps remain on records.
Image descriptions, media transcripts and external linked articles are not collected.

## Facebook groups

The New Posts pass verifies chronological ordering, reaches its cutoff, and fully
expands the accessible discussion for every qualifying post. Comments and replies
within those discussions have no separate age cutoff.

The mandatory Recent Activity pass selects the first configured number of distinct
in-scope discussion IDs in displayed order, or a positively verified end of feed.
It has no date cutoff. Duplicate IDs consume no extra slots. A discussion already
completed in New Posts counts toward the activity sample; its traversal is reused
unless new source evidence requires refreshing it. Confirmed individually
unavailable selected discussions retain their sample position and exclusion proof.

The browser reads scoped document data and responses generated by ordinary UI
actions; it sends no independent GraphQL requests. Quoted/attached stories are not
additional group posts. Explicit attachment-only posts receive a bracketed
`[AUDRE: ...]` description distinguishing images, shared posts with images and
generic attachments. This is generated metadata, not OCR or quoted source text;
actual accompanying text is retained and media is not downloaded.

Recent Activity is a limited sample, not a guarantee that every new comment on
every old group post was found. The source changes during traversal, so the two
passes are not a transactional website snapshot. Counts and explicit exclusions
qualify the completion report.

## Identity, hierarchy and completion

Starter identities combine canonical target, `node_type` (`post` or `comment`)
and source ID. `kind` describes `post`, `comment` or `reply`; replies share the
comment identity namespace. Reddit retains `t3_`/`t1_` source prefixes. Public
author fields and source timestamps are retained when observed; modification
times are never inferred.

Replies reference their immediate parent and separately retain their root post.
Cross-target/entity links, contradictory parents, cycles and self-links fail.
Missing fields cannot erase known data. A source-confirmed deleted or removed
ancestor may remain unresolved, with its source identity, reason and verification
time preserved. No ancestor body is fabricated and no reply is attached to an
invented root. Later collection resolves that relationship atomically. A fresh
verification timestamp is relationship metadata and can count as an update even
when content is unchanged.

Full discussions use an iterative queue for comments, nested replies, text
expansions and source-linked continuations. They require a verified inclusive
mode. A focused continuation may inherit that mode only with matching source-link,
thread, focused-comment and parent evidence. Empty discussions require positive
empty-source evidence. There is no successful count or reply-depth cap; all
accessible continuation work must be exhausted.

Each load must make progress through new identities, content, cursors or verified
control exhaustion. Three consecutive completed loads without progress, repeated
cursors, missing parent evidence, unreadable source structure, response-budget
exhaustion or an active deadline failure prevent publication. Controls target the
English interface. Finite readiness and parsing limits also apply in fast mode.

HTTP 429 or positive quota-exhaustion evidence pauses site traffic under the shared
[cooldown policy](configuration.md). The same attempt resumes safe reads with
completed discussions and feed position retained. Trusted cooldown and explicit
human login time are excluded from active deadlines. Ordinary transient failures
use the runner's finite retry policy. See [runs.md](runs.md).

## Verification

Headless fixtures cover full traversal, old roots, deep parent chains, feed loss,
timestamp boundaries, missing context, repeat stability, throttling and atomic
rollback. Actual authenticated first/repeat runs and developer content reviews
are recorded separately in the [enhancement checklist](../data-retrieval-implementation-checklist.md)
and [browser investigation](retrieval-browser-investigation.md). Their particular
counts and source availability establish those observations, not universal coverage
of inaccessible or future source content.
