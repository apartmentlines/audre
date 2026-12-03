# Connect MCP clients

MCP provides read-only access to collected data, analytics, and diagnostics. It
runs independently of collection and cannot start jobs or change configuration.
Choose local development access or authenticated remote access.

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

## Run as user services on Linux

The [example units](../examples/systemd/) assume Meilisearch at
`/usr/local/bin/meilisearch`, curl at `/usr/bin/curl`, and AUDRE installed in the
pyenv virtualenv `audre` under `~/.pyenv`. Configure HTTPS/OAuth as above and
[enable search](search.md#enable-search), using AUDRE's
[default Linux directories](configuration.md#choose-installation-paths).

From the repository root, install the units as your normal user:

```sh
install -d -m 700 ~/.config/systemd/user ~/.local/share/meilisearch
install -m 600 examples/systemd/meilisearch.service examples/systemd/audre-mcp.service ~/.config/systemd/user/
${EDITOR:-vi} ~/.config/systemd/user/meilisearch.service ~/.config/systemd/user/audre-mcp.service
```

Replace `your_secret_key_here` with the same secret in both installed files and
adjust the commented settings as needed. Then enable and start both services:

```sh
systemctl --user daemon-reload
systemctl --user enable --now meilisearch.service audre-mcp.service
systemctl --user status meilisearch.service audre-mcp.service
```

Both should report `active (running)`. AUDRE's startup waits for Meilisearch's
HTTP health check to succeed. To start at boot and keep running after logout:

```sh
loginctl enable-linger "${USER}"
```

View the latest 100 journal entries for either service; add `-f` to follow live:

```sh
journalctl --user -u meilisearch.service -n 100
journalctl --user -u audre-mcp.service -n 100
```

## Manage accounts and access

```sh
audre users list
audre users passwd alice
audre users grant alice reddit_subreddits
audre users revoke alice facebook_groups
audre users delete alice
```

New users start with no entity access. Grants can precede collection. Accounts
are separate from collection profiles and website logins.

Revocation affects the next query. Password changes invalidate existing access;
deleting an account preserves collected data. Deletion prompts for confirmation.
For automation, `add` and `passwd` accept `--password-stdin` to read one line from
redirected input; `delete --yes` confirms deletion. Passwords are supplied through
hidden prompts or stdin, never command arguments.

## Ask about collected data

For relevance-ranked content queries, enable [indexed search](search.md).

Ask your client to find a community by name, read a full discussion, compare
recorded membership or discussion activity over time, check collection coverage,
or inspect captured evidence of a failure. Results cover the entities granted to
your account; a shared run may show a partial or unknown outcome when other
entities are inaccessible.

## Troubleshoot a connection

To watch a connection attempt, use a second terminal with the same installation;
see [live-follow requirements](diagnostics.md#follow-and-filter-logs):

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

After reproducing the failure, save recent logs to `mcp-connection.jsonl` in the
current directory for diagnosis:

```sh
audre logs --operation library.log --debug --tail 100 --json > mcp-connection.jsonl
```
