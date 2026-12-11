# AUDRE user manual

Start with the [developer quickstart](../README.md) for installation and a first run.

| I want to… | Guide |
| --- | --- |
| Understand the concepts, data flow, and target lifecycle | [AUDRE in three diagrams](overview.md) |
| Choose sources, profiles, credentials, or installation paths | [Configure AUDRE](configuration.md) |
| List sites, profiles, entities, plans, targets, or application settings | [Inspect configuration](configuration.md#inspect-configuration) |
| Run only selected plans or targets | [Select collection work](runs.md#run-selected-plans-or-targets) |
| Choose SQLite, MariaDB, or PostgreSQL storage | [Choose database storage](configuration.md#choose-database-storage) |
| Apply schema migrations after updating AUDRE | [Upgrade the database schema](configuration.md#upgrade-the-database-schema) |
| Log in, run collection, schedule jobs, or stop a run | [Run and schedule collection](runs.md) |
| Run parallel profiles with automatic target repair and resume | [Supervise profiles](supervision.md) |
| Adjust collection windows or understand coverage | [Understand collected data](collection.md) |
| Inspect a run's published records from the command line | [Inspect published records](collection.md#inspect-published-records) |
| Inspect entity counts and target metadata, or clear collected data | [Manage stored entity data](collection.md#manage-stored-entity-data) |
| Back up extracted data or restore a database archive | [Back up and restore](backups.md) |
| Read discussions, filter results, or interpret analytics | [Browse results](web.md) |
| Search collected content or repair index coverage | [Set up and use search](search.md) |
| Browse targets and membership history | [Inspect targets](web.md#inspect-targets) |
| Connect an MCP client and manage its access | [Connect clients](mcp.md) |
| Run MCP and Meilisearch as Linux user services | [Install user services](mcp.md#run-as-user-services-on-linux) |
| Diagnose a failure, follow logs, or export evidence | [Troubleshoot AUDRE](diagnostics.md) |
| Clean up old diagnostics and reclaim SQLite space | [Clean up diagnostics](diagnostics.md#clean-up-diagnostics) |
| Customize a workflow | [Configure advanced plans](pipelines.md) |
| Use an AI step | [Configure models](models.md) |
| Have an agent operate or repair AUDRE | [Use the agent skills](runs.md#use-an-agent) |
| Select and run tests, including opt-in live tests | [Run tests](testing.md) |

Commands in these guides use the default installation. For a custom installation,
append `--config-dir /path/to/config`. In the interactive shell (`audre`), omit
the `audre` prefix. Use `audre help COMMAND` for available command options.
