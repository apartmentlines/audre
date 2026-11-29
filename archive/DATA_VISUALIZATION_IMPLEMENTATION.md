# Data visualization implementation evidence

Final acceptance evidence is recorded under G5 and the A1–A16 matrix below. Earlier sections record each dependency gate's checks and subsequent affected checks. Primary implementation/testing used the existing editable environment; the separate wheel environment is solely a packaging check.

## G1 — Foundation

Passed on 2026-11-29 in the existing editable Audre environment (`/home/hunmonk/.pyenv/versions/audre/bin/python`). Package metadata identifies this repository as the editable source. No environment was created or dependencies installed.

Commands and results:

```text
pytest -q tests/test_browse_contracts.py tests/test_presentation.py tests/test_web_configuration.py tests/test_configuration.py tests/test_entities.py tests/test_initialization.py
112 passed in 8.31s; no skips

basedpyright src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse_cursors.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse_cursors.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py
Exit 0, no findings

black src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse_cursors.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py
22 files formatted/unchanged

black --check src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse_cursors.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py
22 files unchanged

git diff --check
Exit 0
```

Evidence includes `test_presentation_does_not_change_published_schema` (actual migrated SQLite schema digest), `test_presentation_inherits_replaces_and_clears`, `test_contract_imports_do_not_load_web_or_collectors` (clean subprocess), `test_source_values_use_snapshot_and_no_network` (network calls forbidden), and `test_failure_is_detached_and_sanitized`. Source adapters interpret the stored schema while current configuration can have another version. The synthetic third-source adapter and independent provider both use injected registries. Generic tests preserve zero/null/empty/absent distinctions and explicitly bound large previews. Cursor tests independently cover filters, installations, null positions, malformed values, and stale entity boundaries.

Database browsing, HTTP, dashboard, browser and packaging acceptance remain pending. This evidence does not claim those later gates have passed.

## G2 — Storage

Passed on 2026-11-29. The shared record materializer preserves MCP record/schema meaning while batching browser provenance and schema reads. No schema migration was needed.

```text
pytest -q tests/test_browse.py tests/test_queries.py tests/test_parent_resolution.py tests/test_publication.py tests/test_storage.py tests/test_browse_contracts.py tests/test_presentation.py
139 passed in 24.62s; no skips or warnings

pytest -q -s tests/test_browse.py::test_large_feed_has_bounded_materialization_and_batched_queries
1 passed in 6.98s
Browse query plan (2401 records, 50 matches, 7 reads):
(8, 0, 0, 'SEARCH records USING INDEX ix_record_entity_source_time (entity=?)')

basedpyright src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse.py src/audre/storage/browse_catalog.py src/audre/storage/browse_ancestry.py src/audre/storage/browse_threads.py src/audre/storage/browse_cursors.py src/audre/storage/materialization.py src/audre/storage/queries.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py tests/browse_support.py tests/test_browse.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse.py src/audre/storage/browse_catalog.py src/audre/storage/browse_ancestry.py src/audre/storage/browse_threads.py src/audre/storage/browse_cursors.py src/audre/storage/materialization.py src/audre/storage/queries.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py tests/browse_support.py tests/test_browse.py
Exit 0, no findings

black src/audre/presentation src/audre/analytics src/audre/domain/browse.py src/audre/domain/discussion.py src/audre/domain/contracts.py src/audre/config/entities.py src/audre/config/settings.py src/audre/storage/browse.py src/audre/storage/browse_catalog.py src/audre/storage/browse_ancestry.py src/audre/storage/browse_threads.py src/audre/storage/browse_cursors.py src/audre/storage/materialization.py src/audre/storage/queries.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py tests/browse_support.py tests/test_browse.py
31 files formatted/unchanged

basedpyright src/audre/storage/browse.py src/audre/storage/browse_catalog.py src/audre/storage/browse_ancestry.py src/audre/storage/browse_threads.py src/audre/storage/materialization.py tests/browse_support.py tests/test_browse.py
0 errors, 0 warnings, 0 notes (after final storage test additions)

git diff --check
Exit 0
```

Storage evidence:

- All tests use temporary file-backed SQLite initialized through packaged migrations. Independent expected ID sequences test chronological page traversal, ties, nulls, both orders, date/target filtering, and unchanged MCP query behavior.
- `test_nested_matches_have_complete_deduplicated_context` verifies filtered matches and ancestor-only context separately. The 210-level ancestry test proves iterative traversal and explicit context-limit failures. Corruption tests cover cycles, target boundaries, and contradictory full parent/root identities.
- Thread tests traverse all 60 descendants and locate focus beyond page one. Explicit-root orphan fragments preserve missing-parent boundaries; other targets/roots remain separate. The large fixture also verifies a 2,399-comment thread loads only its root and bounded page/lookahead.
- `test_view_uses_one_snapshot_during_coordinated_publication` uses SQLite WAL and threading events, with no timing sleeps. A publication commits between queries in the reader; its header/page retain one snapshot, a fresh request sees committed data, and continuation rejects the stale entity watermark. Separate tests prove another entity does not invalidate it and empty-feed evidence contributes to its watermark.
- Durable record, schema, publication, observation, feed, revision and account tables are compared before/after browsing. Oversized Unicode/HTML-like text has a bounded preview and complete JSON inspection with no operational entity configuration included.
- The 2,401-record fixture loads exactly 51 ORM payload rows for a 50-match chronological page, materializes 50 display records, and executes seven reads including one provenance and one schema query. Classification scans batches of at most 300 records, caches only bounded metadata, and never publishes partial provider totals. The SQLite plan uses the existing source-time index without a temporary sort; no speculative index was added.

Only SQLite runtime behavior has been tested. PostgreSQL uses native null-last ordering; other dialects use an explicit null bucket. Server dialects remain unverified. HTTP response enforcement, browser usability and packaged serving remain pending at G3/G5.

## G3 — Usable browsing

Passed on 2026-11-29. Browsing is usable through `audre web serve` and the shared interactive-shell command. Analytics and final wheel/acceptance work remain pending.

```text
AUDRE_WEB_ARTIFACT_DIR=/tmp/audre-web-review pytest -q tests/test_web_browser.py tests/test_web.py tests/test_web_service.py tests/test_commands.py tests/test_browse.py tests/test_browse_contracts.py tests/test_presentation.py
144 passed in 58.77s; no skips or warnings

pytest -q tests/test_web.py tests/test_web_service.py
38 passed in 10.11s (final HTTP extension/context-limit additions and startup validation)

pytest -q tests/test_mcp_transport.py -k 'service_origins or no_auth_requires_loopback_ip or real_local_mcp_reads_and_rejects_mutations'
6 passed, 9 deselected in 1.93s; no skips

basedpyright src/audre/web src/audre/cli/parsers.py src/audre/cli/shell.py tests/test_web.py tests/test_web_service.py tests/web_support.py tests/test_web_browser.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/web src/audre/cli/parsers.py src/audre/cli/shell.py tests/test_web.py tests/test_web_service.py tests/web_support.py tests/test_web_browser.py
Exit 0, no findings

black src/audre/web src/audre/cli/parsers.py src/audre/cli/shell.py src/audre/domain/browse.py src/audre/storage/browse_ancestry.py tests/test_web.py tests/test_web_service.py tests/web_support.py tests/test_web_browser.py
15 files formatted/unchanged

black src/audre/web tests/test_web.py
8 files formatted/unchanged after final additions

git diff --check
Exit 0
```

The first browser attempt exposed the test suite's isolated XDG cache, not a missing system browser. The final browser fixture locates installed Chromium at session scope before per-test cache isolation, matching the existing MCP test approach. A strict locator conflict was corrected to select the labeled visible input rather than the target-search form's hidden copy. No required browser case is skipped.

Browser tests run headlessly with JavaScript disabled and real local HTTP. They follow generated feed-to-thread focus links, open native disclosures, return to preserved filters, submit forms, paginate, encounter HTTP 409 after publication, and refresh. They visit Facebook, Reddit, a differently shaped registered source, generic JSON, configured-empty and stored-only entities. All observed requests remain local. Keyboard skip navigation and focused deep replies are verified; 375 px pages have no document-wide horizontal overflow.

Screenshots were opened and visually reviewed, including the final compact filter layout and exact UTC-instant form preservation:

- [Desktop browsing](/tmp/audre-web-review/browse-desktop.png): readable cards, compact statistics, controls and keyboard focus.
- [375 px browsing](/tmp/audre-web-review/browse-mobile.png): wrapping controls and text, horizontally scrolling entity/view tabs.
- [Deep focused mobile thread](/tmp/audre-web-review/thread-mobile.png): indentation capped at six levels, depth/parent links retained, 12-level focused content visible and long text wrapped.
- [Empty mobile entity](/tmp/audre-web-review/empty-mobile.png): explicit zero/unknown states and usable filters.

The real CLI subprocess test starts from outside the repository, follows its structured `connection_url`, fetches HTML/CSS, sends SIGINT, and confirms the port can be rebound. Another real process verifies occupied-port failure without a misleading startup URL. Shell dispatch uses actual setup/application validation and returns control. Missing SQLite files are not created; stale migration heads require explicit `audre init`. Host/Origin, escaping, unsafe links, malformed filters, safe database errors, oversized attachments, context-limit corrective links and immutable-schema formatter fallback are covered by HTTP tests.

The browser tests exercise Chromium on Linux. Other browser engines and operating systems remain unverified. G5 still requires a built-wheel resource/isolated-install check; editable-package serving outside the working directory does not replace it.

## Analytics foundation — step 18

The optional metric contract accepts batches of at most 300 detached records. It declares labels, units and missing-value policy, bounds series to 1000 points, rejects nonfinite/ambiguous values, and abandons failed custom calculations instead of returning partial sums. Classification-only providers remain valid and display adapters have no metric requirement. Dashboard result contracts separate generic record/date evidence, classification, discussion statistics and optional provider results.

```text
pytest -q tests/test_analytics_contracts.py tests/test_presentation.py tests/test_browse.py tests/test_web.py
104 passed in 17.20s

basedpyright src/audre/analytics tests/test_analytics_contracts.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/analytics tests/test_analytics_contracts.py
Exit 0 after correcting fixture-import lint issues

black src/audre/analytics tests/test_analytics_contracts.py
8 files formatted/unchanged

pytest -q tests/test_analytics_contracts.py tests/test_presentation.py
43 passed in 0.30s after fixture cleanup
```

G4 remains pending. Numerical dashboard aggregates, discussion statistics, charts, extension documentation, wheel verification and the final acceptance audit are not yet delivered.

## Generic analytics — step 19

Revalidated the worktree after handoff: step 19 had been checked without a service or numerical tests, so it was reopened and implemented before dependent work. `AnalyticsService` now computes generic metadata and calendar counts in SQL within one read snapshot. It counts current identities rather than observations, preserves separate source/first-publication/content-change dates, clips UTC calendar buckets, enforces 1000 buckets, and pages retained feed evidence in batches of 100 with scoped publication-bound cursors. Freshness is explicitly all-time entity/target evidence, independent of the source-date window.

```text
pytest -q tests/test_analytics.py
12 passed in 5.33s

pytest -q tests/test_analytics.py tests/test_analytics_contracts.py
26 passed in 4.50s

basedpyright src/audre/analytics tests/test_analytics.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/analytics tests/test_analytics.py
Exit 0 after correcting one test continuation indent

black src/audre/analytics tests/test_analytics.py
4 files formatted, 7 unchanged
```

Independent expectations cover recollection and content changes, unknown dates, half-open instants, empty buckets, Monday/year/month boundaries, automatic scale thresholds, the exact 1000-bucket limit, 101 feed boundaries and stale/mismatched cursors. A synchronized WAL test publishes between reader queries and proves counts and freshness retain the original snapshot. A 601-record fixture verifies generic aggregation materializes no ORM record payloads and leaves all durable record/schema/feed/account tables unchanged. Discussion classification and aggregate tests remain required for G4.

## G4 — Analytics

Passed on 2026-11-29. Source aggregation classifies immutable schemas independently of display adapters and scans current entity/target records in batches of 300. All-date descendants contribute to selected-post cohorts. SQL recursive relationships preserve full identity/entity/target scope, include explicit-root fragments, and terminate cycles. Only numeric root IDs/counts survive batches; no entire-entity payload cache or persistent rollup is used. Optional metrics receive only selected detached records and abandon failed sums. Classification failure suppresses affected derived series/statistics while retaining generic SQL counts. Corrupt relationships suppress discussion statistics with a scoped notice.

```text
pytest -q tests/test_analytics.py tests/test_analytics_contracts.py tests/test_presentation.py tests/test_browse.py
92 passed in 22.32s

basedpyright src/audre/analytics tests/test_analytics.py tests/test_analytics_contracts.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/analytics tests/test_analytics.py tests/test_analytics_contracts.py
Exit 0 after splitting the aggregation method into focused methods

black src/audre/analytics tests/test_analytics.py tests/test_analytics_contracts.py
14 files formatted/unchanged

pytest -q tests/test_analytics.py tests/test_analytics_contracts.py
35 passed in 9.18s, including final classified-read immutability assertion

git diff --check
Exit 0
```

`test_observed_discussion_cohort_exact_statistics` independently specifies `[0, 1, 2, 9]`, verifies mean 3, median 1.5 and bins `[1, 2, 1, 0, 0]`, and includes recollection, nested replies, explicit-root missing-parent fragments, an unavailable root, another target, and out-of-window descendants. A comment-only date selection confirms available posts outside the window prevent false orphan counts without entering the post denominator. `test_all_distribution_boundaries` specifies `[0, 1, 5, 6, 20, 21, 100, 101]`, total 254, mean 31.75, median 13 and bins `[1, 2, 2, 2, 1]`.

The 1205-reply fixture observes payload batches `[300, 300, 300, 300, 6]` and asserts at most 35 SQL statements for the complete 1206-record dashboard, including metadata and freshness. This exact on-demand operation scans all current records in the selected entity/target, even for a narrow post date window, and stores numeric per-root counts for the median/distribution. It does not perform one query per comment, load all payloads, or invoke display adapters. No dashboard caching is present. SQLite is the tested dialect; other SQL dialects remain unverified.

Unknown stored schemas, null/absent/zero custom readings, generic-only providers, explicit metric overrides, late provider failure, cycles, cross-target root evidence, empty cohorts, UTC boundary grouping, concurrent publication, feed paging, and unchanged durable tables are covered. Charts and their browser verification remain pending for steps 21 and G5.

## Dashboard — step 21

Implemented `/entities/<entity>/analytics` with preserved source/first-publication/change-time filters, calendar bucket selection, same-snapshot all-time header, server-rendered SVG activity/distribution charts, and adjacent accessible tables. Exact interval endpoints retain subsecond precision. Source cohort definitions, unknown dates, unsupported/failed providers, zero-post averages, and verified feed boundaries have explicit labels. Oversized ranges/responses provide coarser-bucket/date correction forms. Records/Analytics navigation and shared filters use ordinary GET requests.

```text
AUDRE_WEB_ARTIFACT_DIR=/tmp/audre-web-review pytest -q tests/test_web_browser.py tests/test_web_analytics.py tests/test_web.py tests/test_analytics.py
70 passed in 24.95s

basedpyright src/audre/analytics src/audre/web tests/test_analytics.py tests/test_web_analytics.py tests/test_web_browser.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/analytics src/audre/web tests/test_analytics.py tests/test_web_analytics.py tests/test_web_browser.py
Exit 0

black src/audre/analytics src/audre/web tests/test_analytics.py tests/test_web_analytics.py tests/test_web_browser.py
23 files unchanged

pytest -q tests/test_analytics.py tests/test_analytics_contracts.py
36 passed in 9.31s after adding dependent-custom-metric invalidation

basedpyright src/audre/analytics tests/test_analytics.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/analytics tests/test_analytics.py
Exit 0

black src/audre/analytics tests/test_analytics.py
13 files formatted/unchanged

git diff --check
Exit 0
```

Browser checks run with JavaScript disabled and verify the independent 74-record fixture: daily totals `[1, 73]`, post totals `[1, 1]`, comment/reply totals `[0, 72]`, mean/median 36, and discussion bins `[0, 0, 1, 1, 0]`. Tests read both table cells and actual SVG coordinates/bar widths. They exercise date meaning and bucket form submissions, Records/Analytics filter preservation, keyboard-focusable scroll regions, empty and generic states, and ensure every request remains local. A select-label ambiguity was fixed with explicit accessible names; the final activity axis labels the final bucket's start. The coordinated publication test now verifies the complete dashboard plus header snapshot.

Opened and visually reviewed the final [desktop dashboard](/tmp/audre-web-review/analytics-desktop.png), [375 px dashboard](/tmp/audre-web-review/analytics-mobile.png), and [375 px empty dashboard](/tmp/audre-web-review/analytics-empty-mobile.png). Charts, wrapping controls, tables, legends and empty states remain readable without document-wide horizontal overflow. Shared browsing browser tests also pass after navigation/template changes. A selected-record classification failure now invalidates optional accumulators that receive that kind, preventing metrics based on a substituted kind from appearing complete. G5 remains pending for executable extensions, documentation, packaging and the final acceptance audit.

## Executable extensions — step 22

Added packaged `audre.examples.web_extensions` and `audre/examples/linkedin.toml`. The pure LinkedIn-like formatter recognizes `message`, `creator` and `category`; an independent provider classifies records and sums explicitly observed current `impressions`, retaining observed zero and excluding absent/null. A compact entity override has no analytics implementation. These are synthetic reference schemas, not a LinkedIn collector or live schema claim.

```text
basedpyright src/audre/examples tests/test_web_extensions.py
0 errors, 0 warnings, 0 notes

flake8 --config /home/hunmonk/.flake8 src/audre/examples tests/test_web_extensions.py
Exit 0 after correcting one continuation indent

black src/audre/examples tests/test_web_extensions.py
3 files formatted/unchanged

pytest -q tests/test_web_extensions.py
1 passed in 0.47s
```

The executable test loads the packaged TOML through `EntityLoader`, resolves inherited/replaced/cleared bindings, publishes through `Publisher`, and exercises six configured entity variants plus a generic non-discussion measurement entity through unchanged feed, focused thread and analytics routes. Current configuration cannot override the unsupported stored version. Generic display can independently select the custom metrics provider. A repeated observation does not inflate the observed-impression total (3, with two eligible values including zero). Unknown fields remain in common raw disclosures. Registration changes no collectors, storage queries, routes or templates.

## Operational documentation — step 23

Updated README and configuration/extensions/query guides; added `docs/web.md`. They document actual CLI/shell startup, configuration limits and loopback access, entity discovery/bindings, match-page nesting, full thread focus, exact UTC bounds and date meanings, stale publication-bound cursors, bounded/full-record inspection, independently defined cohort/metric semantics, generic/provider failures, execution cost and verification limits. Extension documentation links the packaged executable example and explains both injected composition and ordinary CLI registration without recursive example-factory registration.

`audre web serve --help` exited 0 and confirmed the documented directory, dotenv, non-interactive, JSON and debug options. `git diff --check` exited 0. Existing real-process CLI tests exercise the documented launch/cleanup flow; final built-wheel serving and the acceptance matrix remain pending for step 24/G5.

## Final audit — step 24

Reviewed the full specification against current source, tests, rendered artifacts and package contents. Two audit findings were corrected: the generic formatter itself now accepts scalar/array preview values without assuming a mapping length, and nested pages use native reply-group disclosures that collapse all on-page descendants together. Group markup is generated iteratively, capped at six nested disclosures while retaining every deeper record and its depth/parent links. Focused records arrive in open groups. The browser test closes/reopens a group with keyboard controls and verifies the root stays visible while descendants hide together.

Final focused checks in the existing editable environment:

```text
pytest -q tests/test_analytics.py tests/test_analytics_contracts.py tests/test_web_analytics.py tests/test_web_extensions.py tests/test_web_service.py tests/test_presentation.py tests/test_browse_contracts.py tests/test_web_configuration.py tests/test_entities.py tests/test_configuration.py tests/test_initialization.py tests/test_queries.py tests/test_parent_resolution.py tests/test_publication.py tests/test_storage.py tests/test_commands.py
214 passed in 67.36s; no skips

AUDRE_WEB_ARTIFACT_DIR=/tmp/audre-web-review pytest -q tests/test_web_browser.py tests/test_web.py tests/test_browse.py
64 passed in 26.80s; no skips

pytest -q tests/test_mcp_transport.py -k 'service_origins or no_auth_requires_loopback_ip or real_local_mcp_reads_and_rejects_mutations'
6 passed, 9 deselected in 1.85s

pytest -q tests/test_web_analytics.py::test_custom_metric_failure_does_not_render_a_partial_value
1 passed in 0.32s (additional final failure-state assertion)

git diff --check
Exit 0

git diff --cached --stat
Only the two specification/checklist documents already staged by the developer; no implementation files staged
```

These selections comprise 285 passing focused test executions in the final audit, excluding repeated intermediate checks and the wheel run below. No full expensive suite was run. All 58 changed Python files passed basedpyright (0 errors/warnings/notes), flake8 with `/home/hunmonk/.flake8` (no findings), and black `--check` (58 unchanged). The paths were obtained with `git diff --name-only -- '*.py' ':!archive/**'` plus `git ls-files --others --exclude-standard -- '*.py' ':!archive/**'`; [the exact expanded static commands and results](/tmp/audre-web-review/static-checks.txt) are retained. The final additional HTTP assertion also passed its focused basedpyright/flake8/black checks. No source code changed after the final wheel build.

Existing query, parent-resolution, publication, storage, configuration, entity, initialization, CLI and selected MCP transport checks all passed. Browser checks revalidated shared templates/navigation after the subtree-disclosure addition. Analytics checks include same-snapshot headers and failure propagation to optional metrics. The source diff contains the documented web/config/CLI integration, shared materialization extraction, independently composed presentation/analytics, package resources, tests and documentation. No archive content, collection implementation, unrelated user files, schema migration, new dependency, staging or commit was changed by this work.

## G5 — Final acceptance

Passed. All 24 implementation steps and five testing gates are complete in the checklist and progress plan.

The final wheel was built and installed into a packaging-only environment. Commands:

```text
python -m pip wheel --no-deps . --wheel-dir /tmp/audre-web-package-check/dist
Successfully built audre-0.1.0-py3-none-any.whl
SHA256 3d45509ba4d479408eee2d10c893e8279e1f177b6815582e31961519ea67c8bc

python -m venv --system-site-packages /tmp/audre-web-package-check/venv
Exit 0

/tmp/audre-web-package-check/venv/bin/python -m pip install --no-deps --ignore-installed /tmp/audre-web-package-check/dist/audre-0.1.0-py3-none-any.whl
Successfully installed audre-0.1.0

/tmp/audre-web-package-check/venv/bin/audre init --config-dir /tmp/audre-web-package-check/installation/config --data-dir /tmp/audre-web-package-check/installation/data --state-dir /tmp/audre-web-package-check/installation/state --cache-dir /tmp/audre-web-package-check/installation/cache --json
Exit 0; status success, seven configuration files created, database_initialized true; cwd /tmp

AUDRE_WEB_ARTIFACT_DIR=/tmp/audre-web-package-check/screenshots /tmp/audre-web-package-check/venv/bin/python /tmp/audre-web-package-check/verify_wheel.py /tmp/audre-web-package-check/dist/audre-0.1.0-py3-none-any.whl --tests /home/hunmonk/git/apartmentlines/audre/tests/test_web_service.py /home/hunmonk/git/apartmentlines/audre/tests/test_web_analytics.py /home/hunmonk/git/apartmentlines/audre/tests/test_web_extensions.py /home/hunmonk/git/apartmentlines/audre/tests/test_web_browser.py
Verified 188 installed package files byte-for-byte against the wheel
Audre imported from /tmp/audre-web-package-check/venv/lib/python3.14/site-packages/audre/__init__.py
23 passed in 16.03s; no skips; cwd /tmp
```

The nested venv's initial dependency inheritance did not include `cmd2` from the active editable environment. The packaging environment therefore has a one-line `audre_verification_dependencies.pth` containing `/home/hunmonk/.pyenv/versions/audre/lib/python3.14/site-packages`; this reuses installed dependencies without changing the primary environment. Audre itself is installed locally in the wheel environment and checked against every package archive file before pytest imports fixtures. This is an isolated Audre installation with shared dependencies, not a clean dependency-resolution/OS deployment test. [The verifier](/tmp/audre-web-package-check/verify_wheel.py) also passed basedpyright, flake8 and black in the primary environment. Pip's temporary build environment supplied Hatchling; no runtime dependency was added to the project.

The wheel checks require templates, CSS and the example TOML/module in the archive; exercise actual CLI listening, structured URL output, assets, occupied-port failure, Ctrl-C/port release and shell dispatch; and run dashboard failures, extension routes and browser interactions. Screenshots from the installed wheel were opened and reviewed:

- [Desktop records](/tmp/audre-web-package-check/screenshots/browse-desktop.png) and [375 px records](/tmp/audre-web-package-check/screenshots/browse-mobile.png).
- [Deep focused mobile thread with reply groups](/tmp/audre-web-package-check/screenshots/thread-mobile.png).
- [Desktop analytics](/tmp/audre-web-package-check/screenshots/analytics-desktop.png) and [375 px analytics](/tmp/audre-web-package-check/screenshots/analytics-mobile.png).
- Empty mobile records/dashboard states were reviewed during the browsing/dashboard gates; the wheel browser run reproduces those states and screenshots without skips.

The reviewed layouts preserve readable typography, restrained summaries, capped indentation, visible focus, wrapped long content and no document-wide horizontal overflow. Chart values and adjacent table values have independent numerical assertions. All browser interactions run with JavaScript disabled and requests confined to the local listener. G1–G4 evidence remains applicable, with affected checks rerun in the final selections above.

Before closing G5, the same installed-wheel verification command was rerun from `/tmp`: all 188 package files matched, the wheel SHA256 was unchanged, and **23 tests passed in 15.63s with no skips**. `diff -qr --exclude=__pycache__ src/audre /tmp/audre-web-package-check/venv/lib/python3.14/site-packages/audre` exited 0 with no differences, confirming the tested package matches the current source and resources. The desktop analytics and deep mobile thread screenshots were reopened and reviewed. `python -m pip show audre` confirmed the primary environment still uses this repository's editable installation. `git diff --check` passed; the index still contains only the two documents previously staged by the developer.

## Acceptance matrix

All criteria below have passing evidence in the final worktree or installed wheel. Test names are node IDs within the indicated files; commands and execution results are recorded above and in the earlier gates.

| ID | Result | Authoritative evidence |
| --- | --- | --- |
| A1 | Passed | `tests/test_web_service.py`: `test_real_cli_listener_assets_and_shutdown`, `test_occupied_port_is_a_clear_cli_failure`, `test_shell_dispatch_uses_service_and_remains_available`; repeated against the installed wheel. |
| A2 | Passed | `tests/test_web_configuration.py`, presentation registry tests, configuration/entity/initialization suites; `test_unknown_configured_source_fails_before_serving`; packaged extension inheritance/replacement/clearing test. |
| A3 | Passed | `test_discovery_summary_and_target_scope`, `test_empty_feed_changes_entity_watermark` in browse tests; configured-empty/stored-only web cases and browser tabs; target-scoped analytics/freshness tests. |
| A4 | Passed | `test_timestamp_id_order_across_all_pages`, `test_sql_date_target_and_shared_timestamp_filters`; half-open analytics instants, null dates, both directions, exact form preservation and table endpoints. |
| A5 | Passed | `test_nested_matches_have_complete_deduplicated_context`, unavailable-parent and corrupt/deep-ancestry tests; browser group collapse/reopen hides descendants together while preserving the root. |
| A6 | Passed | Thread paging/focus, missing-root fragment tests in `tests/test_browse.py`; actual generated feed-to-thread links in HTTP/browser tests; third-source parent-only thread routes in the executable example. |
| A7 | Passed | Browse-contract/cursor tests; `test_cursor_changes_recollection_and_other_entity`, thread mismatch/focus cases, stale HTTP/browser refresh and feed cursor scope/boundary tests. |
| A8 | Passed | Presentation and web source/override/fallback/failure tests, browser Facebook/Reddit/third-source/generic fixtures; `tests/test_web_extensions.py` exercises six source binding variants and non-discussion JSON. |
| A9 | Passed | Immutable snapshot/digest tests, stored/current schema mismatch tests, generic scalar/array/nested/null/absent/zero/empty previews, observed reading eligibility, and separately labeled source/publication/change-time analytics. |
| A10 | Passed | `tests/test_analytics.py` plus aggregate contracts: independent `[0,1,2,9]` and all-bin boundary oracles, recollections, missing roots, out-of-window replies, unknown dates, empty cohorts, exact even medians, provider failures and UTC calendar boundaries. |
| A11 | Passed | `tests/test_web_browser.py`: disabled JavaScript, filter/date/bucket navigation, focused disclosures, group keyboard controls, chart/table numeric agreement, focusable table scrolling and 375 px bounds; inspected final images linked above. |
| A12 | Passed | `tests/test_web.py`: escaping/unsafe URL/Host/Origin/error/response/context-limit and complete JSON inspection cases; analytics invalid/bucket/HTML-limit corrective forms and provider-failure pages. |
| A13 | Passed | Durable-table equality tests for browsing and generic/classified analytics; synchronized WAL publication tests for browse/header and analytics/header/freshness; no-network formatter tests and browser request-origin assertions. |
| A14 | Passed | 2401-record browse fixture: 51 selected ORM rows for 50 matches, bounded provenance/schema queries and recorded SQLite index plan; 1206-record analytics fixture: batches `[300,300,300,300,6]`, at most 35 SQL statements, no per-comment query or display formatter. |
| A15 | Passed | Wheel manifest/resource byte comparison (188 files), 23 installed-wheel checks outside repository cwd; final focused existing query/MCP/entity/configuration/CLI/publication/storage regressions. |
| A16 | Passed | README, `docs/configuration.md`, `docs/extensions.md`, `docs/queries.md`, `docs/web.md`; executable packaged registration example; verified help, real initialization and CLI launch commands. |

Verification scope: Linux, Python 3.14, SQLite and Chromium. Other operating systems, SQL dialects and browser engines remain unverified. Exact analytics scan cost grows with the selected entity/target's current records; it is documented rather than hidden behind an unproven timing claim. The reader is intentionally local-only and unauthenticated. No required acceptance check remains skipped or pending.

## Classification, global analytics, and readable-content verification

Built-in entity defaults resolve `facebook_groups` and `reddit_subreddits` without
requiring a presentation block. Facebook schemas 2 and 3 and Reddit schema 2
use their stored definitions for formatting and independent classification.
Explicit adapter/site/provider settings retain precedence. The Facebook schema-2
fixture includes its root-level `node_type` definition.

`/analytics` defaults to all entities. Entity links select the entity on this
shared dashboard, with a GET selector to return to all entities. Counts, cohorts,
means and medians combine records across namespaces in one read snapshot; feed
pagination includes entity in its key. Additional provider-specific metrics remain
entity-scoped. Collected fields render expanded as text, objects and lists; bodies
render paragraphs and preserved line breaks; raw metadata stays collapsed.

Focused verification covered 150 tests across presentation, aggregation/contracts,
browsing, HTTP analytics, browser interactions and third-source extensions. The
initial combined run passed 149 tests; the extension test's route expectation was
updated for the shared dashboard, then all 21 affected HTTP/browser/extension tests
passed. Type, lint, formatting and whitespace checks passed for changed modules.
Browser checks exercised JavaScript-disabled interactions, scoped/global filter
changes, default disclosure states, structured fields, and desktop/mobile layouts.
Synthetic screenshots are in `/tmp/audre-web-fixes/`.

A read-only verification of the configured development database counted:

| Scope | Records | Posts | Comments incl. replies | Unclassified |
| --- | ---: | ---: | ---: | ---: |
| Facebook | 146 | 125 | 21 | 0 |
| Reddit | 1090 | 59 | 1031 | 0 |
| All entities | 1236 | 184 | 1052 | 0 |

Actual Facebook, Reddit and global dashboard screenshots were inspected at
`/tmp/audre-facebook-fixes.png`, `/tmp/audre-reddit-fixes.png`,
`/tmp/audre-global-fixes.png`, and `/tmp/audre-global-mobile-fixes.png`.
The mobile dashboard had no page-level horizontal overflow at 375 px. The
review listener was stopped afterward. No development database contents or
configuration files were changed, and no collection or migration was run.
