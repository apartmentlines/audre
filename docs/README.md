# AUDRE user manual

Start with the [developer quickstart](../README.md) for installation and a first run.

| I want to… | Guide |
| --- | --- |
| Choose sources, profiles, credentials, or installation paths | [Configure AUDRE](configuration.md) |
| Choose SQLite, MariaDB, or PostgreSQL storage | [Choose database storage](configuration.md#choose-database-storage) |
| Log in, run collection, schedule jobs, or stop a run | [Run and schedule collection](runs.md) |
| Adjust collection windows or understand coverage | [Understand collected data](collection.md) |
| Inspect a run's published records from the command line | [Inspect published records](collection.md#inspect-published-records) |
| Read discussions, filter results, or interpret analytics | [Browse results](web.md) |
| Connect an MCP client and manage its access | [Connect clients](mcp.md) |
| Diagnose a failure, follow logs, or export evidence | [Troubleshoot AUDRE](diagnostics.md) |
| Customize a workflow | [Configure advanced plans](pipelines.md) |
| Use an AI step | [Configure models](models.md) |
| Have an agent operate or repair AUDRE | [Use the agent skills](runs.md#use-an-agent) |

Commands in these guides use the default installation. For a custom installation,
append `--config-dir /path/to/config`. In the interactive shell (`audre`), omit
the `audre` prefix. Use `audre help COMMAND` for available command options.
