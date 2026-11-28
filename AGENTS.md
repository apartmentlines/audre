## Greenfield Project

This is a greenfield project, backward compatibility considerations are unnecessary unless specifically requested by the user. Do not describe how previous implementations worked in code or documentation; make the code and documentation align with the current implementation.

## File change rules

Staging file changes into the git index is *exclusively* a developer operation -- why? Because the developer must review your changes, and you may edit files that already have staged changes (incremental fix staging), and this allows the developer to review just the most recent changes, then stage them.
