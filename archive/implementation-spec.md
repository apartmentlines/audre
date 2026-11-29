# AUDRE implementation specification

AUDRE stands for **Automated Unified Data Retrieval and Extraction**.

## 1. Purpose, scope, and status

AUDRE is a modular Python system that collects website content through local
Camoufox browsers, processes it through configurable plans, and publishes it for
authenticated, observation-only access through MCP. People and operating agents
control AUDRE through a command interface backed by an importable Python library.

This specification records the agreed behavior and architecture. The
implementation checklist and its acceptance evidence record verification status.
The README provides the developer quick start and follows the interfaces defined
here. For collection behavior, the discussion retrieval enhancement specification
takes precedence where its more detailed requirements apply.

This document governs the implementation. Named commands, flags, configuration
keys, generated filenames, and defaults in sections 4, 8, 9, and 10 are required
interface contracts. Values explicitly marked as placeholders must be supplied
by the operator. Section 12 alone is an illustrative workflow, not executable
syntax or a prescribed site algorithm. Section 14 distinguishes implementation
work from deliberately deferred product choices.

### Initial scope

- Site modules: **Facebook** and **Reddit**.
- Initial entities:
  - **Facebook groups** (`facebook_groups`)
  - **Reddit subreddits** (`reddit_subreddits`)
- Scheduled and agent-controlled execution through the same library and CLI.
- Deterministic Python steps and AI-driven steps with interchangeable contracts.
- Shared relational storage with entity-scoped identity and per-record JSON.
- OAuth-authenticated MCP access to published content and diagnostics.
- Local user and entity-permission administration through the CLI.

Section 12 provides an illustrative collection plan. Actual target lists,
site traversal algorithms, and collection windows belong in plan/site design.

### Design principles

1. Prefer established, reliable software and straightforward operation.
2. Design reusable concepts for any number of instances; one is a valid case.
   Supporting multiple instances does not automatically imply concurrency.
3. Keep site interaction, entity metadata, plan orchestration, model execution,
   persistence, and external interfaces separate.
4. Prefer deterministic behavior where it solves the task. Keep AI-driven
   behavior available where judgment is needed.
5. Prioritize reliability over throughput. Human pacing and sequential plans
   are defaults, with explicit alternatives.
6. Keep deployment choices distinct from application architecture.

### Scope boundaries

The initial architecture does not require hosted browser services, an internal
cron scheduler, a general workflow graph, durable execution checkpoints,
outbound notifications, a web administration interface, or a full-screen TUI.
MCP never provides operational controls. Installable site-plugin discovery and
cloud/proxy services are not initial dependencies.

## 2. Selected technologies and engineering rules

| Concern | Agreed choice |
| --- | --- |
| Language | Python, minimum **3.14**, with a current supported patch release |
| Browser | Local **Camoufox**, using its synchronous Python/Playwright interface |
| Plan concurrency | Synchronous code; worker threads for optional parallel plans |
| Configuration | **TOML**, read using standard-library `tomllib` |
| Application directories | **platformdirs**, following XDG on Linux/Unix and native platform conventions elsewhere |
| Validation | **Pydantic** for configuration, step contracts, and structured results |
| Database access | **SQLAlchemy ORM** |
| Local development database | **SQLite** |
| Schema migrations | **Alembic** |
| Production database | **PostgreSQL or MariaDB**, decision deferred |
| Command interface | **cmd2**, with **argparse** parsing |
| Model backend | **Pydantic AI direct model/provider API**, behind an AUDRE-owned adapter |
| Initial model providers | **OpenAI, Anthropic, Google Gemini, OpenRouter** |
| MCP authentication | **OAuth**, implemented using **Authlib** |

**LiteLLM is excluded.**

All Python implementation, refactoring, testing, and review must follow the
[Python coding skill](/home/hunmonk/.agents/skills/python-coding/SKILL.md) and its
authoritative
[Python coding rules](/home/hunmonk/.agents/skills/python-coding/references/python.md).
The implementer must have access to these sources; they are required engineering
instructions, not assumed knowledge from this conversation. Do not duplicate
their rules or reopen choices they already settle. AUDRE's Python minimum is
3.14 even where the general skill allows older Python versions.

Choose maintained, patched dependency releases and validate the selected
combination on Python 3.14. Dependency versions, HTTP/MCP framework integration,
and packaging details are implementation work. Preserve synchronous plan and
browser APIs; transport-specific integration must not force async throughout
site modules and plans.

## 3. Domain model and responsibility boundaries

| Concept | Responsibility | Does not represent |
| --- | --- | --- |
| Site module | Python implementation of login, navigation, and extraction for a website | Ownership of entity definitions |
| Entity | Reusable metadata definition, collected-data namespace, identity and update rules | A browser session or executable workflow |
| Profile | Execution configuration, selected plans, and browser sessions | A collected-data partition, credential mapping, or authenticated MCP user |
| Plan | Configured workflow using steps, entities, and declared sites | A resumable database process |
| Step | Deterministic or AI-driven operation with explicit inputs and outputs | A separate provider integration |
| Profile run | One invocation of a profile's selected plans, identified by a run ID | One atomic transaction covering all plans |
| Plan attempt | One plan execution within a profile run, with temporary working state and persistent audit history | A durable checkpoint for future execution |
| Record | One stored item with identity, metadata, JSON values, and an optional parent | An entire discussion serialized into one opaque item |
| AUDRE user | Authenticated account with entity access grants | A profile, conversation, or model provider account |

There are two unrelated parent relationships:

- **Entity inheritance** shares metadata defaults between entity definitions.
- **Record parent links** describe nested content within one entity.

Neither relationship merges entities' stored records.

### 3.1 Site modules

Use an explicit registry keyed by stable names such as `facebook` and `reddit`.
Adding a site requires its implementation and registration. Removing its
registration removes it from the available sites without changing unrelated
modules or the core runner. Validate referenced site names before execution.

All modules use a common interface for authentication status and site-specific
retrieval. They expose website mechanics to plan steps and report normalized
outcomes/failures. Exact method signatures are implementation details.

Do not scan directories or automatically discover installed plugins initially.
Keep the interface independent of registration so installable plugins can be
added later.

### 3.2 Entities and metadata inheritance

Store each entity in a separate TOML file referenced by a stable name. Metadata
can include schemas, field descriptions, identity keys, mappings, tracking
policy, URLs, and references to registered Python rules. Entity files contain
configuration; executable rules and browser mechanics remain in Python.

Entities are not required to belong to sites. Plans explicitly declare their
sites independently of their entity references. Multiple plans/profiles may
reuse an entity, and a plan may reference multiple entities.

An entity may have one parent; inheritance chains are allowed, multiple
inheritance is not. Standalone entities need no parent. For example, a
`facebook` metadata definition could provide a base URL inherited by separate
groups and marketplace definitions without establishing mandatory site ownership.

Resolve and validate inheritance before execution:

- Omitted settings inherit; explicit child settings override.
- Merge named metadata fields.
- Replace lists and complete schema/identity-rule definitions.
- Reject missing parents and cycles.
- Keep metadata-inheritance merging distinct from record-update merging.

Use `clear = ["base_url"]` to remove an inherited optional value; the metadata
maps `field_descriptions` and `mappings` can also be explicitly cleared.
Inheriting identity rules does not share the parent's identity namespace.

### 3.3 Profiles and browser sessions

A profile defines execution settings, selected plans, and browser
sessions. Browser storage is separated by **profile and site**. Reuse saved
sessions across runs, and never open one browser-storage directory concurrently
from multiple owners.

Each `run` invocation executes one selected profile. Run multiple profiles by
launching separate instances; there is no internal multi-profile scheduler.
The shell may execute different profiles on successive commands. Initialization,
user administration, diagnostics, and the independent MCP service do not select
or execute a profile unless their command explicitly requires one.

Profiles are configuration, not database-owned records. No profiles table is
required. Audit history may record a profile name/configuration reference as
provenance, but collected records and deduplication are owned by entities.
Changing profiles must not duplicate an entity's data in the shared data store.
There is no requirement for a separate database per profile.

### 3.4 Users

An authenticated account is directly an AUDRE user. Use a stable user identifier
as the authenticated subject and apply that user's entity grants. ChatGPT is
a client acting on the user's behalf, not a separate AUDRE user. Profiles and
browser credentials are unrelated to MCP user identity.

## 4. Configuration and command interface

### 4.1 Configuration

Use TOML for profiles, plans, and entity definitions. Plans describe step
composition and parameters; entities describe reusable metadata. Python supplies
schemas, registered implementations, and executable rules.

Read TOML with `tomllib` and validate configuration with Pydantic before
execution. Choose a TOML writer if generated configuration requires one.
Developer-facing configuration and precedence are defined below. Internal TOML
schema details must preserve these contracts; the pseudo-plan in section 12
is not a final schema.

#### Application settings in `audre.toml`

Keep shared application settings in `audre.toml`:

- **Paths:** Saved data, state, and cache directory selections, using the
  resolution rules below.
- **Database:** Default to SQLite at `audre.sqlite3` inside the resolved data
  directory. Permit an explicit database connection URL for a server database.
  When no URL override is configured, derive the SQLite path from the resolved
  data directory rather than persisting a second, conflicting path.
- **Diagnostics:** Configurable log/event and artifact retention, defaulting to
  30 and 7 days respectively, with independent automatic-deletion controls.
- **Browser identity:** `[browser].identity_mode = "host"` is the default and
  only supported value. Detect the host OS in Python and select the matching
  Camoufox OS for driven browsers; retain automatic canvas/WebGL masking.
  Reject unsupported host operating systems instead of selecting another OS.
- **MCP:** An `[mcp]` table with `listen_address`, `port`, and
  `public_base_url`, as defined in section 9.1.
- **Model providers:** A `[models]` table with global `provider` and `model`
  defaults, plus provider-specific settings. Every plan step can override
  either selection as described in section 8.

Keep plan selection, pacing, execution mode, and browser visibility in profile
configuration rather than duplicating them in application configuration.
Store secrets in environment variables or a selected `.env` file. Profiles do
not map credential variable names or select credential files, and TOML must
not contain secret values. Site modules document fixed credential variable
names; callers supply the appropriate values in the invocation's environment.

Load an optional `.env` from the resolved configuration directory by default.
Support `--env-file <path>` to select a different file for the invocation,
replacing rather than supplementing the default file. Resolve an explicit
relative path against the invocation's working directory. A missing default
file is acceptable; an explicitly selected missing or unreadable file is a
configuration error. Do not search the working directory or its ancestors for
additional `.env` files.

The same default `.env` applies regardless of the selected profile. To use a
different file for a particular run, select it explicitly, for example:
`audre run default --env-file /path/to/account.env`. Changing profiles does not
implicitly change the credential source. This also applies to manual login.

For credential values, existing process environment variables take precedence
over the selected `.env` file. Selecting a file with `--env-file` changes the
file source, not that value precedence. Apply this rule consistently to site
credentials and model/API secrets. This follows the default behavior of
[python-dotenv](https://bbc2.github.io/python-dotenv/reference/) and the
environment-over-dotenv precedence documented by
[Pydantic Settings](https://pydantic.dev/docs/validation/latest/concepts/pydantic_settings/).
Keep the separately specified directory-resolution precedence unchanged:
XDG variables supply platform defaults, not overrides of saved Audrey paths.

In the interactive shell, resolve credentials separately for each command from
the process environment and that command's selected file. File-loaded values
must not become higher-priority process environment values for later commands.
Do not leak a previous command's credential file into the next invocation.

#### Profile settings and plan-name resolution

Generate `profiles/default.toml` with this minimal profile configuration:

```toml
name = "default"
plans = ["collect_facebook", "collect_reddit"]
execution_mode = "sequential"
pacing = "human"
headless = true
```

Use configuration by convention: `plans` contains logical names, not paths.
Resolve each name to `plans/<name>.toml` under the selected configuration
directory. For example, `collect_facebook` resolves to
`<config-dir>/plans/collect_facebook.toml`. Users do not provide the directory
or `.toml` suffix. Resolution is independent of the process working directory
and uses the configuration directory selected by the normal discovery rules.
Report missing or invalid plan names clearly before execution.

Apply the same name-to-file convention to profiles and entities under their
respective directories. A stable name is a logical identifier, not an arbitrary
filesystem path; reject path traversal and inconsistent duplicate identities.
The generated profile's `name` must agree with its filename stem.

The list order controls sequential execution. `execution_mode` accepts
`sequential` or `parallel`; `pacing` accepts `human` or `fast`; `headless` is a
boolean. These settings retain the defaults and restrictions elsewhere in this
specification. Browser sessions remain separate by profile and site under the
state directory. The generated plans require real target configuration before
collection can run.

#### Application directories

Use separate standard user configuration, data, state, and cache locations,
resolved through `platformdirs` with application name `audre`. Follow the XDG
Base Directory Specification on Linux/Unix, honoring valid absolute XDG
environment overrides and using standard defaults when unset or empty. Ignore
relative XDG directory values as invalid. On macOS and Windows, use the native
platform locations selected by the library rather than hard-coding Linux paths.
Use a stable application directory, without per-release version subdirectories.

| Category | Linux default | Contents |
| --- | --- | --- |
| Configuration | `~/.config/audre/` | Application TOML, entity/plan/profile definitions, and optional selected `.env` file |
| Data | `~/.local/share/audre/` | Default SQLite database, including entity records and application account data |
| State | `~/.local/state/audre/` | Persistent browser sessions separated by profile/site, logs, shell history, and diagnostic artifacts |
| Cache | `~/.cache/audre/` | Disposable caches and temporary collection material; never the sole copy of published data or login state |

The corresponding Linux overrides are `XDG_CONFIG_HOME`, `XDG_DATA_HOME`,
`XDG_STATE_HOME`, and `XDG_CACHE_HOME`, each with an `audre` subdirectory.
Diagnostic retention applies only to its managed logs/artifacts, not to every
file in the state directory. Database-backed audit events may remain in the
application database while following their own diagnostic retention policy.

Use the same directory resolver for initialization, interactive commands,
automated runs, and MCP. Print resolved locations during initialization so the
README can describe native defaults without requiring users to guess paths.
Create private application directories and protect credential/session files.
Leave Camoufox-managed browser downloads in the locations managed by that
dependency unless explicitly configured otherwise. Directory portability does
not replace testing browser and service behavior on each supported platform.

#### Explicit directory overrides and discovery

Support `--config-dir`, `--data-dir`, `--state-dir`, and `--cache-dir` on `init`
and other command invocations. Each flag selects the complete application
directory for that category; do not append another `audre` component. These
overrides work independently of XDG or native platform defaults.

Resolve configuration first: use `--config-dir` if supplied, otherwise the
platform/XDG configuration location. Read the application configuration there.
Do not maintain a hidden global installation registry or save a pointer elsewhere
to redirect future commands to the most recently initialized setup.

For data, state, and cache directories, apply this precedence:

1. An explicit command-line directory override for the current invocation.
2. The directory saved in the selected application configuration.
3. The platform/XDG default when no saved value exists.

On initial setup, save the resolved data, state, and cache directories in the
application configuration. Normalize saved paths to absolute paths; relative
command-line paths are resolved against the invocation's working directory so
later commands do not depend on the original working directory. Runtime
overrides do not rewrite saved configuration or move existing data.

If configuration is in a custom location, later commands need only
`--config-dir` to rediscover all saved directory choices. If configuration stays
in its default location, no directory flags are needed on later commands even
when the other categories use custom paths. For example, this agreed setup
syntax selects four complete directories:

```text
audre init --config-dir /srv/audre/config --data-dir /srv/audre/data --state-dir /srv/audre/state --cache-dir /srv/audre/cache
```

Later invocations select `/srv/audre/config` with `--config-dir`; the remaining
paths come from its configuration unless explicitly overridden. Apply the same
resolution rules to the interactive shell, automated runs, and MCP startup.

Flags provided when launching the shell establish its invocation defaults.
An explicit flag on a shell command overrides that default for that command
only; subsequent commands return to the shell defaults. In direct invocations,
accept the documented flags after the command and its positional arguments,
as shown in the README. No command may silently persist a runtime override.

### 4.2 Library and cmd2 interface

All business operations live in an importable Python library. The CLI handles
parsing, dispatch, presentation, and exit behavior.

Use cmd2 as the common shell framework for **all** command-line operations.
Interactive use provides help, history, contextual completion, and appropriate
confirmations. Use argparse for argument parsing.

Direct commands do not enter the interactive command loop, but may prompt when
attached to a terminal. `--non-interactive` prohibits prompts; absence of an
interactive terminal must also prevent indefinite prompting. Cron and agents
use this mode. Share command definitions and library operations between modes.
Provide machine-readable output and meaningful exit statuses alongside
human-readable interactive output. Failed and deferred work must be
distinguishable from complete success and from each other.

The agreed launch and profile-run commands are:

- `audre`: open the interactive cmd2 shell.
- `help` and `help <command>` inside the shell: show available commands and
  their usage; `exit` leaves the shell.
- `run <profile-name>` inside the shell: run the selected profile.
- `audre run <profile-name>`: run that profile directly without entering the shell.
- `audre run <profile-name> --non-interactive`: run without prompts, suitable
  for cron and agents. For example, `audre run default --non-interactive`.

Resolve a profile name by convention to
`<config-dir>/profiles/<profile-name>.toml`; callers need not supply a path or
extension. Use the same configuration resolution and library operations in
both shell and direct execution. In noninteractive execution, reuse saved
sessions and attempt configured credentials when needed. If human login
assistance is still required, log a warning and defer that plan immediately,
then continue other plans according to the execution policy.

Profile execution accepts these optional overrides in both direct commands and
the interactive shell:

- `--headed`: use a visible browser instead of the profile's headless setting.
- `--pacing human|fast`: select the pacing policy for this run.
- `--execution-mode sequential|parallel`: select how this run schedules plans.

For example, `audre run default --headed --pacing fast` runs the default profile
visibly with fast pacing. Explicit flags take precedence over the corresponding
profile settings for the current run only; omitted flags retain profile values.
Do not rewrite the profile TOML. Overrides remain subject to the same execution
constraints, including disjoint sites for parallel plans and correctness waits
in fast mode.

Manual site login uses `audre login <profile-name> <site-name>`, or
`login <profile-name> <site-name>` inside the shell. For example,
`audre login default facebook` opens a visible browser with the default
profile's persistent Facebook session. Resolve the site name through the
site-module registry, navigate to its login flow, and allow the user to
complete login, including any required additional verification. Verify login
through the site module and persist the session for subsequent runs. This
command performs login only; it does not execute the profile's plans. Respect
the existing exclusive ownership rules for browser session storage. If another
command owns that profile/site storage, decline rather than opening it a second
time. This explicit human-login command requires an interactive environment;
unattended automatic login remains part of `run`.

Configuration validation uses `audre validate <profile-name>`, or
`validate <profile-name>` inside the shell. For example, `audre validate default`
checks the selected profile, its referenced plans and entities, and required
settings without executing any plan. Resolve configuration using the same
conventions as execution; report missing references, invalid schemas, and
inconsistent settings with the relevant file and field. Do not launch browsers,
call models, or attempt site logins. Return a successful exit status when valid
and a nonzero status when validation fails. Configuration validity does not
assert that a saved site session or remote service is currently available.

Validate what the selected operation needs. An unset MCP public URL must not
block collection, optional site credentials must not block saved-session reuse,
and unused model providers must not require API keys. Validate selected plans
before executing any of them; a configuration rejection is distinct from a
runtime failure within a valid plan.

User administration, MCP serving, and diagnostic command names are defined in
their respective sections. Output schemas and detailed exit-code assignments
are documented in `docs/configuration.md` and `docs/diagnostics.md`. A separate
HTTP control API is not required.
MCP is a separate observation interface.

### 4.3 Initialization

Provide `audre init`, also available as `init` in the common interactive shell,
to perform initial local setup through the shared Python library. It must:

- Create the required configuration directories and starter configuration.
- Initialize the local SQLite database through Alembic migrations.
- Save selected data/state/cache directory paths in application configuration,
  following the override and discovery rules in section 4.1.
- Supply clearly labeled example entity and plan definitions and a starter
  profile referencing those examples, so developers have an editable starting
  point rather than creating every file manually.
- Report the files/database created and the remaining configuration steps.

Initialization does not execute collection plans. Examples must not imply that
real target lists or credentials have already been configured. Repeated
invocation must not overwrite edited configuration, erase data, or replace
credentials; handle existing state explicitly and report conflicts clearly.
Use the selected database configuration when revisiting an existing setup;
never silently replace a configured connection with a new default SQLite file.
The initial installation and package data must support the README's editable
install and contain the generated templates and Alembic migrations.

Use the application directories in section 4.1. Under the selected configuration
directory, generate this layout:

```text
audre.toml
.env.example
entities/
  facebook_groups.toml
  reddit_subreddits.toml
plans/
  collect_facebook.toml
  collect_reddit.toml
profiles/
  default.toml
```

`audre.toml` holds application settings and the saved directory paths. Entity
files hold reusable metadata, identity rules, and payload definitions or schema
references. Plan files hold workflow composition and target lists. The default
profile selects the starter plans and execution settings. `.env.example`
documents optional credential variables without containing actual secrets.

Use the stable entity names `facebook_groups` and `reddit_subreddits`, with
display names "Facebook groups" and "Reddit subreddits" respectively. The
`collect_facebook` plan references `facebook_groups`; `collect_reddit` references
`reddit_subreddits`. The `default` profile selects those two plans. Entity names
used in permission commands match these same stable names. Generated examples
are general-purpose: business topics and specialized entities belong in
user-authored configuration, not the default initialization templates.

Label generated collection definitions as starter examples. Require real targets
to be configured before they can execute; initialization itself performs no
collection. Both `plans/collect_facebook.toml` and `plans/collect_reddit.toml`
contain a top-level `targets = []` setting. Developers populate it with Facebook
group URLs or subreddit URLs respectively. The starter workflow consumes that
list as its collection targets; it must not embed real targets in site code or
require developers to edit workflow steps simply to change the target list.

`audre validate <profile-name>` reports an empty target list in any selected
starter plan as a configuration error, naming the plan file and `targets`
field. Perform the same validation before execution, before launching a browser
or starting collection. An empty target list is not a successful no-op.
Unselected starter plans may remain unconfigured. This requirement applies to
these collection examples, not to every possible kind of plan.

Generated examples must contain the complete entity/workflow definitions so a
developer can configure initial collection by editing targets, profile settings,
and model settings where needed. `.env.example` must document the supported
fixed credential variables. Internal schema and variable-name implementation
details must follow these contracts; they do not require additional user design
decisions to describe the quick start.

### 4.4 User and permission administration

Provide the following commands, also available inside the shell by omitting
the `audre` prefix:

| Command | Behavior |
| --- | --- |
| `audre users add <username>` | Create a user after prompting for a password and confirmation with input hidden. New users have no entity access. Reject an existing username without changing it. |
| `audre users list` | List users and their entity grants without credential material. |
| `audre users passwd <username>` | Set a new password for an existing user, prompting for the new password twice with input hidden. This also provides local administrative password recovery. |
| `audre users delete <username>` | Name the account and request explicit confirmation before deleting it. Declining leaves it unchanged. |
| `audre users grant <username> <entity-name>` | Grant read access to the named entity. Repeating an existing grant is harmless. |
| `audre users revoke <username> <entity-name>` | Remove read access to the named entity. Repeating a removed grant is harmless. |

For example, `audre users add alice` creates the account Alice uses in the
OAuth login when authorizing ChatGPT. The same command creates the first user;
there is no default account or password and initialization creates none.
Entity grants resolve the configured stable entity names even before any
collection has published records; granting access must not require a dummy run.

Tab completion must suggest existing users and entities. For automated password
enrollment or changes, support `--password-stdin` to read the password from
standard input instead of prompting; never accept a password as a command-line
argument. For automated deletion, require `--yes` as explicit confirmation.
Noninteractive commands must fail clearly when required input or confirmation
is absent rather than waiting for a prompt. Unknown users/entities and invalid
input produce clear errors and nonzero exit statuses without partial changes.

Store password hashes using an established password-hashing implementation,
never plaintext passwords. Password changes invalidate existing login sessions
and token grants for that user and require fresh authentication. Deletion
removes the user's permissions and invalidates its authentication grants;
subsequent MCP access must be denied even if an old token has not expired.
Deleting a user does not delete entity data or operational audit history.
Never include passwords in history, logs, diagnostics, or command output.

Keep administration in the shared Python library. These commands are local
administrative operations for a trusted operator with access to the installation;
entity read grants do not confer administration rights. Do not expose
administration through MCP. Authorization-service initialization belongs behind
the `init` and `mcp serve` setup flow in sections 4.3 and 9.1,
without additional manual database provisioning. A small login/consent flow for
OAuth is distinct from a web administration interface.

## 5. Plan architecture and execution

One profile invocation creates a run ID and one plan attempt for each plan it
executes. Correlate step events, retries, results, and diagnostics with both the
run and the relevant plan attempt. A transient retry within an attempt does not
create a durable checkpoint. Later invocations create new runs and attempts.
Run summaries preserve individual outcomes, including failures and login
deferrals; completion of the scheduling loop does not imply every plan succeeded.

### 5.1 Step contracts and composition

Plans are editable pipelines with structured inputs and results. Support adding,
removing, reordering, and replacing steps. Each step has a stable identifier,
an implementation reference, settings, and explicit input/output contracts.

There are exactly two plan-level implementation categories:

| Step kind | Behavior |
| --- | --- |
| Deterministic | Executes Python-defined control flow; the script may explicitly invoke shared model execution when its work requires it |
| AI-driven | Receives an objective, inputs, available tools, and expected output; the AI decides how to obtain the answer |

Both kinds satisfy the same contract, including semantic meaning, so one can
replace the other without changing downstream expectations. A common development
path is to replace a repeatable AI-driven operation with tested Python behavior.
This is a development activity, not automatic runtime code generation.

Both step kinds receive the effective provider/model selection in their
execution context and may override the global defaults. A Python-controlled
step may call a model through the shared execution interface; the category
describes control flow, not a guarantee that model-dependent results are
deterministic. Changing a step's implementation kind does not require changing
its model-selection configuration.

Use Pydantic to validate configuration, step inputs/outputs, and model results.
Generate JSON Schema where needed. Test replacements against recorded examples
and expected outcomes; matching data shapes alone is insufficient.

Compose meaningful operations in TOML. Support ordered sequences, simple
conditions, and bounded loops with explicit stopping conditions and limits.
Conditions may use validated outputs of either step kind. Delegate more complex
decisions to AI-driven steps rather than building a general workflow graph.

There is no separate plan setting for single-call versus iterative AI tool use.
The AI chooses whether and which tools to request. AUDRE executes those requests,
returns results to the model, and continues until a result or runtime stop
condition. The runtime preserves ownership, pacing, validation, and error policy.
The execution loop and limits are implementation details.

### 5.2 Execution modes and ownership

Default to sequential plans in declared order. An explicit configuration or
CLI switch enables parallel plans within the selected profile.

Parallel plans must declare disjoint site sets. Reject an overlapping selection
before launching it; two different groups on the same website still count as
the same site. A multi-site plan conflicts with any concurrent plan using one
of its sites. Sequential plans may reuse a site.

Use synchronous worker threads for parallel plans. Each worker owns its
Camoufox/Playwright objects and SQLAlchemy session/transaction scope. Do not
share browser objects or mutable ORM sessions across threads. Route browser
actions requested by scripted or AI-driven steps through the owning worker.
Multi-site browser lifecycles and worker limits are implementation details.

Parallelism, pacing, and visibility are independent settings. The defaults are
sequential, human-paced, and headless; selecting one alternative does not
implicitly change the others.

### 5.3 Separate locking responsibilities

| Lock/boundary | Required behavior |
| --- | --- |
| Profile execution | Only one active run per resolved profile in an installation. Decline overlapping starts immediately with “profile already running” and a distinct CLI outcome; do not queue or interrupt the existing run. |
| Browser storage | Only one browser owner per profile/site storage directory. |
| Entity publication | Only one writer per entity across every profile/process, through commit or rollback. |

Different profiles may run independently, including collecting for the same
entity. They share its data and deduplication, but **cannot write to it
concurrently**. The profile lock alone does not enforce entity exclusivity.

Before modifying entity records, tracking, or revisions, acquire exclusive
write ownership. For a multi-entity publication, acquire all affected entities
in consistent order and publish the plan atomically. Keep uniqueness constraints
as a separate data-integrity guarantee. Entity-lock mechanism and contention
behavior remain engineering details; readers and writers must never see partial
publication.

Profile locks identify the resolved configuration/profile, not just a display
name such as `default`. Browser locks identify the actual storage directory;
entity locks identify the shared database and entity. Alternate CLI paths must
not bypass ownership of the same underlying resource. Release locks on normal
exit and recover stale ownership after process death without allowing two live
owners. Mechanisms are implementation details, not durable plan checkpoints.

### 5.4 Temporary execution state and atomic publication

There are no durable plan checkpoints and no cross-process resume command.
Keep intermediate results and execution position temporary. In-process retries
and interactive pauses may continue using that temporary state.

Publish collected results only after the entire plan succeeds, using a short
database transaction. Include associated identity tracking and revisions in the
same atomic publication. Do not hold a transaction open while browsing or
calling models. Larger collections may use temporary storage, but that storage
is not resumable execution state and is not exposed as collected data.

This transaction boundary is per plan attempt, not per profile run. One plan's
failure never rolls back another plan's successful publication. Short reads of
published tracking data must also finish before long browser/model operations;
an ORM session must not accidentally leave a read transaction open throughout
collection. Reconcile updates against the current committed entity data after
acquiring publication ownership, rather than applying stale merged snapshots.

On failure, cancellation, or unattended login deferral, discard partial results.
After a crash, ignore and clean up abandoned temporary data. Each later attempt
starts from the beginning. Results committed successfully before a crash remain
valid. Prior successful collections and persistent browser sessions remain.

Audit events persist independently of collection success. They explain what
happened but are not used to reconstruct an interrupted execution. A restart
may repeat browsing and paid model calls; it cannot undo external effects.

### 5.5 Failures and authentication interruptions

| Outcome | Behavior |
| --- | --- |
| Transient failure | Retry safe work with exponential backoff and finite limits; honor server retry timing. Log attempts and next retry time. |
| Browser HTTP 429 | Pause affected site traffic with durable, configurable global/per-site cooldown; resume verified read units without consuming ordinary retries or publishing partial work. Continue until recovery or cancellation. |
| Retry exhaustion | Fail that plan, discard partial results, retain diagnostics, and continue other plans. |
| Hard failure | Stop that plan; retain the error/traceback and discard partial results. Do not run dependent steps with invalid/missing outputs. Continue other plans. |
| Authentication required | Log a warning, attempt available credentials, then use interactive assistance or unattended deferral as specified in section 6. |
| Unattended login deferral | Record awaiting-login status, discard partial results, and continue other plans. This is not a failed plan. |

Unrelated parallel plans continue after another plan fails. A transient wait or
interactive authentication pause is not itself a terminal failure.

Translate known site/provider failures into shared categories while retaining
diagnostic detail. An exception alone does not imply a script defect. Do not
blindly retry unknown exceptions or repeatedly submit rejected credentials.
Classify model refusals, invalid outputs, access denials, and similar cases
during implementation.

Coordinate provider-SDK and runner retry ownership to avoid multiplying
attempts. Retry only operations safe to repeat. Backoff parameters, jitter,
and time/attempt limits are configurable implementation details. Fast pacing
never disables required retry or readiness waits.

## 6. Browser interaction, pacing, and network access

### 6.1 Sessions, visibility, and credentials

Use local Camoufox browsers through the synchronous Python API. Run headlessly
by default, with a visible developer mode for observing execution and manual
interaction. Use Camoufox's browser identity defaults unless a concrete need
requires an override.

Use Camoufox's persistent-context mechanism (`persistent_context=True` with a
`user_data_dir`) for each profile/site's browser storage, verifying the API
against the selected release. See the
[Camoufox usage documentation](https://camoufox.com/python/usage/).
Browser-state persistence and fingerprint configuration are separate concerns:
a persistent directory alone does not establish browser identity continuity.
Test authenticated session reuse across browser restarts on the intended sites,
including any supported headless/visible handoff, rather than assuming stored
state guarantees that a site will retain the login.

Optional site credentials come from environment variables or a selected
`.env` file. Existing environment values take precedence. Resolve available
credentials from the invocation's environment and selected file at startup
and retain availability in runtime state. Site modules define supported fields,
fixed variable names, and login procedures; there is no per-profile credential
mapping. Browser sessions remain separated by profile and site.
Missing credentials do not prevent reuse of a valid saved session.

Keep `.env` files and browser authentication state out of source control and
restrict their filesystem access. Never put passwords, cookies, or tokens into
results, model prompts, logs, diagnostics, or MCP responses.

### 6.2 Login behavior

1. Reuse the saved site session and continue if authenticated.
2. If authentication is missing/expired, persist a warning identifying the
   affected site, profile, plan, and step. Expose recovery status through MCP.
3. Attempt a supported automatic login when credentials are available; verify
   success and retain the refreshed session.
4. If a person is still needed:
   - **Interactive run:** Pause affected work, explain the need, and present
     the login page in a visible browser. After verified login, continue the
     active attempt using temporary in-process state.
   - **Unattended run, including cron:** Immediately defer the affected plan,
     discard its partial results, and continue other plans. Do not wait for
     input or open an interactive browser.
5. Preserve the original warning and record recovery when authentication is
   restored. A later run of a deferred plan starts from the beginning.

Human assistance may be needed for unsupported flows, rejected credentials, or
two-factor verification. Authentication warnings must not inflate error or
failed-plan counts.

Do not assume a running headless browser can become visible in place. Verify
the selected Camoufox version's handoff behavior; a browser relaunch must
preserve session storage while the Python process retains temporary plan state.
If that process exits, the next attempt restarts. Developer pause/cancel controls
and the login-completion signal remain implementation details.

### 6.3 Shared pacing policy

Use a shared, replaceable pacing policy; do not scatter fixed sleeps through
site modules. Modules identify meaningful browser actions or work units.

- **Human-paced (default):** Aim for a person's working pace, including
  inter-action delays, review time, and pauses during sustained work.
- **Fast (explicit opt-in):** Remove intentional pacing and optional input
  humanization delays while retaining correctness, authentication, and
  recovery waits.

Human-paced behavior covers mouse movement, realistic scrolling, and baseline
inter-action delays with bounded variation. Support paced typing where useful;
bulk entry remains appropriate when the interaction calls for it. The reference
of a person browsing for eight hours describes pace, not a fixed run duration.

Prefer selected-release Camoufox capabilities before adding compatible
extensions or custom behavior. Validate mouse, typing, and scrolling support in
that released package/browser pair; do not assume development-branch features
are available. Avoid duplicating delays already supplied by the browser library.
Input humanization alone does not establish plan-level pacing.

Rates, distributions, scroll increments, review delays, and breaks require
calibration. Log selected mode and wait reasons/durations. Make pacing waits
interruptible. Reduced gating is a reliability objective to evaluate, not a
guaranteed consequence.

### 6.4 Network configuration

Initially use the host's normal internet connection. No residential proxy
service is required. Keep network configuration extensible to proxies,
including future residential IP services, without redesigning plans or modules.
Provider choice, rotation policy, and exact proxy configuration remain deferred.

The browser may later run on a cloud host; interactive-login access will need
appropriate deployment support. Host placement and ingress are operator choices.

## 7. Storage, identity, and nested content

### 7.1 Database boundary

Use SQLAlchemy with explicit transaction/session ownership and Alembic schema
migrations. Keep types and queries portable where practical and isolate
backend-specific behavior. SQLite is the local-development default.
PostgreSQL versus MariaDB remains deferred.

Validate the chosen production dialect and migrations before production use;
SQLite checks alone do not establish server-database behavior. Changing the
connection URL does not transfer data. Data transfer is separate from schema
migration.

### 7.2 Shared records

Use shared tables, not a table hierarchy mirroring each website. Each post,
comment, or reply is an individually addressable record.

The following are logical fields; exact physical names and related provenance
tables remain implementation details.

| Field | Meaning |
| --- | --- |
| Record ID | AUDRE's internal primary key |
| Entity ID | Required data owner/namespace and filter; never substituted with an inherited parent entity |
| Source identity | Source ID or composite identity defined by the entity; unique within that entity, independent of profile |
| Parent record ID | Nullable reference to the immediate parent in the same entity; SQL NULL for a true root or an explicitly confirmed unavailable parent |
| Source parent identity | Source reference used to resolve the internal parent |
| Source root identity | Separate reference to the discussion root for a child record |
| Parent availability | Root/resolved/unavailable status, with reason and verification time for confirmed unavailable ancestry |
| Source-posted time | When the source says the individual item was posted; unknown stays unknown |
| Source-modified time | Source change time, when available |
| Retrieved time | When AUDRE observed the content |
| First published time | When the record first became available in AUDRE after successful publication |
| Content-change time | When a published content change became available in AUDRE |
| Provenance | Source/target, collecting plans/runs, and profile name through execution history where useful |
| Schema reference/version | Identifies the entity payload definition used to interpret the content |
| JSON payload | The record's actual content values |

Index identity, entity/time filters, and parent references for supported queries.
Do not infer data ownership from a collecting profile. Identity uniqueness,
tracking, and publication are entity-scoped across all profiles.

### 7.3 Values versus field descriptions

The entity defines its JSON structure and field meanings through metadata and
a referenced validation schema. One entity may store only `content`; another
may also store author details or source-specific fields.

A record contains values, for example:

```json
{"username": "example_user", "content": "Example message"}
```

Definitions such as “username identifies the author” belong to the entity,
not each record's JSON or duplicated per-record description columns.

MCP returns the entire stored payload plus shared record metadata. Include
field descriptions/schema metadata once per entity/schema in the response's
top-level metadata section. Do not repeat definitions inside individual results.
Schema evolution must preserve interpretation of stored values.

Shared columns provide initial filtering and ordering. Arbitrary querying
inside entity-specific JSON is not an initial requirement.

### 7.4 Parent relationships

Collect accessible parents before children. A child's parent must already be
published or have been collected earlier in the same attempt, unless explicit
source evidence establishes the unavailable relationship described below. Insert
parents before children within atomic publication and enforce valid references.

A reply points to the item it directly answers, not automatically to the root
post. Source references establish hierarchy; timestamps establish chronology.
Reject cross-entity links, cycles, and self-parenting. If an ancestor is explicitly
confirmed unavailable, retain its source parent/root identity, reason and dated
evidence without inventing a record. The child may have a null local parent link;
query metadata must distinguish it from a true root. Later collection resolves
that link atomically under publication ownership, preserving revision and
observation provenance. Unexplained missing parents remain failures.

Later runs may add children to existing parents, regardless of which profile
collected those parents. Order siblings by source-posted time with a stable
record-ID tie-breaker and defined handling of unknown dates.

### 7.5 Existing-record policy

Each entity has an inheritable, overridable policy; **update** is the default.
All policies insert previously unseen identities.

| Policy | Existing identity |
| --- | --- |
| Skip | Leave the stored record unchanged |
| Update | Update explicitly collected fields without retaining prior content versions |
| Version | Apply updates and retain prior versions when the resulting content changes |

For update/version, preserve omitted fields. Explicit empty or null values may
clear a field where its schema permits; omission means “not collected.”
Validation must not fill absent update fields with defaults that erase stored
values. New records still require valid creation fields.

Compare merged content before recording a revision or advancing content-change
time. Unchanged recollection or omission alone is not a new content version.
Record revision history is separate from operational audit history.

Apply inserts, changes, revisions, and identity tracking only on whole-plan
publication. Failed/deferred attempts never mark partial items as collected.
Detailed nested-object merge and comparison rules remain implementation details.

## 8. Shared model execution and provider adapters

The plan runner and Python library callers use AUDRE's shared model execution
capability. An external operating agent can run plans through the CLI without
independently producing and submitting step answers. Direct model calls from
the CLI are deferred and are not part of the initial implementation or README
quick start. MCP never exposes model execution.

Use Pydantic AI's **direct model/provider interface** synchronously behind an
AUDRE-owned adapter. Keep model execution separate from plan orchestration;
do not couple plans to Pydantic AI's high-level agent framework.

AUDRE owns:

- Request/result and tool-conversation contracts.
- Model selection/settings, available capabilities, usage information, and errors.
- Output validation, retry ownership, diagnostic correlation, and tool dispatch.
- Any stored result/diagnostic representation, subject to the temporary-state
  rules in section 5.

Contain Pydantic AI imports and conversions inside its backend adapter. Do not
persist framework-specific agent state or make its serialized history AUDRE's
storage contract. Preserve information required for supported structured
outputs and tool conversations; reject unsupported capabilities explicitly
instead of silently dropping information.

Initially support **OpenAI, Anthropic, Google Gemini, and OpenRouter**, registered
as `openai`, `anthropic`, `google`, and `openrouter` respectively. Configure
model choices. For OpenRouter, validate the selected model's capabilities rather
than assuming all models expose the same features.

Define the global defaults in the `[models]` table of `audre.toml` using
`provider` and `model`. Initialization leaves both unset, with commented
placeholders explaining how to supply them; it does not choose a provider or
model. A step that needs a model must resolve both values from defaults or
overrides. Python steps that do not call models may run without them.
Every plan step, regardless of implementation kind, may contain its own
`provider` and/or `model` setting. Resolve each field from
the explicit step value when present, otherwise from the global default.
Validate the resulting provider/model combination; do not silently replace an
invalid combination or fall back to another provider. When changing providers,
the step author must ensure the effective model is valid for that provider.

Pass the resolved selection to the step's execution context, including when
calling a Python script. Model requests made through that context use the
resolved selection. An override alone does not trigger a model call, and steps
that never call a model do not require model credentials. Credentials remain
in the invocation's environment or selected `.env`, not step configuration.

Check model requirements known from configuration during validation. If Python
code decides dynamically to make a model call, validate the effective selection
and credentials at that call boundary before making the request. Do not reject
all Python steps simply because they could theoretically invoke a model.

Use a provider registry and common contract. Adding a provider requires
configuration/registration, an adapter only when existing backend support is
insufficient, and reusable contract tests. Existing plans and unrelated
adapters should not change for already-supported capabilities. Keep provider
settings scoped to their adapters and unused dependencies optional where
practical. Document the extension process.

Keep backend selection replaceable so future official-SDK adapters can implement
the same contract without changing plans or migrating framework-specific state.
A second backend is not required initially. LiteLLM must not be used.

## 9. MCP: observation, queries, and authentication

### 9.1 Service boundary

Run MCP independently of collection jobs so it can serve existing data between
runs. Expose an authenticated remote interface usable by ChatGPT and other
authorized MCP clients.

Start the service with `audre mcp serve`, or `mcp serve` inside the shell.
Run it in the foreground until stopped; external process supervision is a
deployment concern. Load the same application configuration and database as
the collection commands, without selecting or executing a profile.

Configure the listener and externally reachable origin in `audre.toml`:

```toml
[mcp]
listen_address = "127.0.0.1"
port = 8000
public_base_url = "https://audre.example.com"
```

The address and port shown are the starter defaults. The public URL is an
illustration that the operator must replace; initialization leaves it unset.
Require a valid public HTTPS base URL for `mcp serve`, but do not require MCP
configuration for local collection. The same service exposes the MCP endpoint
at `/mcp` and the OAuth login, authorization, token, and discovery endpoints.
Use the configured public base URL consistently when constructing advertised
external URLs, including OAuth issuer/resource identifiers, rather than the
local listener address. Print the MCP connection URL at startup.

The operator supplies HTTPS ingress through a tunnel or reverse proxy and
forwards requests to the listener. Audrey does not provision or manage that
ingress. MCP and OAuth share the configured public base URL; the initial
deployment contract uses a dedicated origin without a URL path prefix.

For local development, `audre mcp serve --no-auth` (or shell `mcp serve --no-auth`)
explicitly disables authentication. This mode requires a loopback listener IP,
rejects non-loopback listeners and non-loopback HTTP Host/Origin headers, and
does not require `public_base_url`, users, grants, or OAuth setup. It exposes
the same observation-only tools with trusted local access to all entities and
local diagnostics, including unscoped events. Do not advertise OAuth endpoints
in this mode. Print a clear local-development/no-auth startup notice and the
local MCP URL. The flag applies only to this invocation; authenticated OAuth
serving remains the default. Do not expose this mode through public ingress.

MCP permits reading published content, record context, diagnostics, and execution
status. It must not start/cancel/retry plans, control login, edit configuration,
manage users, toggle modules, or execute model calls. Reads never trigger
collection work. Temporary pipeline results are not collected-data responses.

Hosting, process supervision, and HTTPS ingress/tunnel choices are deployment
decisions, not requirements for a particular provider or host.

### 9.2 Query contract

Support record-ID lookup and filters for entity, relevant provenance, and time.
Keep the meanings of time filters explicit:

- Source-posted time answers when content appeared on the source.
- AUDRE first-publication time answers what became newly available to the client.
- AUDRE content-change time answers which stored items changed.

An old post discovered today is new to AUDRE today. Do not substitute source
time for publication time in incremental queries.

Use UTC semantics, deterministic ordering, pagination, and continuation
cursors. Design cursors for timestamp ties and concurrent publication without
silently missing records. The service need not maintain per-client last-read
state; clients supply their timestamp/cursor.

Offer two modes:

| Mode | Response |
| --- | --- |
| New records only | Records matching the requested entity/time filters |
| New records in context | The same matches plus every accessible stored ancestor up to the root or an explicitly unavailable boundary, even if the ancestors predate the cutoff |

Context is the upward parent chain, not all siblings/descendants or historical
content revisions. All ancestors belong to the same entity as the match.
Preserve IDs/parent links, label matches separately from context-only records,
and deduplicate shared ancestors within a response.

Expose confirmed unavailable-parent source references and dated evidence without
inventing an ancestor body or treating the child as a root. Apply entity
authorization to these relationships and all returned context/schema metadata.

Paginate matching records with their full context. Older ancestors do not
advance the new-record cursor or become new matches. Ancestors may repeat
across pages so clients need not cache earlier discussions. Do not silently
truncate required chains; define response-size handling during implementation.

Each response includes complete record JSON values and shared metadata, plus
top-level entity field definitions as specified in section 7.3.

### 9.3 Authentication and authorization

Use OAuth with Authlib. Integrate AUDRE's user store, login/consent, token
persistence, and MCP discovery/registration through supported library interfaces.
Do not implement OAuth grant logic or token security from scratch.

The authenticated subject is directly the AUDRE user. ChatGPT is the OAuth
client. Validate tokens before protected requests, including issuer, audience,
expiry, and applicable permissions. Enforce the user's current active status
and entity grants; deletion or revocation must not remain ineffective merely
because an old token has not expired.

Authentication does not grant all entities automatically. Data queries, schema
metadata, ancestor expansion, diagnostics, and counts must respect entity
permissions. Profile names may be diagnostic filters but are not access-control
boundaries.

These user/grant checks apply to authenticated serving. The explicit loopback-only
development mode in section 9.1 uses trusted local observation access instead.

For diagnostics involving multiple entities, filter/redact unauthorized detail.
Derive remote run summaries and counts from the caller's permitted data; a
profile filter never grants access. Events with no authorizable entity scope
remain available to the trusted local CLI and are not exposed through MCP
merely because a caller is authenticated. Any future broader operational access
requires an explicit permission design rather than an implicit all-users grant.

Observation-only describes MCP application capabilities. OAuth login, consent,
token issuance/refresh, and related authentication-state writes are necessary
protocol operations, not permission to mutate collected data or control plans.

Verify the complete ChatGPT flow during implementation: authorization code with
PKCE, discovery, client registration, audience/resource handling, and token
expiry/refresh. Library selection alone does not establish interoperability.
Credential enrollment and local password recovery use section 4.4's commands.
HTTP integration and token lifecycle mechanics are documented in `docs/mcp.md`;
the setup flow must not require undocumented manual OAuth database edits.
Generate and securely retain any service-owned signing/session material needed
by that integration automatically. Do not require an operator to invent token
secrets or lose authentication state merely because the service restarts.

## 10. Diagnostics and retention

Persist structured events independently of plan-result publication. Include
timestamps, entity where applicable, run/plan/step/site identifiers, and profile
name as provenance. Capture:

- Attempted operation, expected/observed outcomes, errors, and stack traces.
- Step/run transitions, authentication handoffs, recovery, retry attempts,
  next retry time, exhaustion, and terminal outcomes.
- Runtime/dependency versions and relevant redacted configuration.
- Optional screenshots, page snapshots, and browser traces under explicit
  capture controls.
- A diagnostic export with a readable summary and supporting evidence for
  AI-assisted troubleshooting.

Exclude passwords, session cookies, tokens, and other authentication secrets.
Control capture/export of sensitive page content. Export does not automatically
send evidence to an AI service.

Opt-in browser evidence records the final owned page before an attempt closes
its contexts. Page capture requires passive authenticated-state evidence and
excludes login pages and password fields. Snapshots contain redacted visible
text; viewport screenshots mask inputs, embedded content and sensitive text.
Browser action traces record bounded operation/timing/error metadata without
URLs, selectors, input values or raw network traffic. They are AUDRE JSON traces,
not Playwright archives. Capture limitations and unavailable evidence are explicit;
diagnostic capture failures do not change the collection outcome.

Provide local diagnostic commands through the shared library and cmd2 shell
(omit the `audre` prefix inside the shell):

| Command | Behavior |
| --- | --- |
| `audre status` | Show current and recent run status, including run IDs, profile provenance, and terminal or waiting state. |
| `audre logs` | Read structured operational events; support `--run <run-id>`, `--entity <entity-name>`, `--severity <level>`, `--since <timestamp>`, and `--until <timestamp>` filters. |
| `audre diagnostics export <run-id>` | Export a readable summary, that run's logs, and available debugging evidence for troubleshooting. |

Report the generated bundle path after export. Preserve redaction rules and
identify expired or unavailable evidence rather than implying the bundle is
complete. These commands complement MCP observation and do not execute plans
or retry failed work. Apply the shared human/machine output conventions.

MCP must expose both historical events and current execution/recovery status.
Allow filtering by entity, profile name, time, plan, site, severity/category,
and status, plus incremental retrieval by stable event ID/cursor. Include
attempt counts, scheduled retries, artifact identifiers/availability, and
separate warning/error summaries. Polling is sufficient for initial live
visibility; push/subscriptions are not required.

`audre status` and `--run` filters use the profile run ID defined in section 5;
include the individual plan-attempt outcomes within that run. When a process
has died, reconcile its diagnostic status as interrupted rather than leaving it
apparently active forever. This updates audit status only and never resumes
temporary execution state.

Retain original warnings/errors after recovery rather than replacing them
with success. Authentication interruptions appear as warnings and
awaiting-login status, not failed-plan/error counts.

### Retention and alerting

| Category | Default retention |
| --- | --- |
| Diagnostic logs/events, including warnings and recovery history | 30 days |
| Debugging artifacts such as screenshots, snapshots, and traces | 7 days |

Configure periods independently and allow disabling automatic deletion for
either category. Initial retention is age-based, without required size limits.
Clean up only AUDRE-managed diagnostics; do not delete collected entity content,
content revisions, browser sessions, or configuration under this policy.
Retain the provenance required to interpret published records independently of
expiring diagnostic rows; diagnostic cleanup must not cascade-delete records.

Events may outlive their artifacts; MCP must report expired evidence accurately.
Cleanup scheduling and handling of active files remain implementation details.

AUDRE has no initial webhook, email, or messaging notification system. Monitoring
MCP clients decide when and how to alert users. Interactive CLI/login prompts
remain part of normal operation.

## 11. Required extension boundaries

Adding or replacing a component must remain local to its concern:

| Change | Expected extension work |
| --- | --- |
| New website | Site implementation, explicit registration, and interface tests |
| New entity | TOML metadata, schema/rule references as needed; no mandatory website-specific table |
| Entity specialization | Optional parent metadata and explicit overrides |
| New/edited plan | TOML composition and parameters; registered step code where needed |
| AI step replaced with Python | Preserve the input/output semantics and test against examples |
| New model provider | Registration/configuration, adapter if needed, and shared contract tests |
| Model backend replacement | Implement AUDRE's existing contract without rewriting plans |
| Future proxy service | Network configuration integration without changing plan/site logic |

Site registration includes source-specific entity validation. Shared collection
evidence accepts registered site names and named chronological feeds without
requiring every entity to use discussion fields. The Facebook/Reddit contracts
retain their mandatory coupled passes and discussion-specific checks. Other site
implementations define and verify their required source passes. All sites use
the same receipt validation, atomic publication and generic entity storage.

## 12. Illustrative initial pseudo-plan

This sketch guides implementation of general capabilities. It is not executable
syntax, a final TOML schema, or a fixed Facebook/Reddit collection algorithm.
Target lists, first-run lookback, discovery strategy, and traversal belong in
the actual plans and site modules.

```text
External trigger:
  Cron invokes the selected profile roughly 1–3 times daily.

Example plans:
  Facebook collection:
    site: Facebook
    entity: Facebook groups (facebook_groups)
    targets: configured list of roughly 5–10 groups

  Reddit collection:
    site: Reddit
    entity: Reddit subreddits (reddit_subreddits)
    targets: configured list of roughly 5–10 subreddits

Illustrative workflow for either plan:
  Load entity metadata, target configuration, and saved browser session.
  For each target:
    Snapshot independently committed source-feed checkpoints.
    Calculate inclusive feed windows from overlap and the historical backstop.
    Complete both mandatory source passes with validated coverage evidence.
    Collect new posts, comments, replies and required older ancestor context.
    Preserve identity, source dates, and parent-before-child relationships.
    Accumulate temporary results.
  Validate collected values and hierarchy.
  Acquire entity publication ownership.
  Reconcile with current stored records under the entity's tracking policy.
  On whole-plan success: publish records and feed checkpoints atomically.
  Release publication ownership.
  On failure or unattended login deferral: discard partial results.

Plan-design details:
  Initial lookback and timestamp boundaries.
  Discovery of new replies on older posts and coverage limits.
  Concrete step contracts and deterministic versus AI-driven implementations.
```

## 13. Implementation acceptance criteria

These checks express the agreed behavior; they do not authorize implementation
or create a separate product roadmap. Use the Python skill's testing requirements
when implementation is approved.

| Area | Required evidence |
| --- | --- |
| Initialization | `audre init` creates starter configuration and an Alembic-initialized SQLite database; rerunning it preserves existing configuration and data. |
| Starter configuration | Generic entity IDs, plan references, and the default profile agree; configured examples validate, selected empty target lists fail before browsing, and unselected examples may stay empty. |
| Application directories | Initialization and runtime share platform-aware paths; valid XDG overrides work, invalid relative overrides are ignored, and cleanup preserves persistent data and browser sessions. |
| Directory overrides | CLI paths override saved paths, which override platform defaults; custom configuration is rediscovered with only `--config-dir`, and runtime overrides do not rewrite or migrate the saved setup. |
| Credential resolution | Existing environment values beat the selected file; profile changes do not change sources, explicit missing files fail, and shell commands do not leak file-loaded credentials into later commands. |
| Extensibility | A site/entity/provider can be added through its defined boundary without changes to unrelated components. |
| Profiles versus entities | Two profiles reuse the same entity data/identity namespace while keeping browser sessions separate. |
| Profile overlap | A second start of an active profile is declined immediately without disturbing the first. |
| Parallel execution | Overlapping site selections are rejected; valid workers preserve browser/ORM ownership. |
| Entity exclusivity | Competing writers cannot modify one entity concurrently, including from separate processes. |
| Atomic publication | A failed, cancelled, deferred, or crashed plan attempt exposes no partial collection or tracking updates; new attempts restart, and other plans' successful publications remain. Concurrent collectors reconcile against current data under the entity lock. |
| Step interchangeability | Python and AI implementations satisfy equivalent input/output semantics; conditions and bounded loops work with either. |
| AI tools | The model chooses among supplied tools; the runtime executes them with ownership/pacing and validates the result. |
| Model selection | Unset global defaults are allowed until needed; either step kind inherits or overrides provider/model, invalid effective selections fail clearly, and unused providers need no credentials. |
| Record integrity | Identity deduplication, entity-local parent links, parent-first insertion, and skip/update/version policies hold. |
| Partial updates | Omitted fields survive, explicit permitted clearing works, and unchanged data creates no content revision. |
| MCP data queries | Entity/time filters, stable pagination, complete ancestor context, and once-per-entity field definitions return correct results. |
| Access control | OAuth users receive only authorized data, diagnostics, and counts; unscoped events stay local. Password changes, deletion, and permission revocation affect subsequent access as specified. |
| User setup | A fresh installation can create a user, grant configured entities before collection, change its password, and confirm deletion through the documented commands. |
| Login recovery | Saved sessions and optional credentials work; interactive assistance continues an active attempt; cron defers without failure. |
| Pacing | Human-paced mode is default; fast mode removes intentional delays while retaining necessary waits. |
| Diagnostics | Run IDs correlate plan attempts; dead runs are reported as interrupted without resume. Recovery preserves event history, secrets are excluded, retention preserves record provenance, and artifact expiry is represented. |
| Interfaces | Interactive and automated cmd2 commands use the same library; MCP cannot perform operational mutations. |
| Integrations | Selected dependency versions work on Python 3.14; provider contracts and actual ChatGPT OAuth/MCP flow are verified. |
| Database portability | Migrations and relevant integration behavior are checked against the selected production dialect before deployment. |

## 14. Implementation handoff and deferred choices

The architecture and developer-facing behavior above are settled. Once
implementation is authorized, choose straightforward engineering details within
these constraints. The following work does not require reopening the design:

| Area | Implementation responsibility |
| --- | --- |
| Contracts/configuration | Define Python signatures and complete Pydantic/TOML schemas; implement the agreed names, precedence, validation, and inheritance rules; choose explicit syntax for clearing inherited values. |
| Starter workflows | Supply complete generic templates and registered steps; document traversal limits and first-run collection bounds without embedding business-specific targets. |
| Storage | Design tables/indexes, payload-schema evolution, nested-value merging, timestamps, and entity locking; satisfy atomicity and portability requirements. |
| Execution | Implement worker/browser ownership, bounded loops and tool dispatch, retry limits, crash cleanup, and run/attempt diagnostics. |
| Browser | Verify released Camoufox capabilities and session handoff; document fixed credential variables in the generated template; calibrate pacing. |
| CLI | Implement the established command grammar and confirmations; specify machine-output schemas and exit statuses; preserve shell/direct parity. |
| MCP/accounts | Integrate Authlib and the HTTP/MCP library with the documented setup; implement token lifecycle, authorization, queries, cursors, and complete ancestor responses. |
| Diagnostics | Implement capture/redaction, export format, and retention cleanup with active-file and provenance protection. |
| Packaging | Select compatible dependency versions; include templates/migrations; verify editable installation and the README walkthrough. |

Keep the spec, generated examples, CLI help, and README consistent. Verify the
developer path from a clean setup: install, initialize, configure targets and
any required models, validate, authenticate to sites, collect, inspect/export
diagnostics, create/grant a user, and serve authenticated MCP. Exercise both
interactive and unattended execution. Documentation checks alone do not prove
these operations work; implementation acceptance requires the evidence in
section 13.

Deliberately deferred product/operator choices are:

- The production database selection between PostgreSQL and MariaDB.
- Real collection targets and business-specific entities/plans. Generic starter
  workflows still belong in the initial implementation.
- Proxy service/provider and IP-rotation policy.
- Future cloud placement and remote interactive-browser access.
- Direct model calls from the CLI and installable site-plugin discovery.

Hosting and HTTPS ingress remain operator choices. Raise material changes to
agreed behavior with the user, one at a time; routine implementation details
are the implementer's responsibility.

## 15. Technical references

These sources support integration work; released-package behavior must be
verified when dependencies are selected.

- [Camoufox Python interface](https://camoufox.com/python/) and
  [usage](https://camoufox.com/python/usage/).
- [Camoufox cursor behavior](https://camoufox.com/fingerprint/cursor-movement/)
  and [upstream Python README](https://github.com/daijro/camoufox/blob/main/python/README.md).
  Published docs and development branches may describe different humanization
  capabilities; do not assume release parity.
- Playwright [sequential text entry](https://playwright.dev/python/docs/api/class-locator#locator-press-sequentially)
  and [mouse wheel input](https://playwright.dev/python/docs/api/class-mouse#mouse-wheel).
- [Pydantic models](https://docs.pydantic.dev/latest/concepts/models/) and
  [Pydantic AI direct requests](https://ai.pydantic.dev/direct/).
- [cmd2 documentation](https://cmd2.readthedocs.io/en/stable/).
- [XDG Base Directory Specification](https://specifications.freedesktop.org/basedir/latest/)
  and [platformdirs documentation](https://platformdirs.readthedocs.io/en/latest/).
- [Authlib documentation](https://docs.authlib.org/en/stable/) and
  [maintenance/security changelog](https://docs.authlib.org/en/stable/upgrades/changelog.html).
- [OpenAI MCP authentication](https://developers.openai.com/plugins/build/auth).
