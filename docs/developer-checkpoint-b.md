# Developer checkpoint B: small collection and source comparison

Checkpoint 21 is complete: the developer confirmed representative real collected
content, and the repeated live run was checked through the query service and
stored diagnostics. The evidence and coverage limits are recorded below.

This page records the completed checkpoint 21 sample. Current collection settings,
full-run acceptance and developer reviews are in
[Discussion collection](collection.md) and the
[retrieval enhancement checklist](../data-retrieval-implementation-checklist.md).
The commands below describe that checkpoint, not a request for another live run.

The checkpoint used the existing `default` profile and its saved Facebook
and Reddit sessions from checkpoint A. Its schema is migrated and the selected
configuration passes `audre validate`. The approved targets are:

- https://www.facebook.com/groups/9111508275567242/
- https://www.reddit.com/r/PropertyManagement/

Each checkpoint plan was limited to one post, ten comments/replies combined, zero feed
scrolls and at most two expansion actions. A single older-thread revisit is
allowed within the same post budget. Initial lookback is seven days with a
24-hour timestamp overlap. The run stays sequential, human-paced and headless.
These limits cap the sample at 22 records total and do not imply full feed or
thread coverage.

## Developer action

From the repository root, run:

```text
audre run default --config-dir .audre-dev/config --non-interactive
python .audre-dev/review_collection.py
```

The first command runs both small plans using the saved sessions and reports the
run ID and each plan's outcome. The second uses `RecordQueries` to create the
private local file `.audre-dev/collection-review.html` from that run's published
records. It performs no website access or collection. This ignored development
helper does not add a production query CLI.

Open the HTML file in your regular browser. Its source links, displayed text,
UTC timestamps and immediate-parent links support comparison with the source
pages. For each site, compare the post and a few comments/replies:

- Does the text match the source, without surrounding interface labels?
- Are known source timestamps correct, and unknown timestamps labeled unknown?
- Does each reply point to its immediate parent, including nested replies?
- Are there duplicates or missing items that were visibly accessible within the
  configured sample limits?

Report which site passed or the affected review record ID and discrepancy. The
report contains source content and is created with private file permissions;
there is no need to paste passwords, cookies or entire private threads into chat.
If either plan defers or fails, report its outcome/run ID instead of treating an
empty report as success.

After the representative output is confirmed, repeat the same small run. The
agent will inspect publication counts and query-service results for saved-login
reuse, stable identities, content updates and bounded incremental behavior.
A live feed can change between runs, so a different observed item is not by
itself a deduplication failure.

## Prepared evidence

The generated plans use Python collection and make no model calls. Live model
credentials are therefore not required for this checkpoint. All four model
adapters have controlled contract-test evidence; none is claimed live-tested.

The headless runner fixture exercises both generated starter plans against
controlled site pages, including nested parents, complete publication and a
second parallel run with no duplicate inserts. A separate real-browser recovery
test uses isolated local profiles: unattended expired-session deferral publishes
nothing; interactive assistance launches the actual native browser headlessly
against a local login fixture; verified recovery publishes the plan; a following
unattended run reuses the saved cookie and leaves the record unchanged. Warnings
remain in audit history. The developer's browser data is not used by these tests.

The review helper was tested against controlled committed records, checked for
private permissions, and rendered in headless Camoufox.

The developer completed run `fd5dbbdb-2c8f-4d30-b110-26dac8519d67` and confirmed
the review looked correct: Facebook inserted 10 records and Reddit inserted 11.
The Reddit sample contains one post and ten top-level comments. Its diagnostics
report 50 observed comments unselected and zero expansions. The selector emits
top-level comments before their replies, so the ten-comment cap can exclude all
nested replies even when they are loaded. This sample does not establish live
developer verification of Reddit nested-reply relationships.

The developer repeated the small profile in run
`112625b7-73dd-43bd-999a-e8ed42a3e018`. Both plans succeeded without an
authentication-recovery event. `RecordQueries` confirms Facebook retained the
same ten record IDs (one post, six comments, three replies), all unchanged.
Reddit selected thread `t3_1xrigpd`, distinct from the first run's `t3_1y0uk3h`,
and inserted one post and ten comments with no shared record IDs. The selected
post is older, consistent with the configured older-thread allowance; inserted
means new to this database, not necessarily newly posted on the website.
The database then contained ten Facebook records and 22 Reddit records, with no
duplicate source identities.

These runs verify Facebook recollection deduplication, distinct Reddit inserts,
and reusable authenticated access. They did not exercise live content edits or
Reddit recollection deduplication; those paths retain controlled test coverage.
No incorrect mappings or recovery behavior were identified in this checkpoint.
