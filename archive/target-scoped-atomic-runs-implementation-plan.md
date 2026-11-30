The proposed behavior is: execute the complete collection pipeline independently for each target, commit that target atomically, and discard only an unfinished target’s work. Completed targets survive later failures or cancellation. A fresh run uses normal incremental collection from committed checkpoints; it does not resume an interrupted execution.

1. Confirm the environment, installation, and execution rules.

   Verify the existing editable Python installation points to this checkout. Locate the active installation and inspect the plans selected by
   its default profile.

   Establish these rules:
    • Every required pass and downstream validation must succeed before a target commits.
    • Exhausted target-specific failures allow remaining targets to run.
    • Cancellation stops further work; installation-wide failures stop affected execution.
    • A plan succeeds only when all required targets succeed.
    • Collection windows remain fixed during execution; retries retain the affected target’s time budget.

   Acceptance gate: Identify the exact configuration files and define expected outcomes for success, failure, deferral, cancellation, and
   interruption.

2. Introduce target execution and storage contracts.

   Keep the run → plan hierarchy, adding identifiable target executions and their outcomes. Associate publications with target executions so one plan can produce several independent commits. Keep records and checkpoints scoped to their existing entity/site/target identities.

   Store completion and diagnostic evidence, without storing unfinished traversal positions or intermediate pipeline outputs. Make necessary schema changes through the project’s migration mechanism.

   Acceptance gate: Storage tests demonstrate multiple target publications under one plan, unambiguous target attribution, and protection against duplicate publication for the same execution.

3. Prepare an isolated pipeline for each target.

   Prepare each target’s complete ordered pipeline before collection begins. Within that execution, $plan.targets resolves to the current target. Step outputs, loops, and AI conversations remain local to that execution.

   Validate static inputs and enforce scope on dynamically supplied AI tool calls. Reject configurations requiring unsupported cross-target processing with actionable errors. Preserve execution of non-collection workflows where applicable.

   Acceptance gate: Python and AI pipeline tests prove that one target cannot collect or publish another target’s data, and that downstream failure prevents publication of the affected target.

4. Implement atomic target publication.

   Reuse the publisher’s transaction machinery to commit one target’s records, relationships, aliases, observations, and feed checkpoints together. Require complete trusted collection evidence and validated final pipeline output.

   Record successful completion even when a target produces no records.

   Acceptance gate: Publication tests prove that incomplete passes or transaction failures leave no new records or checkpoint advancement for that target, while previously committed targets remain intact.

5. Integrate target execution and retries into the runner.

   Execute targets in order within each plan, retaining existing browser ownership and site concurrency rules. Publish each successful target before starting the next.

   Apply ordinary retries only to the affected target, with fresh temporary outputs. Preserve safe-replay checks, authentication handling, cooldown behavior, and cancellation cleanup.

   Acceptance gate: A three-target fixture demonstrates that:
    • Target A commits.
    • Target B fails and exhausts its retries.
    • Target C still completes.
    • A is never recollected during B’s retries.
    • The plan reports failure while retaining A and C’s publications.

6. Update recovery and user-visible reporting.

   Reconcile interrupted executions using target publication evidence. A single committed target must not imply whole-plan success.

   Update run results, status, logs, diagnostics, and affected CLI/MCP responses to identify target outcomes and publication counts. Preserve access filtering.

   Acceptance gate: Crash tests cover interruption before commit, after commit but before its status event, and between targets. Status and record queries agree about what survived, including successful targets within failed plans.

7. Complete focused regression verification.

   Run the related runner, pipeline, retrieval, publication, recovery, and query tests, plus relevant lint and type checks.

   Include coverage for required-pass failures, AI output tampering, aliases, empty successful collections, cancellation, and independent plans. Add meaningful tests alongside each implementation step; this step verifies their integration.

   Acceptance gate: Related checks pass, with no unresolved failures. Broaden testing only if the actual refactor warrants it.

8. Add both requested targets to the active default-profile plans.

   Preserve existing targets and append:
    • Reddit: https://www.reddit.com/r/maintenance
    • Facebook: https://www.facebook.com/groups/363606865074101

   Confirm default selects both plans and each has at least two distinct targets. The repository’s starter templates currently contain empty target lists, so this change belongs in the active installation’s configuration.

   Acceptance gate: Configuration validation succeeds, existing targets remain present, and each new URL appears exactly once.

9. Update documentation and operational skills.

   Update the collection, run, pipeline, and troubleshooting guides where behavior changes, plus the brief README explanation. Explain target commits, mixed outcomes, retry scope, and fresh-run behavior.

   Review and update both audre-operate and audre-repair, including their whole-plan publication instructions.

   Acceptance gate: Commands and examples match current behavior, local links resolve, and affected guidance consistently describes target- level publication.

10. Verify the configured multi-target plans live and deliver the changes.

   Run the default profile with the existing collection settings and saved sessions. Observe target-level commits and inspect records and checkpoints for each target. Use isolated fixtures for deliberately induced failures.

   Acceptance gate: Both plans demonstrate independent target publication. Report any access, login, or source failures precisely; do not count those targets as verified. Deliver the implementation, configuration changes, and test evidence with all repository changes left unstaged.
