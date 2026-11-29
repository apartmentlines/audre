# AUDRE discussion retrieval implementation checklist

Implement [data-retrieval-implementation-spec.md](data-retrieval-implementation-spec.md)
in the order below. The specification defines behavior; this file defines
execution order, dependencies, completion gates, and evidence. Checkboxes and
the evidence log distinguish completed work from requirements still unverified.

## Execution rules

1. Use the `update_plan` tool to track these phases. Keep one phase in progress;
   mark it complete only when its gate passes. Maintain the detailed checkboxes
   here and append evidence as work proceeds. If the tool is unavailable, disclose
   that limitation and track equivalent statuses here without claiming tool use.
2. Follow repository `AGENTS.md` and applicable skills. Verify the primary Python
   environment contains this repository as an editable installation. If missing,
   stop and ask the developer to repair it. Do not create a replacement environment
   to bypass this requirement.
3. Preserve staged and unstaged work. Never stage or commit changes. Do not wipe
   browser profiles, reset collected history, or alter live account settings.
4. Implement one coupled two-pass operation per site plan. Neither pass may
   publish independently. A required Reddit comments-feed failure is a hard
   failure, not permission to substitute another algorithm.
5. Complete prerequisite gates before dependent work. If later evidence breaks
   an assumption, reopen the affected phase and fix it. Do not weaken requirements
   or tests to make the gate pass.
6. Test each behavior as it is implemented. All automated browser tests must be
   headless. Keep fixture, real authenticated browser, and developer-reviewed
   evidence distinct. Do not invent live results or check off unavailable checks.
7. Request only genuinely missing authorization, login, or developer evidence.
   Routine reversible implementation does not require repeated approval. Pause
   dependent work at an unmet live gate and report the precise blocker.
8. Keep the original implementation checklist's phase 25 paused. Completing this
   enhancement does not authorize resuming unrelated goal work.

## 01. Establish the baseline

**Depends on:** none. **Spec:** 1, 2, 4.2, 11.

- [x] **01.1** Read the enhancement spec and general spec's relevant contracts,
  repository instructions, and applicable Python/browser skills.
- [x] **01.2** Verify the editable Python environment and inspect git status,
  preserving all existing staged and unstaged changes.
- [x] **01.3** Inspect collectors, browser facade, collection tools, normalization,
  tracking reader, publisher, query snapshots, and current tests; map each required
  integration to its owning module.
- [x] **01.4** Initialize `update_plan` and record the baseline and available
  browser/package versions in the evidence log.
- [x] **01.G** Gate: environment and integration points are verified; no unresolved
  baseline issue prevents the required browser investigation.

## 02. Test actual view/feed availability

**Depends on:** 01. **Spec:** 3, 7.1–7.2, 8.1–8.2, 9; acceptance A1.

- [x] **02.1** Use existing authenticated profiles through AUDRE's headless
  Camoufox stack with human-speed pacing. Keep the diagnostic read small and
  non-publishing. Request normal login only if authentication is missing.
- [x] **02.2** Open Reddit New Posts; verify target, sorting, timestamp fields,
  recognizable content, and one continuation where available.
- [x] **02.3** Open Reddit Recent Comments; verify it is community-wide, inspect
  comment/reply identity and parent evidence, and test one continuation.
- [x] **02.4** Open a source discussion from a Reddit feed comment, inspect its
  context/expansion controls, then verify a reliable return to the comments feed.
- [x] **02.5** Select Facebook New Posts; verify that the selection took effect,
  inspect source dates and ordering, and test one continuation where available.
- [x] **02.6** Select Facebook Recent Activity; verify the mode, distinct discussion
  discovery, and continuation. Inspect inclusive comment sorting and reply loading
  in one discussion.
- [x] **02.7** Record sanitized observations for every view, including versions,
  final URLs, mode evidence, source structures, limitations, and timestamps.
  Resolve any contradiction with the spec before dependent implementation.
- [x] **02.G** Gate: all four views are demonstrably accessible in the real browser
  stack, with usable traversal and source evidence. Unavailability, challenges,
  or ambiguous modes block dependent work and require investigation. Public web
  fetches and fixture tests cannot satisfy this gate.

## 03. Define collection contracts and configuration

**Depends on:** 02. **Spec:** 2, 4, 5, 6, 11; acceptance A2.

- [x] **03.1** Define validated site-specific settings with the specified defaults,
  ranges, and rejection of irrelevant settings. Preserve shared pacing ownership.
- [x] **03.2** Define typed per-feed completion evidence, proposed checkpoints,
  target evidence, and the combined temporary collection result.
- [x] **03.3** Define explicit known-but-unavailable parent references and relationship
  status, retaining immediate parent identity separately from root identity.
- [x] **03.4** Test the specified starter defaults and valid/invalid site-specific
  configuration contracts. Install these generated defaults when their consuming
  adapters are wired in 10.1a. Use behavior tests, not assertions about absent
  obsolete features.
- [x] **03.G** Gate: contracts and defaults pass focused validation tests and can
  represent empty success, both required passes, and unresolved ancestry without
  implying partial publication.

## 04. Implement persistent tracking and atomic publication

**Depends on:** 03. **Spec:** 2.1, 4.2, 5.1–5.3, 11; acceptance A3, A9.

- [x] **04.1** Add portable storage/migrations for entity/site/target/feed tracking,
  completion metadata, and publication provenance. Preserve existing records.
- [x] **04.2** Read committed per-feed tracking using short transactions and canonical
  targets; absent tracking remains absent rather than inferred from record maxima.
- [x] **04.3** Extend publication to commit records, aliases, and tracking in one
  transaction, including validated targets with zero collected records.
- [x] **04.4** Reconcile monotonic updates under ownership and reject invalid,
  incomplete, or out-of-scope proposals.
- [x] **04.5** Test database initialization/upgrade, scoped isolation, empty success,
  stale proposals, transaction rollback, and record/checkpoint consistency.
- [x] **04.G** Gate: real database tests prove publication cannot leave records and
  tracking at different outcomes, and migrations invent no historical coverage.

## 05. Implement parent resolution and deduplication

**Depends on:** 04. **Spec:** 6, 11; acceptance A4, A7, A10.

- [x] **05.1** Accumulate repeated observations by stable source identity, merging
  explicit fields and rejecting contradictory parent/root evidence.
- [x] **05.1a** Add the starter entities' source node namespace, update their
  identity/schema definitions, and migrate stored keys/references without changing
  record IDs or losing publication history. Test collisions and custom-entity
  handling explicitly.
- [x] **05.2** Resolve parent references against both temporary and committed records
  in the same entity/target; retain complete observed chains and detect cycles.
- [x] **05.3** Persist confirmed unavailable-parent references without fabricated
  content; distinguish unresolved children from actual root records.
- [x] **05.4** Resolve relationships when ancestors are later collected and preserve
  historical publication/query semantics and schema metadata.
- [x] **05.5** Test cross-pass duplicates, missing fields, deleted ancestors, later
  resolution, nested ancestry, snapshot queries, and cross-entity denial.
- [x] **05.G** Gate: hierarchy remains truthful, stable, and authorized for both
  fully observed and explicitly unavailable ancestors.

## 06. Implement time windows and traversal safeguards

**Depends on:** 04–05. **Spec:** 5, 9, 10.1; acceptance A3, A8.

- [x] **06.1** Implement one fixed attempt boundary, inclusive cutoffs, overlap,
  backstop calculations, and feed-only checkpoint candidates.
- [x] **06.2** Implement classification of cutoff completion, verified exhaustion,
  non-feed inserts, ordering violations, unknown dates, and premature truncation.
- [x] **06.3** Add monotonic target deadlines and progress detection shared by
  traversals; preserve the deadline across retries and test login-pause treatment.
- [x] **06.4** Test equal timestamps, new arrivals, delayed visibility overlap,
  empty feeds, repeated pages, backstop gaps, and late failures without advancement.
- [x] **06.G** Gate: deterministic tests distinguish successful termination from
  every supported stalled/incomplete outcome; context timestamps never advance feeds.

## 07. Implement complete accessible discussion traversal

**Depends on:** 02, 05–06. **Spec:** 6.2–6.3, 9, 10.1; acceptance A4, A5, A7–A8.

- [x] **07.1** Implement site-specific inclusive comment-mode verification using
  the structures established by the live investigation.
- [x] **07.2** Implement iterative reply/continuation queues, full text expansion,
  scoped links/controls, and incremental normalized observations for both sites.
- [x] **07.3** Handle virtualized pages, settled loading, repeated controls,
  cancellation, response limits, and confirmed individual unavailability.
- [x] **07.4** Add real headless browser fixtures for deep nesting, pagination,
  delayed loading, no-progress controls, and large traversal/resource behavior.
- [x] **07.G** Gate: both site adapters traverse all fixture-accessible discussion
  content without arbitrary depth/count caps, and fail explicitly when traversal
  cannot complete.

## 08. Implement the coupled Reddit algorithm

**Depends on:** 03–07. **Spec:** 2, 5–7, 9–10; acceptance A4, A6, A8.

- [x] **08.1** Implement authenticated required-feed preflight and chronological
  New Posts traversal with staged post records/checkpoint evidence.
- [x] **08.2** Implement the subreddit Recent Comments parser and chronological
  traversal, preserving direct parents for comments and nested replies.
- [x] **08.3** For an unknown root, fetch the post and full accessible discussion;
  resolve missing intermediate context for known roots and deduplicate all reads.
- [x] **08.4** Preserve and resume comment-feed traversal after context navigation,
  verifying target/mode and avoiding skipped unread entries.
- [x] **08.5** Test both passes together, including feed disappearance after a
  successful posts pass, missing old roots, empty feeds, and multiple comments
  referencing one newly fetched discussion.
- [x] **08.G** Gate: one complete Reddit result requires both feeds; any required
  feed failure produces no publishable partial result or checkpoint advancement.

## 09. Implement the coupled Facebook algorithm

**Depends on:** 03–08. **Spec:** 2, 5–6, 8–10; acceptance A5–A8.

- [x] **09.1** Implement verified New Posts traversal to the cutoff with full
  accessible discussion retrieval for every selected post.
- [x] **09.2** Implement verified Recent Activity traversal of the configured first
  distinct posts without applying age cutoffs.
- [x] **09.3** Deduplicate overlapping posts across passes while counting them in
  the activity sample and reusing completed expansion work appropriately.
- [x] **09.4** Test old active posts, fewer-than-limit true exhaustion, duplicate
  entries, overlap, missing modes, premature stalls, and expansion failures.
- [x] **09.G** Gate: both passes return one combined valid result; the activity
  sample has correct membership and any required retrieval failure fails the plan.

## 10. Integrate runner, tools, recovery, and diagnostics

**Depends on:** 08–09. **Spec:** 2, 5.1, 10–11; acceptance A6, A8–A10.

- [x] **10.1** Wire both collectors through plan execution and registered collection
  tools, preserving declared scope, ownership, and the whole-plan commit boundary.
- [x] **10.1a** Update generated starter plan settings and registered step/tool
  settings together, then verify generated configuration validates and executes
  against the implemented adapters.
- [x] **10.2** Integrate existing retries, authentication handoffs, cancellation,
  and deadlines without multiplying retries or resetting source windows.
- [x] **10.2a** Verify shared human pacing, cancellation, fast-mode behavior and
  browser integration under the general spec's section 6.3. Page-review pauses
  are 2–5 seconds; source backstop configuration controls chronological coverage.
- [x] **10.3** Emit scoped completion/failure/coverage diagnostics and distinguish
  staged pass completion from successful publication in CLI/status/MCP observations.
- [x] **10.4** Test second-pass failure, later-target failure, publication failure,
  restart after interruption, and idempotent re-collection using real storage.
- [x] **10.5** Test diagnostic redaction and authorization, including new relationship
  metadata and both successful and failed runs through observation interfaces.
- [x] **10.6** (**Spec: 10.1.1**) Implement validated global defaults and partial
  site overrides, safe server-header parsing, and a persistent site circuit with
  exclusive ownership. Test fallback escalation, longer server delays, restart,
  contention, and cancellation with fake time; no live source requests.
- [x] **10.7** (**Spec: 10.1.1–10.1.2**) Integrate browser traffic quiescence,
  controlled reopening and trusted deadline exclusion.
  Test main-document and background/XHR 429s headlessly, including empty error
  responses and no traffic during cooldown.
- [x] **10.8** (**Spec: 10.1.2**) Resume safe read units while preserving completed
  discussions/passes and unread comment cursors. Verify repeated 429s do not use
  ordinary retry limits, publish partial results, reset the window, or exhaust
  the active budget merely by waiting. Verify cancellation and diagnostic scope.
- [x] **10.G** Gate: no adapter or recovery path can publish partial results;
  failures are visible, correctly scoped, and safe to retry.

## 11. Verify real collection and obtain developer review

**Depends on:** 10. **Spec:** 3, 7–10, 12; acceptance A1, A4–A6, A11.

- [x] **11.1** Prepare isolated publication storage/configuration for the authorized
  live targets without deleting working sessions or history; record test settings.
- [x] **11.2** Run the complete Reddit algorithm headlessly at human speed and record
  both pass outcomes, cutoff/exhaustion evidence, counts, hierarchy, and checkpoints.
- [x] **11.3** Run the complete Facebook algorithm similarly and record both verified
  modes, activity membership, discussion expansion, and coverage qualifications.
- [x] **11.4** Provide a reviewable report and obtain developer comparison against
  representative real source content, including a nested reply and an old-root
  comment. Record unavailable cases explicitly rather than fabricating them.
- [x] **11.4a** (**Spec: 6.1**) Address the developer-reviewed image-only Facebook posts: detect
  explicit post attachment evidence and display a clear image-only placeholder
  rather than `None`, without downloading images or inventing extracted text.
  Verify the three reported source cases and add focused parser/rendering checks.
- [x] **11.5** Run both collectors again; verify stable identities, deduplication,
  legitimate new observations, checkpoint behavior, and preserved parent context.
- [x] **11.5a** (**Spec: 6.1, 7.1–7.2**) Correct Reddit repeat observations that
  omit post bodies or vary text/URL representation by source view. Verify complete
  current text, meaningful edit detection and stable repeated observations with
  headless fixtures, then repeat the authorized Reddit collection. Preserve the
  accepted first-run report and baseline; do not rerun Facebook.
- [x] **11.6** Reconcile live limitations with controlled failure tests. Do not
  provoke site restrictions or change accounts to create a failure scenario.
- [x] **11.G** Gate: real browser collection and developer review establish the
  claimed behavior. Missing live evidence remains an open gate unless explicitly
  deferred by the developer, with its acceptance impact recorded.

## 12. Reconcile documentation and finish verification

**Depends on:** 11. **Spec:** 1, 4, 11–12; acceptance A1–A12.

- [x] **12.1** Update the general spec and relevant checklist evidence, README,
  collection/configuration/query docs, templates, and operational examples to
  describe the final implemented contracts and limitations.
- [x] **12.2** Run the full pytest suite, basedpyright, flake8 with the developer's
  required configuration, and Black verification in the primary Python environment.
  Resolve relevant warnings and failures; record exact commands/results.
- [x] **12.3** Verify built-package configuration/resources where packaging changed;
  review migrations and existing local-data preservation evidence.
- [x] **12.4** Map every A1–A12 acceptance row to concrete tests and live/manual
  evidence in the table below. Clearly label any explicit deferral.
- [x] **12.5** Review the final diff for secrets, retained source content, stale
  settings, invented coverage, unrelated edits, and staged-work preservation.
- [x] **12.6** **Final developer-authorized data handoff:** back up
  `.audre-dev/data/audre.sqlite3`, then replace its existing Reddit records with
  the verified Reddit test-run data. Rehearse the import and preserve source
  identities, parent/root links, observation/publication provenance and feed
  tracking while remapping local database IDs. Preserve Facebook records and
  account/grant/OAuth settings. Verify exact imported values, database integrity,
  ancestry, checkpoints and authorized MCP queries. Retain the source test
  database and private backup; perform this after the preceding fixes and checks.
- [x] **12.G** Gate: all required acceptance evidence and quality checks pass.
  Mark this enhancement complete in `update_plan`, summarize results and remaining
  limitations, and leave general checklist phase 25 paused.

## Acceptance evidence index

Populate this table with test names, command results, evidence paths, and dates.
An empty row is not a passed acceptance criterion.

| Criterion | Evidence | Status |
| --- | --- | --- |
| A1 | [2026-11-28 authenticated headless investigation](docs/retrieval-browser-investigation.md) | Verified availability |
| A2 | `test_retrieval_contracts.py` settings validation; generated-plan and full-discussion fixtures; packaged defaults inspected; 31 affected Reddit/runner tests passed after repeat corrections | Verified configuration and traversal behavior |
| A3 | Contract/tracking/traversal/runner tests; Reddit publications 3–6 verify independent overlap cutoffs and atomic checkpoint completion; cooldown retained the fixed source boundary | Verified controlled and live first/repeat evidence |
| A4 | `test_reddit_retrieval.py` old roots, nested replies, unread queue, saved cursor and committed parents; first live run 1,086 records; developer accepted nested reply 1025 and comment 674 under a 2023 root | Verified headless, live and developer-reviewed evidence |
| A5 | `test_facebook_retrieval.py` distinct activity sample, overlap reuse/refresh, old discussions, exclusions and true exhaustion; actual publications 1 and 2; developer review and three corrected textless-post cases, detailed below | First/repeat live runs and developer review verified |
| A6 | `test_runner_browser.py` both actual fixture adapters fail second pass with zero records/aliases/checkpoints; adapter mode-loss cases | Automated headless/storage evidence |
| A7 | `test_parent_resolution.py`, `test_collection.py`, `test_users.py::test_unavailable_ancestor_metadata_obeys_entity_authorization` | Automated database/query evidence |
| A8 | Traversal/discussion/feed/runner failures and deadline tests; actual 429 cooldown resumed the same attempt and completed; cancellation/durable-state/response-budget fixtures | Verified live recovery and controlled failure cases; final suite 351 passed |
| A9 | `test_retrieval_tracking.py`, `test_retrieval_runner.py` later-target and post-flush rollback, `test_runner.py` interruption/replay, integrated headless second-pass failure | Automated storage/runner evidence |
| A10 | Parent/query snapshot and scoped account tests; generated-plan MCP facade test; current non-browser regression 293 passed; affected Reddit/runner regression 31 passed; live stability run preserves all payloads, URLs, identities and ancestry | Verified controlled/live regression evidence; final suite 351 passed |
| A11 | Facebook publications 1–2 and Reddit publications 3–6 in isolated storage; developer accepted both reports; cutoff/exclusion evidence and repeat correction audits recorded below | Verified first/repeat live runs and developer review |
| A12 | Updated docs/main configuration; packaged templates/migrations/assets match source; type/lint/Black checks pass; rebuilt wheel smoke passes; full current suite 351 passed with warnings as errors | Verified quality/acceptance checks and final authorized Reddit handoff |

### Phase 11 failure-evidence reconciliation

The controlled cases below have regression evidence in the execution log. Live
failures were observed during authorized collection, not deliberately induced.
Successful complete Reddit collection and developer review are recorded separately
from controlled failure injections.

| Condition | Controlled evidence | Actual source evidence and limits |
| --- | --- | --- |
| Required second feed disappears or loses its mode | `test_coupled_reddit_empty_success_and_second_pass_failures`, `test_facebook_coupled_collection_distinguishes_exhaustion_exclusions_and_late_failures`, integrated `test_runner_browser.py` | All four required views were accessible. No deliberate live removal or account restriction was attempted. Actual Reddit transport failure subsequently prevented both required-feed preflight and publication. |
| Unknown timestamps, inconsistent ordering, loops, or stalled loading | `test_traversal.py`, `test_discussion.py`, both coupled source fixture suites | Live timeouts and an unsupported continuation shape failed explicitly. Successful narrow continuation reads are adapter evidence, not evidence that every live loop/stall scenario was exercised. |
| Retry, deadline, cancellation, and interrupted process | `test_retrieval_runner.py` fixed-window timeout replay/manual-clock exclusion; `test_traversal.py` deadline tests; `test_runner.py` cancellation and restart tests | Live retries exhausted three attempts without publication. A fresh browser also failed during the transport incident; access later recovered after a pause. The cause remains unknown. Cancellation and deadline exhaustion were not intentionally induced on the source sites. |
| Rate limiting and response budgets | Traffic/policy fixtures cover offline cooldown, retained work, cancellation, durable escalation and header timing; generated-plan fixture completes after repeated 429s with one ordinary attempt; login cooldown waits for the interrupted document commit; four headless recovery cases and both deterministic navigation outcomes pass | Run `8791a274-19fa-49f3-9006-5a3cf26a476e` observed HTTP 429 with used 600, remaining zero and reset after 43 seconds, waited 957.24 seconds without observed traffic, then completed in the same attempt. No restriction or response-budget failure was deliberately provoked. Earlier errors without captured HTTP status remain unclassified beyond their browser error. |
| Individual deletion/removal and unavailable ancestry | Bodyless Reddit feed tests, focused continuation tests, `test_parent_resolution.py`, scoped unavailable-ancestor query test | Actual Reddit moderator-removal and focused legacy continuation cases were verified narrowly. They did not publish diagnostic records. Facebook's completed runs reported no unavailable ancestors. |
| Failure after staged records, another target, or checkpoint flush | `test_retrieval_tracking.py`, `test_retrieval_runner.py`, integrated `test_runner_browser.py` | Failed Reddit run `aaa60f35-7109-46a8-b565-003130e249b3` accumulated 945 temporary items but left zero Reddit records, publications, aliases, or tracking rows. Both Facebook publications remained intact. Database commit failure was tested only under controlled injection. |
| Empty/short source exhaustion | Both coupled source suites and tracking empty-completion tests require positive terminal evidence | No live empty feed was observed. Facebook's activity pass completed its configured 25 distinct slots, rather than proving source exhaustion. |

## Execution evidence log

Append dated entries with phase/task IDs, actions, verification results, relevant
paths, and unresolved issues. Retain no credentials or unnecessary source content.
Document writing alone does not satisfy any implementation or live-test gate.

### 2026-11-28 — phase 01 baseline

- Primary interpreter: `/home/hunmonk/.pyenv/versions/audre/bin/python`;
  `audre` 0.1.0 is editable from this repository. Camoufox Python package 0.5.9,
  Playwright 1.62.0, installed Camoufox browser 158.0.1-beta.41-3f2eb1d0.
- Reviewed the current enhancement spec (including developer edits), relevant
  general publication contracts, repository instructions, and Python/browser
  skills. The source draft is no longer present in the worktree; the enhancement
  spec supplies the implementation contract.
- Integration map: `sites/*_collection.py` owns traversal; `sites/*_data.py` and
  `sites/collection.py` own source normalization; `browser/session.py` owns paced
  browser operations; `plans/steps.py` owns collection step/tool results;
  `plans/preflight.py` reads tracking; `plans/runner.py` owns retries/publication;
  `storage/publication.py`, `storage/tables.py`, and migrations own durable state;
  `storage/queries.py` and domain query contracts own observed hierarchy.
- Existing staged application/spec changes were preserved. No staging occurred.
  Initialized `update_plan`; phase 02 requires actual authenticated browser reads.

### 2026-11-28 — phase 02 actual browser gate

- [Browser evidence](docs/retrieval-browser-investigation.md) records all four
  authenticated views, continuation reads, comment-to-thread navigation and
  cursor return, Facebook inclusive comment mode, and reply expansion.
- Reddit comments use legacy markup with a positive logout form omitted from
  the existing authentication selector. Facebook hides its sort switcher but
  accepts normal sorted-view navigation, with verified response sorting metadata
  and mode-specific ordering. Clarified this access mechanism in spec section 3;
  no ranked-feed fallback or independent HTTP extraction was substituted.
- Existing parser baseline: 10 tests passed with warnings treated as errors.
  Local diagnostic helper passed basedpyright and flake8 and was formatted with
  Black. Both browser workers closed; no diagnostic data was published.

### 2026-11-28 — phase 03 collection contracts

- Added `domain/retrieval.py` with site-specific settings, scoped feed tracking,
  chronological/activity completion evidence, coupled target results, and
  explicit unavailable-parent evidence. Feed checkpoint candidates must match
  staged source records; incidental context cannot advance feed timestamps.
- `python -m pytest tests/test_retrieval_contracts.py -q -W error`: 9 passed.
  Focused basedpyright and flake8 checks passed; Black applied. Tests cover empty
  completion, missing/wrong passes, timestamp ties, scope/provenance validation,
  deduplication, context exclusion, activity counts, and unavailable ancestry.
- Refined dependency ordering: generated starter defaults and their registered
  consumers change together in task 10.1a. Phase 03 validates the new contracts;
  the existing collectors are not yet wired to them. This avoids installing new
  defaults before their consuming adapters exist and does not defer any final
  requirement.
- Corrected the local probe's response-listener cleanup order and verified a
  headless capture/open/close cycle exited successfully without network reads.

### 2026-11-28 — phase 04 atomic source tracking

- Migration 0004 creates `feed_tracking` keyed by entity/site/canonical-target
  digest/feed, preserving full target text for collision checks. Upgrade does
  not seed tracking from existing records. ORM/schema drift tests pass.
- `CollectionTracking.read` returns detached coverage through short transactions.
  `Publisher.publish` revalidates coupled evidence, checks staged source support,
  and commits aliases (including verified empty targets), records, and both feed
  proposals together. Stale attempts cannot replace newer completion provenance;
  empty successful reads retain prior newest-item timestamps.
- Real SQLite tests cover schema upgrade with preserved records, empty success,
  entity/target isolation, stale proposals, post-reconciliation rollback, and
  rejection of mutated/incomplete/out-of-scope proposals without changing prior
  published state.
- `python -m pytest tests/test_retrieval_contracts.py tests/test_retrieval_tracking.py
  tests/test_publication.py tests/test_storage.py -q -W error`: 36 passed.
  After adding publisher revalidation coverage, the tracking suite passed all
  6 tests. Focused basedpyright reported zero errors/warnings; flake8, Black, and
  `git diff --check` passed. No live database migration was run.
- Runner/preflight integration with these contracts remains phase 10; current
  collector behavior has not yet been replaced. Phase 05 is next.

### 2026-11-28 — phase 05 hierarchy and stable source identity

- Source references use distinct post/comment namespaces; nested replies retain
  comment identity. Normalization merges explicitly observed fields, rejects
  contradictory ancestry, and can use detached committed ancestor records.
- `CollectionHistory.lookup` reads only requested identities within one entity
  and target, closes its transactions, and retains unavailable-parent evidence.
  Runner injection is part of phase 10.
- Migration 0005 stores explicit root and unavailable-parent evidence. Publication
  rechecks scope, cycles, and root consistency; later ancestor discovery resolves
  local links atomically with revision and publication provenance. Queries expose
  root/resolved/unavailable status without inventing ancestor records.
- Migration 0006 and starter schema version 2 separate descriptive nesting kind
  from identity. Real database tests preserve record IDs, parent IDs, immutable
  historical schema/payload definitions, and publication history. Collisions and
  incompatible customized starter layouts abort; unrelated entities are untouched.
- Verification: focused collection, parent-resolution/history, and migration tests
  passed (17 tests); `python -m pytest -m 'not browser' -q -W error --tb=short`
  passed (218 tests, 17 browser tests deselected). `python -m basedpyright src tests`
  and `python -m flake8 --config /home/hunmonk/.flake8 src tests` passed. Black ran
  on phase 05 files; `git diff --check` passed. This is synthetic/isolated database
  evidence, not a live collection result. No live data migration or staging occurred.
- Phase 05 gate passed. Phase 06 starts with reusable window, progress, and deadline
  primitives; collector and runner wiring remain phases 07–10.

### 2026-11-28 — phase 06 windows and traversal safeguards

- Added `sites/traversal.py`: fixed UTC source intervals, overlap bounded by the
  historical backstop, explicit initial/gap reporting, and validated feed-only
  checkpoint observations. Full batches and cross-page order are checked before
  accepting a cutoff; pinned/non-feed placements cannot terminate traversal.
- Empty DOM observations are incomplete unless the adapter supplies positive
  exhaustion evidence. Missing dates, unverified mode, contradictory timestamps,
  ordering violations, and truncation before cutoff fail explicitly.
- Progress uses source identities, cursors, content revisions, and positively
  exhausted controls; three consecutive completed loads without progress fail.
  Repeated pagination loops fail without relying on DOM counts.
- Attempt-owned target clocks retain one run boundary and budget across replay.
  Automatic waits consume monotonic time; only explicit interactive login time
  is excluded, including exception cleanup. Browser readiness timeout calculation
  is capped by the remaining target budget. Runner wiring remains task 10.2.
- `python -m pytest tests/test_traversal.py tests/test_retrieval_contracts.py
  tests/test_retrieval_tracking.py -q -W error --tb=short`: 31 passed. Focused
  basedpyright/flake8 checks passed, then Black formatted both new files.
  These are controlled unit/database checks, not live feed completion evidence.
- Phase 06 gate passed; phase 07 discussion traversal is next.

### 2026-11-28 — phase 07 in progress

- Added a shared iterative discussion work queue with source scope, inclusive-mode,
  settled-loading, cancellation and deadline checks. Synthetic adapters test 80
  expansions, shared continuations, graph cycles, persistent controls, mode loss,
  scope escape and late interruption. Site adapter implementation remains open.
- Reddit parsing now prefers explicit `parentid` source attributes, can refine
  unknown ancestry with later context, and handles source-post parent IDs. Both
  source parsers support a complete-discussion read that fails on unexplained
  missing ancestors/content. Tests cover 80-level chains and late parent context.
- Fixed Reddit's positive legacy listing authentication marker. Bounded browser
  extraction uses a finite Playwright wait. A real headless fixture proves timeout
  recovery, false/null result handling, and positive legacy authentication.
- `tests/test_discussion.py`, `tests/test_reddit_data.py`, and
  `tests/test_facebook_data.py`: 20 passed. Existing headless Reddit/Facebook
  collector fixtures: 3 passed; the added browser timeout/authentication fixture
  passed separately after making its synthetic listing visibly render content.
- Latest `python -m pytest -m 'not browser' -q -W error --tb=short`: 248 passed,
  18 browser tests deselected. Full basedpyright and flake8 checks passed; Black
  formatted the touched Python files. These checks do not close phase 07's gate.
- One further live Reddit thread inspection supplied explicit parent/sort evidence;
  another navigation became unresponsive and was interrupted. See the investigation
  document. No records or checkpoints were published and no profiles were reset.
- A fresh owned live worker successfully reopened the affected thread, identified
  hidden continuation fallback links and source bundle loaders, and verified the
  corrected legacy authentication check on return to the comments feed. It closed
  normally. Reddit snapshots now exclude non-rendered continuation links.
- Next work: implement both site-specific discussion adapters for the shared queue,
  inclusive-mode/readiness verification and full-text controls, then add the required
  real headless fixtures. Phase 07 checkboxes and its gate remain open.

### 2026-11-28 — phase 07 discussion adapters completed

- Added Reddit and Facebook discussion adapters using the shared iterative queue.
  Reddit verifies New sorting from returned source metadata; Facebook selects
  All comments through the visible menu and rechecks it after every action.
- Scoped light/shadow DOM inspection finds visible continuation/text controls,
  constructs current selectors, and waits for stable content with no positive
  busy indicator. Hidden fallback links/dialogs are excluded; ambiguous scopes,
  missing modes and persistent controls fail instead of ending a partial read.
- Facebook response capture starts before navigation and drains after each settled
  unit. Resource budgets remain enforced. Both adapters return complete observed
  ancestry without successful depth/comment/expansion caps. Explicit individual
  deletion/unavailability has a distinct typed outcome; parser/login failures do not.
- Headless Camoufox fixtures: `tests/test_reddit_discussion.py` (4 passed) and
  `tests/test_facebook_discussion.py` (2 passed). They exercise 80-level ancestry,
  continuation pages with only newly loaded descendants, delayed loading, full text,
  inclusive sorting, mode loss, stalled controls, explicit individual unavailability,
  source parsing limits and actual browser-response overflow. The first Facebook
  fixture run exposed a test-page JavaScript quoting error, which was corrected;
  the rerun passed.
- Shared traversal/parser tests: 36 passed with warnings treated as errors. Full
  basedpyright and flake8 checks passed; Black formatted the new/touched modules;
  `git diff --check` passed. Page-source helpers now have dedicated modules.
- Phase 07 gate is satisfied by controlled headless fixture evidence. Full live
  algorithm verification and developer review remain phase 11. Phase 08 is next.

### 2026-11-28 — phase 08 coupled Reddit retrieval completed

- Added required New/comments feed readers and one coupled target operation.
  Both feeds are preflighted and revalidated during collection. Post traversal
  waits for actual source progress, accommodates tall pages and virtualization,
  and requires a cutoff or positive exhaustion evidence. Missing Next alone is
  not proof of true exhaustion.
- Comment traversal saves its validated normal-page cursor and unread entries.
  Missing roots trigger full discussion retrieval once; committed immediate
  parents can be reused without adding them to the current batch. Confirmed
  individual deletion retains explicit unresolved references where source parent
  identity is known. Required-feed loss still fails the operation.
- Read-only context/history capabilities and one source accumulator keep the
  result temporary. Runner/tool integration remains phase 10; this collector
  does not independently publish anything.
- Source precision is explicit: a whole-second comment-feed observation may
  match a finer discussion timestamp in the same second. Records retain the
  finer time, feed checkpoints retain source precision, and future context
  cannot advance coverage. The fixed run boundary uses UTC whole seconds.
- Headless fixtures exercise both passes, two old roots, nested comments,
  full-thread reuse, a moving feed with saved unread entries, cursor restoration,
  virtualized scrolling, repeat collection using committed parents, empty feeds,
  confirmed deletion, feed loss after preflight or context navigation, and
  unexplained truncation. These are synthetic source pages, not live collection.
- Latest focused command covering `test_reddit_retrieval.py`,
  `test_reddit_feeds.py`, `test_traversal.py`, `test_collection.py` and
  `test_retrieval_contracts.py`: 37 passed with warnings treated as errors.
  An earlier broader contract/parser/database group passed 59 tests. Full
  basedpyright and flake8 checks passed; Black formatted the touched modules;
  `git diff --check` passed.
- Phase 08 gate passed. Phase 09 now implements the coupled Facebook operation;
  complete live collection, developer review and final integrated checks remain open.

### 2026-11-28 — source readiness rechecked before phase 09

- Later Facebook inspection established actual source section headers for both
  modes, explicit streamed feed-edge paths, and separate feed page-info packets.
  A worker then returned hidden incomplete Recent Activity pages; those reads were
  not accepted as authentication or availability evidence. The worker closed.
- A fresh worker successfully verified authenticated Recent Activity with a visible
  feed and the exact visible account label `Account, your profile`, while the
  document remained `interactive`. Added that positive label and made scoped DOM
  settling require visible, quiet content without waiting for unrelated document
  assets to finish. Hidden surfaces and active loading still cannot pass.
- Temporarily reopened phase 07's gate for this correction. Headless discussion
  fixtures and shared queue tests passed (16 tests), including a real pending-image
  request that keeps the document interactive during successful source traversal.
  Full basedpyright/flake8 passed; Black and `git diff --check` passed. The gate is
  closed again; phase 09 resumes. Actual complete Facebook collection is unverified.
- The preceding full non-browser run passed 251 tests (27 browser cases deselected).

### 2026-11-28 — phase 09 coupled Facebook retrieval completed

- Added a source feed parser for indexed group-feed edges, scoped mode headers,
  and deferred pagination. It preserves page boundaries, deduplicates identical
  cursor/page delivery, rejects gaps/conflicts, and excludes unrelated pagination
  and ancillary media fragments from coverage evidence. Browser capture observes
  only requests generated by ordinary navigation and scrolling.
- Added one coupled Facebook operation: chronological New Posts selection plus
  complete discussions, followed by the first configured distinct activity posts
  and their discussions. Cross-pass overlap occupies its sample slot and reuses
  completed expansion unless observed content/comment signals require a reread.
- Both modes are preflighted and revalidated. Capture closes before discussion
  reads so unrelated responses cannot accumulate in an idle feed buffer. Source
  aliases retain the attempt's existing target budget when resolved.
- Clarified spec section 8.2 and extended the completion contract for dated
  individual exclusions. An unavailable selected activity discussion retains its
  slot without a fabricated record or replacement; it cannot advance a feed
  checkpoint without a collected record. Focused contract/database tests passed
  (17 tests) before the collector used this extension. Target-alias deadline tests
  passed with the traversal group (18 tests).
- Source `has_next_page=false` alone does not prove true exhaustion. The browser
  adapter also requires a visible explicit terminal state. Positive empty/short
  terminal states are verified by controlled fixtures only; no live terminal feed
  was observed. Unexplained truncation or three stalled loads fails.
- Headless Facebook feed-browser and parser tests passed (10 tests). Coupled
  Facebook fixtures passed and were then rerun with Reddit coupled collection,
  contracts, feed parsing and traversal safeguards: 42 passed with warnings as
  errors. Cases include old roots and old comments, duplicate/overlapping sample
  entries, newly observed comment signals, missing sort mode, feed/discussion
  stalls, short true exhaustion, confirmed individual exclusions and empty feeds.
- These are controlled fixture gates. The small live feed-parser read is recorded
  separately in the browser investigation; full live collection and developer
  review remain phase 11. Runner integration, generated plan settings and removal
  of the bounded collector paths remain phase 10. No staging or publication occurred.

### 2026-11-28 — phase 10 started

- Added detached, validated collection receipts to the attempt state. Repeated
  tool reads can reuse a completed target; downstream output cannot mutate the
  retained receipt. Replay discards temporary receipts while keeping its fixed
  boundary and target clocks. Runner/tool consumers are not wired yet.
- Focused receipt and traversal tests passed (20 tests); incomplete and wrong-window
  results are rejected. These are unit checks, not integrated publication evidence.
- Outstanding: wire read-only history/tracking, enforce final outputs against
  actual collection evidence, update generated plan/registered tool settings,
  remove the bounded collector paths, and test whole-plan recovery/publication.

### 2026-11-28 — phase 10 integration verified

- Connected both site adapters, generated settings, registered Python operations
  and model tools to coupled target results. The runner snapshots committed feed
  tracking once before browsing and supplies scoped, short-lived history reads.
  Temporary receipts require the final output to retain the exact records and
  completion evidence obtained by collection. Repeated tool calls reuse detached
  results; conflicting coverage settings within an attempt fail.
- Entity preflight rejects depth-dependent field identities and missing source
  namespace declarations. Registered custom rules remain supported and actual
  observations must resolve to the same identity as minimal source references.
- Retry keeps its fixed run boundary, tracking snapshot and monotonic target
  budgets. Only the explicit manual login window pauses target clocks. Automatic
  credential attempts, verification, and retry waits remain charged. Required
  feed disappearance remains failure; actual login routes use authentication
  recovery. Obsolete bounded collector modules and their cap-specific tests were
  removed with their consumers.
- Added scoped staged coverage, previous/proposed checkpoints, target counts,
  expansion/duplicate/pagination metrics, exclusions and incomplete-pass events.
  Publication success remains a separate runner outcome. The MCP observation
  facade sees only permitted entity events, attempt outcomes, records and context.
  Authorization-scoped run summaries intentionally retain `outcome="scoped"`;
  the permitted attempts report succeeded/failed independently.
- Integrated headless starter-plan test passed after correcting its status
  assertion: real browser fixtures fail each site's second pass with zero records,
  aliases, publications or checkpoints, then succeed sequentially and repeat
  successfully in parallel with stable identities and parent links. The same test
  verifies scoped successful/failed diagnostics through the MCP observation facade.
  Command: `python -m pytest tests/test_runner_browser.py -q -W error --tb=short`:
  1 passed in 64.92 seconds. Source adapter fixture group separately passed its
  four Reddit/Facebook coupled cases; these remain synthetic source evidence.
- Runner/receipt/pipeline group: 31 passed, 1 browser case deselected. Tests cover
  model output alteration/omission/skipped calls, repeated tool calls, later-target
  failure, failure after checkpoint flush, successful fresh recollection, and
  exact manual-login clock exclusion. Saved-login recovery plus the initial
  integrated browser test passed (2 tests). Account tests including unavailable
  ancestor metadata authorization passed (8 tests).
- Full non-browser suite at the integration checkpoint: 271 passed, 29 deselected.
  Subsequent receipt-policy and unavailable-ancestor authorization additions passed
  their focused groups. Full basedpyright and flake8 passed; Black formatted the
  touched modules and `git diff --check` passed. Final full-suite checks remain 12.2.
- Final login-redirect and discussion adapter checks passed: 4 headless tests in
  84.02 seconds. Phase 10.G passed; phase 11 is now active.
  No full live collection, developer review, original development configuration
  replacement, live-store migration, staging or commits occurred in this phase.

### 2026-11-28 — phase 11 live verification started

- Initialized private `.audre-dev/retrieval-live/config`, `data` and `cache`
  directories, with a separate freshly migrated publication database. Browser
  state remains `.audre-dev/state` so the default profile reuses its authenticated
  Reddit/Facebook sessions under the existing ownership locks. Original config
  and collection history remain untouched.
- Selected the authorized r/PropertyManagement and Facebook group
  9111508275567242 targets. Defaults are seven historical days, 24-hour overlap,
  a 3600-second per-target deadline and 25 Facebook activity posts. The default
  profile runs Reddit then Facebook sequentially, headless at human speed.
- Generated live configuration validation passed. Full live collection is now
  running; no success or coverage claim is made until its terminal evidence and
  publication state are inspected. Developer review remains outstanding.

- First full live run `6f0281ea-711e-47b2-b992-80cdc0a39cba` did not publish:
  Reddit passed both feed preflights but lost its positive login marker on the
  subsequent New Posts read and deferred. Facebook passed both mode preflights,
  then failed on an unrecognized group-feed continuation shape during New Posts.
  These are live failures, not coverage evidence. Investigating small structural
  reads before deciding whether login or adapter corrections are required.

- Corrected the phase 09 feed parser for the observed nested Reel attachment
  fragments. Source order/count/scope remain derived only from group-feed edges.
  The parser and headless feed-browser tests passed (10 tests), full basedpyright
  and flake8 passed, and Black/whitespace checks passed. This closes the narrow
  adapter regression gate; full live traversal still needs verification.
- Repeating Reddit's exact preflight/New sequence in a fresh owned worker
  reproduced the missing authentication marker, although individually paced
  navigation through the same views was authenticated. Inspecting the resulting
  page before choosing a fix; no fresh login has been requested or performed.

- The reproduced Reddit page also timed out on a bounded structural evaluation
  and on subsequent navigation. It was unresponsive, rather than positively
  identified as logged out. Closed the probe normally. Reopened 10.2/10.G while
  testing a responsive-document check before login deferral and browser relaunch
  within the existing bounded timeout replay policy. Saved profiles, run boundary,
  tracking snapshot and charged target deadlines must remain intact.

- Recovery correction validated: 13 runner/browser/feed tests passed in 50.99
  seconds with warnings as errors. Headless checks distinguish responsive logout,
  delayed positive markers and unresponsive readiness; runner checks prove one
  timeout-triggered relaunch, fixed windows/budgets, and one atomic publication.
  Full basedpyright/flake8 passed; Black and whitespace checks passed. Closed
  10.2/10.G again and resumed full live verification with the corrections.

- Second live run `6d5c2626-338f-434d-9b75-58b260e6bafe`: Reddit staged 50
  qualifying New posts to its seven-day cutoff, but timed out during comments.
  The runner relaunched and replayed with the identical source boundary/cutoff;
  repeated timeouts exhausted the configured three attempts without publication.
  Facebook's independent plan then began. This verifies bounded live recovery
  and refusal to publish partial work, not successful retrieval coverage.
- Corrected incomplete-source event classification so browser timeouts are
  transient warnings, consistent with the runner's retry event. The running
  process predates that diagnostic correction; its earlier source timeout events
  retain their original hard-failure labels. The focused runner group passed
  11 tests, including secret-free scoped transient diagnostics; type/lint/format
  checks passed. A narrow Reddit feed-to-discussion probe is next.

- The second run's Facebook plan also failed, on another unrecognized New Posts
  continuation fragment after approximately 130 seconds. Both plans finished
  failed without publication. The four-view availability gate remains supported;
  complete traversal and phase 11 acceptance remain open.
- Narrow Reddit feed/discussion/return and New/Comments/New probes succeeded,
  but the actual collector in a fresh worker reproduced an unresponsive page on
  reopening New Posts. Its authentication readiness wait timed out, followed by
  a separate five-second document-state probe using numeric polling. This is not
  evidence of an expired login. Testing fresh-tab navigation within the same
  owned authenticated session is diagnostic only until full traversal succeeds.
- Fresh-tab-per-navigation did not fix the actual Reddit collector: reopening
  New Posts still stalled and a separate document-state read timed out. No
  production tab-navigation change was adopted. A retained-tab comparison is
  next; all probes remain headless, source-only and non-publishing.
- Facebook's actual collector reproduced the unknown fragment: attached-story
  video metadata under an indexed attachment/media subtree. The phase 09 parser
  correction recognizes media descendants without assigning them feed positions
  or pagination authority. Unknown core paths and invalid media positions still
  fail. Parser plus headless feed-browser checks passed (12 tests in 18.49
  seconds); focused basedpyright/flake8 and Black passed. Full live verification
  remains open.
- Retaining separate Reddit feed/discussion tabs progressed through 51 qualifying
  New posts and into comments. It then encountered a source-confirmed deleted
  comment with a readable reply. The tombstone has an identity/depth/deletion
  marker and enclosing thread ID, but no post ID/permalink/body of its own.
  The adapter now retains the child's immediate parent/root and verified deleted
  status without manufacturing a parent record. Missing fields without that
  explicit marker still fail. Retained-tab navigation remains a private probe,
  not a production change or a completed live gate.
- Facebook progressed past the continuation failure to discussion reads. One
  discussion uses nested dialog wrappers and explicitly reports no comments.
  Scope now selects the innermost visible dialog, rejecting separate competing
  dialogs. Empty completion requires a scoped source total of zero, a visible
  `No comments yet` marker, no readable comments and settled traversal. A missing
  sort control or a count alone cannot prove completion.
- Tightened asynchronous discussion settling: the bounded extraction must return
  a positive settled result; a false result is a timeout. Busy ancestors of the
  selected discussion also block readiness. Focused Reddit data and both
  headless discussion adapter tests passed (12 tests in 118.18 seconds); the
  additional empty Facebook discussion test passed (1 in 20.03 seconds), including
  positive-count, readable-comment and absent-marker rejection. Full type/lint
  checks passed. Coupled adapter regressions and new live probes are underway.
- Coupled headless adapter and parser regression group passed (21 tests in
  129.65 seconds). Additional scoped Facebook total-count tests passed after
  removing unrelated duplicate comment identities from that test's two-post
  fixture (18 parser tests total). Reddit unavailable-parent tests also verify
  retaining a genuine source deletion marker if readable text exists.
- The next retained-tab Reddit probe passed the deleted-parent case, then
  reported an unrecognized collapsed-comment control after 220 seconds. A small
  read identified native `details`/`summary` markup. A normal paced click opened
  the details and made the source body visible while the host's `collapsed`
  attribute remained present. The DOM adapter now expands that native control
  and checks its actual open state. Four headless Reddit discussion tests passed
  in 63.67 seconds, including the native control, deep replies, unavailable
  ancestors and settling checks. Full type/lint/whitespace checks passed.
- Facebook's latest fresh-worker probe passed preflight but its next New Posts
  navigation left the feed and account markers under a hidden ancestor. The
  document remained responsive with `readyState="interactive"`, no visible login
  form, and hidden source markup. A repeated read in that worker also timed out;
  the worker then closed normally. This is incomplete rendering, not verified
  logout or complete collection. No profile was reset and no result published.
- The focused actual Facebook empty-discussion probe passed with the corrected
  adapter: one root item, zero expansion actions, verified scoped empty evidence.
  This is live discussion-case evidence, not completion of either collection
  pass. The coupled Reddit test now also proves that feed/discussion merging
  retains unavailable-parent evidence for readable replies (1 headless test in
  31.44 seconds). Runner, parent-resolution and retrieval-contract tests passed
  (29 tests in 3.95 seconds). Another live probe and broader regressions continue.
- Full non-browser regression suite passed at this checkpoint: 278 passed,
  30 browser cases deselected, in 100.96 seconds with warnings as errors.
  The subsequent explicit cycle check for unavailable Reddit ancestry also
  passed its focused parser tests (5 tests). Final all-browser/full-suite quality
  evidence still belongs to 12.2 after live fixes and integration are finished.
- Retained-tab Reddit probe reached 12 complete discussions and 202 temporary
  items before a comments-page navigation returned Firefox's
  `NS_ERROR_NET_EMPTY_RESPONSE`. No results were published. This is transport
  failure, not a successful feed end or unavailable-feed substitution. Navigation
  now normalizes recognized empty/reset/timeout transport errors into the existing
  bounded transient retry policy, without exposing URLs in public descriptions.
  The controlled HTTP-close test produces `NS_ERROR_NET_RESET` on this browser;
  its assertion checks the shared transport category rather than assuming which
  connection-close code the browser chooses. Focused verification is in progress.
- Transport recovery verification passed: the real headless HTTP-close/auth/
  extraction test passed in 31.01 seconds, and all 11 runner recovery tests
  passed. Type/lint/format/whitespace checks passed. Reclosed 10.2/10.G and
  returned to phase 11. No new retry loop, source-window reset, credential request,
  partial publication, staging or commit was introduced.
- The latest Facebook source-only collector progressed through feed traversal
  into discussion reads, then failed after 519 seconds with `Collection response
  budget exceeded` while opening one source post. No result was published.
  The exact post was identified privately for a narrow follow-up; the capture
  limit remains unchanged. Full Facebook completion and developer review remain
  unverified. Next investigate whether one response or accumulated unrelated
  responses exhausted the bounded capture, before choosing a correction.
- Reopened 08.G/10.G for retained-page integration. The real headless page
  capability test passed (1 in 15.53 seconds): shared authentication, independent
  view state and response capture, worker-thread ownership, child cleanup and
  surviving parent session. Reddit now keeps its two feeds in scoped secondary
  pages and discussions in the owning page; it revalidates the retained comments
  surface after processing each item. Coupled/runner regression checks are in
  progress before another actual runner collection.
- Retained-page integration checks passed: coupled required-feed failure and
  runner publication tests passed in the three-case group (111.53 seconds).
  The repeat-run fixture now models a pending comment disappearing from the
  retained page explicitly; that case passed separately (22.65 seconds). Child
  pages close after success/failure, and the original unread comment queue is
  preserved. Reclosed 08.G; 10.G remains open while the Facebook discussion fix
  is verified.
- Reopened 09.G after a narrow actual Facebook discussion read identified reply
  expansion controls beside their comment articles. Three controls had two
  identical labels; article-ancestor lookup therefore assigned ambiguous tokens.
  The correction uses the nearest unambiguous comment permalink container.
  The capture did not reproduce response overflow; that remains an open live
  investigation, not a reason to increase limits.
- Facebook discussion verification passed: five headless tests in 107.09 seconds
  and both coupled collector tests in 72.47 seconds. A narrow authenticated read
  of the affected discussion returned 13 items after four expansion actions,
  including a deeper reply. No capture overflow occurred. Reclosed 09.G; full
  live collection remains unverified. A subsequent whole-collector probe in that
  same worker stopped during preflight with a hidden feed and a readiness timeout;
  the worker closed normally without publication. The actual runner's fresh
  session and bounded retry remain the next full verification path.
- Browser/session/login/checkpoint recovery regression group passed: 20 tests
  in 349.17 seconds, headless and with warnings as errors. Full basedpyright and
  flake8 passed; Black verified 146 source/test files and whitespace checks
  passed. Reclosed 10.G and resumed phase 11. This regression evidence does not
  replace successful complete live runs or developer review.
- Actual runner run `47b760da-c8c5-43f9-9f0b-2330aad0bd05` reached the Reddit
  seven-day cutoff with 50 staged posts, then failed during discussion ancestry/
  content validation in the required comments pass after 181 seconds. No Reddit
  records/checkpoints published. Reopened 07.G/08.G/10.G to investigate the actual
  source case before another live acceptance attempt. The independent Facebook
  plan passed preflight and is still running; its outcome is not yet evidence of
  completion.
- The Reddit source case has a visible, comment-scoped `Comment removed by
  moderator` notice outside its body slot. Author deletion alone is insufficient.
  The adapter recognizes the explicit removal notice, excludes an unreadable
  removed body and retains accessible children's exact unavailable-parent
  references. Six focused headless/parser tests passed in 14.05 seconds, including
  quoted/hidden-notice rejection. The actual affected discussion then passed:
  100 items, one expansion, one page, one unavailable-parent relationship. This
  establishes the case correction, not complete feed traversal.
- The same actual runner finished Facebook as deferred for login after 213
  seconds in New Posts. A fresh owned worker opened the same source post with
  positive authentication using the unchanged saved profile. Collection readiness
  must distinguish missing/hidden account controls from an explicit login form
  or challenge; the correction uses bounded readiness recovery for unverified
  rendering. No password entry or profile reset is required by this evidence.
  Both live probe workers closed normally. Gates remain open pending recovery
  regression checks and another complete run.
- Readiness/recovery checks passed (12 tests in 31.38 seconds): an incomplete
  source surface times out for bounded runner recovery, while an explicit
  credential form still requires authentication. Full type/lint checks passed.
  The coupled Reddit tests also passed after the source removal correction
  (2 in 60.18 seconds). Confirmed unavailable comment bodies now contribute
  scoped individual-exclusion events and completion evidence, including leaves
  with no collected child; the final coupled/runner check is in progress.
- Final coupled Reddit/actual-adapter runner regressions passed (3 tests in
  117.91 seconds), including exclusion metadata and whole-plan second-pass
  failure. Retrieval contract/tracking tests passed (17 in 0.93 seconds).
  Type/lint/Black/whitespace checks passed. Reclosed 07.G/08.G/10.G and resumed
  phase 11 with another actual full runner attempt. The preceding live run
  published no complete result for either site.
- Actual runner run `314336af-1b44-4e33-9a86-963cee2e0b18` passed the corrected
  removal cases and recorded scoped exclusion evidence. Reddit then failed after
  307 seconds because one feed comment still lacked parent context after thread
  retrieval. Its 50 staged posts and comments were not published. Reopened
  07.G/08.G/10.G to inspect continuation coverage and this specific source case.
  Facebook's independent attempt passed preflight and remains in progress.
- The failed Reddit feed entry is absent from its normal thread view but its
  direct permalink exposes the exact identity/depth and `Comment removed by
  Reddit`. The adapter now recognizes that scoped notice and the collector uses
  a direct permalink for still-missing feed context, retaining previously verified
  thread ancestry. Explicit parent permalinks resolve omitted ancestors without
  guessing. Readable feed content remains eligible once its parent is verified;
  direct-view unavailability is separately qualified in exclusion evidence.
  New headless fixtures cover ordinary and removed context, a separate missing
  parent page, and one full-thread read per root. Focused regressions and a narrow
  actual feed-item verification are underway; no full-run gate is closed.
- Facebook's second live attempt timed out after 263 seconds and correctly
  entered bounded retry in a fresh session, preserving its original cutoff and
  run boundary. It did not misclassify rendering as expired credentials. The
  retry remains in progress, so this is recovery evidence only.
- Narrow actual Reddit feed-item verification passed with the production
  collector: five temporary items, two context reads (thread then permalink),
  one explicit removal exclusion, and the verified root-post parent for the
  affected feed item. No record body or parent was fabricated, no publication
  occurred, and the worker closed normally. Full type/lint checks passed;
  broader Reddit regressions and the ongoing Facebook retry remain pending.
- Reddit coupled collectors, discussion adapters and parser regressions passed
  (14 tests in 178.95 seconds), including missing normal/permalink-only context,
  source parent-link traversal, unavailable bodies and retained feed pages.
  Full type/lint/Black/whitespace checks passed. Reclosed 07.G/08.G; the integrated
  runner browser check is running before reclosing 10.G.
- Integrated runner browser verification passed (1 test in 62.63 seconds).
  Reclosed 10.G and resumed phase 11. Reddit's new context behavior has both
  controlled and narrow actual evidence; its complete first/repeat runs remain
  required. Facebook's existing actual retry is still running.
- **11.3 actual Facebook completion:** run
  `314336af-1b44-4e33-9a86-963cee2e0b18` published 143 inserted records at
  20:00:42 UTC (publication 1): 123 posts, 11 comments, nine replies. New Posts
  reached the fixed seven-day cutoff; Recent Activity selected exactly 25 distinct
  posts, reused 24 completed discussions and refreshed one. Diagnostics record
  124 context reads, 24 expansion actions and 64 feed batches, with no individual
  exclusions or unavailable ancestors. The post checkpoint advanced atomically
  to source time 19:17:35 UTC after both passes completed. Elapsed target time,
  including the initial timeout/retry, was 1773 seconds. This was a large
  successful traversal, not a browser deadlock; the limited process inspection
  was inconclusive. Facebook repeat verification and developer review remain
  open; Reddit's failure in this run remains distinct and published nothing.
- Reopened 08.G/10.G for an acceptance edge case: a feed comment without readable
  content must either recover its body from the permalink or have explicit source
  unavailability evidence. Confirmed exclusions create no fabricated record and
  contribute no checkpoint observation; unexplained missing content still fails.
  Four headless cases passed in 92.20 seconds (readable permalink, deleted body,
  platform removal, unexplained absence); focused type/lint/Black checks passed.
  Coupled collector and integrated runner regressions are running before reclosing
  the gates. The full suite started before this change is interim evidence only.
- Run `492742c9-068b-4858-ba50-f90e510d7b35` exhausted Reddit's three retries on
  `NS_ERROR_NET_EMPTY_RESPONSE`; no Reddit records or checkpoints were published.
  The latest source history places the failure after comments page 150. A narrow
  authenticated browser read successfully opened that exact continuation, so the
  feed itself is available; investigation continues on its next discussion read.
  Facebook's repeat passed its checkpoint-overlap New Posts cutoff (14 posts) and
  is traversing the required 25-post Recent Activity sample. Completion is pending.
- Facebook repeat completed at 22:11:01 UTC in the same run (publication 2):
  three inserted, 35 unchanged, zero updated/skipped. Its 25 distinct activity
  discussions reused 14 completed New Posts discussions; final membership was
  25 posts, seven comments and six replies. The two new posts and one new comment
  have source timestamps after publication 1, and the comment retains an existing
  parent record. Read-only storage verification confirmed 35 reused identities
  and the atomically advanced post checkpoint at 21:33:56 UTC, publication 2.
  No Reddit tracking was written. Private first/repeat review reports are ready;
  developer review and Reddit's first/repeat collection remain open.
- Interim full regression run passed: `python -m pytest -q -W error --tb=short`,
  313 tests in 922.57 seconds. This run predates the four added bodyless-feed
  cases; it is not the final phase-12 suite for the current worktree.
- **11.4 developer evidence:** the developer reviewed `facebook-first-review.html`
  and confirmed correct immediate parent/child relationships, metadata, and text
  extraction. Three posts (`29740303192261115`, `29740393682252066`,
  `29740626248895476`) display `None` and appear image-only. Added 11.4a to verify
  source attachment evidence and provide a clear placeholder without image
  downloads. This is a specific remaining Facebook review issue; Reddit review
  remains outstanding.
- Bodyless-feed coupled and runner regressions passed (nine headless tests in
  255.40 seconds); full basedpyright and flake8 passed. Reclosed 08.G/10.G.
  Continuing phase 11 with failure-only navigation tracing on the normal runner;
  tracing logs only source IDs, continuation counts and exception types.
- The isolated live profile now selects only `collect_reddit` while diagnosing
  its remaining failure; both required Reddit passes and all default retrieval
  settings remain unchanged. Facebook's completed first/repeat evidence is
  retained. The ordinary developer configuration was not modified.
- The three Facebook review cases have explicit absent messages. Two share posts
  containing photos; one has a `GenericAttachmentMedia` attachment. Added scoped
  attachment descriptions prefixed `[AUDRE: ...]`, preserving actual captions and
  excluding quoted/shared text and avatars. Starter Facebook schema version 3
  describes these generated labels, retaining immutable version-2 snapshots.
  Parser/migration checks passed (18 tests in 1.06 seconds); focused type/lint and
  Black passed. Live adapter verification and headless integration are running.
- Targeted live verification passed for all three reported Facebook posts using
  the production discussion adapter: the two shared-photo cases returned
  `[AUDRE: shared post with image; no accompanying text]`; the generic attachment
  returned `[AUDRE: attachment-only post; no accompanying text]`. No image
  download or quoted-text substitution was added. The private review renderer
  also labels existing null values `[No accessible text]` (54 existing null
  bodies, zero literal `None` bodies); published history remains unchanged.
  Full type/lint checks passed. Integrated headless checks remain in progress.
- Closed 11.4a after the production Facebook discussion, coupled collection and
  generated-plan runner checks passed: eight headless tests in 230.34 seconds.
  All three reported cases have actual adapter evidence, and the developer's
  accepted hierarchy/text/metadata review is retained. Reddit's traced full
  run `fdd0c3cc-a5f6-4712-a88b-51da50c0e71f` remains in progress; its fifty staged
  posts and any comment/context records have not yet been published.
- That run completed with a hard failure after 547 target seconds: a comment
  permalink in an older discussion failed positive thread-identity validation.
  It passed the earlier transport-failure location and reached comments page 300;
  no transport failure was captured in this run. No Reddit publication occurred.
  Reopened 07.G/08.G/10.G to inspect the actual permalink structure and verify any
  correction against explicit source identity, without weakening scope checks.
- Actual reproduction identified a source-provided `force-legacy-sct=1` reply
  continuation: its tree supplies a thread permalink and focused comment ID but
  no global sort widget or `post-id`; explicit parent IDs remain available while
  visual depth restarts at zero. The adapter accepts this shape only through a
  continuation previously observed during verified inclusive traversal, with
  matching thread/focus/parent evidence and no contradictory sort metadata.
  Explicit parents now take precedence over relative visual depth. Source
  permalinks also retain root identity for a tombstone without its own `postid`.
- The narrow actual discussion passed with the correction: 102 records across
  two pages, one expansion action, three explicitly unavailable ancestors. The
  worker closed normally; no diagnostic records were published. Six focused
  headless continuation cases passed in 102.21 seconds after correcting an empty
  fixture root element that was not visible to Playwright. Parser checks passed
  (five in 0.17 seconds); full type/lint checks passed. A missing-parent rejection
  case and existing discussion/coupled/runner regressions are still running.
- Missing-parent rejection passed (one headless test in 19.88 seconds), completing
  all seven focused-continuation cases. Existing discussion, coupled Reddit and
  generated-plan runner regressions passed (14 tests in 308.49 seconds). Full
  basedpyright, flake8, Black and whitespace checks passed. Reclosed 07.G/08.G/10.G
  and resumed phase 11 with the actual full Reddit runner. The diagnostic launcher
  now reports occasional context-read counts and failing comment/root IDs only;
  browser pacing, source windows, retries and publication behavior are unchanged.
- Prepared the private review report's read-only publication audit: it checks
  entity/target/parent identity agreement, root/kind consistency, unavailable-parent
  proof, unique source identities and parent cycles, and separates matched records
  from ancestor context. Both Facebook publications passed (143 and 38 matched
  records respectively); nested reply candidates are linked by record ID in the
  report. This strengthens storage/query evidence without replacing developer
  content review. The new actual Reddit run is `aaa60f35-7109-46a8-b565-003130e249b3`;
  its New Posts pass staged 49 eligible posts before entering required comments.
- Run `aaa60f35-7109-46a8-b565-003130e249b3` exhausted transport retries after
  507 target seconds. Tracing identified navigation 66, discussion `t3_1wweg72`
  while processing feed comment `t1_19t76jxggip2d`; both retries then failed during
  required-feed preflight. No Reddit publication or checkpoint was written. A
  fresh diagnostic browser also returned `NS_ERROR_NET_EMPTY_RESPONSE` for that
  discussion, so a context restart alone is not established as the remedy.
  Source-availability investigation continues before changing recovery behavior.
- The fresh diagnostic browser also failed New Posts with the same transport
  error, then closed normally. Reddit's public status page reports operational
  service, which does not prove this account/network/browser path is available.
  Requested a regular Firefox/Vivaldi comparison from the developer. Recovery
  code remains unchanged; a full current-worktree automated suite is running
  while source availability is unresolved. Phase 11 remains open.
- Read-only storage verification after the failed run confirmed zero Reddit
  records, publications, target aliases or feed checkpoints despite 945 temporary
  items in the trace. The two successful Facebook publications, 146 records,
  one target alias and one post-feed tracking row remain intact. This is actual
  failed-run atomicity evidence, separate from controlled rollback tests.
- Current-worktree full regression suite passed: `python -m pytest -q -W error
  --tb=short`, **331 tests in 1005.11 seconds**. This includes the bodyless-feed,
  attachment-description and focused-continuation cases. No implementation changes
  occurred during the run. The result is quality evidence for this worktree;
  phase 11's live first/repeat/manual Reddit gate remains open. A single fresh
  availability check follows the extended pause in site requests.
- The fresh actual AUDRE headless browser check recovered: New Posts loaded
  authenticated, and the required comments listing contained 25 comments and its
  next-page link. The worker closed normally. No identity, pacing, retry or
  collection-limit changes were made; the cause of the earlier transport failure
  remains unproven. Resuming the ordinary isolated Reddit collection run.
- Recorded the phase-11 failure-evidence matrix and closed 11.6. It separates
  controlled fault injection from actual transport/readiness failures, unavailable
  source items, atomicity checks and unobserved live terminal states. This does
  not close Reddit's first/repeat/manual collection gates. Current run
  `09eab453-a392-41b8-9318-031073207ef2` has staged its New Posts pass and entered
  required comments collection.
- Run `09eab453-a392-41b8-9318-031073207ef2` exhausted retries after 331 target
  seconds. Navigation 44 failed while reading `t3_1y6milz` for comment
  `t1_19t9dj883csf7`; retries failed required-feed preflight. No Reddit publication
  occurred. Stopped further full-run attempts to investigate the recurring error.
- A narrow fresh-browser response observer identified **HTTP 429 with no
  Retry-After header** on New Posts. Firefox raised `NS_ERROR_NET_EMPTY_RESPONSE`
  for the empty response body, hiding the HTTP status from the navigation return.
  This establishes actual rate limiting for that probe, without proving that all
  earlier empty-response errors had the same status. Closed the worker and stopped
  Reddit requests. Correcting main-document status/timing preservation and testing
  empty 429/403/503 responses against a local HTTP server; no retry-policy or source
  limits are being changed. The prior 331-test suite predates this correction.
- Temporarily reopened 10.G for the navigation status correction. Runner,
  recovery and atomic tracking regressions passed (33 tests in 9.72 seconds);
  headless browser checks are still running. Type checking, developer-configured
  flake8 and Black checks passed for the changed implementation/test files.
- The six existing headless browser tests passed. The new empty-response test
  initially raced Firefox's pending error-page navigation when immediately
  opening its next fixture; status and retry-timing assertions had passed. After
  explicitly waiting for that error page to settle, all four empty-response
  variants passed (one headless test in 17.04 seconds). Empty 429/503 responses
  retain transient classification and supplied retry timing; empty 403 is hard;
  absent Retry-After remains absent. Integrated generated-plan browser verification
  is running. No further live Reddit requests have been made.
- Integrated generated-plan browser verification passed (one headless test in
  62.99 seconds). The child-frame/image HTTP-error isolation test passed in 13.68
  seconds after using response events rather than assuming Firefox fires a frame
  load callback for its internal error page. Together with the six existing
  browser tests, empty-response test and 33 runner/tracking tests, the focused
  correction checks pass. Type/lint/Black and whitespace checks passed. Reclosed
  10.G; the current full-suite rerun remains part of final verification.
- Live Reddit collection remains blocked by the observed rate limit. No browser
  worker or collection run remains active, and no additional Reddit request was
  made after the confirming 429 probe. Read-only storage checks still show only
  Facebook's 146 records, two publications and one tracking row. Reddit's first
  complete run, repeat run and developer review remain open; phase 12 and the
  general checklist's phase 25 have not been advanced.
- Current-worktree regression verification passed after the HTTP-status fix:
  `python -m pytest -q -W error --tb=short`: **333 passed in 1031.60 seconds**.
  `python -m basedpyright`: zero errors/warnings; `python -m flake8 --config
  /home/hunmonk/.flake8 src tests`: passed; `python -m black --check src tests`:
  all 146 files unchanged. The active environment still reports this repository
  as editable `audre 0.1.0`. No implementation changes occurred during this suite,
  and no Reddit requests were made while it ran. The browser investigation now
  records the actual 429 evidence separately from initial feed availability.
  Phase 11's Reddit first/repeat/manual gate remains open; these local checks
  neither establish source recovery nor advance dependent phase 12.
- After the source-request pause, a narrow actual-browser recheck at approximately
  23:42 UTC returned HTTP 200 for both New Posts and Recent Comments. The latter
  had positive login evidence, 25 listing comments and a next-page link. The
  worker closed normally. Resuming one complete normal collection with unchanged
  settings and the corrected HTTP diagnostics; this probe establishes current
  view access only, not sustained collection success.
- Run `baf95c7c-4869-4325-9abf-30bef0f0986b` failed with explicit HTTP 429 at
  navigation 42, followed by two HTTP 429 preflight retries; target time was 340
  seconds. No Reddit records, publications or tracking were committed. This
  establishes recurrence during sustained reads despite initially recovered
  feeds; another unchanged full run is not the next diagnostic step.
- Reopened 10.G and added 10.2a for shared pacing calibration under the general
  spec's section 6.3. Human-mode successful navigations now allow 10–20 seconds
  for page review. All source coverage settings, target deadlines, retry budgets
  and account profiles remain intact. This is a conservative calibration to test,
  not a claim about Reddit's unpublished rate limit or its cause. Local pacing
  and browser integration checks are next; live requests remain stopped. The
  333-test result predates this timing adjustment.
- Shared pacing/cancellation, real headless human-input/login and retrieval-runner
  checks passed (13 tests in 29.65 seconds); full type/lint/Black checks passed.
  Reclosed 10.2a/10.G. Live effectiveness of the calibration remains unverified.
- In response to the developer's progress question, read-only diagnostics show
  the last run completed its 50-post pass and reached comments offset 125 (the
  sixth 25-item page). The failure trace did not retain comment creation times;
  closed-browser disk-cache inspection could not recover that feed page. No
  date-based coverage percentage is claimed. The private trace now includes
  parsed comment creation time, fixed run boundary and cutoff in progress/failure
  output so subsequent runs can report approximate time-window coverage. That
  measure describes the source window, not remaining runtime or record count.
- The isolated profile temporarily selects Facebook only for a repeat run with
  calibrated shared human pacing while Reddit remains idle. Existing Facebook
  first/repeat/manual evidence is retained, and neither the developer's original
  configuration nor source coverage settings were changed. This run checks the
  pacing change against an actual source, not just local fixtures.
- **Developer direction:** restore 2–5 second page review; use a three-day
  historical backstop for both sites; make no further live Facebook run; rerun
  Reddit. Stopped the additional Facebook process (`00f559fb-0ed4-4b05-b953-e156f010e4a9`,
  session terminal exit 130) without a new publication. Its audit row still needs
  normal interrupted-run reconciliation. The two completed Facebook publications
  and 146 records are intact in isolated retrieval storage. The original MCP
  configuration points to the separate original database with 10 Facebook records;
  no database switch or data merge has occurred.
- Restored shared pacing and changed the settings default, both starter plans,
  both isolated live plans, specification and relevant configuration documentation
  to three days. The isolated profile selects Reddit only. Existing parent/thread
  context rules remain in force. The developer's accepted Facebook evidence uses
  its recorded seven-day settings; no additional three-day live Facebook run will
  be performed. Configuration/window/pacing checks passed (49 tests in 16.06
  seconds). Non-browser regression and local coupled-source fixture checks follow
  before the authorized Reddit rerun. The 333-test suite predates the backstop change.
- Three-day verification passed: 285 non-browser tests (48 deselected) in 88.87
  seconds; three headless coupled-source/generated-runner fixtures in 123.65
  seconds; full type/lint/Black checks passed. Started only the authorized Reddit
  live plan with the three-day backstop and original human pacing. Timestamp
  diagnostics now distinguish source-window position from remaining runtime.
- **Developer-authorized Facebook import:** rehearsed the main database upgrade
  and replacement on a private copy, then backed up and applied it to
  `.audre-dev/data/audre.sqlite3`. Replaced its 10 Facebook records with all 146
  verified source records (125 posts, 12 comments, nine replies). Preserved source
  timestamps, all observation provenance, parent/root links, aliases and verified
  tracking. Imported publication IDs are 5/6; new local record IDs are 33–178.
  All 22 Reddit record IDs, content, parent links and timestamps were preserved
  through the normal 0003→0006 schema migration. Account/grant/OAuth tables were
  unchanged by the import. Exact imported-value comparison, integrity/foreign-key
  checks and a complete record query passed. The source test database is intact.
- The private pre-import backup is
  `.audre-dev/retrieval-live/import-backups/backup-20261129T000631494391Z.sqlite3`
  (mode 0600). The import helper and rehearsal are ignored local artifacts;
  no source content or authentication material was added to tracked files.
  The developer independently granted Facebook to `mcp-review`; verification
  through `AuthorizedObservation` returned 146 Facebook matches and correct
  three-record ancestor context for reply 121. This verifies the same authorization
  and query layer used by MCP, not a new end-to-end ChatGPT request. No grant was
  changed by the assistant. Main collection-config reconciliation remains pending.
- The authorized three-day Reddit run `d4b5388d-3620-4e2c-af1c-2e3b6d09579d`
  failed after reaching feed comment `t1_19t9xorm913q9`, created
  `2026-11-27T16:20:48Z`. Its fixed window was `2026-11-26T00:03:31Z` through
  `2026-11-29T00:03:31Z`: approximately 44% of the time span had been traversed
  when navigation failed, not 44% of estimated runtime. Both retry preflights
  also failed. No partial Reddit records or tracking were published. Further
  live attempts are stopped; retain the developer's three-day backstop and
  original pacing. Current-worktree full regression is running locally before
  reporting the remaining sustained-access blocker. No further live Facebook
  request is authorized or planned.
- **Rate-limit recovery implementation:** global defaults and partial per-site
  overrides are available in `audre.toml`. Persistent site ownership/cooldown
  coordinates collection profiles sharing a state directory. The policy uses
  15/30/60-minute fallback cooldowns plus positive jitter, honors longer applicable
  server timing, observes Reddit quota exhaustion on successful responses, and
  retains escalation across restarts and isolated successful pages. Shared human
  review remains 2–5 seconds. Cooldown values are engineering defaults, not
  verified website quotas.
- Headless loopback tests verify empty 429 recovery, successful exhausted-quota
  headers, no background polling during cooldown, interrupted fetch/capture replay,
  cancellation with durable timing, and deadline suspension beginning at the
  observed 429 rather than after a browser timeout. Four focused headless recovery
  tests passed in 83.63 seconds. The coupled Reddit fixture preserves completed
  roots, unread comments and the saved cursor through repeated throttling.
- The generated-plan integration test passed in 80.40 seconds with ordinary
  attempts limited to one and two injected Reddit 429 responses. It verifies
  complete atomic publication, repeat deduplication, source hierarchy, scoped
  cooldown diagnostics and MCP authorization. Fake-clock policy tests cover
  including restart/ownership, cancellation, inherited settings, malformed headers,
  sustained recovery and representable long server dates. Type/lint checks pass.
- A broad regression run passed 291 non-browser tests (51 deselected) in 88.59
  seconds. Full regression output is being retained privately at
  `.audre-dev/retrieval-live/rate-limit-regression.log`; 10.G remains open until
  that run is checked. No result is claimed for the earlier test session whose
  process handle was unavailable after context restoration.
- The next authorized live run remains Reddit-only, with a three-day backstop,
  original human pacing and a 3,600-second active target budget. Cooldown time
  is excluded separately. No live retry is allowed before
  `2026-11-29T01:09:00Z`, and none will
  start before the recovery verification gate is complete. Facebook will not be
  run again.
- Current pacing/configuration verification passed after restoring the original
  operating parameters: 26 policy/configuration/initialization tests, four
  headless cooldown/runner checks in 144.38 seconds, and type/lint/Black checks.
  Long offline waits dispatch local driver events without requesting source
  data; ten focused policy/browser tests passed in 70.04 seconds. A site pause
  also covers target clocks created after throttling was observed (33 traversal,
  attempt and runner checks passed in 4.01 seconds).
- Automatic login recovery keeps credential submission single-shot. An
  interrupted submission resumes a fresh GET verification after cooldown. The
  headless fixture passed with exactly one credential POST and verified session
  recovery (21.55 seconds); the existing human-input/headless-restart test also
  passed. The initial fixture assertion undercounted the normal login-page GET;
  its expected request count was corrected without changing runtime behavior.
  Runner/authentication controls passed 27 tests in 10.84 seconds. The broad
  regression was started before these focused refinements; retain its result
  alongside the current focused evidence, and perform final full regression at
  the acceptance gate.
- Broad regression completed with **343 passed in 1177.10 seconds**, using
  `-W error`. The later focused refinements are covered by the results above;
  final full regression remains required in phase 12. Type/lint/Black and diff
  whitespace checks pass. Reclosed 10.G. The authorized Reddit-only live run may
  now proceed after the verified one-hour source quiet period; retain the
  original pacing and 3,600-second active budget.
- Live Reddit run `8791a274-19fa-49f3-9006-5a3cf26a476e` started at
  `2026-11-29T01:13:57Z`, after the source quiet period. Its first actual HTTP
  429 reported quota used 600, remaining zero and reset after 43 seconds.
  In-flight responses coalesced into one cooldown, ending no earlier than
  `2026-11-29T01:35:16.372606Z`. The same process remains active; its last
  completed progress marker retained 567 temporary items after 30 context
  fetches and reached comments dated `2026-11-27T20:18:44Z` (approximately
  40% of the fixed three-day time span). These are unpublished intermediate
  results, not a completed collection or an estimate of remaining runtime.
  Live sustained recovery and publication remain unverified.
- Current non-browser regression passed **293 tests, 53 deselected, in 80.27
  seconds**, with `-W error`. The log is retained privately at
  `.audre-dev/retrieval-live/cooldown-current-nonbrowser.log`.
- The same live Reddit attempt resumed at `2026-11-29T01:35:16Z` after
  957.24 excluded cooldown seconds, with no observed source traffic during the
  wait. New HTTP 200 responses reported replenished quota. Its next completed
  marker advanced to 40 context fetches and 697 temporary items at comment time
  `2026-11-27T08:48:57Z`, with the original window unchanged. The database still
  contains one attempt and no publication for this run. This verifies actual
  in-process recovery and retained progress; complete coverage, publication and
  subsequent-run behavior remain open.
- **11.2 complete:** run `8791a274-19fa-49f3-9006-5a3cf26a476e` exited successfully
  and committed isolated publication 3 at `2026-11-29T01:38:54Z`: 1,086 inserted,
  comprising 59 posts, 592 comments and 435 replies. Both mandatory feeds reached
  the fixed `2026-11-26T01:13:57Z` cutoff (21 post-feed items and 321 comment-feed
  items). The target recorded 58 context fetches, 12 expansion actions, 14 feed
  batches, 340 duplicates and 528.41 active seconds. One 957.24-second cooldown
  was excluded without creating a second attempt or resetting the source window.
  Both feed checkpoints reference publication 3 and the same run boundary.
- The paginated query/hierarchy audit passed for all 1,086 records, including
  identity uniqueness, parent/root scope and cycle checks; SQLite integrity and
  foreign keys passed. Eleven unavailable ancestors retain explicit evidence.
  The private static report is `.audre-dev/retrieval-live/reddit-first-review.html`.
  Requested developer review of representative content, nested reply 1025, and
  comment 674 under old root 147 (posted in 2023). Manual acceptance remains open.
  No Reddit records were imported into the main development database.
- **11.4 complete:** the developer reviewed the Reddit first-run report and
  confirmed that content and hierarchy look correct, including the requested
  nested-reply and old-root cases. Facebook's prior developer acceptance remains
  intact. No additional Facebook run is authorized.
- Reddit repeat run `e19989b1-8754-4e38-9a40-3eed19b0fac4` committed publication 4
  (two inserted, 52 updated, 82 unchanged). Identity, ancestry, integrity and
  checkpoint audits passed, but payload comparison found three title-only feed
  cards overwrote complete post text. Fourteen comment updates were layout
  whitespace differences; 48 source URLs differed by view-specific paths.
  The repeat gate remains open while these defects are corrected and verified.
  The accepted first report and private pre-repeat database snapshot are retained.
- The developer authorized replacing Reddit data in the main development
  database with the verified test-run data as the final task. Added 12.6; no
  Reddit import has been performed yet.
- Repeat-extraction corrections now fetch complete discussion text for bodyless
  feed cards, use rendered text consistently across both Reddit layouts, and
  publish stable identity-based URLs. The affected data/feed/discussion/retrieval
  and generated-plan suite passed **31 tests in 490.00 seconds**, with `-W error`.
  Type checking, developer-configured lint and Black checks pass. The initial
  new body-omission fixture needed corrected route discrimination and visible
  custom-element styling; the complete corrected batch passed. Live verification
  of the corrected repeat remains next.
- Corrected live run `8f78e99d-ef66-47c4-b244-37d094b22e77` succeeded (two
  inserted, 135 updated). The three affected post bodies match the accepted
  first-run text after ignoring formatting whitespace; all 1,086 original
  identities and immediate-parent/root links are preserved. Both feeds reached
  their independent overlap cutoffs, with 92.55 active seconds and five context
  reads. The private corrected report passed its full hierarchy audit. Saved
  `.audre-dev/retrieval-live/reddit-corrected-baseline.sqlite3` for the subsequent
  stability comparison; the update count includes the corrected text/URL
  representation, so it does not alone establish stable repeat behavior.
- **11.5/11.5a/11.G complete:** stability run
  `5ddc0b8d-a33d-42a5-a05d-c51a331becf3` committed isolated publication 6 with zero
  inserted, one updated and 136 unchanged. Comparison against the corrected
  baseline verified identical payloads, source URLs, identities and immediate
  parent/root links across all stored records. The sole update refreshed the
  explicit deleted-parent verification timestamp on record 213; publication
  versions this relationship evidence as metadata. Both feed checkpoints retained
  their newest source timestamps and atomically advanced their completed-run
  boundary. The repeat report's full ancestor audit, SQLite integrity and foreign
  keys passed. Reddit now contains 1,090 records. Existing Facebook first/repeat
  evidence and both developer content reviews complete phase 11. No further live
  collection is needed for this gate; phase 12 remains open.
- Phase 12 documentation now describes coupled passes, independent feed tracking,
  three-day defaults, complete current text, explicit unavailable ancestry and
  stable repeat observations. Updated collection/run/storage/query/configuration
  and pipeline docs, README, general-spec relationships and current browser
  evidence. Historical checkpoint evidence is clearly separated from current
  operating instructions. General implementation checklist phase 25 remains paused.
- Backed up the four main development plan/entity files to
  `.audre-dev/retrieval-live/config-backup-20261129`, retained both target selections,
  and reconciled only their retrieval settings and starter schema contracts.
  `audre validate default --config-dir .audre-dev/config --non-interactive` passed.
  Browser profiles, pacing, account configuration and database selection were
  preserved. Validation did not perform source collection.
- Built the wheel with `python -m pip wheel --no-deps --wheel-dir
  .audre-dev/retrieval-live/package-check .`. Its 17 template/migration/OAuth
  resource files match the source, including the three-day/24-hour/3600-second
  defaults and Facebook's 25-discussion activity sample. The primary editable
  environment has no Hatchling backend; standard isolated build dependencies
  supplied that backend without replacing the primary environment.
- Final full regression is active in
  `.audre-dev/retrieval-live/final-retrieval-regression-20261129.log`. It reported
  a failure in the early browser batch; the candidate login-cooldown test passed
  individually (17.60 seconds). The full failure traceback and remaining results
  must be reviewed before closing quality gates or applying the Reddit import.
  A private Reddit import helper is prepared and passes type/lint/format checks;
  neither its rehearsal nor main-database replacement has been run.
- The built wheel was extracted into an isolated artifact directory and imported
  ahead of the editable source, using the primary interpreter's dependencies.
  Its CLI initialized all seven configuration files and a valid SQLite database
  at migration `0006`; integrity passed. Template/migration/OAuth resources match
  source bytes. Existing-data preservation is supported by migration fixtures,
  the verified Facebook import and unchanged Reddit first/repeat identity audits.
  Task 12.3 is complete for this build; rebuild if resolving the suite failure
  changes packaged runtime code.
- Current full basedpyright reports zero errors/warnings; developer-configured
  flake8 and Black checks pass (151 source/test files). Tracked changes exclude
  private development artifacts; private-key/API-key pattern inspection and both
  staged/unstaged whitespace checks passed. No staging or committing occurred.

- The first final suite finished with **348 passed, one failed in 1179.09
  seconds**. The failure exposed a Firefox navigation race: a throttled form
  POST could commit after recovery began its session-verification GET. Recovery
  now settles the specific interrupted document navigation before reopening
  traffic; an offline-aborted navigation is stopped. Credential submissions are
  never replayed. The four headless traffic/recovery tests passed in 82.76
  seconds, and deterministic late-commit/aborted-navigation cases both passed.
  Full basedpyright, developer-configured flake8 and Black verification pass.
- A complete `pytest -q -W error --tb=short` rerun is active in
  `.audre-dev/retrieval-live/final-retrieval-regression-fixed-20261129.log`.
  No additional live Facebook or Reddit requests were made for this fix.
- Rebuilt the final wheel in `.audre-dev/retrieval-live/package-check-final`.
  All **119 packaged source/resource files** match the working tree. Imported
  the extracted wheel ahead of editable source and initialized seven config
  files and a migration-0006 database; integrity passed. SHA-256:
  `8f7ad074717cc0400cbad206d56838c63b056f6f231b8238501e6b1318c8f787`.

- Final diff review covers the retrieval changes and the navigation recovery
  correction, with unrelated existing MCP work preserved. Both staged and
  unstaged whitespace checks pass. The 110 changed tracked paths contain no
  private `.audre-dev` artifacts or detected private-key/provider-key patterns.
  Source content, profiles, credentials, test databases and backups remain local.
  No files were staged or committed by this work. Task 12.5 is complete.
- Read-only import preflight verified source and destination SQLite integrity
  and foreign keys. The source has **1,090 Reddit records: 59 posts, 595 comments
  and 436 replies**. The main development database still has **22 Reddit and
  146 Facebook records**. The import helper now also verifies the existing
  `mcp-review` account's complete Reddit hierarchy through the MCP authorization
  facade and confirms its 146 Facebook records remain accessible. Rehearsal and
  application remain queued after the final suite; no main data was changed.

- **12.2/12.4 complete:** `pytest -q -W error --tb=short` finished with
  **351 passed in 1191.81 seconds (19:51)**. The complete current suite has no
  warnings or failures. Full basedpyright reports zero errors/warnings;
  `flake8 --config /home/hunmonk/.flake8 src tests` and `black --check src tests`
  pass. Final package smoke, source/resource matching and diff review pass.
  Every A1–A12 row now has concrete controlled, live and/or developer-reviewed
  evidence appropriate to that criterion. Only the final authorized Reddit
  data handoff and overall completion gate remain.

- **12.6 complete:** rehearsed the final Reddit replacement on a private SQLite
  copy, then applied it to `.audre-dev/data/audre.sqlite3` after retaining
  `.audre-dev/retrieval-live/reddit-import-backups/backup-20261129T024545044878Z.sqlite3`
  (mode `0600`). Replaced 22 Reddit records with all **1,090 verified records**
  from the first/corrected/stability test runs. Local record IDs are **179–1268**;
  four source publications map to main publications **7–10**. All **1,496**
  publication observations, source identities, values, immediate-parent/root
  links, aliases and both feed checkpoints match after local-ID remapping.
- Rehearsal and application each verified exact Facebook record/provenance
  preservation (**146 records**) and unchanged users, grants, OAuth clients,
  codes, tokens and service secrets. Complete paginated production queries and
  the existing `mcp-review` account's authorized MCP observation facade returned
  all Reddit records with valid ancestry and retained Facebook access. These
  are local service-layer checks, not a new ChatGPT/OAuth interaction.
- Independent post-import checks verified both main database and backup
  counts, SQLite integrity and foreign keys. Reddit posts retain newest time
  `2026-11-29T00:54:45.957Z`; comments retain `2026-11-29T01:47:33Z`; both
  checkpoints reference publication 10 and completed-run boundary
  `2026-11-29T01:57:24Z`. The source test database and rehearsal copy remain intact.
- **12.G complete:** all enhancement tasks and A1–A12 acceptance gates are
  satisfied. Required live evidence, controlled tests and developer reviews are
  distinguished above. No further live Facebook/Reddit collection was performed
  during final verification or import. General implementation-checklist phase
  25 remains unadvanced. No staging or committing was performed.
