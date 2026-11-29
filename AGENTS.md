## Greenfield Project

This is a greenfield project, backward compatibility considerations are unnecessary unless specifically requested by the user. Do not describe how previous implementations worked in code or documentation; make the code and documentation align with the current implementation.

## File change rules

Staging file changes into the git index is *exclusively* a developer operation -- why? Because the developer must review your changes, and you may edit files that already have staged changes (incremental fix staging), and this allows the developer to review just the most recent changes, then stage them.

## File access

Ignore all files in the `archive` directory unless specifically directed by the developer.

## Python environment

Your current Python environment should already contain audre installed as an editable package. If it does not, then stop work and ask the developer to fix the issue -- this is the primary environment that you run tests/linting/formatting in -- only create another environment if a task or operation requires an isolated Python environment.

## Testing

Note that the full test suite takes a very long time to run, therefore, only run focused tests that you reasonably believe are related to any changes being made, unless the changes involve a large refactor that warrants a full test suite run.
