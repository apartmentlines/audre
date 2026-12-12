## Greenfield Project

This is a greenfield project, backward compatibility considerations are unnecessary unless specifically requested by the user. Do not describe how previous implementations worked in code or documentation; make the code and documentation align with the current implementation.

## Scope and implementation discipline

* Adhere to any specification, whether provided directly by the developer or developed collaboratively. Do not expand, reinterpret, or deviate from that specification without explicit developer approval.
* Implement the simplest solution that satisfies the stated requirements.
* When a material decision is unspecified, ask the developer rather than inventing a requirement. Exercise independent judgment only on routine implementation details.
* If you identify a worthwhile improvement outside the requested scope, suggest it separately. Do not implement it without approval.
* Before finishing, review the diff against the given/decided specification. Remove anything that is neither explicitly requested nor necessary to fulfill the specification correctly.
* Documentation guidelines are distinct, and specified in the `Documentation` section of this document, and MUST be adhered to.

## File change rules

Staging file changes into the git index is *exclusively* a developer operation -- why? Because the developer must review your changes, and you may edit files that already have staged changes (incremental fix staging), and this allows the developer to review just the most recent changes, then stage them.

## File access

Ignore all files in the `archive` directory unless specifically directed by the developer.

## Python environment

Your current Python environment should already contain audre installed as an editable package. If it does not, then stop work and ask the developer to fix the issue -- this is the primary environment that you run tests/linting/formatting in -- only create another environment if a task or operation requires an isolated Python environment.

## Documentation

Before editing `README.md` or `docs/`, read this section, acknowledge the review, and name the reader's task, the specific information gap, and the smallest change needed.

* **Require necessity.** Add content only when its absence would materially impair the reader's task, decision, interpretation, or recovery. Accuracy, relevance, possible usefulness, and implementation completeness do not justify inclusion.
* **Check before explaining.** Inspect the relevant interface, CLI help, output, and existing guides. Omit what they already explain adequately. Give each topic one authoritative home; update it and link from elsewhere. Repeat only to prevent a concrete misunderstanding at that point, identified before editing.
* Keep `README.md` a brief developer quickstart: install, configure one source, validate, log in, run, inspect results, read logs, and export diagnostics. Lead with copyable commands. Keep task-oriented detail in `docs/` and maintain `docs/README.md` as its index.
* Keep examples minimal and executable: necessary prerequisites, identified placeholders, configuration location, and expected result. CLI help owns option inventories.
* Describe the current user experience. Keep implementation mechanics in source/tests and investigation history in the development workflow. Create project reports only when requested.
* **Verify constraints.** Local configuration, test fixtures, and development versions are not product requirements. Verify what enforces a claimed version, limit, or restriction. Never present an installation-specific value as universal.
* **Review by deletion.** Compare the actual diff with the named task and existing interface/help/manual. For each addition, ask: “What specific difficulty would removing this create?” Remove it unless the answer shows material impairment; remove duplication. Then verify commands, defaults, settings, and links against current behavior. A stated purpose, review announcement, or passing technical check is not evidence that content belongs.

## Skill maintenance

After each code or documentation change, assess its impact on `.agents/skills/audre-operate/` and `.agents/skills/audre-repair/`. Review affected skills; leave accurate, sufficient guidance unchanged. The impact check is mandatory; edits are conditional.

Before editing `.agents/skills/`, read this section, acknowledge the review, and name the agent's task, the changed decision or guidance gap, and the smallest correction needed.

* **Require operational necessity.** Include only what materially affects when to act, required authorization, the next step, or verification. A new feature or a possibly useful instruction does not justify an addition.
* Inspect existing skills and authoritative docs first. Link to command usage and product behavior; include examples only when necessary for the agent's task. Keep local settings and test assumptions out of general requirements.
* Update guidance where it belongs; remove superseded instructions and duplication. Share common guidance through references. Repeat critical authorization boundaries wherever each skill must enforce them independently.
* **Review by deletion.** For each addition in the actual skill diff, ask: “What specific operational mistake would removing this cause?” Remove it without a concrete answer, or when existing guidance already prevents that mistake. Then verify instructions, examples, and references against current behavior and check both skills for contradictions. Announcing a review or checking links alone does not satisfy this requirement.

## Testing

Note that the full test suite takes a very long time to run, therefore, only run focused tests that you reasonably believe are related to any changes being made, unless the changes involve a large refactor that warrants a full test suite run.
