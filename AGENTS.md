# Audre project instructions

Before starting work in this repository, you must load and review `~/git/repository-agent-instructions/AGENTS.md` in full and follow its instructions.

This project is greenfield. You must also load and review `~/git/repository-agent-instructions/greenfield.md` in full before starting work and follow its instructions.

## File access

Ignore all files in the `archive` directory unless specifically directed by the developer.

## Python environment

Your current Python environment should already contain audre installed as an editable package. If it does not, then stop work and ask the developer to fix the issue -- this is the primary environment that you run tests/linting/formatting in -- only create another environment if a task or operation requires an isolated Python environment.

## Documentation

Before editing `README.md` or `docs/`, read this section, acknowledge the review, and name the reader's task, the specific information gap, and the smallest change needed.

* Keep `README.md` a brief developer quickstart: install, configure one source, validate, log in, run, inspect results, read logs, and export diagnostics. Lead with copyable commands. Keep task-oriented detail in `docs/` and maintain `docs/README.md` as its index.
* Keep examples minimal and executable: necessary prerequisites, identified placeholders, configuration location, and expected result. CLI help owns option inventories.
* Create project reports only when requested.

## Skill maintenance

After each code or documentation change, assess its impact on `.agents/skills/audre-operate/` and `.agents/skills/audre-repair/`. Review affected skills; leave accurate, sufficient guidance unchanged. The impact check is mandatory; edits are conditional.

Before editing `.agents/skills/`, read this section, acknowledge the review, and name the agent's task, the changed decision or guidance gap, and the smallest correction needed.

* **Require operational necessity.** Include only what materially affects when to act, required authorization, the next step, or verification. A new feature or a possibly useful instruction does not justify an addition.
* Inspect existing skills and authoritative docs first. Link to command usage and product behavior; include examples only when necessary for the agent's task. Keep local settings and test assumptions out of general requirements.
* Update guidance where it belongs; remove superseded instructions and duplication. Share common guidance through references. Repeat critical authorization boundaries wherever each skill must enforce them independently.
* **Review by deletion.** For each addition in the actual skill diff, ask: “What specific operational mistake would removing this cause?” Remove it without a concrete answer, or when existing guidance already prevents that mistake. Then verify instructions, examples, and references against current behavior and check both skills for contradictions. Announcing a review or checking links alone does not satisfy this requirement.

## Testing

Note that the full test suite takes a very long time to run, therefore, only run focused tests that you reasonably believe are related to any changes being made, unless the changes involve a large refactor that warrants a full test suite run.
