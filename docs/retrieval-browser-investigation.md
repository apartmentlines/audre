# Discussion retrieval browser investigation

## Current validation status: November 29, 02:00 UTC

All four required authenticated views have been verified through AUDRE's actual
headless browser stack. Complete-run acceptance remains separate from that gate.

| Evidence | Result |
| --- | --- |
| Facebook first complete collection | Publication 1 from run `314336af-1b44-4e33-9a86-963cee2e0b18`: 123 posts, 11 comments, nine replies. New Posts reached the seven-day cutoff; Recent Activity selected 25 distinct posts and reused 24 completed discussions. |
| Facebook recovery | A rendering timeout caused a bounded replay in a fresh session with the original source boundary. Both passes subsequently completed and published together. |
| Reddit source cases | Narrow actual checks passed explicit deleted/removed ancestors, native collapsed comments, and a feed item requiring its direct permalink to establish parent context. These are case-level checks, not completed feed coverage. |
| Reddit complete collection | Run `8791a274-19fa-49f3-9006-5a3cf26a476e`, publication 3: 59 posts, 592 comments and 435 replies. Both feeds reached the three-day cutoff; 58 context fetches, 12 expansions and 11 explicit unavailable ancestors. Hierarchy, source timestamps, database integrity and atomic checkpoints passed. |
| Reddit live cooldown | Actual HTTP 429 reported used 600, remaining zero and reset after 43 seconds. The same attempt suspended traffic for 957.24 seconds, then resumed its retained work and completed with 528.41 active seconds. These headers describe this observed quota, not a universal Reddit website limit. |
| Reddit repeats | Corrected repeat `8f78e99d-ef66-47c4-b244-37d094b22e77` restored omitted feed-card bodies and normalized view-dependent text/URLs. Stability run `5ddc0b8d-a33d-42a5-a05d-c51a331becf3` returned 136 unchanged and one refreshed unavailable-parent verification timestamp, with no payload/URL/identity/ancestry changes. Both independent checkpoints committed atomically. |
| Facebook repeat | Publication 2 from run `492742c9-068b-4858-ba50-f90e510d7b35`: three new observations (two posts and one comment), 35 unchanged, zero updated. Both passes completed; the post checkpoint advanced to 21:33:56 UTC. All three additions have source timestamps after the first publication. |
| Developer review | Both Facebook and Reddit content/hierarchy were accepted. Reddit review included nested reply 1025 and comment 674 under root 147, a 2023 post. Facebook's three textless-post cases passed targeted adapter checks after the requested display correction. |

Current live limitations have corresponding controlled checks:

| Observed condition | Controlled evidence |
| --- | --- |
| Missing/hidden account controls or unresponsive rendering | `test_bounded_extraction_and_positive_legacy_reddit_authentication`; `test_browser_timeout_relaunches_before_safe_replay_without_resetting_coverage`. A visible credential form/challenge remains distinct from unverified rendering. |
| Network connection reset | The real HTTP-close case in `test_bounded_extraction_and_positive_legacy_reddit_authentication` verifies safe transient classification; runner tests verify bounded replay. |
| Removed or deleted comment with accessible descendants | `test_reddit_removed_parent_requires_its_own_visible_source_notice`, parser ancestry tests, and coupled deleted-ancestor checks preserve exact source parents without fabricated records. |
| Feed item absent from the main thread view | `test_reddit_feed_permalink_resolves_missing_context_without_repeating_whole_thread` verifies scoped direct-permalink retrieval, explicit parent-link traversal, retained verified ancestry, and unavailable-body qualification. |
| Feed item without readable body | `test_bodyless_reddit_feed_items_require_readable_content_or_explicit_exclusion` covers recovered permalink text, confirmed deletion/removal without a checkpoint observation, and hard failure for unexplained missing content. |
| Focused Reddit reply continuation without global sort controls | Actual `force-legacy-sct=1` continuation supplies a thread permalink, focused comment identity and explicit parents; depth restarts relative to the subtree. The corrected adapter completed 102 records across two pages. `test_reddit_focused_continuations_require_verified_source_links_and_parent_ids` covers verified source-link provenance, wrong thread/focus, missing focus/parent, ranked metadata and unlinked navigation. |
| Facebook post without accompanying text | Developer review identified three examples. Actual source reads verified two shared-photo posts and one generic attachment. `test_textless_posts_describe_verified_attachments_without_borrowing_text` verifies explicit AUDRE descriptions while retaining actual captions; unobserved content and avatars do not imply an image post. |
| Identical Facebook reply labels beside comment articles | `test_facebook_sibling_reply_controls_use_their_own_comment_identity` verifies distinct source identities and rejects ambiguous containers. |
| Empty Facebook discussion without a sort menu | `test_facebook_empty_discussion_requires_scoped_zero_and_visible_marker` requires positive scoped zero-total and visible empty evidence, with no contradictory readable comments. |
| Capture overflow or incomplete source traversal | Bounded response and discussion stall tests fail explicitly. The earlier live capture overflow has not been independently diagnosed; successful later collection does not justify removing its limit. |
| Rate limiting during collection | Headless traffic tests verify quiescence, retained work, durable cooldown and cancellation; generated-plan tests verify coupled publication after repeated 429s. Live recovery completed in the original attempt. |
| Repeat feed cards omitting post text or varying formatting | The body-omission fixture requires a fresh complete discussion read, including actual edits. Rendered-text and stable-URL tests cover both layouts; live comparison verified restored bodies and stable subsequent content. |

No restrictions were deliberately triggered, no accounts were changed, and no
working browser profile was reset for these checks. Source counts describe
accessible observations, not unseen or moderated content. Detailed run IDs,
commands, gates, and remaining acceptance work are maintained in the
[implementation checklist](../data-retrieval-implementation-checklist.md).

Facebook's accepted runs used a seven-day backstop. The current default and
Reddit's accepted runs use three days. No further live Facebook run was made
after the developer's instruction to stop those checks. The dated investigation
entries below retain the evidence that led to the completed validation above.

## Full-run follow-up: November 28, 17:44 UTC

The first complete live attempt used isolated publication storage and the
default seven-day/25-activity-post settings. Both sites passed their initial
required-view checks, but the plan run did not publish any records. Reddit later
lost its positive authentication marker on reopening New Posts and deferred.
Facebook failed on an unrecognized New Posts continuation fragment.

A fresh authenticated AUDRE worker opened Reddit New Posts, Comments, then New
Posts successfully without a login or profile reset. This verifies continued
access in that worker; the earlier missing marker remains an investigation item,
not evidence of expired credentials or a successful complete collection.

Repeating the collector's exact New/Comments/New sequence reproduced the missing
marker. A subsequent structural evaluation timed out after 15 seconds and a
navigation timed out after 45 seconds. The page was unresponsive; the probe then
closed normally. Collection now verifies document responsiveness before treating
a missing marker as a login requirement. Browser timeouts use the existing finite
whole-plan replay policy with a browser relaunch, retaining saved profile data,
source-window boundaries and charged target budgets. Controlled headless tests
cover this distinction; the full live retry remains a separate check.

A small Facebook continuation read returned indexed Story edges, explicit
group-feed pagination, and nested Reel metadata below an attachment's
`style_infos/.../fb_shorts_story` path. That path carried affiliate information
and a later Reel metadata object, distinct from the enclosing ordered feed edge.
These attachment fragments must not count as new group posts or pagination
progress. The parser correction recognizes this observed ancillary path while
retaining scope, edge-order and page-completion validation. No raw source body or
authentication data is retained in this evidence.

A subsequent actual-collector probe identified the next unrecognized fragment:
an attached story's media subtree ending in
`all_subattachments/nodes/1/media/video_grid_renderer/video`, carrying
`id`, `instream_extra_config` and `instream_video_ad_breaks_comet`. The parser
recognizes media descendants beneath an indexed attachment, while still
rejecting unknown core feed structures and invalid source positions. Such
metadata neither adds feed entries nor establishes exhaustion. Twelve parser
and headless feed-browser tests passed after this correction; full live
collection is still outstanding.

The second full run exhausted Reddit's bounded retries and failed Facebook's
New Posts traversal, with neither plan publishing. A source-only Reddit collector
probe also stalled on reopening New Posts. A fresh-tab-per-navigation experiment
reproduced the same failure, including a timed-out document-state read with
numeric polling. That experiment does not justify changing production navigation.
The upstream [Camoufox issue 719](https://github.com/daijro/camoufox/issues/719)
describes similar unresponsive protocol symptoms in another build and launcher;
it is a diagnostic lead, not a confirmed cause of this failure.

Retaining separate feed and discussion tabs subsequently allowed Reddit's New
pass to reach 51 qualifying posts and the comments pass to open discussions.
One thread contained an explicitly deleted `shreddit-comment` with a readable
nested reply. The deleted node supplied `thingid`, `depth` and
`is-comment-deleted`, and its containing `shreddit-comment-tree` supplied the
root `post-id`; the deleted node had no `postid`, `permalink` or own comment body.
This is positive unavailable-parent evidence, not a reason to discard its reply
or attach the reply directly to the root. The source adapter preserves that
relationship without a fabricated parent record. A complete retained-tab live
traversal has not yet passed.

After the attachment correction, Facebook reached a post discussion rendered in
two nested visible dialog elements. They represent one active surface, not two
independent dialogs. The inner dialog visibly reported `No comments yet` and
`Be the first to comment.` without a sort menu. Its source comment-rendering
instance reported `total_count: 0` and an empty edge array. Background stories
had unrelated positive totals, reinforcing the need for post-scoped metadata.
Empty discussion completion requires the visible empty state and scoped zero
evidence together; separate dialogs, conflicting comments, missing empty state,
or a positive count cannot satisfy it.

A later Reddit discussion used native `details`/`summary` for a collapsed
comment, with no visible button or `role="button"` control. A normal summary
click opened the details and exposed the comment body; the surrounding
`shreddit-comment[collapsed]` attribute remained present. Completion must inspect
the disclosure's actual open state and expand its source control, rather than
treating the unchanged host attribute as permanent incomplete loading.

One subsequent Facebook worker passed both feed preflights, then left its New
Posts feed and authenticated markers beneath a hidden ancestor on the next
navigation. Structural evaluation remained responsive and reported an
interactive document with no visible login form. Repeating collection in the
same worker still timed out waiting for visible source controls. The worker
closed normally. This is a rendering/readiness failure, not evidence that the
saved login expired. Complete live collection remains unverified.

## Environment and scope

2026-11-28, Linux, editable AUDRE 0.1.0, Camoufox Python package 0.5.9,
Playwright 1.62.0, Camoufox browser 158.0.1-beta.41-3f2eb1d0.
Reads use `BrowserWorker`, `BrowserSession`, `PacingPolicy("human")`, configured
host-matched browser identity, headless mode, and the existing default profile's
authenticated storage. No collection results are published. Source text and
authentication material are excluded from this evidence.

Authorized targets are r/PropertyManagement and Facebook group 9111508275567242.
This investigation establishes available views and mechanics, not full coverage.

## Reddit observations

- `/r/PropertyManagement/new/` loads authenticated and exposes the selected
  `New` label in `shreddit-sort-dropdown`. Post elements carry `t3_` identifiers,
  subreddit identity, and exact timezone-bearing creation timestamps.
- Initial DOM count was 26 posts. A paced scroll through the initial page caused
  continuation loading: the page height grew from 7,881 to 15,338 pixels and
  older posts through November 21 appeared. The remaining DOM count was 23,
  demonstrating virtualization: element count alone is not a progress measure.
  A `faceplate-partial` names the `/svc/shreddit/community-more-posts/new/`
  continuation path. No direct requests were made to that endpoint.
- `/r/PropertyManagement/comments/` renders a legacy listing with 25
  `.thing.comment` entries, exact `<time datetime>` values, source fullnames,
  permalink/context/full-discussion links, and a `.next-button a` continuation.
- Clicking Next loads another 25 comments with an older first timestamp and a
  different first ID. The cursor is a source comment ID in the normal page URL.
- A source comment permalink opens a modern thread with `shreddit-comment`
  elements. Returning by the saved comments-page cursor URL restores the same
  first entry and 25-item page, also confirmed after restarting the browser.
- The comments listing is authenticated (`body.loggedin` and an actual POST
  logout form). The existing `Reddit.authenticated_selector` misses this legacy
  marker and reports false. This is an adapter limitation, not lost credentials
  or an unavailable feed. The implementation needs a positive legacy marker.
- A diagnostic evaluation immediately after clicking Next raced navigation and
  saw a temporarily absent body. Readiness waits are required after click-driven
  navigation. A later navigation stopped responding and the diagnostic session
  was interrupted; a fresh owned session successfully reopened both views.

## Facebook observations

- The group and a selected post load with positive authenticated account markers.
- The normal group view reports `TOP_POSTS` in source sorting metadata and
  `can_viewer_see_sorting_switcher: false`; no sort switcher is rendered for this
  account. The page offers Join group; no membership action was taken.
- Navigating normally to the group with `sorting_setting=CHRONOLOGICAL` returns
  feed data identifying `CHRONOLOGICAL` in both `sortingSetting` and
  `sorting_setting`, with stable post IDs and integer creation timestamps.
- Navigating with `sorting_setting=RECENT_ACTIVITY` returns feed data identifying
  `RECENT_ACTIVITY`, also authenticated, with a different initial post.
  Navigation parameters alone are not accepted as proof; the returned source
  mode is checked.
- Capturing only browser-generated responses through `capture_responses` and
  applying the existing Facebook parser showed New Posts growing from one to
  seven distinct posts after one paced 2,400-pixel scroll. Their source creation
  times were monotonically descending (1795879027 through 1795831735).
- The same small continuation test in Recent Activity grew from four to ten
  distinct posts. It included an older discussion (creation time 1795701283)
  ahead of newer posts, unlike the chronological ordering. One comment was
  exposed in the captured feed data. This supplies continuation and mode-specific
  behavior evidence, not merely an echoed navigation parameter.
- A source discussion exposes Most relevant sorting and reply controls such as
  View 4 replies and View 1 reply. Duplicate/hidden dialog markup exists;
  actionable controls must be selected by visibility and active discussion scope.
- Clicking Most relevant opens a menu with Most relevant, Newest, and All comments.
  The All comments description explicitly includes potential spam. Selecting it
  updates the visible discussion control to All comments. A View 4 replies action
  increased rendered article count from 16 to 18 and removed the visible control.
  This proves actionable reply loading, not that article counts equal source
  comment totals. The probe did not attempt exhaustive discussion retrieval.
- Select controls by their visible nested label: the menu's Newest description
  also contains the words "all comments", making broad text matching ambiguous.
  `:has(:text-is("All comments"))` distinguishes the actual menu choice.

## Availability gate outcome

All four required views are accessible through the authenticated headless AUDRE
stack, with continuation evidence. Reddit comment-to-thread navigation and saved
cursor return work. Facebook supports inclusive comment sorting and reply
expansion. Both diagnostic workers were closed after the reads; no records were
published and no profile was reset.

Implementation must accommodate Reddit's legacy comments layout and Facebook's
URL-based sort selection when the switcher is hidden. Verify the returned sort
metadata and observed feed behavior rather than assuming a query parameter took
effect. Required-feed absence remains a hard failure. These findings satisfy
the availability prerequisite only; complete algorithm coverage and recovery
still require implementation and subsequent tests.

The local response-capture probe initially attempted to detach its listener
after browser shutdown, causing a cleanup exception after successful reads.
The worker had already closed its browser; no publication was involved. The
probe's context ordering was corrected so capture detaches before session close.

## Discussion implementation observations

A subsequent small authenticated read of a 14-comment Reddit discussion with
`sort=new` confirmed the returned `shreddit-comments-sort-dropdown` source path
and visible New label. Nested `shreddit-comment` elements expose an explicit
`parentid` in addition to their enclosing comment structure. All 14 source
comments were rendered in that example; this does not establish general
discussion completeness or make displayed totals an acceptance count.

A second discussion navigation became unresponsive during a structural probe.
The diagnostic worker was interrupted and closed without publication. Browser
extraction now uses a finite Playwright wait; a controlled headless test verifies
that a never-resolving extraction promise times out and subsequent reads work.
This is recovery-mechanism evidence, not a claim that the live source issue was
resolved. Full live algorithm verification remains outstanding.

A fresh owned worker subsequently reopened that discussion successfully with
authenticated access and verified New sorting. It exposed 45 source comment
elements; all had recognizable body slots. Twelve `more-comments-permalink`
anchors were present as hidden fallback markup (zero layout rectangles), with
no visible continuation control. Such hidden links must not be treated as pending
work. `faceplate-loader` elements in this page are source bundle loaders containing
scripts, not evidence that comment data is still loading. Active loading checks
must distinguish those structures. Displayed totals remain diagnostic only.
Returning to the community comments feed in this worker reported authenticated
access using the corrected legacy marker. The worker then closed normally.

## Feed implementation observations

A further bounded authenticated Reddit read confirmed the New feed's returned
`shreddit-feed[reload-url]` path as `/svc/shreddit/community-more-posts/new/`,
with the selected community in `name`. The sort dropdown did not supply a stable
accessible label in this rendering. The adapter therefore verifies the returned
feed metadata. Its `faceplate-partial` continuation carries an opaque `after`
cursor; collection scrolls the normal page rather than requesting that endpoint.

Legacy comment entries supply whole-second `<time datetime>` values. Modern
discussion comments can supply fractional seconds for the same source item.
Collection preserves the finer record time while recording the feed's actual
precision in checkpoint evidence. The same read confirmed `listing-page loggedin`
body classes and normal `count`/`after` listing links. The worker closed normally;
these were structural reads, not a complete collection or a publication.

Further Facebook inspection confirmed source `GroupsSectionHeaderUnit` nodes
whose `title.text` names New posts or Recent activity and whose `target_group.id`
identifies the selected group. New-feed stories arrived as streamed edges with
explicit paths such as `group/group_feed/edges/1`. A separate deferred packet
for `group/group_feed` supplied `page_info`; unrelated page-info objects also
exist elsewhere in the page and must not be treated as feed completion evidence.

In this worker, New Posts loaded with positive visible authentication. Subsequent
Recent Activity navigations returned source data but left both the feed and
account controls hidden and the document `interactive`. This is an incomplete
page load, not successful view access or proof of expired credentials. A source
account label variant, `Account, your profile`, was present but hidden. The worker
closed normally; a fresh-session recheck is required before dependent Facebook
work continues. No records were published.

The fresh worker subsequently loaded Recent Activity with positive authentication,
a visible feed, and the visible `Account, your profile` control. The document was
still `interactive`. This distinguishes a usable scoped surface from the earlier
hidden incomplete load: document-wide completion alone is neither sufficient nor
necessary for source readiness. The authenticated selector now accepts that exact
visible account label; discussion settling still requires a visible source root,
quiet source content and no active source-loading indicator. The worker closed
normally. This recheck establishes access, not complete feed coverage.

A separate small activity-feed continuation captured browser-generated pagination
responses. Initial connection edges and indexed stream fragments use
`node/group_feed`; media-only deferred fragments also appear under attachment
paths and do not change feed membership. The scoped page-info packet ends the
page. The worker closed normally.

The implemented New Posts feed reader was then exercised on the authenticated
target. It verified the returned section and parsed source creation times, but
duplicate delivery of a continuation page appeared in the captured stream.
The source reader now deduplicates identical page/cursor evidence and preserves
page boundaries instead of flattening overlapping pages into one chronological
batch. Controlled tests cover this correction. This small live parser check was
not a full chronological collection and advanced no checkpoint; the worker closed.

## Sustained collection evidence — 2026-11-28

The isolated Facebook first and repeat runs completed, and the developer accepted
the extracted hierarchy, content and metadata. Three textless attachment cases
were subsequently verified through the actual discussion adapter and receive
explicit generated descriptions without image downloads. Detailed run identities,
counts and review evidence are in the enhancement checklist's phase-11 log.

Reddit's initial feed availability did not establish sustained collection
availability. Full runs encountered navigation errors after staging posts and
reading discussion context. The latest failed run,
`09eab453-a392-41b8-9318-031073207ef2`, exhausted bounded retries without publishing
Reddit records or checkpoints. A narrow fresh-browser probe then observed an empty
**HTTP 429 response without a Retry-After header** on the New Posts view. The
browser raised `NS_ERROR_NET_EMPTY_RESPONSE` rather than returning the response
from navigation. A scoped response observer supplied the actual HTTP evidence;
the error string alone does not establish the status of earlier failures.

AUDRE now preserves main-document HTTP status and supplied retry timing when
navigation raises. Controlled local-server tests verify empty 429/403/503
classification and isolation from iframe/image failures. These tests do not
establish that Reddit's restriction has cleared. No cooldown duration was supplied
by Reddit, and no cause beyond the observed rate limiting is asserted. Live
requests were stopped after the confirming probe. Complete Reddit first/repeat
collection and developer content review remain open acceptance gates.

## Baseline verification

`python -m pytest tests/test_collection.py tests/test_reddit_data.py
tests/test_facebook_data.py -q -W error`: 10 passed. This is baseline fixture
evidence, not verification of the proposed algorithms.
