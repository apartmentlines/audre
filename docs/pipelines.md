# Typed plan steps

`StepLibrary` explicitly registers input/output schemas, implementations and
model-available tools. Each implementation declares Pydantic `input_type` and
`output_type` contracts. `RegisteredStep` also declares its kind, settings type,
required sites and optional preflight validation. Tools declare their description,
settings type and required sites. Registrations supply code; TOML does not import
or execute arbitrary Python expressions.

`Pipeline.prepare(plan, models)` resolves these registrations before execution.
It rejects wrong contracts/kinds, missing or forward references, known missing
fields and incompatible reference types, invalid literal inputs/settings,
undeclared required sites and unavailable tools. AI requirements check the
effective provider/model, credentials and required capabilities. Python steps
that never call models require neither defaults nor credentials. Collection
preflight checks statically resolved entities and targets against the plan's
declarations; runtime checks also apply to dynamic inputs and AI tool arguments.

`Pipeline.execute(prepared, context)` runs ordered steps on the context's owning
worker. Inputs and outputs are validated at each boundary. Intermediate outputs,
loop state and model conversations remain in memory for this attempt. A failure
returns no pipeline result. The engine has no database session or publisher.
`PipelineResult.final` is the configured last step's output, or `None` if that
step was skipped; it does not implicitly concatenate intermediate outputs.
Whole-plan reconciliation/publication belongs to the runner.

## References, conditions and loops

An input value that is an entire reference retains its JSON type:

- `$plan.name`, `$plan.targets`, `$plan.sites`, `$plan.entities` read plan values.
- `$steps.<earlier-id>` reads a complete validated output; append `.field` paths
  to read object fields. References cannot read a future or skipped producer.
- `$loop.iteration` is the current one-based iteration.
- `$loop.previous` is the preceding iteration's validated JSON output, initially
  null. A field path into a missing previous output fails explicitly.
- `$$text` is the literal string `$text`. Embedded text is not interpolated.

References can appear inside lists or objects. There is no expression evaluator,
array indexing language or general workflow graph. Dynamic JSON fields receive
full validation when their values become available.

Conditions compare one preceding step's output field to an explicit JSON value:

```toml
[steps.condition]
step = "inspect"
field = "ready"
equals = true
```

A nonmatching condition skips the step and records a diagnostic event. A later
step that requires that missing output fails rather than receiving an invented
null. Comparisons use exact JSON equality, avoiding boolean/integer coercion.

A bounded loop repeats the same step with current iteration/previous-output
context and stops only when its validated output matches the condition:

```toml
[steps.loop]
max_iterations = 3
until_field = "done"
equals = true
```

Reaching the limit without a match is an exhausted execution failure. The next
attempt begins at the first step with fresh loop state. Complex decisions remain
inside registered Python code or AI-driven steps.

## AI control and tools

`AIImplementation` has the same declared input/output contracts as a Python
implementation. It receives the configured objective, validated inputs, current
loop context, selected tool definitions and output schema. It can return an
answer directly or request supplied tools repeatedly. AUDRE validates arguments,
dispatches tools synchronously on the owning worker, validates returned values,
and continues the conversation with matching call IDs and signed continuation.

There is no plan-level single-call/iterative mode. AI settings bound work:

| Setting | Default |
| --- | --- |
| `max_model_requests` | 8 |
| `max_tool_calls` | 32 |
| `max_conversation_bytes` | 4 MiB |
| `model_settings` | Empty; shared/provider defaults apply. |
| `tool_settings` | Per-selected-tool settings, validated against registration. |

Exhausting a budget fails the step. Unknown tools, invalid arguments/results,
model failures and tool exceptions stop execution; shared transient,
authentication and cancellation categories propagate to the runner. A model
cannot choose its own targets, credentials, traversal budgets, site ownership
or publication capability outside the supplied tool contract.

Built-in collection operations are registered for each explicitly registered
site as `<site>_collect`, using `collection_request` and `collected_records`.
They are available as Python steps and read-only collection tools. Their inputs
contain `entity` and `targets`; traversal bounds come from trusted settings.
They receive copied committed tracking windows and cannot advance them.
Their output includes coupled target-completion evidence as well as records.
The attempt privately retains the actual browser-read receipts; final output
must match those receipts. Model-produced success claims, omitted targets, altered
source records or fabricated checkpoint evidence cannot establish completion.
The runner rechecks this evidence before whole-plan publication.
Entity normalization uses the invocation's identity resolver, including explicitly
registered identity rules, so collection and later publication share the same policy.
`ai_collect` exposes the same contracts with AI control; its objective and chosen
collection tools must be supplied explicitly. The generated starter plans use
Python collection and do not require model credentials.

Both step kinds receive independently inherited provider/model selection.
Python code can call `context.models.request(...)` with that selection. The
bound model service checks worker ownership and credentials at the call boundary;
it rejects a request that tries to replace the effective step selection.

Diagnostics correlate model requests, tool calls, step iterations and skips
with run, attempt, profile, plan, step and declared entities. They retain usage
and operation counts, not prompts, source values, reasoning or step outputs.
Browser handles never cross workers. SDK HTTP state is isolated as described in
[models.md](models.md); model-selected browser actions still execute on the
plan's owning worker.

Verification compares Python and controlled AI implementations against arithmetic
examples and their unchanged downstream consumers. Additional tests exercise
loops, branching, missing outputs, preflight failures, model/tool budgets,
scope rejection, dynamic Python model calls, cancellation and foreign-worker
rejection. A headless browser test executes an AI-selected read tool and all
four production SDK translations with controlled HTTP responses while the
browser remains usable on its owner. These tests do not claim live model quality;
developer semantic checks remain checkpoint 21.
