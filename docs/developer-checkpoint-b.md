# Developer checkpoint B: small collection and source comparison

Steps 15–20 are implemented and verified through controlled fixtures. Checkpoint
21 remains open until the developer confirms representative real collected
content and the repeated live run has been checked. The checklist requires this
confirmation before OAuth/MCP implementation proceeds.

The development setup uses the existing `default` profile and its saved Facebook
and Reddit sessions from checkpoint A. Its schema is migrated and the selected
configuration passes `audre validate`. The approved targets are:

- https://www.facebook.com/groups/9111508275567242/
- https://www.reddit.com/r/PropertyManagement/

Each plan is limited to one post, ten comments/replies combined, zero feed
scrolls and at most two expansion actions. A single older-thread revisit is
allowed within the same post budget. Initial lookback is seven days with a
24-hour timestamp overlap. The run stays sequential, human-paced and headless.
These limits cap the sample at 22 records total and do not imply full feed or
thread coverage.

## Developer action

From the repository root, run:

```text
.venv/bin/audre run default --config-dir .audre-dev/config --non-interactive
.venv/bin/python .audre-dev/review_collection.py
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
private permissions, and rendered in headless Camoufox. Live semantic comparison
and live repeated-run evidence remain pending.
