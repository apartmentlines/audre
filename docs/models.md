# Shared model execution

`ModelService` registers `openai`, `anthropic`, `google` and `openrouter` behind
AUDRE's synchronous `Provider` contract. It accepts invocation-scoped credentials
and the application's `ModelsSettings`. Global `provider` and `model` defaults
remain unset after initialization. `service.selection(step)` resolves each
explicit step override independently; it never substitutes a different model
when the resulting combination is invalid.

Only an operation that needs a model validates its selection and credentials.
Unused providers require no API keys and their transport endpoints are not
opened. `service.validate(selection, structured=..., tools=...)` supports
preflight checks. `service.request(ModelRequest(...))` validates dynamic calls
at the same boundary. Python-only steps need not invoke either method.

| Provider | Credential | Transport configuration |
| --- | --- | --- |
| `openai` | `OPENAI_API_KEY` | `[models.openai]` |
| `anthropic` | `ANTHROPIC_API_KEY` | `[models.anthropic]` |
| `google` | `GOOGLE_API_KEY` | `[models.google]` |
| `openrouter` | `OPENROUTER_API_KEY` | `[models.openrouter]` |

Each provider table supports `base_url` and `timeout_seconds` (default 60).
Endpoint URLs cannot contain embedded credentials or query parameters. A custom
OpenRouter base also supplies its `/models` catalog endpoint. Credentials come
from the invocation's environment/selected dotenv resolution, never model settings.

Request settings support `max_tokens` (default 4096), `temperature`, `top_p`,
`seed`, `stop_sequences`, `parallel_tool_calls` and `timeout`. A request timeout
overrides the selected provider's default for inference and supplies the direct
request deadline. Provider-specific options are scoped explicitly:
`openai_reasoning_effort`, `anthropic_thinking`, `google_thinking_config` and
`openrouter_reasoning`. Unknown settings and another provider's options are
rejected. Model-specific setting constraints remain subject to the selected
backend/provider's validation.

The adapter calls Pydantic AI's direct model interface inside a private event
loop and closes its HTTP transport before returning. When the calling worker
already has Playwright's driver loop active, a short-lived transport thread owns
that model loop. Only copied request/result values cross that boundary; browser
objects, ORM sessions and tool dispatch remain on the plan's owning worker.
Framework and SDK imports
remain in `models/pydantic_backend`; plans use only AUDRE contracts. No high-level
agent owns orchestration or executes tools. See the
[direct request interface](https://pydantic.dev/docs/ai/core-concepts/direct/).

Capabilities distinguish native object-schema output, function tools, and their
combination. Native providers use the pinned backend's model profiles. OpenRouter
additionally checks the selected catalog entry's advertised `tools` and
`structured_outputs` parameters before inference; missing models or unavailable
capabilities fail explicitly. Actual account access and provider acceptance are
verified by the request, and no fallback model is selected. The catalog fields
are described in [OpenRouter's models documentation](https://github.com/OpenRouterTeam/docs/blob/main/guides/overview/models.mdx).

Structured results are parsed and validated with the supplied JSON schema.
Tool calls must name a supplied tool and satisfy its input schema before they
are returned for dispatch. Unknown tools, malformed output, unsupported response
modalities, incomplete responses and invalid capability combinations fail.
Reported token usage is retained, including when returned content fails validation.

`ModelResult.continuation` preserves ordered text, tool calls, reasoning signatures,
IDs and provider metadata in AUDRE-owned temporary types. To continue a tool
conversation, append an assistant `ModelMessage` containing that continuation,
then a tool message with the corresponding `ToolResult` values. Error results
retain their error status. Signed continuation cannot move to a different
provider/model. Prompts, source content, reasoning and continuation values are
not persisted or logged by the adapter.

AUDRE owns retries. OpenAI, Anthropic and OpenRouter clients set SDK retries to
zero; Google uses one total attempt. Rate limits, server errors and connection
failures are normalized as transient with server retry timing when available.
Authentication, quota and validation failures are hard/configuration errors.
Provider error bodies and keys are excluded from returned failure descriptions.
The adapter neither sleeps/retries nor dispatches model-requested tools; those
are execution-layer responsibilities. Google's attempt semantics are documented
in its [SDK types](https://googleapis.github.io/python-genai/genai.html).

The shared contract suite exercises all four production SDK translations with
controlled HTTP responses: structured output, schema rejection, usage, signed
multi-request tool conversations, error tool results, unavailable tools,
single-attempt rate limiting, hard errors, transport overrides and capability
rejections. These are adapter integration tests, not evidence of live account
access or output quality. If a selected developer-checkpoint plan needs AI,
checkpoint 21 requires the chosen model's real integration result.

To add a provider, implement AUDRE's `Provider` protocol and explicitly register
it in the service's provider registry. Reuse the backend where its translation
supports the required features; otherwise keep the new SDK adapter behind the
same boundary. Run the common request/result, tool conversation, failure and
retry tests. Plans and stored records must not gain framework-specific fields.
