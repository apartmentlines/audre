# AUDRE implementation checklist

This is the ordered execution plan for
[implementation-spec.md](implementation-spec.md). The spec
defines required behavior; this document defines implementation order and
verification. The [README](README.md) defines the developer-facing walkthrough.

## Execution and tracking rules

1. **Follow phases 01–25 in order.** Their order places prerequisites before
   their consumers. The dependency notes identify the main inputs to each phase;
   they do not authorize skipping earlier gates.
2. Use the `update_plan` **tool** for phase-level tracking. It is not a Python
   skill or a substitute for this file. If unavailable, disclose that limitation
   and track the same statuses here; never claim to have called a missing tool.
3. Treat task IDs as stable references. Mark `[x]` only after the described work
   and its relevant verification pass. A phase remains in progress until its
   gate passes. Record commands/results, relevant file paths, and remaining
   limitations in the evidence log at the end. Never record secrets.
4. A later discovery may require correcting an earlier phase. Reopen affected
   tasks, fix the prerequisite, and rerun affected verification before proceeding.
   Do not silently work around a broken foundation or weaken a test to pass.
5. Implement real library behavior before connecting its CLI or MCP adapter.
   Intermediate phases intentionally expose only completed commands; the final
   package must contain no production placeholder that reports fake success.
6. Add meaningful pytest tests with each behavioral subsystem. Use isolated
   configuration/database/browser directories, injectable clocks and model
   transports, and controlled failures. Exercise real database/process/browser
   boundaries when the behavior depends on them. Do not repeatedly rerun
   unrelated suites without a change or failure that justifies it.
7. Follow the [Python coding skill](/home/hunmonk/.agents/skills/python-coding/SKILL.md)
   and its [rules](/home/hunmonk/.agents/skills/python-coding/references/python.md).
   Python 3.14 is this project's minimum. Include class-based core functionality,
   typing, docstrings, argparse, `--debug`, logging, pathlib, and pytest as required
   by those rules. Keep plan/browser code synchronous.
8. Preserve the user's staged and unstaged work. Do not commit, publish, choose
   a production database, or configure external hosting unless authorized.
9. The three developer checkpoints are **14, 21, and 24**. Request only missing
   actions or evidence; an already verified result need not be repeated without
   a relevant change. Do not introduce approval requests after every coding task.
   If a checkpoint needs new input, stop dependent implementation until it arrives.
10. A developer may explicitly change scope or defer a check. Record that decision
    and its effect on acceptance; a waived or unavailable check is not a passed
    check. Ordinary implementation difficulty is not a reason to skip a task.

## 01. Establish the implementation baseline

**Inputs:** spec sections 1–2 and 14–15; README; repository instructions.

- [x] **01.1** Read the entire current spec, README, checklist, applicable
  `AGENTS.md` files, and Python skill. Note any user changes made since this plan.
- [x] **01.2** Inspect repository state and existing code. Preserve unrelated
  edits and reuse compliant implementations instead of recreating them.
- [x] **01.3** Initialize `update_plan` with these phases and phase 01 in progress.
- [x] **01.4** Verify Python 3.14 availability and inspect the available lint,
  type-check, formatting, test, and browser tools.
- [x] **01.5** Check official documentation/release metadata for compatible
  Camoufox, Playwright integration, Pydantic AI direct APIs, cmd2, SQLAlchemy,
  Alembic, and Authlib. Select the HTTP/MCP integration and any small supporting
  libraries without substituting a different agreed architecture. Exclude LiteLLM.
- [x] **01.6** Record chosen versions and concrete compatibility concerns. Keep
  production database, hosting, real targets, and business-specific plans deferred.
- [x] **01.G** Gate: the implementer has the required instructions and a feasible
  dependency set; unresolved incompatibilities are reported before dependent work.

## 02. Create the package and test foundation

**Depends on:** 01. **Spec:** 2, 4.3, 14.

- [x] **02.1** Create editable-install package metadata with Python >=3.14 and an
  `audre` console entry point. Include appropriate runtime/development dependencies.
- [x] **02.2** Establish package boundaries for config, domain contracts, storage,
  browser/sites, plans, models, users, diagnostics, CLI, and MCP. Avoid business
  logic in entry points or transport handlers.
- [x] **02.3** Establish pytest fixtures for temporary directories/databases,
  deterministic time/randomness, and simulated external failures.
- [x] **02.4** Set up the required logging/debug and quality-check conventions,
  with errors producing meaningful exit statuses rather than silent failures.
- [x] **02.5** Verify editable installation and imports on Python 3.14. Do not
  imply application commands work before their later implementation phases.
- [x] **02.G** Gate: the package installs and its foundational checks pass in an
  isolated development environment.

## 03. Define shared contracts, registries, and outcomes

**Depends on:** 02. **Spec:** 3, 5.1, 5.5, 8, 11.

- [x] **03.1** Define typed/Pydantic contracts for profiles, entities, plans,
  steps, records, profile runs, plan attempts, events, and model requests/results.
- [x] **03.2** Distinguish profile-run IDs from plan-attempt IDs. Define terminal,
  retrying, awaiting-login, deferred, and interrupted outcomes without durable
  resume/checkpoint semantics.
- [x] **03.3** Define site, step, and provider interfaces and explicit registries.
  Reject duplicate/unknown registrations. Do not implement directory scanning or
  installable plugin discovery.
- [x] **03.4** Define normalized error categories: configuration, transient,
  exhausted retries, hard failure, authentication warning, and cancellation.
- [x] **03.5** Define step context boundaries for configuration, temporary data,
  diagnostics, model selection, and browser operations owned by the current worker.
- [x] **03.6** Define model/tool contracts owned by AUDRE, including structured
  output, tool requests/results, capabilities, usage, and normalized errors.
- [x] **03.G** Gate: contract validation and registry tests reject invalid inputs
  and preserve the distinction between warnings, failures, and successful results.

## 04. Implement configuration, paths, and credential resolution

**Depends on:** 03. **Spec:** 4.1–4.2, 6.1, 8.

- [x] **04.1** Implement application/profile/plan TOML loading with `tomllib` and
  Pydantic. Preserve documented key names and source-file/field error context.
- [x] **04.2** Implement platformdirs/XDG config, data, state, and cache roots;
  ignore invalid relative XDG paths and respect native platform defaults.
- [x] **04.3** Implement configuration bootstrap and CLI directory overrides.
  Save absolute paths; enforce CLI > saved paths > platform defaults. Do not create
  hidden global setup pointers or silently move data.
- [x] **04.4** Resolve profile, plan, and entity names by convention under the
  selected config root. Reject path traversal, missing references, and conflicting
  identities; keep resolution independent of the working directory.
- [x] **04.5** Implement per-command `.env` selection and environment precedence.
  Missing default files are optional; explicit missing/unreadable files fail.
  Prevent file-loaded values leaking between commands in one shell process.
- [x] **04.6** Document fixed site/provider credential variable names for the
  later `.env.example`. Do not add profile-to-variable mappings or store secrets
  in TOML. Resolve optional credentials only where needed.
- [x] **04.7** Implement defaults and per-command/per-step overrides: sequential,
  human-paced, headless; unset global provider/model; per-step model selection
  available to both step kinds. Do not persist runtime overrides.
- [x] **04.G** Gate: tests cover default/custom directories, precedence, shell
  isolation, independent setups, missing optional configuration, and invalid names.

## 05. Implement entity metadata and validation

**Depends on:** 03–04. **Spec:** 3.2, 7.2–7.5.

- [x] **05.1** Implement named entity definitions containing payload schema or
  schema reference, field meanings, identity rules, mappings, and tracking policy.
- [x] **05.2** Implement optional single-parent metadata inheritance with the
  agreed merge/replacement rules. Reject missing parents and cycles; choose and
  document explicit clearing syntax without confusing TOML omission with null.
- [x] **05.3** Preserve entity-specific identity namespaces despite inheritance.
  Keep record-parent links separate from entity-parent metadata.
- [x] **05.4** Implement identity extraction through metadata/registered rules.
  Include target/type scope when a source's IDs are not unique across the entity.
- [x] **05.5** Implement creation versus partial-update validation. Preserve
  omitted fields and distinguish explicit allowed null/empty values from omission.
- [x] **05.6** Define schema-version interpretation and once-per-entity field
  descriptions for later query responses; never duplicate definitions per record.
- [x] **05.G** Gate: inheritance, identity, creation/update, and schema tests pass
  for at least two differently shaped entities without website-specific tables.

## 06. Implement persistent storage and migrations

**Depends on:** 03–05. **Spec:** 3.3–3.4, 7, 9.3, 10.

- [x] **06.1** Design portable SQLAlchemy models for generic records, revisions,
  entity identity/schema references, run/attempt history, events/artifacts, users,
  grants, and authentication persistence needed by the selected integration.
- [x] **06.2** Include the spec's logical record fields, entity-scoped uniqueness,
  parent constraints, indexes, and separate source/retrieval/publication times.
  Profiles appear only as execution provenance, never as record ownership.
- [x] **06.3** Implement engine/session/transaction factories with explicit owner
  boundaries. Derive default SQLite location from the resolved data directory;
  honor an explicit database URL without pretending it migrates existing data.
- [x] **06.4** Create Alembic migrations and package their resources. Require
  schema updates through migrations, including subsequent schema refinements.
- [x] **06.5** Define diagnostic retention relationships so removing old audit
  rows cannot delete collected data or destroy necessary record provenance.
- [x] **06.G** Gate: clean-database creation and upgrade tests pass on SQLite,
  constraints are enforced, and backend-specific behavior is isolated. Production
  dialect verification remains conditional on the later database selection.

## 07. Implement durable events and secret-safe logging

**Depends on:** 03, 06. **Spec:** 5.5, 10.

- [x] **07.1** Implement independent audit/event writes with run, attempt, step,
  site, entity, and profile provenance where applicable.
- [x] **07.2** Implement retry metadata, warning/error separation, status
  transitions, artifact references, and available/expired evidence indicators.
- [x] **07.3** Implement redaction before logs/evidence are persisted or exported.
  Exclude passwords, cookies, tokens, and sensitive credential configuration.
- [x] **07.4** Define capture controls and artifact storage under managed state
  paths; do not capture sensitive login content indiscriminately.
- [x] **07.5** Keep original failure/warning events after recovery and keep audit
  commits independent of later record-publication rollback.
- [x] **07.G** Gate: injected secrets are absent from persisted diagnostics, and
  recovery/rollback tests retain accurate historical events.

## 08. Implement initialization and the basic shell entry point

**Depends on:** 02, 04–07. **Spec:** 4.2–4.3; README installation/configuration.

- [x] **08.1** Implement the library initializer: private directories, resolved
  path settings, SQLite migrations, and safe handling of an existing setup.
- [x] **08.2** Generate `audre.toml`, `.env.example`, the two generic entity files,
  two collection-plan files, and `profiles/default.toml` with the exact agreed
  names. Include complete declarative templates; their runtime steps are wired
  in phases 15–19, not replaced with fake successful execution.
- [x] **08.3** Generate empty target lists, unset model defaults, unset public
  URL, and documented settings/credentials. No users, passwords, real business
  targets, or collection jobs are created by initialization.
- [x] **08.4** Build the common cmd2/argparse command infrastructure and wire
  `audre`, `help`, `exit`, and `audre init` to real library operations. Include
  common path/env/debug options; later phases add commands to this same interface.
- [x] **08.5** Implement human and machine output conventions, noninteractive
  prompt handling, and documented exit outcomes for the command framework.
- [x] **08.G** Gate: editable install → init → shell works; generated files parse;
  repeated init preserves edited files/data; overrides resolve consistently.
  Full collection-template executability is verified in phases 19–20.

## 09. Implement locks and atomic entity publication

**Depends on:** 05–07. **Spec:** 5.3–5.4, 7.4–7.5.

- [x] **09.1** Implement immediate-decline profile-run ownership and exclusive
  browser-storage ownership based on resolved resources, not display names alone.
- [x] **09.2** Implement entity write ownership shared across profiles/processes;
  acquire multiple entities in a consistent order. Handle process death safely.
- [x] **09.3** Implement whole-plan publication in a short transaction, including
  identities, records, tracking, revisions, and timestamps.
- [x] **09.4** Reconcile against current committed data after obtaining ownership.
  Implement skip/update/version, no-op recollection, and omission-preserving merges.
- [x] **09.5** Insert parents before children, accept already-published parents,
  and reject cross-entity links, missing parents, cycles, and self-links.
- [x] **09.6** Keep temporary collection material outside published data. Support
  discard/crash cleanup without checkpoints or cross-process resume.
- [x] **09.G** Gate: real concurrent-process and rollback tests prove exclusivity,
  immediate profile rejection, stale-lock recovery, no partial visibility, and
  preservation of another plan's prior successful commit.

## 10. Implement record and diagnostic query services

**Depends on:** 05–09. **Spec:** 7.2–7.3, 9.2, 10.

- [x] **10.1** Implement record-ID/entity/provenance/time filters with explicit
  source-posted, first-published, and content-changed meanings.
- [x] **10.2** Define UTC handling and stable ordering, including ties and unknown
  source dates. Implement cursors with a documented consistency strategy under
  concurrent publication; do not use naive timestamp-only pagination.
- [x] **10.3** Implement new-only and new-in-context queries. Add complete same-entity
  ancestor chains, label context versus matches, and deduplicate each response.
- [x] **10.4** Paginate matches without silently truncating ancestors; preserve
  match cursors when context predates the cutoff. Define bounded response handling.
- [x] **10.5** Return complete JSON values and field definitions once per relevant
  entity/schema. Do not introduce arbitrary JSON-payload query requirements.
- [x] **10.6** Implement event/status querying with run/entity/severity/time
  filters and incremental event IDs/cursors, ready for CLI and authorized MCP use.
- [x] **10.G** Gate: hierarchy, late-discovery, equal-timestamp, concurrent-insert,
  revision, and multi-page tests prove query correctness without client read-state.

## 11. Implement user accounts and entity authorization

**Depends on:** 05–07, 10. **Spec:** 3.4, 4.4, 9.3.

- [x] **11.1** Implement user create/list/password-change/delete library operations
  with established password hashing and stable user identities.
- [x] **11.2** Implement grant/revoke operations, initially no grants, and entity
  resolution before collection has created any records. Preserve data on deletion.
- [x] **11.3** Implement authorization over records, schemas, ancestors, events,
  counts, and summaries. Profile provenance never confers access.
- [x] **11.4** Filter/redact mixed-entity diagnostics and keep unscoped operational
  events local. Do not invent implicit access to all entities for authenticated users.
- [x] **11.5** Implement credential/token revocation state so password changes,
  deletion, and permission removal take effect on subsequent protected requests.
- [x] **11.G** Gate: two-user/two-entity tests prove isolation, denial, grant/revoke,
  pre-collection grants, and preservation of records/audit history on user deletion.

## 12. Implement browser ownership, sessions, and pacing

**Depends on:** 04, 07, 09. **Spec:** 5.2–5.3, 6.

Developer direction (2026-11-27): all automated browser tests must run headless.
The initial visible-handoff test passed before this direction. Future visible
login/handoff checks are manual; headless tests must not be reported as visible
integration evidence.

- [x] **12.1** Implement synchronous Camoufox lifecycle and persistent contexts
  using the resolved profile/site directory. Enforce one owner for each directory
  and thread ownership of browser objects.
- [x] **12.2** Implement headless default and visible mode; test the selected
  release's close/relaunch handoff instead of assuming a live visibility toggle.
- [x] **12.3** Implement the shared human/fast pacing policy with interruptible
  delays and variation, mouse/scroll/typing behavior, and logged wait reasons.
- [x] **12.4** Reuse released Camoufox humanization capabilities where supported;
  avoid duplicate delays. Fast mode retains readiness and retry waits.
- [x] **12.5** Implement the login-assistance interface for site modules: detect
  authentication, attempt supported credentials, request interactive assistance,
  verify completion, and persist sessions. Leave site-specific checks to phase 13.
- [x] **12.6** Keep network configuration separate from plans and preserve normal
  host networking by default, without adding a required proxy service.
- [x] **12.G** Gate: controlled local-page tests exercise real browser persistence,
  thread/storage ownership, visibility handoff, and pacing with no live account needed.

## 13. Implement both site login flows and the login command

**Depends on:** 03–04, 08, 12. **Spec:** 3.1, 4.2, 6.1–6.2.

- [x] **13.1** Register `facebook` and `reddit` modules with the common site
  interface. Implement their login navigation and authenticated-state checks.
- [x] **13.2** Implement supported optional username/password flows using fixed
  documented variables; distinguish rejected credentials and human challenges
  from successful login without repeatedly submitting bad credentials.
- [x] **13.3** Implement visible manual login and session verification for both
  modules. Do not require configured collection targets simply to log in.
- [x] **13.4** Wire `audre login <profile> <site>` and its shell equivalent to
  the real service. Reject conflicting browser ownership and unattended human login.
- [x] **13.5** Update generated credential documentation and test authentication
  warnings/redaction with fixtures. Extraction is implemented in phases 15–16.
- [x] **13.G** Gate: both real login commands are ready for the developer to use;
  fixture tests pass, and no live session is assumed to exist yet.

## 14. Developer checkpoint A: verify login and save sessions

**STOP point. Depends on:** 13. **Why now:** extraction must be built against
accessible authenticated pages and proven session reuse, not guessed login state.

Completed result: both sites passed fresh standalone login and headless
verification, with a corrected nested account-control selector for Facebook.
Standalone is now the sole manual login path and temporary diagnostics have been
removed. All 104 tests pass headlessly. After both development profiles were
cleared, the developer completed both final fresh logins successfully. Audit
events confirm command success after reset, and independent headless reopens
of both actual saved profiles authenticated successfully. The developer supplied
both test targets and explicitly authorized a small diagnostic read. One headless
page read per target verified authentication, the expected target location, and
visible post structure without login or access-denied screens. Sanitized results
are recorded in the audit history and docs/developer-checkpoint-a.md. Checkpoint
14 is complete; implementation is at developer checkpoint 21.

- [x] **14.1** Prepare an isolated development profile/configuration and the exact
  commands for its paths. Confirm browser installation and graphical access work.
- [x] **14.2** Ask the developer to run `audre login default facebook` and
  `audre login default reddit` with any required `--config-dir`/`--env-file` flags,
  complete login/challenges privately, and leave the verified sessions saved.
  Completed: developer confirmed both final fresh logins; audit events and
  independent headless reopens verified both saved sessions. No further login
  action is needed from the developer.
- [x] **14.3** Ask for one suitable accessible test group and subreddit, or reuse
  already supplied targets. Obtain permission for a small diagnostic read of them;
  do not ask the developer to paste passwords or session cookies into chat.
  Completed: the developer supplied r/PropertyManagement and Facebook group
  9111508275567242, with explicit permission for a small diagnostic read of each.
- [x] **14.4** Reopen each saved session after browser restart, including the
  intended headless path, and verify authentication and target access remain valid.
  Completed: both target pages remained authenticated after headless restart.
  Reddit exposed three post elements; Facebook exposed a feed and three article
  elements. Neither target presented a password form or an unavailable message.
- [x] **14.5** Record sanitized results and any required site-specific corrections.
  Fix failed login/persistence behavior before proceeding to extraction.
  Completed: login evidence and corrections are recorded in the audit history
  and docs/developer-checkpoint-a.md; both final fresh-login checks passed.
- [x] **14.G** Gate: both required site sessions and test targets are verified.
  If the developer cannot complete a needed action, leave this checkpoint open
  and state exactly what is missing; do not infer success from the prompt closing.

## 15. Implement Facebook groups extraction

**Depends on:** 05, 09–10, 12–14. **Spec:** 3.1, 7, 12.

- [x] **15.1** Inspect the authorized test group with the saved session. Determine
  stable identities, parent relationships, timestamps, and available content fields.
- [x] **15.2** Implement bounded navigation and extraction through the shared
  browser/pacing interface; handle incremental loading without uncontrolled loops.
- [x] **15.3** Normalize posts/comments/replies into the generic record contract,
  preserving source identities and parents before children.
- [x] **15.4** Define/document generic first-run bounds, timestamp overlap/ties,
  new replies on older posts, and limitations imposed by the accessible interface.
  Do not equate a UI feed's newest timestamp with proof of complete coverage.
- [x] **15.5** Add fixture-based contract tests and a small authorized live read.
  Keep collection temporary; repository publication remains the runner's responsibility.
- [x] **15.G** Gate: the module returns valid, correctly nested records from the
  accessible test group and reports failures/coverage limits accurately.

## 16. Implement Reddit subreddits extraction

**Depends on:** 05, 09–10, 12–15. **Spec:** 3.1, 7, 12.

- [x] **16.1** Inspect the authorized subreddit and determine identities, source
  dates, parent links, and field mappings for posts and nested comments.
- [x] **16.2** Implement bounded navigation, pagination, and expandable comments
  through the same browser and pacing interfaces used by Facebook.
- [x] **16.3** Normalize records without a Reddit-specific table hierarchy. Apply
  explicit target/identity scope and parent-before-child ordering.
- [x] **16.4** Define/document generic first-run and incremental collection bounds,
  late-discovered comments, timestamp ties, and accessible-content limitations.
- [x] **16.5** Add fixture-based tests and a small authorized live read. Reuse
  common infrastructure without forcing identical site navigation behavior.
- [x] **16.G** Gate: both site modules satisfy the same contracts and have verified
  examples; neither requires business-specific names or targets in source code.

## 17. Implement shared model execution and provider adapters

**Depends on:** 03–04, 07. **Spec:** 8.

- [x] **17.1** Implement AUDRE's synchronous adapter boundary over Pydantic AI's
  direct model/provider interface. Keep framework types/imports inside the backend.
- [x] **17.2** Register `openai`, `anthropic`, `google`, and `openrouter`; wire their
  documented credentials and selected-release SDK/backend configuration.
- [x] **17.3** Implement global provider/model selection and per-step overrides,
  available capabilities, structured results, usage, and normalized errors.
- [x] **17.4** Handle unsupported capabilities and invalid selections explicitly;
  do not silently fall back to a different provider/model.
- [x] **17.5** Establish retry ownership so SDK and runner retries do not multiply.
  Keep credentials and framework conversation state out of persistent plan state.
- [x] **17.6** Run a shared adapter contract suite against all four provider
  translations, including tool requests, invalid structured responses, and failures.
- [x] **17.G** Gate: callers depend only on AUDRE contracts, all four adapters pass
  contract tests, and unused providers require no credentials. No direct model CLI
  or second production backend is added.

## 18. Implement steps, conditions, bounded loops, and AI tool execution

**Depends on:** 03–05, 12, 15–17. **Spec:** 5.1, 8, 11.

- [x] **18.1** Implement registered Python step execution with validated inputs,
  outputs, and the shared execution context, including effective model selection.
- [x] **18.2** Implement AI-driven step execution with objectives, available tools,
  typed output contracts, and repeated model-requested tool calls as needed.
- [x] **18.3** Dispatch tools through the owning worker/browser and shared services;
  return results to the model without giving it separate publication authority.
- [x] **18.4** Implement ordered TOML composition, simple conditions, and bounded
  loops. Reject undefined references and invalid contracts before execution where
  knowable; enforce runtime limits without adding a general workflow graph.
- [x] **18.5** Permit either step kind to override model selection. Validate dynamic
  Python model calls at the call boundary; model-free Python steps need no API key.
- [x] **18.6** Test replacing an AI step with Python behavior while preserving
  downstream semantic contracts, not just matching JSON shapes.
- [x] **18.G** Gate: controlled pipelines exercise both kinds, branching, loop
  bounds, tool failures, and structured validation without durable resume state.

## 19. Implement profile orchestration and finish executable starter plans

**Depends on:** 04, 07–09, 12, 15–18. **Spec:** 4.3, 5, 6.2, 12.

- [x] **19.1** Implement profile-run creation, sequential plan ordering, and
  optional threaded execution of plans with disjoint site sets. Reject overlaps
  before launching work; keep worker browser/ORM ownership isolated.
- [x] **19.2** Implement plan-attempt temporary state and per-plan atomic publication.
  Close tracking reads before browser/model work and clean up abandoned temporary data.
- [x] **19.3** Implement transient backoff/exhaustion, hard failure, cancellation,
  and continuation of unrelated plans with independently recorded outcomes.
- [x] **19.4** Integrate authentication warnings: credential attempt, interactive
  pause/verified continuation, or immediate unattended deferral with no partial results.
- [x] **19.5** Implement crash-status reconciliation and lock cleanup without
  reconstructing interrupted steps or losing already committed results.
- [x] **19.6** Wire both generated collection plans to registered executable steps,
  generic entities, and configurable target lists. Keep business choices out of code.
- [x] **19.7** Complete operation-specific validation, including selected empty
  targets, missing references, and effective model requirements. Unused starter
  plans and unset unrelated MCP settings must not block a valid operation.
- [x] **19.G** Gate: integration tests cover sequential/parallel behavior, overlap
  rejection, warning/defer versus failure, per-plan rollback, restart, and valid
  starter-plan execution against controlled site fixtures.

## 20. Implement diagnostics operations and collection/admin CLI commands

**Depends on:** 07–11, 19. **Spec:** 4.2–4.4, 10.

- [x] **20.1** Implement local status, filtered log inspection, and diagnostic
  bundle export, including run/attempt summaries and missing/expired evidence.
- [x] **20.2** Implement configurable age-based retention: 30 days for events/logs,
  7 days for artifacts, with deletion independently disableable. Protect live
  files, published data, browser state, configuration, and record provenance.
- [x] **20.3** Wire `validate`, `run`, and temporary headed/pacing/execution overrides
  to their library implementations in both direct and shell modes.
- [x] **20.4** Wire `users add/list/passwd/delete/grant/revoke`, hidden password
  prompts, password-stdin, deletion confirmation/`--yes`, and completion.
- [x] **20.5** Wire `status`, `logs`, and `diagnostics export`. Complete machine
  output and exit outcomes; unattended execution must never wait for human input.
- [x] **20.6** Test command parsing, directory/env flags, shell command reuse,
  redaction/history, and the README's current commands. MCP serving is wired in 23.
- [x] **20.G** Gate: the developer can validate, run, inspect, export, and administer
  users through real commands with no transport-specific business logic.

## 21. Developer checkpoint B: verify a small collection and its meaning

**STOP point. Depends on:** 20. **Why now:** validate the actual data and login
behavior before presenting it through a public authenticated service.

- [x] **21.1** Prepare exact commands, conservative collection bounds, and the
  approved small Facebook/Reddit target lists using the saved sessions from 14.
  Prepared: existing default profile, one post and at most ten comments/replies
  per site, two expansions, zero feed scrolls; migrated and validated. Exact
  commands and the private review helper are in docs/developer-checkpoint-b.md.
- [x] **21.2** Ask the developer to confirm or exercise one small run per site and
  compare a few returned posts/comments/replies to the source. Request specific
  feedback on content, timestamps, parents, and missing or duplicated items.
  Developer confirmed the review for run `fd5dbbdb-2c8f-4d30-b110-26dac8519d67`:
  Facebook inserted 10 records; Reddit inserted 11. Reddit's ten-comment budget
  selected ten top-level comments before considering nested replies, leaving
  50 observed comments unselected with zero expansions. This sample does not
  provide developer verification of Reddit nested-reply relationships.
- [x] **21.3** If these steps need AI, have the developer configure a chosen model
  and credentials privately, then verify a real model call through the plan/library.
  Do not add the deferred model CLI. Contract tests still cover all four providers;
  record separately which providers were live-tested and which lacked credentials.
  Not required for these generated Python plans: they make no model calls. All
  four adapters have controlled contract coverage; no provider is claimed live-tested.
- [x] **21.4** Rerun the small plans to verify saved login, deduplication/update
  behavior, and appropriate incremental collection. Check stored output through
  the query service without requiring a new public data-query CLI.
  Verified run `112625b7-73dd-43bd-999a-e8ed42a3e018` through `RecordQueries`
  and stored diagnostics: both plans succeeded without authentication recovery.
  Facebook reused all ten record IDs unchanged. Reddit selected a different
  thread (`t3_1xrigpd` versus `t3_1y0uk3h`) and inserted eleven distinct records.
  Stored totals are ten Facebook and 22 Reddit records, with no duplicate source
  identities. Live content updates and Reddit recollection deduplication were
  not exercised by these samples; controlled tests cover those paths.
- [x] **21.5** Demonstrate unattended deferral and interactive recovery through
  controlled expired-session tests without altering the developer's main session.
  Passed: real headless runner test defers an expired local session without
  publication, recovers through native login plus verification, then reuses the
  saved cookie unattended with one unchanged record and retained warnings.
- [x] **21.6** Fix any incorrect mappings, hierarchy, timestamps, or recovery
  behavior found here; keep changes generic and add regression coverage.
  No incorrect mappings or recovery behavior identified. The Reddit nested-reply
  sampling limitation is explained in docs/developer-checkpoint-b.md.
- [x] **21.G** Gate: the developer has confirmed representative real outputs and
  reusable sessions. Required AI paths have live evidence when used; missing
  provider credentials are explicit coverage limits, never reported as successful
  live tests. No confirmation or needed result means the checkpoint stays open.
  Passed with developer content confirmation and the repeated-run evidence above.
  No AI paths were required; nested Reddit replies remain outside this developer
  sample's verification coverage.

## 22. Implement OAuth and observation-only MCP

**Depends on:** 06, 10–11, 20–21. **Spec:** 9.

- [x] **22.1** Integrate the selected HTTP/MCP framework and Authlib with the user
  store; implement login/consent and supported discovery/registration flows.
- [x] **22.2** Implement authorization code/PKCE, resource/audience binding,
  expiry/refresh, and persistent authentication material through established APIs.
  Generate required service-owned secrets automatically and retain them securely.
- [x] **22.3** Validate current user status and entity grants on protected requests,
  including after password changes, user deletion, and permission revocation.
- [x] **22.4** Expose authorized record/context/schema queries and operational
  diagnostics through MCP. Apply authorization before counts and ancestor expansion.
- [x] **22.5** Enforce observation-only application capabilities. No plan control,
  configuration edits, user administration, browser login, or model-execution tool
  may be exposed; OAuth's own state changes are separate protocol operations.
- [x] **22.6** Implement listen address, port, public HTTPS origin, `/mcp`, and
  external URL construction. Service startup must not execute a profile.
  Support explicit loopback-only no-auth development serving with trusted local
  reads, no OAuth endpoints or public-origin requirement, and Host/Origin checks.
- [x] **22.7** Test two users, mixed-entity events, unauthorized ancestors/counts,
  unscoped diagnostics, wrong audience, expired tokens, refresh, and restart.
- [x] **22.G** Gate: real HTTP integration tests exercise authenticated reads and
  denied mutations/access; service state persists across restart without a manual
  OAuth database setup procedure. Actual ChatGPT verification follows in 24.
  Passed: ten real HTTP/configuration tests cover both modes, S256/CSRF/redirect
  rejection, expiry, issuer/resource binding, two-user scope, counts/ancestors,
  mixed diagnostics/status, account/grant changes, refresh rotation/replay, and
  restart with persisted clients/codes/tokens/signing state. A separate CLI process
  serves no-auth reads. Broader non-browser suite: 187 passed; basedpyright,
  flake8, black, and diff checks passed. Exact discovery issuer matching was
  subsequently fixed and all ten HTTP/configuration tests re-passed. OAuth
  fixtures simulate HTTPS ingress over local HTTP; real ingress and ChatGPT
  remain checkpoint 24. See docs/mcp.md for supported registration and lifetimes.

## 23. Complete the CLI and rehearse the full quick start

**Depends on:** 08, 13, 20, 22. **Spec:** 4, 9.1, 13–14; README.

- [x] **23.1** Wire `audre mcp serve` and shell `mcp serve` to the real service.
  Print the connection URL and honor common config/env/debug flags.
  Include invocation-only `--no-auth`, a clear local-development notice, and
  loopback validation; OAuth remains the default.
- [x] **23.2** Confirm all documented commands share library behavior and agreed
  spellings. Complete help, dynamic completion, noninteractive handling, and
  machine-readable output without adding unsupported commands.
- [x] **23.3** Rehearse installation/init/configuration/validation/login/run/user
  grants/service startup in a clean isolated setup. Include custom paths and an
  alternate env file; prove that a grant works before the first collection.
- [x] **23.4** Verify package data, migrations, entry points, optional provider
  behavior, and the full generated examples in an installed package.
- [x] **23.G** Gate: the entire README path is executable in controlled integration
  tests; the real external ChatGPT endpoint is the only remaining service checkpoint.
  Passed: built a wheel and installed it to an isolated directory while retaining
  the active Python environment for dependencies. Verified imports and the console
  entry point use that artifact. Thirty-six packaged initialization, CLI, native
  headless login/recovery, starter-plan browser collection, and MCP tests passed.
  Rebuilt after origin canonicalization and expected-tool-error handling; eighteen
  packaged initialization/MCP tests passed against the updated artifact. Both
  serving modes ran as separate CLI processes with custom directories and an
  alternate env file. OAuth enrollment/grants and schema reads worked before
  first collection. Confidential Basic/form clients also passed real HTTP checks.
  Live website semantics remain the separate completed checkpoints 14/21; no
  fixture is claimed as real ChatGPT evidence.

## 24. Developer checkpoint C: verify the real ChatGPT connection

**STOP point. Depends on:** 23. **Why now:** protocol tests alone cannot prove
the intended external client successfully connects and enforces permissions.

- [x] **24.1** Give the developer the working service command and exact local
  listener/public URL requirements. Ask them to supply or confirm their HTTPS
  ingress and configure `public_base_url`; do not provision hosting without authority.
  Verified 2026-11-28: developer configured HTTPS ingress; public authorization
  discovery returned 200 with the configured issuer and registration endpoint.
- [x] **24.2** Prepare an AUDRE test user with explicit entity grants and the actual
  MCP URL. Ask the developer to connect ChatGPT and complete login/consent.
  Verified `mcp-review` exists with only the `reddit_subreddits` grant. The first
  connection supplied that username as an OAuth client ID; no OAuth clients had
  been registered. Clarified dynamic registration setup and requested a retry
  with optional client credentials empty. Added a safe `invalid_client` response
  and warning log; all 13 MCP tests passed. Developer subsequently confirmed
  successful consent and the connected ChatGPT account on 2026-11-28, with
  token exchange and MCP requests returning 200. The developer's exported chat
  subsequently demonstrated ordinary-language protected queries.
- [x] **24.3** Verify an authorized data query, new-only/context responses, schema
  metadata, and warning/error/status visibility. Confirm a second ungranted entity
  is inaccessible, including through counts, ancestors, and diagnostic summaries.
  Reviewed the developer's 2026-11-28 chat export against local authorized reads:
  22 Reddit records (2 posts, 20 comments), record 14's context (11 as ancestor),
  two successful Reddit attempts, and two coverage warnings matched. No Facebook
  content was disclosed. ChatGPT inferred an extra parent relationship and the
  developer corrected it; stored relationships were correct. Raw tool arguments
  are absent from the export. The developer subsequently supplied ChatGPT's
  targeted query of known Facebook IDs 1 and 2 in new_in_context mode: zero
  matches, zero context records, and no disclosed existence or parent relationship.
  Together with the ordinary queries, this confirms real-client scoped access.
- [x] **24.4** Verify revocation/password-change behavior and service restart with
  test accounts, avoiding disruption of the developer's ordinary account.
  Developer confirmed revoke/grant/password-change behavior on 2026-11-28.
  Supplied logs show a records-tool entity denial, subsequent queries, credential
  rejection (401), then fresh authorization (302), token exchange (200), and
  successful MCP requests. Developer confirmed retained-login reads after the
  2026-11-28 09:20:43 server restart; the new process logged MCP POST 200 without
  a fresh authorization/token exchange.
- [x] **24.5** Record sanitized integration evidence and any client constraints;
  fix actual discovery, registration, redirect, or token issues and retest.
  Developer reached consent after DCR. Form submission exposed `no-referrer`
  producing a null Origin, rejected at the boundary. Changed to `strict-origin`
  and verified headless browser consent/callback/code exchange with simulated
  HTTPS ingress. Added safe HTTP status and boundary-rejection logs, including
  CLI `--debug` coverage. Thirteen HTTP/config tests and the browser test passed;
  ordinary-language query evidence is recorded under 24.3.
  A subsequent Vivaldi submission issued 302 but its callback was blocked by
  `form-action 'self'`. Reproduced in Chromium and permitted the validated
  registered callback origin in the consent policy. All 15 MCP tests passed,
  including real headless Chromium and Camoufox consent/code-exchange checks;
  developer subsequently confirmed the ChatGPT connection, token exchange, and
  successful MCP HTTP responses. One unidentified unmatched GET returned 404;
  the supplied log does not reveal its path. No blocking client issue remains.
- [x] **24.G** Gate: the real ChatGPT OAuth/MCP flow works and the developer confirms
  the intended access. An unavailable client, endpoint, or required human action
  leaves this gate pending; a mock client cannot satisfy it.
  Passed 2026-11-28: developer-confirmed ChatGPT/Vivaldi OAuth, ordinary-language
  queries, scoped diagnostics, Facebook entity/ID isolation, revoke/regrant,
  password invalidation and reauthentication, and retained login after restart.

## 25. Complete documentation, quality checks, and acceptance reconciliation

**Depends on:** all preceding phases. **Spec:** 2, 11, 13–14.

- [x] **25.1** Update the README to describe implemented behavior in its established
  overview/dependencies/install/configuration/running order. Preserve the user's
  style and generic naming; remove the design-stage notice only when accurate.
- [x] **25.2** Document how to add a site, entity, step, and provider; include
  configuration schemas, fixed credential names, defaults, merge rules, output
  formats, exit statuses, collection bounds, and known integration limitations.
- [x] **25.3** Ensure site/provider extension contract tests demonstrate isolated
  additions, with no changes required to unrelated adapters or entity storage.
- [x] **25.4** Run the complete relevant pytest suite. Run basedpyright if available;
  run flake8 with `~/.flake8` if available; fix issues. Run black afterward if
  available, then rerun checks affected by any formatting/code changes.
- [x] **25.5** Reconcile every row of the spec's acceptance table with the coverage
  map below and concrete evidence. Record platform/browser versions and distinguish
  fixtures, real processes, real browsers, live providers, and actual ChatGPT tests.
- [x] **25.6** If a production database has been selected, verify its migrations
  and integration behavior before claiming production readiness. Otherwise retain
  the explicit PostgreSQL/MariaDB deferral; SQLite does not prove either dialect.
- [x] **25.7** Inspect the final diff for regressions, secrets, placeholders, stale
  requirements, and accidental changes to user work. Do not stage/commit unless asked.
- [x] **25.G** Gate: required implementation and acceptance evidence are complete;
  report remaining intentional deferrals and any unverified external coverage
  honestly. Mark the tracked plan complete only when its required gates are met.

## Acceptance coverage map

Use this table to check coverage, not to replace phase verification. The left
column corresponds to every acceptance area in spec section 13.

| Spec acceptance area | Implementation / verification phases |
| --- | --- |
| Initialization | 06, 08, 23 |
| Starter configuration | 04–05, 08, 15–16, 18–20, 23 |
| Application directories | 04, 08, 12, 18–20, 23 |
| Directory overrides | 04, 08, 20, 23 |
| Credential resolution | 04, 08, 13–14, 17, 20, 23 |
| Extensibility | 03, 05, 13, 15–18, 25 |
| Profiles versus entities | 05–06, 09, 12, 19–21 |
| Profile overlap | 09, 19–20 |
| Parallel execution | 09, 12, 18–20 |
| Entity exclusivity | 09, 19 |
| Atomic publication | 07, 09, 19–21 |
| Step interchangeability | 03, 17–19 |
| AI tools | 03, 12, 17–19, 21 |
| Model selection | 04, 17–19, 21 |
| Record integrity | 05–06, 09–10, 15–16, 21 |
| Partial updates | 05, 09–10, 21 |
| MCP data queries | 10–11, 22–24 |
| Access control | 11, 20, 22–24 |
| User setup | 08, 11, 20, 23–24 |
| Login recovery | 12–14, 19–21 |
| Pacing | 12, 15–16, 18–21 |
| Diagnostics | 07, 10, 19–24 |
| Interfaces | 08, 13, 20, 22–24 |
| Integrations | 01–02, 12–17, 21–25 |
| Database portability | 06, 09–11, 25; selected production dialect only when chosen |

Spec sections 1–2 govern all phases; section 3 maps to 03–05 and 11–13;
section 4 to 04, 08, 13, 20, 23; section 5 to 03, 09, 18–19;
section 6 to 12–16 and 19–21; section 7 to 05–06 and 09–10;
section 8 to 17–18; section 9 to 10–11 and 22–24; section 10 to 07, 10,
18–20, and 22–24; section 11 to 03, 05, 13, 15–18, and 25;
section 12 to 15–16 and 18–21; sections 13–14 to 25; section 15 supplies
reference material to verify while implementing the relevant integrations.

## Execution evidence log

The implementing AI fills this in as work proceeds. Add rows per phase or
significant checkpoint; reference artifacts rather than pasting large logs.

| Phase/task | Status | Implementation and verification evidence | Developer result / limitation |
| --- | --- | --- | --- |
| 01.1–01.G | Passed | Read full spec, README, checklist and Python skill/rules; no AGENTS.md found. Python 3.14.10; selected 116 packages installed in .venv, integration imports and uv pip check passed. See docs/dependencies.md for versions, references and risks. update_plan initialized with phases 01–25. | No application existed; four staged user documents preserved. Browser/live-service behavior remains for later gates. |
| 02.1–02.G | Passed | pyproject.toml, src/audre package boundaries, tests/conftest.py and tests/test_foundation.py; editable install on Python 3.14.10; 8 pytest tests passed; basedpyright zero errors/warnings; flake8 with ~/.flake8 passed; black left 16 files unchanged; installed audre --version passed. requirements-dev.lock records all resolved versions. | Entry point exposes version/help only until phase 08; unsupported operations exit 2. No real browser or remote-service claim. |
| 03.1–03.G | Passed | src/audre/domain defines validated profiles/plans/steps/entities/records, distinct run/attempt wrappers, outcomes, events, model/tool messages, typed worker capabilities and explicit component registries. tests/test_contracts.py: 12 passed; basedpyright and flake8 passed; black check passed after formatting. | Contracts only; no collection, provider calls or durable resume implemented/claimed. |
| 04.1–04.G | Passed | src/audre/config implements typed TOML loading, native/XDG directory resolution, saved absolute paths, independent setup/bootstrap resolution, per-command dotenv values and runtime overrides. Fixed credentials/settings documented in docs/configuration.md. tests/test_configuration.py: 11 passed after formatting; basedpyright and flake8 passed. | Configuration resolution creates nothing; initializer writes are phase 08. Linux paths tested; platform-native defaults delegated to platformdirs. Operation-specific validation remains at its consumer phases. |
| 05.1–05.G | Passed | EntityLoader, PayloadValidator and IdentityResolver in src/audre/config/entities.py; inheritance/clearing/merge/version rules in docs/configuration.md. Seven tests cover two differently shaped schemas, required creation vs partial updates, clearing/no-op behavior, inheritance/cycles, scoped identity and registered schemas/rules. basedpyright and flake8 passed after black formatting. | Immutable schema snapshots and record-parent enforcement are subsequent storage/publication work. |
| 06.1–06.G | Passed | SQLAlchemy models, Database session/migration owner, immutable EntityCatalog, packaged 0001 migration and docs/storage.md. Six real SQLite tests passed: clean/repeated upgrades, Alembic drift check, empty downgrade/reupgrade, identity/parent constraints, rollback, retention/account deletion provenance, schema versions and UTC. Wheel built in /tmp/audre-phase06-wheel; extracted-wheel subprocess applied migrations outside repository and created 19 tables including Alembic version. basedpyright/flake8 passed after formatting. | PostgreSQL/MariaDB remain unselected and untested. Long-cycle checks and digest collision checks belong to phase 09 publication. |
| 07.1–07.G | Passed | EventWriter/AuditLifecycle independently commit redacted correlated events and state changes; SecretRedactor/RedactingFilter protect nested values, messages and exception traces; ArtifactStore enforces opt-in snapshots, no login-page capture, private files and availability states. Four real SQLite diagnostics tests plus 12 affected contract tests passed after formatting; basedpyright/flake8 passed. | Screenshot/trace acquisition belongs to browser integration; capture defaults remain off. Retention execution/export commands arrive in phase 20. |
| 08.1–08.G | Passed | Initializer, packaged complete TOML/env templates, shared cmd2/argparse shell and direct dispatcher. Five initialization tests plus eight foundation tests passed after formatting, covering edited files/data, custom-path rediscovery, explicit database selection, JSON errors/help and shell overlays. Real PTY shell opened, answered help init and exited successfully after real init at /tmp/audre-phase08-verification. Extracted wheel in /tmp/audre-phase08-wheel created all seven starter files and migrated its isolated database. basedpyright/flake8/black checks passed. | Only implemented commands are exposed; collection templates are declarative until phases 15–19. No users, credentials, live targets or jobs created. |
| 09.1–09.G | Passed | Ownership/FileLease, Publisher and TemporaryWorkspace implemented; docs/storage.md records locking, merge and publication semantics. Fifteen tests passed, including real subprocess profile/browser/entity ownership, immediate rejection, symlink/hard-link aliases, killed-owner recovery, crash after INSERT with no partial visibility, waiting-collector reconciliation, multi-entity rollback, staged-write cancellation, parent cycles, skip/update/version, omitted metadata and abandoned-cache cleanup. basedpyright/flake8/black passed. | SQLite intentionally serializes short publications with a database-inode lease; PostgreSQL/MariaDB advisory branches await selected-dialect integration evidence. No resume/checkpoint behavior. |
| 10 prerequisite refinement (06.3, 09.3) | Passed | Query design requires real multi-query SQLite read snapshots and stable membership across concurrent updates. Added explicit SQLite BEGIN handling, migration 0002 observation timestamps/change flags, and server publication ordering ownership. Reverified affected storage/publication gates: 26 SQLite storage, publication and diagnostics tests passed, including populated revision 0001 to 0002 upgrade; basedpyright and flake8 passed; black formatted touched files. | No historical payload versions added for update policy. Initial migration backfill cannot reconstruct earlier metadata; new cursors begin at the current boundary. |
| 10.1–10.G | Passed | RecordQueries, DiagnosticQueries, versioned cursor contracts and docs/queries.md implement time/provenance/ID filters, immutable match membership with current values, full ancestors, bounded responses, once-per-schema definitions, event polling and scoped status summaries. Eleven query tests cover ties, late discovery, concurrent inserts/updates between pages, revisions/no-ops, hierarchy, scope, retained warnings, artifact state and retention gaps. Combined affected suite: 37 passed; basedpyright/flake8/black passed. | Account-to-scope resolution is phase 11; dead-run reconciliation is phase 19. Server database branches remain conditional on selection. |
| 11.1–11.G | Passed | UserService and AuthorizedObservation implement Argon2id accounts, stable subjects, pre-collection grants, atomic credential-generation revocation, deletion and current entity authorization. Seven two-user/two-entity tests prove schema/record/ancestor/count isolation, scoped diagnostics, immediate grant removal, password token/code invalidation and preservation of data/audit on deletion. Account conventions documented in docs/accounts.md. Full implemented suite: 87 passed; basedpyright/flake8/black and diff checks passed. | CLI user administration is wired in phase 20; actual Authlib token enforcement and ChatGPT remain later required gates. |
| 12.1–12.G | Passed | BrowserWorker/BrowserSession, PacingPolicy and LoginAssistance; docs/browser.md records release behavior. Three tests passed using real Camoufox 158.0.1-beta.41 with local HTTP pages, including persistent cookies, isolated contexts, alias/thread ownership rejection, fast readiness, human input, single credential attempt, unattended deferral and headless/visible/headless handoff. basedpyright/flake8/black/diff checks passed. | Camoufox setup required creating ~/.camoufox outside the sandbox. Browser identity matches the host OS with automatic canvas/WebGL masking; live authentication evidence is recorded at checkpoint 14. |
| 12 test-policy update | Passed | Per developer direction, all automated browser tests run headless. An autouse guard rejects visible launches/relaunches, including native processes. Interactive production login remains visible. The initial full headless suite passed 97 tests; current validation is recorded below. | Historical visible-handoff evidence remains recorded above; future visible verification is manual. No headless test is presented as visible-login evidence. |
| 13.1–13.G | Passed | Explicit Facebook/Reddit modules, shared positive-origin/account checks, one credential submission, LoginService and shared direct/shell login command. Private manual completion is verified again after headless restart; no plans or targets required. Six login tests passed with real local form fixtures using headless workers, including warning/recovery events and persistence. Full suite: 97 passed; focused six-test recheck passed after final origin/readiness hardening. basedpyright/flake8/black/diff checks and installed login help passed. Generated env and docs/configuration.md updated. | Current live selectors/accounts remain unverified; phase 14 is required. Credential-like entity keys now retain their authorization identity while values are redacted; regression test passed. No collection implementation claimed. |
| 14.1–14.2 | Passed | Private .audre-dev configuration and browser profiles are initialized. The developer completed fresh native logins for both sites; command audit events and independent headless restarts verified saved-session reuse. Both commands use the sole native manual flow and normal headless verification defaults. | All developer login actions are complete. Current login instructions are in docs/developer-checkpoint-a.md. |
| 14.3–14.G authorized target verification | Passed; checkpoint complete | Developer supplied r/PropertyManagement and Facebook group 9111508275567242 and explicitly authorized a small diagnostic read. One headless page read per target verified the saved authenticated session, expected location, and visible post structure. Reddit exposed three post elements and timestamp/identity/permalink fields; Facebook exposed one feed and three article elements. Neither page showed a password form or unavailable message. Persisted target_access_verified events and sanitized structural evidence in docs/developer-checkpoint-a.md. | No source content retained, pagination, post/comment expansion, or collection plan execution. Facebook permalink/time extraction remains phase 15 work. All developer tasks for step 14 are complete; implementation proceeds to phase 15. |
| 15.1–15.G | Passed | Bounded Facebook collector parses observed story/comment data and browser-generated responses, preserves immediate parents and source dates, and validates temporary records with entity identity/schema rules. Authorized live sample: one post, six comments, three replies; two expansions; all ten schema-valid and parent-first, no publication. Full suite: 114 passed, including headless loading, failure, authentication, ownership, cancellation and native-login checks. Bounds and incomplete ranked-interface coverage documented in docs/collection.md. | Developer content comparison remains checkpoint 21; source timestamps do not prove complete coverage. |
| 16.1–16.G | Passed | Reddit page observations preserve scoped source IDs, creation dates, exact text slots and immediate nested parents. Shared bounds/normalization; finite scrolling, comment controls and continuation links; no collection publication. Authorized live sample: one post, three comments, seven replies; all eleven schema-valid and parent-first, no content retained. Headless fixture verifies both expansion mechanisms, caps, stalled scrolling and auth/cancellation. Full suite: 118 passed. basedpyright, flake8, black and diff checks passed. Navigation now classifies HTTP 429/5xx and preserves retry timing; shared browser and Facebook tests pass. | docs/collection.md describes timestamp ties, older-thread revisits, missing ancestors, ranked UI and media limitations. Developer semantic verification remains checkpoint 21. |
| 17.1–17.G | Passed | ModelService and isolated Pydantic AI direct backend register all four providers, resolve independent model overrides, honor provider transport settings, validate native output/tool capabilities and OpenRouter catalog entries, preserve signed temporary conversations and usage, and normalize safe errors. SDK retries disabled; runner owns retry policy. 24 shared adapter tests use real SDK translations and controlled HTTP responses, including signatures, invalid results, hard failures, one-attempt rate limits and endpoint/timeout overrides. All 130 non-browser tests passed; shared browser response test also passed after retry-timing extraction. Type/lint/format/diff checks clean. | No live model account or content-quality claim. docs/models.md defines supported settings, capabilities, runtime boundaries and extension procedure. No direct model CLI or second backend. An active headless Playwright worker also passed real SDK translation calls for all four providers; the synchronous adapter isolates its model transport loop and returns value contracts while browser/tool ownership stays on the plan worker. |

| 18.1–18.G | Passed | Typed pipeline preflight, ordered Python/AI execution, owner-bound tools and models, conditions, bounded loops, independent selection overrides and semantic replacement tests implemented. All 19 pipeline tests and three normalization tests pass; the browser integration is headless and exercises all four real SDK translations with controlled HTTP responses. Type, lint and formatting checks pass. | docs/pipelines.md records contracts, limits and reference syntax. Only temporary outputs are returned; publication belongs to the runner. |

| 19.1–19.G | Passed | RunService validates selected configuration before workers, owns profile/site lifecycles, reads tracking in short snapshots, replays only explicitly safe steps/tools with bounded server-respecting backoff, retains authentication warnings, and publishes after complete cleanup. Per-plan outcomes and commits remain independent. Crash reconciliation confirms durable publication or marks interruption without resuming. Sixteen runner integration tests pass; generated starter plans also pass real headless extraction/publication twice, sequential then parallel, with zero second-run inserts and intact parents. Type/lint/format checks pass; 21 focused runner/initialization tests pass after final refinements. | docs/runs.md records retry defaults, scope, target aliases, ownership and recovery. Real source-content confirmation remains checkpoint 21. |

| 20.1–20.G | Passed | Shared cmd2 commands now implement validate/run/status/logs/diagnostics export and all users operations, with runtime overrides, private password input, contextual completion, machine envelopes and distinct outcome codes. DiagnosticService reconciles abandoned local owners, protects active work during independent age-based retention, and creates private redacted ZIP bundles with explicit evidence availability. Nine command/export/retention integration tests pass; final foundation/command suite passes all 14 tests. Final non-browser regression: 173 passed. All 15 browser tests passed headlessly (14 in the full regression plus the dedicated checkpoint recovery test). Type/lint/format/diff checks pass. | docs/diagnostics.md and updated configuration/account docs describe working commands and limits. No MCP serving or live source-content confirmation is claimed. |

| 21.1, 21.3, 21.5 | Prepared / verified | Approved target URLs and conservative development limits configured and validated using the existing default browser profiles. No AI call is required. Real headless native-login runner recovery test passes, including zero publication on deferral and saved-cookie reuse. Private query-service HTML review helper tested and rendered against controlled records. | Developer source-content comparison and repeated live-run verification remain required; 21.G stays open. See docs/developer-checkpoint-b.md. |

Completion evidence should distinguish passed tests, developer confirmation,
explicitly deferred scope, and blocked checks. Never record passwords, API keys,
cookies, OAuth tokens, or private source content in this log.

### Phase 25 final reconciliation

- Confirmed the existing editable environment at
  `/home/hunmonk/.pyenv/versions/audre/bin/python`: CPython 3.14.10, editable AUDRE
  from this repository. Read the current specs, README, checklist, AGENTS.md and
  Python skill/rules. Phases 01–24 and the retrieval enhancement gates are complete;
  their live/manual evidence is retained. The retrieval spec controls collection
  requirements where it is more specific. No additional live collection is needed.
- **25.1–25.3:** Updated current operating documentation and added
  `docs/extensions.md` with site/entity/step/provider registration, schema,
  credential, recovery and verification contracts. Corrected shared collection
  contracts that prevented a registered third site from using another entity
  shape or named feed. Facebook/Reddit retain mandatory coupled passes and
  discussion validation. `tests/test_extensions.py` verifies a third catalog site
  through real headless Camoufox, shared publication/tracking/query services,
  two profile directories, deduplication and a later update. Existing pipeline
  tests exercise separately registered providers, tools and replacement steps.
  Focused contracts/runner/pipeline verification: **45 passed**, two browser cases
  deselected; the dedicated catalog browser test passed separately.
- Acceptance audit identified optional screenshot/trace flags without capture
  implementations. Added bounded private browser-action traces, authenticated
  final-page snapshots and masked viewport screenshots, with explicit unavailable
  evidence and export/retention integration. Headless tests inspect actual PNG
  mask pixels, redacted text, login-page exclusion and a real runner-generated
  diagnostic bundle. Initial focused diagnostic/extension group: **11 passed**.
  These additions reopen the relevant diagnostics verification under phase 25;
  the final full-suite result below closes that verification.
- **25.5 complete:** `docs/acceptance.md` maps all 25 spec acceptance areas to
  concrete tests and the completed developer checkpoints, distinguishing
  controlled, database/process, browser, live/manual and actual ChatGPT evidence.
  It records source coverage limits and Linux/browser versions.
- **25.6:** No production database has been selected. PostgreSQL/MariaDB migration
  and integration verification remain an explicit pre-deployment requirement;
  neither is claimed verified by SQLite tests. Live model inference and
  macOS/Windows execution remain unverified external coverage, not completed tests.
- No staging or committing was performed by the implementation work, and private
  browser/data/account state has not been changed by phase 25.
- Final focused capture/export checks passed: **6 tests in 58.87 seconds**, plus
  **4 diagnostic-operation tests** including unavailable capture preserving a
  successful collection outcome. Current basedpyright has zero errors/warnings;
  developer-configured flake8 and Black checks pass (155 source/test files).
  `pip check` reports no broken requirements. Local documentation links resolve.
- Rebuilt and installed the wheel into `/tmp/audre-phase25-installed`, using the
  existing interpreter/dependencies. All **121 packaged source/resource files**
  match the worktree. The installed module path points to that isolated artifact;
  CLI initialization creates seven files and a migration-0006 SQLite database
  with integrity `ok`; repeat init preserves the setup. Wheel SHA-256:
  `21d7fb67263caee6380a88b695639934697c01bb6f2e8614ff91dcfaee5a87ee`.
  Rechecked this final wheel against both source and installed bytes after the
  logging style adjustment; fresh/repeated isolated CLI initialization passed.
- The initial broad regression completed with **352 passed in 1350.75 seconds**,
  using `python -m pytest -q -W error --tb=short`. Diagnostic capture changes were
  added after that process imported the application, so this result alone does
  not close 25.4; the final code-state result is recorded below.
- **25.7 complete:** Reviewed the final implementation, tests and documentation
  against the main acceptance matrix and the completed retrieval gates. No private
  development artifacts or detected credential patterns are included. Diff
  whitespace checks pass. Developer edits to AGENTS.md and the developer-owned
  index are preserved; subsequent checklist/evidence edits remain unstaged.
  The developer explicitly requested no commit.
- **25.4 complete:** The final `python -m pytest -q -W error --tb=short` run
  exited successfully with **355 passed in 1365.05 seconds (22:45)**; log:
  `/tmp/audre-phase25-final-pytest.log`. All browser cases ran headlessly with
  controlled/local content. The formatting-only logging adjustment made during
  that run also passed all four affected diagnostic-operation tests separately.
  Final `basedpyright` reports zero errors/warnings;
  `flake8 --config /home/hunmonk/.flake8 src tests` and subsequent
  `black --check src tests` pass (155 files).
- **25.G complete:** All 25 acceptance rows have concrete evidence in
  `docs/acceptance.md`; their test references and local documentation links were
  checked. Both implementation checklists have no remaining unchecked tasks.
  Final wheel/source/installed-byte matching, clean/repeated initialization,
  SQLite integrity, static checks and diff review pass. The retrieval spec's
  coupled passes, source windows, cooldown and publication guarantees remain
  authoritative. PostgreSQL/MariaDB selection/testing, live model inference and
  native macOS/Windows execution retain their documented limits; none is claimed
  verified. Hosting, proxy policy, cloud interaction, installable plugin discovery
  and direct model CLI remain intentional deferrals.
