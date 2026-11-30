# Configure advanced plans

Use this guide when you need different targets, collection policies, or AI steps.
For the supplied workflows, [editing targets and profiles](configuration.md) is
sufficient. Plans select capabilities already installed in AUDRE; a TOML name
cannot add support for a new website or import Python code.

## Create a plan with a different collection policy

In the configuration directory printed by `audre init`, copy
`plans/collect_reddit.toml` to `plans/reddit_weekly.toml`. Change its top-level
`name` to `reddit_weekly`, supply your targets, and edit the existing collection
settings. For example:

```toml
[steps.settings]
historical_backstop_days = 7
timestamp_overlap_hours = 48
collection_timeout_seconds = 7200
```

Add `reddit_weekly` to your profile's `plans` list, then validate that profile:

```sh
audre validate default
```

Two plans using Reddit must run sequentially. Plans writing the same entity and
target share records and feed checkpoints, so different windows do not establish
independent collection histories. Review [repeat-run behavior](collection.md#understand-repeat-runs).

## Store a separate collection

To keep a separate Reddit dataset, create `entities/research_reddit.toml`:

```toml
name = "research_reddit"
parent = "reddit_subreddits"
display_name = "Research Reddit"
```

This inherits the starter record definition while keeping its own data namespace.
In your copied plan, change the top-level `entities` to `["research_reddit"]`
and the collection step's `inputs.entity` to `"research_reddit"`. Validate again.
The new entity has its own MCP grant; see [accounts](mcp.md#manage-accounts-and-access).

An inherited entity merges field descriptions and mappings by name; supplied
schema, identity, and presentation definitions replace their inherited blocks.
Keep the starter schema and identity for built-in collectors. For a custom
entity definition, `tracking_policy` chooses `skip` (keep existing records),
`update` (replace changed values), or `version` (also retain revisions). Changed
schema or field meanings require a new `schema_version`.

## Choose an AI collection step

The starter Python steps need no model. If you want model-directed tool use,
first [configure a provider and model](models.md). In a Reddit plan, replace the
existing collection step and its settings with:

```toml
[[steps]]
id = "collect"
kind = "ai"
implementation = "ai_collect"
input_schema = "collection_request"
output_schema = "collected_records"
inputs = { targets = "$plan.targets", entity = "reddit_subreddits" }
objective = "Collect every supplied target using reddit_collect and return its complete result."
tools = ["reddit_collect"]

[steps.settings]
max_model_requests = 8
max_tool_calls = 32
max_conversation_bytes = 4194304

[steps.settings.tool_settings.reddit_collect]
historical_backstop_days = 3
timestamp_overlap_hours = 24
collection_timeout_seconds = 3600
```

Keep the plan's `sites`, `entities`, and `targets` declarations; match the input
entity to your plan. Validate before running. The budgets limit work per step
iteration; exhausting one fails the step. Tool collection settings belong under
`tool_settings`, while Python collection uses `[steps.settings]` directly.
Model calls incur provider charges, and retries can repeat them.

## Connect steps and control repetition

Steps run in file order. A plan publishing entities must finish with
`collected_records`; outputs from earlier steps are not automatically combined.
Collection plans run the whole sequence separately for each target. Use
`$plan.targets` in collection inputs; a step cannot collect another target or
read its outputs. Loops and AI conversations also start anew for each target.
Every required step must succeed before that target publishes; see
[run outcomes](runs.md#run-a-profile). Workflows without collectors run once.

Use these references as complete input values:

| Reference | Value |
| --- | --- |
| `$plan.targets` | Current target as a one-item list for collection; declared targets for other workflows |
| `$plan.name`, `$plan.sites`, `$plan.entities` | Declared plan values |
| `$steps.STEP_ID` or `$steps.STEP_ID.field` | An earlier step's output or field |
| `$loop.iteration` | Current iteration, starting at 1 |
| `$loop.previous` | Previous output, initially null |
| `$$text` | Literal `$text` |

References work inside lists and objects; embedded string interpolation and
array-index expressions are unsupported. Reading a skipped step's output fails.

For an installed step that returns a `ready` field, a later step can use
`[steps.condition]` with `step = "EARLIER_STEP_ID"`, `field = "ready"`, and
`equals = true`. Replace the ID with the preceding step's ID. A mismatch skips
that later step.

For a step returning `done`, add `[steps.loop]` with `max_iterations = 3`,
`until_field = "done"`, and `equals = true`. It repeats until the output matches;
reaching the limit fails the attempt. Use these controls only with steps whose
outputs provide the named fields, and validate the selected profile after edits.
