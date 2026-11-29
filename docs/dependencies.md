# Dependency baseline

Checked 2026-11-27 on Linux x86_64, CPython 3.14.10. The repository initially
contained four staged design documents and no application code or commits.
No applicable `AGENTS.md` was present in the repository or its ancestors.
The staged documents remain owned by the user; implementation changes are unstaged.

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

The HTTP integration will use Starlette/Uvicorn for MCP and mount the supported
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

Compatibility risks to verify at their ordered gates:

- Camoufox's released API and browser build may differ from current documentation.
  Import/install checks do not prove persistence, visibility handoff, humanization,
  or live website authentication. Phase 12 requires a real local browser; phase 14
  requires developer login and target access. Xvfb and DISPLAY=:1 are available.
- Pydantic AI, cmd2, and MCP have newer major versions. Inspect installed APIs when
  implementing adapters; do not copy older signatures blindly. Model contracts
  need provider translation tests; actual model evidence is separate.
- Authlib server integration must enforce PKCE, audience/resource binding and
  current authorization. Actual ChatGPT discovery and token behavior remain a
  required phase 24 checkpoint, regardless of local HTTP test success.
- SQLite is the development database. PostgreSQL/MariaDB selection, hosting,
  real targets and business-specific plans remain deferred operator choices.

OAuth/MCP uses the installed Authlib grant interfaces and MCP 2.x `MCPServer`.
Real HTTP integration and installed-wheel verification are recorded in phases
22–23. Actual ChatGPT integration remains the separate phase 24 gate.
