# Audre data visualization implementation checklist

Implement [the specification](DATA_VISUALIZATION_SPEC.md) in this order. Each numbered item is a reviewable increment with an explicit completion condition. Finish the foundational items before their dependents; browsing is delivered before analytics. The specification defines behavior when the short checklist omits detail.

Do not stage changes. Ignore `archive`. Use the existing editable Audre Python environment; stop and ask the developer to repair it if unavailable. Run focused tests and checks as each component becomes executable, rather than deferring all verification to the end.

Testing gates below are required implementation checkpoints, not requests for user approval. Pass each gate before starting the steps that follow it. Fix failures and rerun affected checks; a missing prerequisite, skipped required test, or unverified manual check does not count as a pass. Record exact commands/test selections, results, and any manual evidence in the gate evidence table at the end. Use focused suites or test node IDs; proposed test filenames may change with module organization. After a gate passes, rerun its affected checks only when later changes could invalidate its evidence. No full-suite run is required by these gates.

## Foundation

1. [x] **Confirm the integration baseline.** Read repository instructions and the spec's integration map; inspect configuration/entity inheritance, publication metadata, query helpers, and CLI serving composition. Verify the existing editable environment. Identify reusable helpers without changing MCP query semantics. Done: the implementation locations and targeted existing test suites are known. Spec §§2–3, 10.

2. [x] **Define extension contracts and explicit registries.** Add schema context, structured presented content, adapter protocol, and registered site defaults. Also define the independent analytics-provider registry and basic classification contract needed by header counts. Support injection; reject duplicate/unknown registrations. Done: contract/registry tests pass without importing Flask or collection sites. Spec §§5.2–5.3, 7.2, 8.2; A8–A9.

3. [x] **Add configuration contracts and templates.** Add `[web]` settings and entity `[presentation]` bindings; implement whole-block inheritance and `clear = ["presentation"]`. Add Facebook/Reddit site bindings to packaged starter entities. Keep display metadata outside immutable schema digests. Done: defaults, validation, inheritance, clearing, schema immutability, and initialization-preserves-files tests pass. Spec §§4.1, 5.1; A2.

4. [x] **Implement the generic formatter.** Render arbitrary JSON with schema field descriptions, shared metadata, explicit null/missing handling, and raw-data disclosure models. Define bounded previews and full-record links. Done: scalar/array/nested-object/non-discussion fixtures remain inspectable and unchanged after formatting. Spec §§3, 5.3–5.4, 6.5; A8–A9.

5. [x] **Implement source formatters and resolver.** Add Facebook/Reddit mappings and schema support checks, entity override/site default/generic resolution, unsupported-schema notices, and isolated adapter-failure fallback. Implement independent provider selection and basic post/comment/record classification for header summaries. Done: stored Facebook schemas 2/3 and Reddit schema 2 work without new presentation config, and a synthetic third-source adapter render through the same content contract; unknown configured names fail explicitly; classification requires no formatting. Spec §§5, 7.2, 8.2; A2, A8–A9.

6. [x] **Define browse contracts and cursor validation.** Specify typed filters, match/context distinction, timestamp/null/ID keys, thread selectors, page bounds, database/filter binding, and entity-publication watermark. Done: invalid intervals, malformed cursors, mismatched scopes, null buckets, and stale boundaries have testable typed outcomes. Spec §6.1–6.2; A4, A7.

### Gate G1 — Foundation, before step 7

- [x] **Pass contract and configuration checks.** Run the new presentation/classification and browse-contract tests plus affected cases in `tests/test_configuration.py`, `tests/test_entities.py`, and `tests/test_initialization.py`. Verify schema snapshots are unchanged by presentation settings; overrides/inheritance, unsupported schemas, adapter failures, and distinct null/absent/zero values behave correctly.
- [x] **Pass extension isolation checks.** Exercise a differently shaped third-source formatter and generic non-discussion data with injected registries; assert formatting leaves its input unchanged and invokes neither collection nor network services. Run formatting, lint, and type checks for the changed foundation modules.

Pass condition: the independently testable contracts, configuration, and formatting/classification behavior required by steps 7–12 pass. Database-backed paging and HTTP behavior are verified at later gates. Covers A2, A8–A9 and the contract portion of A7.

## Storage and browsing services

7. [x] **Implement catalog and summary reads.** Read the configured/stored entity union, bounded target choices, all-time selected-entity/target metadata counts/date ranges, and publication/feed freshness. Use step 5's independent classification for post/comment/unclassified totals. Do not create namespaces. Done: configured-empty, stored-only, multi-target, and verified-empty-feed fixtures have correct summaries and watermarks. Spec §§3, 6.2, 7.2; A3, A13.

8. [x] **Implement chronological match queries.** Add SQL keyset selection, date/target filters, exact match counts, bounded materialization, and batched schema/provenance reads. Refactor shared helpers only where necessary. Done: ties, null dates, both directions, filters, stable traversal without new publications, and stale-watermark rejection pass; relevant existing query tests pass. Spec §6.1–6.2; A4, A7, A15.

9. [x] **Implement ancestor expansion and nested grouping.** Add complete bounded parent context, iterative traversal, missing-parent boundaries, deterministic group/sibling ordering, and context labels. Done: shared ancestors are deduplicated; out-of-window parents remain visible; cycles/cross-entity links/over-limit chains fail clearly. Spec §§3, 6.3; A5, A12.

10. [x] **Implement thread selection and focus.** Resolve full root identities and accessible fragments; include orphan descendants with explicit root evidence; paginate descendants and add required ancestors. Locate a focus record beyond page one. Done: all thread records are reachable, focus cannot cross a thread/entity, unavailable roots remain labeled, and generic parent-only trees work. Spec §6.4; A6–A7.

11. [x] **Implement detail and large-record reads.** Add bounded previews, complete record inspection, full-JSON attachment fallback, and corrective links for context/response limits. Done: one oversized payload does not break the entity feed, complete data is available explicitly, and no truncation is concealed. Spec §6.5; A12.

12. [x] **Check storage scale and concurrent publication.** Exercise a large synthetic fixture, inspect SQLite plans, count loaded rows/queries, and test publication between pages and during snapshot reads. Add only justified indexes via migrations. Done: bounded page memory, no N+1 provenance reads, correct stale-page handling, and unchanged collection/MCP behavior are demonstrated. Spec §§6.2, 10; A7, A13–A15.

### Gate G2 — Storage correctness, before step 13

- [x] **Pass database integration tests.** Run `tests/test_browse.py` and relevant existing query, parent-resolution, publication, and storage cases. Use a temporary file-backed SQLite database initialized through packaged migrations. Traverse all pages against independently specified expected IDs, covering timestamp ties/nulls, both directions, filters, missing ancestors, focus beyond page one, and response limits.
- [x] **Pass concurrency and bounded-work checks.** Publish between page requests and during a coordinated snapshot read; assert stale cursors are rejected, other-entity publications do not invalidate them, and fresh reads see committed data. Use synchronization rather than timing sleeps. Verify read-only data invariants, bounded row materialization, and batched queries on a large fixture. Record query-plan evidence; test any new migration. Run changed-module static checks.

Pass condition: query results and counts match fixture expectations, concurrency outcomes are deterministic, relevant existing query behavior remains intact, and scale assertions use row/query bounds rather than machine-dependent timing thresholds. Covers storage portions of A3–A7 and A12–A15.

## Web browsing delivery

13. [x] **Create the Flask application and local transport boundary.** Compose injected services, validate configuration before listening, add Host/Origin handling, escaping/link rules, response headers, and styled HTTP errors. Done: local unauthenticated reads work and non-loopback configuration, unsafe URLs, hostile payloads, and bad requests are handled as specified. Spec §§4, 7.1, 9; A2, A12–A13.

14. [x] **Build the shared visual shell and entity routes.** Add packaged base templates/CSS, entity tabs, bounded target selection, compact all-time header, filter form, empty states, and chronological cards/navigation. Done: ordinary GET URLs preserve/reset the specified parameters, list totals are distinct from header scope, and the flat feed works without JavaScript. Spec §7; A3–A4, A11.

15. [x] **Build nested, thread, and record pages.** Reuse shared cards; add ancestry guides, context labels, missing-parent placeholders, native disclosures, focus expansion/highlighting, full-record links, and pagination/refresh messages. Done: every browsing acceptance case is usable through the UI, including stale cursors, deep chains, and large content. Spec §§6.3–6.5, 7; A5–A7, A11–A12.

16. [x] **Wire the foreground CLI and shell service.** Add `web serve` grammar and command handler, selected-installation setup, a2wsgi/Uvicorn lifecycle, structured/human startup URL, missing-initialization and occupied-port errors, and cleanup. Done: direct CLI and shell entry points use the same service without a profile, source login, model credential, debugger, or automatic browser launch. Spec §4.2; A1, A13.

17. [x] **Verify the complete browsing slice.** Run focused web/CLI/query tests and local browser checks for Facebook, Reddit, empty data, stored-only data, third-source, and generic entities. Check keyboard navigation, disabled JavaScript, desktop/mobile layout, and packaging resources. Done: browsing is independently usable before adding dashboard features. Spec §§7, 9–11; A1–A9, A11–A15.

### Gate G3 — Usable browsing, before step 18

- [x] **Pass HTTP and command integration tests.** Run `tests/test_web.py` and affected command/MCP transport tests. Check route validation, escaping, local transport boundaries, adapter fallback, oversized-record access, and structured startup output. Start a real local listener in a controlled subprocess to verify a usable URL, occupied-port failure, and clean shutdown; exercise shell dispatch as well.
- [x] **Pass browser and visual checks.** Run the browsing cases in `tests/test_web_browser.py` against controlled local data with JavaScript disabled. Follow feed-to-thread focus, filters, pagination, stale-page refresh, and record disclosures. Review desktop and 375 px screenshots, keyboard focus, long text, deep threads, and empty states. Verify assets load outside the repository working directory. Run changed-module static checks.

Pass condition: the browsing feature works end to end without source credentials, collection activity, or JavaScript; screenshots have been inspected, not merely generated. Required browser checks remain pending if the browser environment is unavailable. Covers A1–A9 and browsing portions of A11–A15.

## Analytics delivery

18. [x] **Extend providers with dashboard aggregate contracts.** Build on the foundation's independent provider registry/classification; add metric labels/units/missing-value policies, typed aggregates/series, and bounded aggregation interfaces. Implement scoped provider-failure handling. Done: a display-only adapter needs no analytics code; unsupported or failed calculations preserve generic counts and never become invented or silently partial metrics. Spec §8.2; A8–A10.

19. [x] **Implement generic time/count aggregates.** Add filtered current-record counts, UTC day/week/month buckets, unknown-date accounting, source/first-publication/change-time labels, and freshness evidence. Enforce bucket limits and coherent snapshots. Done: hand-computed fixtures cover duplicate observations, boundary dates, empty buckets, missing dates, empty targets, and verified feed boundaries. Spec §8.1; A10, A13.

20. [x] **Implement discussion aggregates.** Use the foundation's Facebook/Reddit classification to add selected-post cohort descendant counts, mean/median, distribution buckets, and orphan/unclassified notices. Use bounded scans/batched relationships or database aggregates. Done: zero-comment posts, replies, explicit-root orphans, out-of-window comments, unsupported schemas, and even-sized medians produce the exact specified values. Spec §8; A10, A14.

### Gate G4 — Analytics correctness, before step 21

- [x] **Pass independently calculated metric tests.** Run `tests/test_analytics.py` with fixed expected counts, buckets, means, medians, and distributions; do not generate expected values with the production aggregation code. Include a post cohort with observed comment counts `[0, 1, 2, 9]`: mean `3`, median `1.5`, distribution counts `1, 2, 1, 0, 0` in the specified bucket order. Include recollections, out-of-window descendants, missing-root comments, unknown dates, empty cohorts, and month/week boundaries.
- [x] **Pass provider and execution checks.** Verify provider selection, unsupported-schema fallback, failed-provider notices without partial totals, generic metric survival, coherent snapshots, and bounded batch processing. If caching exists, verify publication invalidation and installation/filter/provider isolation. Run changed-module static checks.

Pass condition: every required metric has an independent numerical oracle and defined empty/missing-data behavior before chart rendering starts. No full dashboard or browser test is required at this gate. Covers A10 and analytics portions of A8–A9, A13–A14.

21. [x] **Render the analytics dashboard.** Add top-level Analytics navigation defaulting to all entities, entity filter and entity-page shortcuts, preserved filters, bucket control, restrained summaries, server-rendered SVG trends/distributions, and equivalent accessible tables. State cohort and collected-data limitations near the relevant measures. Done: all charts and tables agree, work without JavaScript, and have usable empty/mobile states. Spec §§7, 8; A10–A11.

## Completion

22. [x] **Prove the extension boundary end to end.** Add the executable differently shaped LinkedIn-like formatter example and independent custom analytics example. Exercise entity override, inherited binding, unknown-schema fallback, and generic non-discussion display through real local routes. Done: adding a formatter/provider requires registration/configuration, not route/storage/collector rewrites. Spec §5.5, 8.2; A8–A9, A16.

23. [x] **Finish operational and extension documentation.** Update README, configuration, extensions, and query docs; add `docs/web.md`. Document launch/config, entity-site binding, filters and date labels, match-page nesting, focus, stale-cursor refresh, metric formulas, local-only access, large-record inspection, and registration examples. Done: a developer can use and extend the feature using only the repository documentation. Spec §11; A16.

24. [x] **Complete the acceptance audit.** Check every A1–A16 criterion against tests or recorded manual evidence. Run formatting/lint/type checks for changed Python and relevant existing suites, verify packaged assets outside the repo cwd, review desktop/mobile screenshots, and inspect the final diff for unintended edits. Done: all required behavior is verified, remaining platform/dialect limits are stated, and changes remain unstaged for developer review. Spec §§10–11.

### Gate G5 — Final acceptance, after step 24

- [x] **Pass final integration and packaging checks.** Verify dashboard chart/table agreement, filters, metric labels, provider failure states, and the third-source extension through local HTTP/browser tests. Build the package and verify its templates/static resources and serving behavior from outside the repo; an isolated installation is appropriate for this packaging check only. Review final desktop/mobile screenshots and exercise the documented launch instructions against a disposable initialized installation.
- [x] **Close the acceptance matrix.** Map every A1–A16 criterion to a passing test or concrete manual evidence. Ensure G1–G4 evidence still applies to the final changes; rerun only checks affected since those gates. Run outstanding formatting/lint/type checks and targeted regressions, inspect the diff, and leave changes unstaged. Do not mark an acceptance criterion complete solely because its code was written.

Pass condition: all A1–A16 criteria are evidenced, all required checks pass, and no required check is skipped or pending. State platform/dialect limitations without claiming unsupported environments were tested. Documentation-only changes to this plan do not themselves execute or satisfy implementation gates.

## Gate evidence

Fill this table during implementation. All gates begin pending. Record selected commands and pass/fail/skip counts; link test node IDs, query-plan notes, screenshots, or manual check details as appropriate. References may point to the implementation report or existing test artifacts; a new reporting framework is unnecessary.

| Gate | Status | Commands/results | Manual or artifact evidence |
| --- | --- | --- | --- |
| G1 — Foundation | Passed | 112 focused tests passed; basedpyright, flake8, black and whitespace checks passed | [Commands and evidence](DATA_VISUALIZATION_IMPLEMENTATION.md#g1--foundation) |
| G2 — Storage | Passed | 139 focused tests passed; changed-module static checks passed | [Commands, query plan and concurrency evidence](DATA_VISUALIZATION_IMPLEMENTATION.md#g2--storage) |
| G3 — Browsing | Passed | 144 focused tests; 38 final HTTP/CLI checks; 6 MCP transport checks; static checks passed | [Commands and inspected screenshots](DATA_VISUALIZATION_IMPLEMENTATION.md#g3--usable-browsing) |
| G4 — Analytics | Passed | 92 focused tests; 36 aggregate/contract follow-up tests; static and whitespace checks passed | [Commands, independent numerical oracles and bounded execution](DATA_VISUALIZATION_IMPLEMENTATION.md#g4--analytics) |
| G5 — Final acceptance | Passed | 285 focused test executions passed; 23 installed-wheel checks passed and revalidated; static checks passed for 58 changed Python files; whitespace check passed | [Commands, package verification, inspected screenshots and A1–A16 matrix](DATA_VISUALIZATION_IMPLEMENTATION.md#g5--final-acceptance) |
