# MCP serving and authentication

`audre mcp serve` runs independently of collection, using the selected installation
and its existing database. It neither selects a profile nor launches a browser or
model. `mcp serve` inside the shell uses the same service. Common directory,
environment-file, debug, and JSON flags apply to both forms.

For request diagnostics, run:

```text
audre mcp serve --config-dir .audre-dev/config --debug
```

OAuth authorization, registration, and token responses log their route and HTTP
status at INFO; rejected requests log at WARNING. `--debug` also shows MCP,
discovery, and stylesheet request statuses and elapsed time. Boundary warnings
distinguish a Host mismatch from a null or untrusted Origin. Request summaries
omit query strings, credentials, cookies, authorization codes, and response bodies.

The four tools are `records`, `schemas`, `events`, and `status`. They use the
existing query contracts, including record IDs, entity/provenance/time filters,
new-only and ancestor-context modes, schema metadata, and pagination. No tools
control plans, credentials, configuration, accounts, or models.

## OAuth serving

Configure a dedicated public HTTPS origin with no path prefix:

```toml
[mcp]
listen_address = "127.0.0.1"
port = 8000
public_base_url = "https://audre.example.com"
```

Forward HTTPS ingress to the listener, preserving the public Host header.
Advertised URLs come from configuration; forwarded headers cannot override
issuer or resource identity. The service rejects other Host headers and foreign
Origin headers. Requests without an Origin header are supported for MCP clients.
The operator supplies ingress; AUDRE does not provision it.

Create an account with `audre users add NAME` and grant entities with
`audre users grant NAME ENTITY`. Grants can precede collection. Then run:

```text
audre mcp serve
```

The printed connection URL is `https://YOUR_HOST/mcp`. The service exposes
OAuth authorization-server discovery, protected-resource discovery, `/register`,
`/authorize`, and `/token` at the same origin. Authlib handles dynamic client
registration, authorization-code exchange, S256 PKCE, and refresh grants.
Public clients use PKCE; confidential clients may register HTTP Basic or form
client authentication. Redirects match registered URLs exactly and require
HTTPS, except literal loopback HTTP callback IPs.

For a ChatGPT connection, select OAuth with dynamic client registration and
leave optional client ID and client secret fields empty. These fields identify
an OAuth application, not an AUDRE user. Enter the AUDRE username and password
only on AUDRE's sign-in and consent page. An unregistered client ID produces
`invalid_client` before login; the server logs the error category without
including the authorization URL, state, or credentials.

Consent requires an AUDRE password and explicitly permits only reading the
account's currently granted entities. Signed, expiring consent sessions bind
CSRF tokens to the authorization request. Authorization and token requests
must include `resource=https://YOUR_HOST/mcp`; the scope is `audre:read`.
Consent responses use `Referrer-Policy: strict-origin` so browser form submissions
retain their same-origin identity without sending authorization paths or query
parameters in the referrer. Null and foreign request origins remain rejected.
The consent page's `form-action` policy permits AUDRE and the validated callback
origin so Chromium browsers can follow the OAuth redirect after submission.
Only registered, validated redirect destinations enter that policy.

Authorization codes expire after five minutes and are consumed atomically.
Access tokens expire after one hour. Refresh credentials rotate and have an
absolute thirty-day lifetime. Replaying a rotated refresh credential revokes
remaining credentials for that user/client pair. Password changes, deletion,
and inactive accounts invalidate access; entity revocation affects the next
query even while an access token remains unexpired.

The database stores code/token digests, hashed confidential-client secrets, and
automatically generated session-signing material. Initialized installation
permissions protect this material. Restarting the service retains clients,
unused codes, tokens, and consent-session signing state. No manual OAuth schema
or secret setup is needed after `audre init`.

Protected reads enforce current grants before counts, schemas, ancestor
expansion, and diagnostic summaries. Unscoped events remain local. Mixed-entity
diagnostics exclude unauthorized fields. OAuth protocol state writes do not
grant access to application mutations.

## Local development without authentication

```text
audre mcp serve --no-auth --config-dir .audre-dev/config
```

This invocation requires a literal loopback listener IP (`127.0.0.1` or `::1`),
uses a local HTTP URL, and requires no public origin, users, grants, or OAuth
state. It exposes all local entities and local diagnostics, including unscoped
events, through the same four read-only tools. OAuth endpoints are not mounted.
Host/Origin checks allow only the configured local address. The startup message
explicitly identifies authentication as disabled. Do not expose this mode
through public ingress. Omitting the flag restores mandatory OAuth.

## Verification and client limits

Real loopback HTTP tests cover both modes, code/refresh expiry, S256 enforcement,
CSRF and redirect rejection, token resource/issuer checks, refresh replay, two
users, permission changes, record counts and ancestor scope, mixed diagnostics,
and service restart. Separate CLI processes exercise both modes, custom paths,
an alternate env file, and grants before first collection. The built wheel was
also tested from an isolated installation directory, including headless native
login, starter-plan collection, and MCP. OAuth tests simulate HTTPS ingress over local HTTP; they do
not prove deployment TLS or the external ChatGPT client.

Dynamic registration is supported; client-ID metadata document retrieval is not
advertised. Actual ChatGPT discovery, consent, queries, revocation, password
invalidation and retained access after restart passed developer checkpoint 24;
see [the client evidence](developer-checkpoint-c.md).

The headless consent tests cover Camoufox/Firefox and Chromium, including browser
origin/referrer handling and redirects for both approval and denial. Install the
additional test browser with `python -m playwright install chromium` before
running `pytest -m browser`. The HTML and CSS are included in the wheel under
`audre/mcp/templates` and `audre/mcp/static` by the `src/audre` package selection.

The implementation uses the installed Authlib grant interfaces and MCP 2.x
`MCPServer`. See [Authlib's authorization-server documentation](https://docs.authlib.org/en/latest/flask/1/authorization-server.html)
and the [MCP authorization specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization).
