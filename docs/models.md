# Configure models

The starter collection plans use Python and need no model credentials. Configure
models when selecting an [AI step](pipelines.md#choose-an-ai-collection-step) or
another installed step that calls a model.

## Select a provider and model

Edit the existing `[models]` table in `audre.toml`. Replace both placeholders:

```toml
[models]
provider = "YOUR_PROVIDER"
model = "YOUR_MODEL_ID"
```

Supply the matching key in the process environment or selected `.env` file:

| Provider value | Credential variable |
| --- | --- |
| `openai` | `OPENAI_API_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` |
| `google` | `GOOGLE_API_KEY` |
| `openrouter` | `OPENROUTER_API_KEY` |

Choose a model available to your account with the structured-output and tool
capabilities required by the step. AUDRE reports unsupported selections instead
of substituting a model. Validate the profile before running:

```sh
audre validate default
```

Validation does not establish live account access or make a trial generation.
Provider errors during a run appear in [diagnostics](diagnostics.md).

## Override a step or provider connection

Add `provider` and/or `model` directly to a plan's `[[steps]]` entry to override
the global values for that step. Each omitted field inherits independently.

Provider tables such as `[models.openai]` accept `base_url` and
`timeout_seconds` (default 60, maximum 600). Use these only when selecting a
compatible endpoint or changing its timeout. Credentials remain in environment
variables or `.env`; endpoint URLs exclude credentials and query parameters.

## Set AI request options

To limit response length or adjust sampling, add these settings to the AI step
in your plan file:

```toml
[steps.settings.model_settings]
max_tokens = 4096
temperature = 0.2
```

Set `timeout` in the same table to override the provider's inference timeout for
this step. Accepted settings and combinations depend on the selected model.

Check [logs](diagnostics.md#follow-and-filter-logs) for model usage and operation
counts.
