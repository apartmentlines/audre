## Greenfield Project

This is a greenfield project, backward compatibility considerations are unnecessary unless specifically requested by the user. Do not describe how previous implementations worked in code or documentation; make the code and documentation align with the current implementation.

## File change rules

Staging file changes into the git index is *exclusively* a developer operation -- why? Because the developer must review your changes, and you may edit files that already have staged changes (incremental fix staging), and this allows the developer to review just the most recent changes, then stage them.

## File access

Ignore all files in the `archive` directory unless specifically directed by the developer.

## Python environment

Your current Python environment should already contain audre installed as an editable package. If it does not, then stop work and ask the developer to fix the issue -- this is the primary environment that you run tests/linting/formatting in -- only create another environment if a task or operation requires an isolated Python environment.

## Documentation

Before making ANY changes to README.md or any files in the `docs` directory, ALWAYS review this, mention that you've reviewed it, then name the reader's task and the minimum documentation change needed to support it, using the guidelines in this section BEFORE you make the change. I'm tired of you documenting things incorrectly, the guidance below is your true north for documentation changes, fucking use it!

Treat documentation as a task-oriented guide for humans and AI agents using AUDRE.

* Keep `README.md` a brief developer quickstart: install, configure one source, validate, log in, complete an initial run, inspect results, read logs, and export diagnostics. Lead with copyable commands and link to the manual for detail.
* Use `docs/` as the user manual. Organize pages around tasks such as configuring collection, scheduling runs, browsing results, connecting clients, and troubleshooting. Maintain `docs/README.md` as the task index.
* Give every paragraph a user purpose: help the reader perform a task, choose a setting, interpret a result, or recover from a problem. Retain technical details when they directly support one of those purposes.
* Give each topic one authoritative home and link to it from related guides. Prefer updating an existing guide and removing redundant prose when behavior changes.
* Keep examples minimal and executable. State prerequisites, identify placeholders, show where configuration belongs, and explain the expected result. CLI help owns complete option inventories; guides show the commands and options needed for the named task.
* Describe the current user experience. Keep implementation mechanics in source code and tests; record development evidence, investigation history, and progress in the development workflow. Create separate project reports only when requested.
* Match documentation changes to the user-visible impact of a code change. Implementation completeness does not determine documentation scope; include only what the reader needs for the named task.
* Before finishing, review the actual documentation diff. For each added paragraph, identify the necessary reader action, decision, interpretation, or recovery it supports. Remove paragraphs without a specific purpose, repetition, and unnecessary detail already available in CLI help or an authoritative guide. Only after this scope-and-brevity review, verify commands, defaults, and settings against CLI help, generated configuration, and current behavior, and check local links. Announcing a review or passing technical checks does not satisfy this requirement.

## Skill maintenance

Before making ANY changes to any files in the `.agents/skills` directory of this repository, ALWAYS review this, mention that you've reviewed it, then name the agent's task and the minimum skill change needed to support it, using the guidelines in this section BEFORE you make the change. I'm tired of you managing skills incorrectly, the guidance below is your true north for changes to skills, fucking use it!

After each code or documentation change, assess whether it affects the workflows, instructions, examples, or references in `.agents/skills/audre-operate/` or `.agents/skills/audre-repair/`. Review affected skills. Leave them unchanged when their guidance remains accurate; the impact check is mandatory, an edit is conditional.

* Keep each skill focused on the agent's operational decisions: when to act, what authorization is required, how to choose the next step, and how to verify the result.
* Give each instruction a concrete purpose in that workflow. Implementation completeness does not determine skill scope.
* Keep detailed command usage and product behavior in authoritative documentation and link to it. Include examples only when needed to carry out the agent's task.
* Update existing guidance where it belongs. Remove superseded or redundant instructions instead of accumulating caveats. Share common guidance through references; repeat critical authorization boundaries where either skill must enforce them independently.
* Before finishing, review the actual skill diff. For each addition, identify the agent action, decision, authorization boundary, or verification it supports. Remove additions without a specific purpose, duplication, and unnecessary detail. Then verify instructions and examples against current behavior, check references, and check both skills for contradictions. Announcing a review or checking links alone does not satisfy this requirement.

## Testing

Note that the full test suite takes a very long time to run, therefore, only run focused tests that you reasonably believe are related to any changes being made, unless the changes involve a large refactor that warrants a full test suite run.
