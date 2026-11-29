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

## Add a web formatter

Presentation is explicitly composed independently of collection sites. Implement
`PresentationAdapter` from `audre.presentation.contracts`: a stable `name`,
`supports(SchemaContext)`, and `present(StoredRecord, SchemaContext)` returning
`PresentedContent`. Check both immutable schema version and structure; versions
are entity-local. Current entity configuration is separately identified in the
context and cannot replace a stored schema's meaning.

Return plain body/title/author/link/metric/field values. Do not return HTML, query
storage, fetch URLs, instantiate a collector, or mutate supplied data. Shared
templates own escaping, link validation, identity, dates, ancestry, disclosures
and navigation. Use an observed title only when actually stored. Missing values,
explicit null, numeric zero and empty text have different meanings. Unknown
payload fields remain available through the common raw-data disclosure and full
record inspection.

Register adapters in `PresentationRegistry.adapters`, then register a site with
`register_site(name, adapter, analytics=None)`. Built-in entity defaults map
`facebook_groups` and `reddit_subreddits` to their sites, independently of
collection plans. Explicit entity settings take precedence. Select a site through an entity's
`[presentation] site`, or override just the display selection with an explicitly
configured `adapter`. Unknown registered names fail startup. Unsupported stored
schemas or a formatter failure use generic display with a notice. Optional
package-owned specialized template fragments are not part of the current API;
standard structured fields use the shared templates.

The packaged [`audre.examples.web_extensions`](../src/audre/examples/web_extensions.py)
and [example entity TOML](../src/audre/examples/linkedin.toml) provide a synthetic
LinkedIn-like schema using `message`, `creator` and `category`, a pure formatter,
a compact override, and a separately implemented metrics provider. They are
reference code, not a LinkedIn integration. Execute their end-to-end example:

```sh
pytest -q tests/test_web_extensions.py
```

The test loads actual inherited/replaced/cleared configuration, publishes records,
and follows the ordinary feed/thread/analytics routes. It also covers unsupported
stored versions, a generic formatter with custom metrics, and non-discussion JSON.

For embedding with an initialized `Database` and resolved `dict[str, Entity]`:

```python
from audre.examples.web_extensions import ExampleWebExtensions
from audre.web.app import create_app

registry = ExampleWebExtensions.registry()
app = create_app(database, entities, registry=registry)
```

Ordinary `audre web serve` uses `PresentationRegistry.builtins()`. To ship a new
formatter through that command, add explicit adapter/provider/site registrations
at that composition point, then configure the entity. Register the individual
example classes there; do not call `ExampleWebExtensions.registry()` from
`builtins()`, because the example factory itself calls `builtins()`. No route,
storage, collector, payload rewrite or template change is needed.

## Add an analytics provider

`AnalyticsProvider` independently implements `name`, `supports(schema)`, and
`classify(record, schema)`, returning `post`, `comment`, `reply`, or `record`.
Register it in `registry.analytics`; bind the entity's `presentation.analytics`
or the optional site's analytics default. Display adapters need no analytics
methods. Generic records/dates remain available without a provider.

For additional measures, implement `AggregatingProvider` with `metrics` and
`accumulator(AggregationContext)`. Each `MetricDefinition` names its label, unit,
description, and `missing_policy` (`exclude` or `unavailable`). The per-request
accumulator receives batches of at most 300 detached `AnalyticsRecord` values,
containing the record, immutable schema context and independently classified kind.
Only date-selected records with supported schemas reach the optional accumulator.
These additional source metrics run when their entity is selected. The global
dashboard uses each record's provider for classification and combines common
discussion measures across entities without mixing unrelated custom units.
Keep constant numeric state or bounded series, not source payloads. `finish()`
returns typed `MetricResult` values with eligibility counts; a result is a finite
scalar or an ordered, unique-timestamp series of at most 1000 points. Definitions
and results are limited to 32 registered measures. Use `None` when unavailable.

The example's impressions provider sums explicitly observed current values,
counts zero as eligible and excludes null/absent values. It makes no historical
engagement or rate claim. Missing-policy labels describe behavior the provider
must actually implement. Unsupported schemas remain in generic counts with a
scoped notice. A failure suppresses affected custom measures, including partial
sums; classification failures suppress dependent measures. Exceptions are logged
with sanitized identifiers, not payloads. Implementations are trusted pure
Python extensions, not sandboxed plugins; configuration cannot load arbitrary code.

## Reference contracts

- [Configuration](configuration.md): schemas, defaults, merge/credential rules,
  JSON command output and exit statuses.
- [Collection](collection.md): source windows, required passes, expansion,
  unavailable ancestors and coverage limits.
- [Runs](runs.md), [browser](browser.md), and [storage](storage.md): ownership,
  recovery, pacing, publication and production-dialect limitations.
- [Models](models.md), [queries](queries.md), and [MCP](mcp.md): model contracts,
  pagination, authorization and transport limitations.
- [Web reader](web.md): local serving, views, date filters, metric definitions,
  extension registration and bounded inspection.
