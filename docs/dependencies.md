# Dependency baseline

Verified on Linux x86_64 with CPython 3.14.10 and SQLite 3.37.2. The active
`audre` environment installs this repository as an editable package. Runtime
dependencies are pinned in `pyproject.toml`; `requirements-dev.lock` records the
resolved development set. See [acceptance evidence](acceptance.md) for the final
verification results and the distinction between controlled and live checks.

Selected releases from the package index:

| Component | Selected version | Integration |
| --- | --- | --- |
| Camoufox | 0.5.9 | Synchronous persistent Playwright contexts |
| Pydantic AI slim | 2.76.0 | Direct requests; OpenAI, Anthropic, Google, OpenRouter extras |
| cmd2 | 4.4.3 | Shared argparse command definitions |
| SQLAlchemy | 2.1.9 | Synchronous ORM and explicit transactions |
| Alembic | 1.20.1 | Packaged migrations |
| Authlib | 1.9.10 | Flask authorization server and grant implementations |
| MCP SDK | 2.3.0 | Official Python SDK, HTTP transport |

The HTTP integration uses Starlette/Uvicorn for MCP and mounts the supported
Authlib Flask authorization server through a2wsgi. This keeps OAuth grant logic
inside Authlib and transport-specific asynchronous work outside synchronous
plans/browser workers. Supporting libraries: platformdirs, python-dotenv,
jsonschema, argon2-cffi and portalocker. LiteLLM is excluded.

Official references inspected:

- [Camoufox persistent contexts and launch options](https://camoufox.com/python/usage/).
- [Pydantic AI direct requests](https://pydantic.dev/docs/ai/core-concepts/direct/).
- [cmd2 framework](https://cmd2.readthedocs.io/en/stable/).
- [SQLAlchemy release history](https://docs.sqlalchemy.org/en/20/changelog/changelog_20.html).
- [Alembic release history](https://alembic.sqlalchemy.org/en/latest/changelog.html).
- [Authlib release history](https://docs.authlib.org/en/stable/upgrades/changelog.html)
  and [supported Flask server](https://docs.authlib.org/en/stable/oauth2/authorization-server/flask/authorization-server.html).
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).

Verification scope and limitations:

- Camoufox Python 0.5.9, browser 158.0.1-beta.41 and Playwright 1.62.0 have real
  headless persistence, ownership, pacing, recovery and collection fixture coverage.
  Developer checkpoints separately verify actual site login and source content.
  Linux is the verified execution platform; macOS/Windows browser behavior is
  unverified even though native directory resolution is supported.
- All four provider adapters exercise real SDK translation with controlled HTTP
  responses. No live model provider is claimed verified; the starter plans do
  not call models or require provider credentials.
- Authlib PKCE, resource binding, token lifecycle and current authorization have
  HTTP/process/browser coverage. Actual ChatGPT/Vivaldi connection, scoped queries,
  revocation, password invalidation and restart passed developer checkpoint 24.
- SQLite is verified. Production PostgreSQL/MariaDB selection and dialect testing,
  production hosting, and business-specific plans remain operator choices.

OAuth/MCP uses the installed Authlib grant interfaces and MCP 2.x `MCPServer`.
Real HTTP integration and installed-wheel verification are recorded in phases
22–23. Actual ChatGPT integration evidence is recorded in
[checkpoint C](developer-checkpoint-c.md).
