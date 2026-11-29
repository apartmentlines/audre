# Accounts and authorized observation

`UserService` implements create/list/password-change/delete/grant/revoke operations
for a trusted local operator. The `users` CLI commands call these same services.
OAuth uses these accounts through Authlib. Account subjects are UUIDs and are
independent of profiles, website credentials, model providers and the username's
spelling.

Usernames contain 1–100 ASCII letters, digits, dots, underscores or hyphens and
begin with a letter or digit. They are normalized to lowercase for consistent
uniqueness across database dialects. Recreating a deleted username creates a new
subject; its old tokens/principals cannot regain access.

Passwords contain 12–1024 characters, cannot be blank, and cannot contain line
breaks or NUL characters. The established argon2-cffi PasswordHasher stores
Argon2id hashes with unique salts. Plaintext passwords are never persisted or
returned in account views. Authentication returns only the stable subject and
credential generation, not a cached list of permissions.

New accounts have no grants. Granting resolves the configured entity definition
and creates its namespace without publishing dummy records. Repeating a grant or
revocation is harmless. An existing namespace can be revoked even if its config
file was subsequently removed. Unknown accounts/entities and malformed inputs
fail without partial account changes.

Password changes atomically advance the user's credential generation and remove
persisted authorization codes/access/refresh grants. Every protected observation
checks that generation and the user's current active status. Account deletion
cascades to grants and authentication material, but never records, revisions,
publication provenance or audit history. Entity revocation is enforced on the
next protected request without waiting for token expiry.

`AuthorizedObservation` exposes only records, schemas, events and status. Each
call resolves current permissions before querying. Explicit unauthorized entity
requests are denied; an inaccessible record ID returns no match, count, schema
or ancestors. An unrestricted entity filter means the user's granted set, not all
entities. Profile provenance never grants access.

Schema reads can return permitted configured definitions before collection and
retain versioned published definitions afterward. Unscoped events stay local.
Mixed-entity event details are restricted to permitted entity-specific fields;
remote summaries and counts exclude hidden attempts and errors. The actual OAuth
token protocol and ChatGPT integration are verified in phases 22–24; see
[the recorded client evidence](developer-checkpoint-c.md).
