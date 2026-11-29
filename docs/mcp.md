# Connect MCP clients

MCP provides read-only access to collected records, schemas, logs, and execution
status. It runs independently of collection and cannot start jobs or change
configuration. Choose local development access or authenticated remote access.

## Connect locally

```sh
audre mcp serve --no-auth
```

Connect your local MCP client to the printed URL, normally
`http://127.0.0.1:8000/mcp`. This mode requires a literal loopback listener address
and exposes all local entities and diagnostics without accounts. Keep it local;
use OAuth for public ingress. Ctrl-C stops the server.

## Connect through HTTPS and OAuth

Edit the existing `[mcp]` table in `audre.toml`:

```toml
[mcp]
listen_address = "127.0.0.1"
port = 8000
public_base_url = "https://audre.example.com"
```

Replace the public URL with your HTTPS origin, without a path prefix. Configure
your tunnel or reverse proxy to forward to the listener and preserve the public
Host header. AUDRE supplies the OAuth endpoints; you supply HTTPS ingress.

Create an account and grant the entities it may read:

```sh
audre users add alice
audre users grant alice reddit_subreddits
audre users grant alice facebook_groups
audre mcp serve
```

Account creation prompts for a password. Configure your client with the printed
`https://YOUR_HOST/mcp` URL and OAuth. For a client supporting dynamic registration,
let it register its own client ID; optional manually supplied client ID/secret
fields can remain empty. Enter the AUDRE username and password on AUDRE's sign-in
page. An OAuth client ID identifies an application, not your AUDRE user.

Clients need authorization-code OAuth with S256 PKCE and resource
`https://YOUR_HOST/mcp`, with scope `audre:read`. Dynamic registration is supported;
client-ID metadata document retrieval is not. Restarting AUDRE retains registered
clients and authorization. Expired or invalidated credentials require reconnecting.

## Manage accounts and access

```sh
audre users list
audre users passwd alice
audre users grant alice reddit_subreddits
audre users revoke alice facebook_groups
audre users delete alice
```

New users start with no entity access. Grants can precede collection. Accounts
are separate from collection profiles and website logins. Usernames start with
an ASCII letter or digit and accept letters, digits, dots, underscores, and
hyphens (1–100 characters); they are normalized to lowercase. Passwords accept
12–1024 characters and exclude line breaks and NUL.

Revocation affects the next query. Password changes invalidate existing access;
deleting an account preserves collected data. Deletion prompts for confirmation.
For automation, `add` and `passwd` accept `--password-stdin` to read one line from
redirected input; `delete --yes` confirms deletion. Passwords are supplied through
hidden prompts or stdin, never command arguments.

## Query records and status

The client discovers four tools:

| Tool | Use |
| --- | --- |
| `records` | Filter and page through records, optionally with ancestors |
| `schemas` | Understand the fields of permitted entities |
| `events` | Read recorded logs and catch up later |
| `status` | Inspect current runs, plan outcomes, and scheduled retries |

For a conversational client, ask “Show recent Reddit comments with their parent
posts” or “Explain why the latest collection failed.” For direct tool calls, use
the discovered schema. These are example `records` arguments:

```json
{"query":{"entities":["reddit_subreddits"],"mode":"new_in_context","time_field":"source_posted","since":"2026-11-28T00:00:00Z","until":"2026-11-29T00:00:00Z","page_size":50}}
```

Replace the dates with the interval you want. `since` is inclusive; `until` is
exclusive. `time_field` accepts `source_posted`, `first_published` (default), or
`content_changed`. `new_only` returns matches; `new_in_context` also includes
available ancestors, which are marked as context and can repeat between pages.

Pass `next_cursor` as `cursor` with the same selection until it is null. Pages fix which
observations match but return current stored values. For incremental reading,
save the completed sweep's `next_after_publication` and supply it as
`after_publication` on the next sweep. Use `content_changed` to include updates,
or `first_published` for newly collected records. Responses contain complete
payloads and schemas; overly large responses fail explicitly. Reduce `page_size`
or increase the response bounds exposed by the tool schema.

## Read logs through a client

These are `events` arguments, followed by a `status` example:

```json
{"query":{"entities":["reddit_subreddits"],"severity":"warning","tail":50}}
```

```json
{"query":{"entities":["reddit_subreddits"],"outcomes":["retrying","awaiting_login"],"page_size":20}}
```

Events are bounded history, not a live stream. Pass `next_cursor` as `cursor`
to finish pages, then use `resume_cursor` as `resume` to catch up later with the
same filters. Supply only one of `tail`, `cursor`, or `resume` per request.
`tail: 0` starts a position without returning history. Use the local
[log follower](diagnostics.md#follow-and-filter-logs) for live monitoring.

Permissions are checked on every request. Users see only their granted entities;
partially visible runs can report a scoped or unknown outcome. Local-only events
stay local. Permission changes can invalidate cursors; start a new query then.

## Troubleshoot a connection

In a second terminal using the same installation:

```sh
audre logs --operation library.log --debug --tail 0 --follow
```

| Problem | Check |
| --- | --- |
| Discovery cannot reach AUDRE | HTTPS ingress, listener port, and the configured public origin |
| Host or Origin rejected | Proxy preserves the public Host; the client uses the configured origin |
| `invalid_client` before login | Use dynamic registration or the client's registered ID, rather than an AUDRE username |
| Login succeeds but no records appear | Entity grants, selected installation, and successful collection |
| Access stops after a password or grant change | Reauthorize or restart the query with current permissions |

Use [diagnostic export](diagnostics.md#export-evidence) when logs alone are
insufficient.
