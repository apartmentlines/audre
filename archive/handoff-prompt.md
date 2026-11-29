## Handoff prompt

Give the following prompt to the implementing AI when authorizing the build:

Implement AUDRE according to `implementation-spec.md`, following
`implementation-checklist.md` in order. Read both documents, the README, and
the required Python coding skill before coding. Use `update_plan` to track
the numbered phases, with one current phase in progress, and maintain the
detailed checkboxes and completion evidence in the checklist. Complete each
phase's tasks and verification gate before advancing. At the designated
developer checkpoints, prepare the working commands and evidence, request the
specific developer action, and wait for the required result. Do not treat
silence as approval or substitute mocked tests for real integration evidence.
Preserve existing user work and agreed interfaces. Resolve routine engineering
choices yourself; raise material changes to the spec. Continue until every
required task and acceptance criterion is verified, or report the precise
external dependency preventing completion. Do not claim unimplemented,
untested, or deferred work is complete.
