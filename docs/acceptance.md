# Implementation acceptance evidence

This reconciles every acceptance area in implementation-spec.md section 13.
The discussion retrieval specification governs the detailed collection behavior;
its [A1–A12 evidence index](../data-retrieval-implementation-checklist.md#acceptance-evidence-index)
remains the source for the completed enhancement gates.

Phase 25 verification is complete. The matrix identifies concrete coverage;
the final quality results and external coverage limits are recorded below.

## Environment and evidence types

The verified environment is Linux x86_64, kernel 7.2.15, glibc 2.35,
CPython 3.14.10 and SQLite 3.37.2. AUDRE 0.1.0 is installed editable from this
repository in the existing `audre` Python environment. Browser versions are
Camoufox Python 0.5.9, Camoufox 158.0.1-beta.41 and Playwright 1.62.0. The OAuth
consent suite also uses Playwright's installed headless Chrome for Testing
151.0.7922.34. The dependency
versions are recorded in [dependencies](dependencies.md) and `pyproject.toml`.

Evidence labels below have distinct meanings:

- **Controlled:** deterministic source/model responses, fake clocks or injected
  failures. Model adapter cases still execute the real provider SDK translation.
- **Database/process:** migrated on-disk SQLite, actual transactions, leases and
  subprocesses, including process death and independent HTTP servers.
- **Browser:** actual headless Camoufox or Chromium with local/controlled content.
  These tests do not establish real website authentication or extraction semantics.
- **Live/manual:** authorized Facebook/Reddit reads, developer source comparison,
  and the actual ChatGPT/Vivaldi OAuth integration recorded at the checkpoints.

## Acceptance matrix

Test paths are under `tests/`. Each row identifies the behavior checked, not just
the existence of a similarly named test file.

| Spec area | Concrete verification | Evidence scope |
| --- | --- | --- |
| Initialization | `test_initialization.py`: seven complete starter files, private permissions, Alembic initialization, repeated init preserving edited TOML/credentials/data, and configured database reuse. `test_storage.py`: packaged migration upgrade and schema checks. | Database/process; installed package verification. |
| Starter configuration | `test_initialization.py` checks matching profile/plan/entity names. `test_runner.py::test_selected_validation_and_profile_ownership_precede_all_work` rejects selected empty targets before workers; unselected plans remain optional. `test_runner_browser.py` executes the actual starter plans. | Controlled/database/browser. |
| Application directories | `test_configuration.py` checks XDG/native resolver agreement and ignores relative XDG values. `test_diagnostic_operations.py` retention preserves sessions/configuration/content and active evidence. | Linux filesystem/database; native path selection delegated to platformdirs. |
| Directory overrides | `test_configuration.py::test_cli_saved_native_precedence_without_rewrite` and `test_initialization.py::test_repeated_init_preserves_edits_data_and_saved_paths` verify explicit > saved > native and rediscovery with only config-dir. Shell tests reset per-command overrides. | Filesystem/process/shell. |
| Credential resolution | `test_configuration.py` verifies environment precedence, selected-file replacement, missing/unreadable explicit files, literal values and no process-environment mutation. `test_initialization.py`/`test_commands.py` exercise successive shell commands. | Controlled/process. |
| Extensibility | `test_extensions.py` registers a third site and a product schema, traverses a real page, publishes/query/recollects with a custom feed and two profiles. `test_pipeline.py` adds independent steps/tools/provider and compares Python/AI semantics. `test_entities.py` checks schema and identity-rule registries. | Controlled/database/browser; no third-party live-site claim. |
| Profiles versus entities | `test_publication.py::test_profiles_share_identity_and_parent_hierarchy` adds children across profiles without duplicate roots. `test_extensions.py` retains one product record with distinct browser directories. | Database/browser. |
| Profile overlap | `test_publication.py::test_process_profile_browser_ownership_and_death` declines a live second owner in under one second and releases leases after death; runner preflight checks ownership before work. | Separate processes and actual OS leases. |
| Parallel execution | `test_runner.py` rejects overlapping site sets and verifies distinct worker owners with independent commits. `test_runner_browser.py` runs both starter sites sequentially and in parallel. | Controlled/database/browser. |
| Entity exclusivity | `test_publication.py` tests independent publication owners, hard-link aliases, waiting collectors and current-state reconciliation. | Separate processes, SQLite and inode leases. |
| Atomic publication | Publication tests inject cancellation after INSERT, multi-entity failure and process death. Runner tests preserve unrelated successful plans. `test_retrieval_tracking.py`/`test_retrieval_runner.py` cover records plus checkpoints, failed second passes/targets and forged or omitted receipts. | Database/process/controlled/browser. |
| Step interchangeability | `test_pipeline.py::test_python_replaces_ai_without_changing_downstream_meaning` compares arithmetic results and the same downstream consumer; related tests exercise conditions, bounded loops and missing outputs. | Controlled provider with actual pipeline execution. |
| AI tools | Pipeline tests verify model-selected tools, validated arguments/results, budgets, failures, cancellation and foreign-worker rejection. The headless AI read-tool test keeps browser operations on the owning worker while executing all four SDK translations. | Controlled/provider SDK/browser. |
| Model selection | `test_models.py` and `test_pipeline.py` test unset defaults, independently inherited overrides, dynamic Python calls, invalid capabilities and unused credentials. | Controlled provider SDK; no live inference. |
| Record integrity | Entity/publication/parent-resolution/discussion-migration tests cover scoped identity, immediate parents, root references, cycles, skip/update/version, unavailable ancestors and later atomic resolution with stable IDs/history. | Database/controlled plus accepted live hierarchy. |
| Partial updates | `test_entities.py` and `test_publication.py::test_tracking_policies_omission_null_and_noop` verify omitted fields, permitted clearing, nested merges and no-op revisions. Metadata omission preserves parent and source dates. | Database/controlled. |
| MCP data queries | `test_queries.py` verifies source/publication/change time distinctions, late discovery, equal timestamps, concurrent changes/inserts, cursors, complete ancestors, response bounds and shared schemas. Parent-resolution tests preserve snapshot membership. | Database; actual ChatGPT ordinary-language/context queries. |
| Access control | `test_users.py` and real HTTP `test_mcp_transport.py` verify entity/ID/context/schema/count isolation, mixed-event filtering, local-only unscoped events, current grants and invalidation on password/deletion. | Database/HTTP; actual ChatGPT deny/regrant/password/restart checks. |
| User setup | `test_commands.py` and MCP CLI process tests create users, grant configured entities before collection, change passwords, decline/confirm deletion, and reject missing unattended inputs. | Shell/process/HTTP. |
| Login recovery | `test_site_login.py`/`test_checkpoint_recovery.py` use real headless native/driven browser persistence, one credential attempt, verified continuation and unattended deferral without publication. | Browser; developer fresh manual login and saved-session reuse for both real sites. |
| Pacing | `test_browser.py::test_pacing_variation_fast_required_and_cancellation` verifies human defaults, variable/interruptible waits and fast correctness waits; real input tests exercise typing and scrolling. | Controlled clocks/randomness and real headless browser; no anti-throttling guarantee. |
| Diagnostics | Event/export/retention/query/runner tests cover correlated IDs, crash reconciliation, retained warnings, redaction, active-file protection and expired artifacts. Browser-evidence tests check masked PNG pixels, sanitized snapshots, bounded traces and actual runner export. | Database/process/browser. |
| Interfaces | Initialization/command tests share direct and cmd2 dispatch, machine envelopes and exit statuses. MCP HTTP tests expose exactly the four observation tools and reject operational calls. | Shell/process/HTTP. |
| Integrations | All four real SDK adapters have shared translation/error/tool tests. Browser collection and installed entry points use the pinned Python 3.14 environment. Checkpoint 24 records actual OAuth discovery, consent, protected queries and lifecycle changes. | SDK/HTTP/browser plus actual ChatGPT/Vivaldi. |
| Database portability | SQLite migrations, constraints, ownership and transaction behavior are verified. No production dialect has been selected; PostgreSQL/MariaDB integration remains a deployment gate. | Explicit conditional deferral, not a server-database pass. |

## Live evidence and limits

[Checkpoint A](developer-checkpoint-a.md) records developer-completed fresh
standalone Facebook/Reddit logins and saved-session verification. [Checkpoint B](developer-checkpoint-b.md)
records the initial small samples. The retrieval enhancement then verified all
four required feeds, complete first/repeat runs and representative text/metadata,
nested replies and comments beneath old roots. The developer approved Facebook
and Reddit content/hierarchy. Reddit's first successful coupled run published
1,086 records, retained work across a real 429 cooldown, and reached its fixed
three-day cutoff. Corrected/repeated runs brought the verified dataset to 1,090
records with stable identities, text, URLs and parent chains; the final repeat's
one change refreshed unavailable-parent verification metadata.

Facebook's accepted first run used the then-configured seven-day window; the
current default is three days and was verified in configuration/tests. The
developer explicitly requested no additional Facebook live run. Facebook Recent
Activity is a 25-distinct-discussion sample, not proof of every group comment.
Explicitly unavailable ancestors and source/backstop limits remain visible.

[Checkpoint C](developer-checkpoint-c.md) records actual ChatGPT OAuth/MCP
discovery, DCR, Vivaldi consent/callback, ordinary-language reads, ID/context
authorization, revoke/regrant, password invalidation/reauthentication and retained
access after restart. One unidentified unmatched GET returned 404 without blocking
the verified flow. The chat export lacked raw tool arguments; protocol tests
separately verify exact request semantics and refresh/replay/expiry behavior.

No live model inference was required by the starter Python plans, and none is
claimed. Linux is the only verified execution platform. Production database,
hosting, proxy/rotation policy, cloud interactive access, installable plugin
discovery and direct model CLI remain the specification's intentional deferrals.

## Final quality results

- `python -m pytest -q -W error --tb=short`: **355 passed in 1365.05 seconds
  (22:45)**, with headless browser cases and no live collection. The log is
  `/tmp/audre-phase25-final-pytest.log`. A formatting-only logging adjustment also
  passed the four affected diagnostic-operation tests separately.
- `basedpyright`: zero errors/warnings. Developer-configured
  `flake8 --config /home/hunmonk/.flake8 src tests` and subsequent
  `black --check src tests` pass (155 files); `python -m pip check` reports no
  broken requirements.
- The final wheel's 121 source/resource files match both the worktree and its
  isolated installation. Installed CLI initialization creates seven starter files
  and a migration-0006 SQLite database with integrity `ok`; repeating it preserves
  all seven files. Wheel SHA-256:
  `21d7fb67263caee6380a88b695639934697c01bb6f2e8614ff91dcfaee5a87ee`.
- All 25 acceptance rows, named test references and local documentation links
  were checked. Final diff review and whitespace checks pass; no private
  development artifacts or detected credential patterns are included. The
  developer's index and AGENTS.md edits are preserved. No commit was made.
