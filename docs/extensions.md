# Extending AUDRE

Registrations are explicit Python composition. TOML selects registered names;
it does not import arbitrary code or discover installed plugins. Start with the
contracts in `audre.domain.interfaces` and the executable examples in
`tests/test_extensions.py` and `tests/test_pipeline.py`.

## Add a site

Implement the synchronous `Site` protocol:

- Supply a stable `name`, a `login_url`, and a Pydantic `collection_settings` type.
- Implement `canonical_target()` to reject unrelated locations and normalize
  targets before browsing. Validate source-resolved aliases as well.
- Implement `validate_entity(entity, identities)` to check the schema and identity
  fields your source requires. Discussion adapters use `RecordNormalizer`;
  another source can have a different payload and identity structure.
- Implement `open_login()`, positive `authenticated()` checks, and one-attempt
  `login()`. `FormLoginSite` supplies shared form mechanics when applicable.
  Declare fixed username/password environment names in `SITE_CREDENTIALS` and
  the packaged `.env.example` if automatic credentials are supported. This also
  includes their values in diagnostic redaction. Saved/manual sessions need no
  credential variables.
- Implement `collect()` using only the owning context's browser operations,
  cancellation, shared pacing, finite readiness waits and source-scope checks.
  Return a `TargetCollection`; do not write to the database from the collector.

Register the instance in `Sites.builtins()` for the normal CLI, or supply a
registry to `RunService(..., sites=registry)` in an embedding application.
`StepLibrary.builtins(registry)` creates the site's `<name>_collect` Python step
and AI tool with the site's settings contract. No runner or storage adapter
change is needed for a new site using these contracts.

Each target result carries records plus `CollectionCompletion`: entity/site/target
scope, requested target, source target ID, fixed attempt boundary and verified
pass evidence. Chronological feeds use stable `FeedCompletion.pass_name` values
and exact observed source identities/times. They must reach an older cutoff
boundary or a positively verified end. Use the context's committed tracking and
fixed run boundary when calculating windows. The site owns its required pass set
and must fail if any pass is unavailable or incomplete. Facebook and Reddit have
additional shared validation enforcing their two mandatory passes, canonical
community URLs and discussion node types. Other sources are not required to
model their records as posts/comments or use those same passes.

The runtime retains independent receipts and compares the final records,
completion evidence and target resolutions against them. Publication revalidates
the evidence and commits records, target aliases and feed timestamps together.
Empty feeds still require explicit completion evidence. Never use a known record
or absence of a selector as proof of feed completion.

The catalog extension test registers a third site alongside both built-ins,
reads a controlled page with real headless Camoufox, and stores a product schema
with an `inventory` feed. Two profiles retain distinct browser directories while
sharing entity identity. Repeat collection preserves the record, a price change
updates it, and ordinary record queries and feed snapshots read the result.
It verifies an extension boundary, not compatibility with an actual catalog site.

For a real site, add tests for its positive login markers, target validation,
parser semantics, complete traversal, cancellation, unavailable content, bounded
failure, and safe recovery. Verify authenticated live access and representative
content separately. Never infer live compatibility from fixture success.

## Add an entity

Create `entities/<name>.toml` with matching `name`, `display_name`, a payload
JSON Schema or registered `schema_ref`, identity rules and field descriptions.
For example, a non-discussion entity can use:

```toml
name = "products"
display_name = "Products"
schema_version = "1"
tracking_policy = "update"

[identity]
fields = ["sku"]
include_target = true

[field_descriptions]
sku = "Stable source product identifier"
price_cents = "Observed price in cents"

[payload_schema]
type = "object"
required = ["sku", "price_cents"]
additionalProperties = false

[payload_schema.properties.sku]
type = "string"

[payload_schema.properties.price_cents]
type = "integer"
```

Reference the entity in the collecting plan and its step inputs. No entity-specific
table or query adapter is needed. Schemas and identity functions can also be
registered with `EntityLoader` and `IdentityResolver` by library callers. The
default CLI uses inline schemas and its explicit built-in registrations.
An optional `parent` inherits metadata without sharing the parent's data namespace.
See [configuration](configuration.md) for inheritance, explicit clearing, nested
update merging, schema versions and credential precedence. Published schema
versions are immutable; change the version when meanings change.

Test creation, omission-preserving updates, permitted clearing, duplicate
identities and every chosen tracking policy. Test parents if the entity has
hierarchy, and entity-scoped query/authorization behavior. The generic entity,
publication and query suites provide examples.

## Add or replace a step

Define Pydantic input/output contracts, then a class with `input_type`,
`output_type` and `execute(inputs, context)`. Register contracts in
`StepLibrary.schemas` and the implementation in `StepLibrary.steps` using
`RegisteredStep`. Declare its settings type, required sites, optional preflight
validation and `retry_safe` only when replay is safe. Supply the resulting library
to `RunService`, or compose it in `StepLibrary.builtins()` for the normal CLI.

Register an operation separately in `StepLibrary.tools` with `RegisteredTool`
when models may call it. Tools use the same owning worker and validation. Use
`AIImplementation` with the same schemas to make model-controlled decisions;
model requests go through `context.models` with the effective selection.
An AI replacement must preserve semantic results, not just JSON shape.

A plan names `implementation`, `kind`, `input_schema`, `output_schema` and
`inputs` in each `[[steps]]` entry. Optional settings, conditions, loops and
per-step model overrides are described in [pipelines](pipelines.md). Publishing
plans finish with `CollectedRecords`. Downstream steps must retain all verified
collection receipts and records; they cannot manufacture successful collection
evidence or omit required targets. No step has publication authority.

`tests/test_pipeline.py` registers arithmetic steps and a controlled provider,
compares Python/AI outcomes with an unchanged downstream consumer, and exercises
tool dispatch, conditions, loops, invalid outputs, cancellation and worker ownership.

## Add a provider or replace the model backend

Implement `Provider.capabilities(model)` and `Provider.request(request)` using
AUDRE's `ModelRequest`/`ModelResult` contracts. Register it with
`ModelService.providers.register(name, adapter)`, or supply a `Registry[Provider]`
when constructing the service. Pass that service to `RunService(..., models=...)`.
The global and per-step provider names already resolve through this registry.

For normal CLI availability, add explicit registration in `ModelService`, its
fixed credential name in `PROVIDER_CREDENTIALS`, and credential documentation
in `.env.example`. Add a typed provider settings table only if the adapter needs
one. Keep SDK imports/conversions in its backend package. Do not change unrelated
provider adapters, plan contracts or stored records. Existing backend support
may be reused where its translation and capability checks fit the new provider.

Preserve structured validation, tool arguments/results, continuation signatures,
usage and normalized errors. The runner owns retry decisions; an adapter performs
one request and returns retry timing without an independent retry loop. Never
log prompts, source content, keys or raw provider errors. New credentials must
participate in the shared redaction registry.

Run the shared contract cases in `tests/test_models.py`: valid/invalid output,
tool conversations, unsupported capabilities, one-attempt failures and scoped
settings. The controlled provider in `tests/test_pipeline.py` proves a separate
adapter can run through the same pipeline without backend-specific plan fields.
Production provider tests exercise real SDK translations against controlled HTTP
responses. Live account access and model quality require separate authorized
evidence; neither is claimed by those tests.

## Reference contracts

- [Configuration](configuration.md): schemas, defaults, merge/credential rules,
  JSON command output and exit statuses.
- [Collection](collection.md): source windows, required passes, expansion,
  unavailable ancestors and coverage limits.
- [Runs](runs.md), [browser](browser.md), and [storage](storage.md): ownership,
  recovery, pacing, publication and production-dialect limitations.
- [Models](models.md), [queries](queries.md), and [MCP](mcp.md): model contracts,
  pagination, authorization and transport limitations.
